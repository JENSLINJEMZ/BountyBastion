import os
import sys
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("DATABASE_URL", "postgresql://test:test@localhost/test")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gateway"))
import database as db


class DashboardAssetQueryTests(unittest.TestCase):
    def test_asset_search_and_filters_are_parameterized_and_paginated(self):
        conn = Mock()
        summary_result = Mock()
        summary_result.fetchone.return_value = {"total": 31, "unique_count": 24}
        rows_result = Mock()
        rows_result.fetchall.return_value = [{"id": "asset-1", "value": "https://example.test"}]
        conn.execute.side_effect = [summary_result, rows_result]

        @contextmanager
        def fake_connection():
            yield conn

        with patch("database.connection", fake_connection):
            result = db.dashboard_assets(
                search="example",
                asset_type="url",
                run_id="123e4567-e89b-42d3-a456-426614174000",
                limit=10,
                offset=20,
            )

        self.assertEqual(result["total"], 31)
        self.assertEqual(result["unique_count"], 24)
        self.assertEqual(result["limit"], 10)
        self.assertEqual(result["offset"], 20)
        self.assertEqual(len(result["assets"]), 1)
        count_call, list_call = conn.execute.call_args_list
        expected_filter_params = [
            "url",
            "123e4567-e89b-42d3-a456-426614174000",
            "%example%",
            "%example%",
            "%example%",
            "%example%",
        ]
        self.assertEqual(count_call.args[1], expected_filter_params)
        self.assertEqual(list_call.args[1], [*expected_filter_params, 10, 20])
        self.assertIn("count(DISTINCT a.value)", count_call.args[0])
        self.assertIn("ORDER BY a.created_at DESC", list_call.args[0])
        self.assertIn("LIMIT %s OFFSET %s", list_call.args[0])

    def test_run_detail_returns_a_bounded_asset_list_and_total(self):
        conn = Mock()
        run_result = Mock()
        run_result.fetchone.return_value = {"id": "run-1", "workstreams": {}}
        jobs_result = Mock()
        jobs_result.fetchall.return_value = []
        findings_result = Mock()
        findings_result.fetchall.return_value = []
        audit_result = Mock()
        audit_result.fetchall.return_value = []
        relations_result = Mock()
        relations_result.fetchall.return_value = []
        assets_result = Mock()
        assets_result.fetchall.return_value = [{"id": "asset-1", "value": "https://example.test"}]
        assets_count_result = Mock()
        assets_count_result.fetchone.return_value = {"count": 201}
        evidence_result = Mock()
        evidence_result.fetchall.return_value = []
        conn.execute.side_effect = [
            run_result,
            jobs_result,
            findings_result,
            audit_result,
            relations_result,
            assets_result,
            assets_count_result,
            evidence_result,
        ]

        @contextmanager
        def fake_connection():
            yield conn

        with patch("database.connection", fake_connection):
            result = db.dashboard_run("run-1")

        self.assertEqual(result["assets_count"], 201)
        self.assertEqual(result["assets"], [{"id": "asset-1", "value": "https://example.test"}])
        self.assertIn("LIMIT 200", conn.execute.call_args_list[5].args[0])


if __name__ == "__main__":
    unittest.main()
