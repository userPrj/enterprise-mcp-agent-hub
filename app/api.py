"""Pure-stdlib HTTP + JSON-RPC 2.0 MCP Server & interactive Upwork-compliant UI."""
from __future__ import annotations

import json
import os
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Dict

from app.mcp_server import TOOL_SCHEMAS, handle_jsonrpc

STATIC_HTML = Path(__file__).resolve().parent / "static" / "index.html"


class MCPHandler(BaseHTTPRequestHandler):
    def _send_json(self, payload: Dict[str, Any], code: int = 200) -> None:
        raw = json.dumps(payload, indent=2).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _send_html(self, html: str, code: int = 200) -> None:
        raw = html.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:  # noqa: N802
        if self.path in ("/", "/index.html"):
            self._send_html(STATIC_HTML.read_text(encoding="utf-8"))
        elif self.path == "/health":
            self._send_json({"status": "ok", "service": "enterprise-mcp-agent-hub"})
        elif self.path == "/api/tools":
            self._send_json({"tools": TOOL_SCHEMAS})
        else:
            self._send_json({"error": "Not found"}, code=404)

    def do_POST(self) -> None:  # noqa: N802
        if self.path not in ("/mcp", "/api/invoke"):
            self._send_json({"error": "Not found"}, code=404)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            if self.path == "/api/invoke":
                rpc_req = {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": body.get("name", ""), "arguments": body.get("arguments") or {}},
                }
            else:
                rpc_req = body
            resp = handle_jsonrpc(rpc_req)
            self._send_json(resp)
        except json.JSONDecodeError:
            self._send_json({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}, code=400)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


def main() -> None:
    port = int(os.environ.get("PORT", "8080"))
    server = HTTPServer(("0.0.0.0", port), MCPHandler)
    print(f"Enterprise MCP Agent Hub listening on http://0.0.0.0:{port}")
    server.serve_forever()


if __name__ == "__main__":
    main()
