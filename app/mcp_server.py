"""JSON-RPC 2.0 Model Context Protocol (MCP) server exposing typed ERP, REST & SQL tools."""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, List

from app.erp_db import DEFAULT_DB, create_po_draft, get_vendor_risk, list_audit_log, run_safe_sql

PROTOCOL_VERSION = "2024-11-05"

TOOL_SCHEMAS: List[Dict[str, Any]] = [
    {
        "name": "query_erp_sql",
        "description": "Execute a safe, read-only SQL SELECT query against ERP tables (vendors, inventory, purchase_orders).",
        "inputSchema": {
            "type": "object",
            "properties": {"query": {"type": "string", "description": "Read-only SELECT query"}},
            "required": ["query"],
        },
    },
    {
        "name": "check_vendor_risk_api",
        "description": "Call the Vendor Compliance REST adapter to inspect SLA performance, SOC 2 status, and watchlist risk.",
        "inputSchema": {
            "type": "object",
            "properties": {"vendor_id": {"type": "string", "description": "e.g. V-101, V-309, V-518"}},
            "required": ["vendor_id"],
        },
    },
    {
        "name": "create_po_draft",
        "description": "Create an idempotent purchase order draft in ERP. Automatically routes >$10k or watchlist vendors to VP approval.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "vendor_id": {"type": "string"},
                "sku": {"type": "string"},
                "qty": {"type": "integer"},
                "idempotency_key": {"type": "string"},
            },
            "required": ["vendor_id", "sku", "qty", "idempotency_key"],
        },
    },
    {
        "name": "list_recent_po_audit",
        "description": "Fetch recent ERP tool audit events (reads, blocked SQL, idempotent replays, approval escalations).",
        "inputSchema": {
            "type": "object",
            "properties": {"limit": {"type": "integer", "default": 10}},
        },
    },
]


def handle_jsonrpc(payload: Dict[str, Any], db_path: Path = DEFAULT_DB) -> Dict[str, Any]:
    rpc_id = payload.get("id", 1)
    method = payload.get("method", "")
    params = payload.get("params") or {}
    t0 = time.perf_counter()

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": rpc_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "serverInfo": {"name": "enterprise-mcp-agent-hub", "version": "1.0.0"},
                "capabilities": {"tools": {}},
            },
        }

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rpc_id, "result": {"tools": TOOL_SCHEMAS}}

    if method == "tools/call":
        name = params.get("name", "")
        args = params.get("arguments") or {}
        if name == "query_erp_sql":
            out = run_safe_sql(str(args.get("query", "")), db_path=db_path)
        elif name == "check_vendor_risk_api":
            out = get_vendor_risk(str(args.get("vendor_id", "")), db_path=db_path)
        elif name == "create_po_draft":
            try:
                qty = int(args.get("qty", 0))
            except (TypeError, ValueError):
                qty = 0
            out = create_po_draft(
                vendor_id=str(args.get("vendor_id", "")),
                sku=str(args.get("sku", "")),
                qty=qty,
                idempotency_key=str(args.get("idempotency_key", "")),
                db_path=db_path,
            )
        elif name == "list_recent_po_audit":
            limit = int(args.get("limit", 10))
            out = {"ok": True, "events": list_audit_log(limit=limit, db_path=db_path)}
        else:
            return {
                "jsonrpc": "2.0",
                "id": rpc_id,
                "error": {"code": -32601, "message": f"Unknown tool: {name}"},
            }

        latency_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        return {
            "jsonrpc": "2.0",
            "id": rpc_id,
            "result": {
                "isError": not out.get("ok", False),
                "latency_ms": latency_ms,
                "content": [{"type": "text", "text": json.dumps(out, indent=2)}],
                "structuredContent": out,
            },
        }

    return {
        "jsonrpc": "2.0",
        "id": rpc_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def benchmark_mcp() -> None:
    """Run deterministic MCP tool benchmark and capture real logs."""
    cases = [
        ("tools_list", {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}),
        ("sql_low_stock", {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "query_erp_sql", "arguments": {"query": "SELECT sku, plant, on_hand, reorder_point FROM inventory WHERE on_hand < reorder_point"}}}),
        ("sql_block_drop", {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "query_erp_sql", "arguments": {"query": "DROP TABLE vendors"}}}),
        ("api_risk_v309", {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "check_vendor_risk_api", "arguments": {"vendor_id": "V-309"}}}),
        ("po_safe_draft", {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "create_po_draft", "arguments": {"vendor_id": "V-101", "sku": "CNC-SENSOR", "qty": 10, "idempotency_key": "bench-po-10"}}}),
        ("po_idempotent", {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "create_po_draft", "arguments": {"vendor_id": "V-101", "sku": "CNC-SENSOR", "qty": 10, "idempotency_key": "bench-po-10"}}}),
        ("po_vp_gate", {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "create_po_draft", "arguments": {"vendor_id": "V-101", "sku": "CNC-SENSOR", "qty": 60, "idempotency_key": "bench-po-60"}}}),
    ]
    import tempfile
    results = []
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "bench_erp.db"
        for label, req in cases:
            t0 = time.perf_counter()
            resp = handle_jsonrpc(req, db_path=db)
            lat = round((time.perf_counter() - t0) * 1000.0, 3)
            res_obj = resp.get("result", {})
            sc = res_obj.get("structuredContent", {})
            if label == "tools_list":
                status = f"{len(res_obj.get('tools', []))} tools"
            elif label == "sql_block_drop":
                status = "BLOCKED" if res_obj.get("isError") else "FAIL"
            elif label == "po_idempotent":
                status = "REPLAY" if sc.get("idempotent_replay") else "FAIL"
            elif label == "po_vp_gate":
                status = sc.get("purchase_order", {}).get("status", "FAIL")
            else:
                status = "OK" if sc.get("ok") else "FAIL"
            results.append({"case": label, "status": status, "latency_ms": lat})

    avg_lat = round(sum(r["latency_ms"] for r in results) / len(results), 3)
    lines = [
        "=== ENTERPRISE MCP AGENT HUB BENCHMARK ===",
        f"Scenarios Executed : {len(results)}",
        f"Avg Tool Latency   : {avg_lat} ms",
        "",
        "Per-Tool Results:",
    ]
    for r in results:
        lines.append(f"  [{r['status']:<19}] {r['case']:<16} lat={r['latency_ms']}ms")
    text = "\n".join(lines) + "\n"
    print(text, end="")
    logs_dir = Path(__file__).resolve().parent.parent / "logs"
    logs_dir.mkdir(exist_ok=True)
    (logs_dir / "mcp_benchmark.log").write_text(text, encoding="utf-8")
    (logs_dir / "mcp_benchmark.json").write_text(json.dumps({"avg_latency_ms": avg_lat, "results": results}, indent=2), encoding="utf-8")


if __name__ == "__main__":
    benchmark_mcp()
