# EnterpriseMCP — AI Agent Integration Hub (MCP · APIs · SQL)

Independent R&D Demonstration (Synthetic Data) for B2B Procurement Operations.
Zero external database setup required—runs cleanly on Render Free Tier (`$0 / month`) and Windows PowerShell.

## Exposed MCP Tools (`POST /mcp`, JSON-RPC 2.0)
- `query_erp_sql`: Safe read-only SQL `SELECT` tool with mutation/DDL blocking.
- `check_vendor_risk_api`: Vendor compliance REST adapter returning SLA, SOC 2, and watchlist risk tier.
- `create_po_draft`: Idempotent ERP purchase order creator with `>$10k` / watchlist VP approval gate.
- `list_recent_po_audit`: Audit log query tool.

## Quick Run
```bash
python -m unittest discover -s tests -v
python -m app.mcp_server
python -m app.api
```
