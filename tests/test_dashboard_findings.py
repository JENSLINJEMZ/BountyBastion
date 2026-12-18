import os
import sys
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("DATABASE_URL", "postgresql://test:test@localhost/test")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gateway"))
import database as db


class DashboardFindingQueryTests(unittest.TestCase):
    def test_search_and_pagination_are_parameterized(self):
        conn = Mock()
        count_result = Mock()
        count_result.fetchone.return_value = {"count": 31}
        rows_result = Mock()
        rows_result.fetchall.return_value = [
            {"id": "finding-1", "run_id": "run-1", "title": "CSRF"}
        ]
        conn.execute.side_effect = [count_result, rows_result]

        @contextmanager
        def fake_connection():
            yield conn

        with patch("database.connection", fake_connection):
            result = db.dashboard_findings("pending", "csrf", limit=10, offset=20)

        self.assertEqual(result["total"], 31)
        self.assertEqual(result["limit"], 10)
        self.assertEqual(result["offset"], 20)
        self.assertEqual(len(result["findings"]), 1)
        count_call, list_call = conn.execute.call_args_list
        expected_filter_params = [
            "pending",
            "%csrf%",
            "%csrf%",
            "%csrf%",
            "%csrf%",
        ]
        self.assertEqual(count_call.args[1], expected_filter_params)
        self.assertEqual(list_call.args[1], [*expected_filter_params, 10, 20])
        self.assertIn("ILIKE", list_call.args[0])
        self.assertIn("LIMIT %s OFFSET %s", list_call.args[0])


if __name__ == "__main__":
    unittest.main()
