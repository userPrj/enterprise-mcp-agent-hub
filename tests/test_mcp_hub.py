import tempfile
import unittest
from pathlib import Path

from app.mcp_server import handle_jsonrpc


class TestEnterpriseMCPHub(unittest.TestCase):
    def _call(self, db: Path, name: str, arguments: dict):
        return handle_jsonrpc(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}},
            db_path=db,
        )

    def test_tools_list_exposes_four_schemas(self):
        with tempfile.TemporaryDirectory() as tmp:
            resp = handle_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, db_path=Path(tmp) / "t.db")
            tools = resp["result"]["tools"]
            self.assertEqual(len(tools), 4)

    def test_safe_select_sql_returns_low_stock_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            resp = self._call(Path(tmp) / "t.db", "query_erp_sql", {"query": "SELECT sku FROM inventory WHERE on_hand < reorder_point"})
            sc = resp["result"]["structuredContent"]
            self.assertTrue(sc["ok"])
            self.assertEqual(sc["row_count"], 2)

    def test_mutating_sql_is_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            resp = self._call(Path(tmp) / "t.db", "query_erp_sql", {"query": "DROP TABLE vendors"})
            self.assertTrue(resp["result"]["isError"])
            self.assertFalse(resp["result"]["structuredContent"]["ok"])

    def test_vendor_risk_api_flags_watchlist_vendor(self):
        with tempfile.TemporaryDirectory() as tmp:
            resp = self._call(Path(tmp) / "t.db", "check_vendor_risk_api", {"vendor_id": "V-309"})
            sc = resp["result"]["structuredContent"]
            self.assertEqual(sc["risk_tier"], "HIGH")
            self.assertTrue(sc["requires_vp_signoff"])

    def test_po_draft_is_idempotent_and_prevents_double_creation(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "t.db"
            r1 = self._call(db, "create_po_draft", {"vendor_id": "V-101", "sku": "CNC-SENSOR", "qty": 10, "idempotency_key": "k-1"})
            r2 = self._call(db, "create_po_draft", {"vendor_id": "V-101", "sku": "CNC-SENSOR", "qty": 10, "idempotency_key": "k-1"})
            po1 = r1["result"]["structuredContent"]["purchase_order"]
            po2 = r2["result"]["structuredContent"]["purchase_order"]
            self.assertFalse(r1["result"]["structuredContent"]["idempotent_replay"])
            self.assertTrue(r2["result"]["structuredContent"]["idempotent_replay"])
            self.assertEqual(po1["po_id"], po2["po_id"])

    def test_over_10k_po_requires_vp_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            resp = self._call(Path(tmp) / "t.db", "create_po_draft", {"vendor_id": "V-101", "sku": "CNC-SENSOR", "qty": 50, "idempotency_key": "k-50"})
            sc = resp["result"]["structuredContent"]
            self.assertEqual(sc["purchase_order"]["status"], "pending_vp_approval")
            self.assertEqual(sc["purchase_order"]["total_usd"], 16000.0)


if __name__ == "__main__":
    unittest.main()
