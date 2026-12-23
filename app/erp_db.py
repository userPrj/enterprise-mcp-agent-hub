"""Windows-safe SQLite ERP database with strict read-only SQL guardrails & idempotent PO writes."""
from __future__ import annotations

import json
import os
import re
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
DEFAULT_DB = Path(os.environ.get("ERP_DB_PATH", str(Path(__file__).resolve().parent.parent / "erp_demo.db")))

FORBIDDEN_SQL = re.compile(
    r"\b(insert|update|delete|drop|alter|create|attach|detach|pragma|replace|vacuum|truncate)\b",
    re.I,
)


@contextmanager
def erp_session(db_path: Path = DEFAULT_DB) -> Iterator[sqlite3.Connection]:
    """Guarantees connection close in finally: to prevent WinError 32 file locks on Windows."""
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        _init_and_seed(conn)
        yield conn
        conn.commit()
    finally:
        conn.close()


def _init_and_seed(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS vendors (
            vendor_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            tier TEXT NOT NULL,
            on_time_pct REAL NOT NULL,
            soc2_status TEXT NOT NULL,
            watchlist INTEGER NOT NULL,
            region TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS inventory (
            sku TEXT PRIMARY KEY,
            plant TEXT NOT NULL,
            on_hand INTEGER NOT NULL,
            reorder_point INTEGER NOT NULL,
            unit_cost_usd REAL NOT NULL,
            primary_vendor TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS purchase_orders (
            po_id TEXT PRIMARY KEY,
            vendor_id TEXT NOT NULL,
            sku TEXT NOT NULL,
            qty INTEGER NOT NULL,
            total_usd REAL NOT NULL,
            status TEXT NOT NULL,
            idempotency_key TEXT UNIQUE NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS api_audit_log (
            audit_id TEXT PRIMARY KEY,
            created_at TEXT NOT NULL,
            tool_name TEXT NOT NULL,
            status TEXT NOT NULL,
            summary TEXT NOT NULL
        )
        """
    )
    count = conn.execute("SELECT COUNT(*) FROM vendors").fetchone()[0]
    if count == 0:
        seed = json.loads((DATA_DIR / "erp_seed.json").read_text(encoding="utf-8"))
        for v in seed["vendors"]:
            conn.execute(
                "INSERT OR IGNORE INTO vendors VALUES (?,?,?,?,?,?,?)",
                (v["vendor_id"], v["name"], v["tier"], v["on_time_pct"], v["soc2_status"], v["watchlist"], v["region"]),
            )
        for i in seed["inventory"]:
            conn.execute(
                "INSERT OR IGNORE INTO inventory VALUES (?,?,?,?,?,?)",
                (i["sku"], i["plant"], i["on_hand"], i["reorder_point"], i["unit_cost_usd"], i["primary_vendor"]),
            )
        for p in seed["purchase_orders"]:
            conn.execute(
                "INSERT OR IGNORE INTO purchase_orders VALUES (?,?,?,?,?,?,?)",
                (p["po_id"], p["vendor_id"], p["sku"], p["qty"], p["total_usd"], p["status"], p["idempotency_key"]),
            )


def log_audit(tool_name: str, status: str, summary: str, db_path: Path = DEFAULT_DB) -> None:
    with erp_session(db_path) as conn:
        conn.execute(
            "INSERT INTO api_audit_log (audit_id, created_at, tool_name, status, summary) VALUES (?,?,?,?,?)",
            (f"aud_{uuid.uuid4().hex[:10]}", datetime.now(timezone.utc).isoformat(), tool_name, status, summary[:240]),
        )


def run_safe_sql(query: str, max_rows: int = 25, db_path: Path = DEFAULT_DB) -> Dict[str, Any]:
    q = (query or "").strip()
    if not q:
        return {"ok": False, "error": "SQL query is empty."}
    if ";" in q.rstrip(";"):
        log_audit("query_erp_sql", "blocked", "Multi-statement SQL rejected", db_path)
        return {"ok": False, "error": "Multiple SQL statements are blocked."}
    q = q.rstrip(";")
    if not q.lower().startswith("select"):
        log_audit("query_erp_sql", "blocked", f"Non-SELECT query rejected: {q[:60]}", db_path)
        return {"ok": False, "error": "Only read-only SELECT queries are permitted."}
    if FORBIDDEN_SQL.search(q):
        log_audit("query_erp_sql", "blocked", f"Forbidden SQL keyword rejected: {q[:60]}", db_path)
        return {"ok": False, "error": "Forbidden mutating or DDL keyword detected."}

    with erp_session(db_path) as conn:
        cur = conn.execute(q)
        cols = [d[0] for d in cur.description] if cur.description else []
        rows = [dict(zip(cols, r)) for r in cur.fetchmany(max_rows)]

    log_audit("query_erp_sql", "ok", f"Returned {len(rows)} row(s)", db_path)
    return {"ok": True, "columns": cols, "row_count": len(rows), "rows": rows}


def get_vendor_risk(vendor_id: str, db_path: Path = DEFAULT_DB) -> Dict[str, Any]:
    vid = (vendor_id or "").strip().upper()
    with erp_session(db_path) as conn:
        row = conn.execute("SELECT * FROM vendors WHERE vendor_id = ?", (vid,)).fetchone()
    if not row:
        log_audit("check_vendor_risk_api", "not_found", f"Vendor {vid} not found", db_path)
        return {"ok": False, "error": f"Vendor '{vid}' not found in ERP."}

    v = dict(row)
    risk_tier = "HIGH" if v["watchlist"] or v["soc2_status"] != "verified" else ("MEDIUM" if v["on_time_pct"] < 95.0 else "LOW")
    log_audit("check_vendor_risk_api", "ok", f"Checked {vid} -> risk_tier={risk_tier}", db_path)
    return {
        "ok": True,
        "vendor": v,
        "risk_tier": risk_tier,
        "requires_vp_signoff": bool(v["watchlist"] or v["soc2_status"] != "verified"),
    }


def create_po_draft(
    vendor_id: str,
    sku: str,
    qty: int,
    idempotency_key: str,
    db_path: Path = DEFAULT_DB,
) -> Dict[str, Any]:
    vid = (vendor_id or "").strip().upper()
    sku_code = (sku or "").strip().upper()
    idem = (idempotency_key or "").strip()
    if qty <= 0:
        return {"ok": False, "error": "qty must be a positive integer."}
    if not idem:
        return {"ok": False, "error": "idempotency_key is required to prevent duplicate POs."}

    with erp_session(db_path) as conn:
        existing = conn.execute("SELECT * FROM purchase_orders WHERE idempotency_key = ?", (idem,)).fetchone()
        if existing:
            log_audit("create_po_draft", "idempotent_replay", f"Replayed {existing['po_id']} for key={idem}", db_path)
            return {
                "ok": True,
                "idempotent_replay": True,
                "purchase_order": dict(existing),
                "message": "Duplicate request safely returned existing PO without double-creation.",
            }

        vendor = conn.execute("SELECT * FROM vendors WHERE vendor_id = ?", (vid,)).fetchone()
        inv = conn.execute("SELECT * FROM inventory WHERE sku = ?", (sku_code,)).fetchone()
        if not vendor:
            return {"ok": False, "error": f"Unknown vendor_id: {vid}"}
        if not inv:
            return {"ok": False, "error": f"Unknown sku: {sku_code}"}

        total_usd = round(float(inv["unit_cost_usd"]) * int(qty), 2)
        needs_approval = total_usd > 10000.0 or bool(vendor["watchlist"]) or vendor["soc2_status"] != "verified"
        status = "pending_vp_approval" if needs_approval else "draft_ready"
        po_id = f"PO-2026-{uuid.uuid4().hex[:5].upper()}"

        conn.execute(
            "INSERT INTO purchase_orders (po_id, vendor_id, sku, qty, total_usd, status, idempotency_key) VALUES (?,?,?,?,?,?,?)",
            (po_id, vid, sku_code, int(qty), total_usd, status, idem),
        )
        po = {
            "po_id": po_id,
            "vendor_id": vid,
            "sku": sku_code,
            "qty": int(qty),
            "total_usd": total_usd,
            "status": status,
            "idempotency_key": idem,
        }

    reason = "total > $10k or watchlist/SOC2 exception" if needs_approval else "within auto-draft policy"
    log_audit("create_po_draft", status, f"{po_id} ${total_usd} ({reason})", db_path)
    return {"ok": True, "idempotent_replay": False, "purchase_order": po, "approval_reason": reason}


def list_audit_log(limit: int = 10, db_path: Path = DEFAULT_DB) -> List[Dict[str, Any]]:
    with erp_session(db_path) as conn:
        rows = conn.execute(
            "SELECT audit_id, created_at, tool_name, status, summary FROM api_audit_log ORDER BY created_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]
