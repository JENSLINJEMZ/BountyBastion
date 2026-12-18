import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
from starlette.requests import Request

os.environ.setdefault("DATABASE_URL", "postgresql://test:test@localhost/test")
os.environ.setdefault("GATEWAY_ADMIN_TOKEN", "test")
os.environ.setdefault("AGENT_DISPATCH_TOKEN", "test")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gateway"))
from app import admin, app, dashboard, dashboard_coverage, dashboard_findings, dashboard_overview, dashboard_run


class DashboardTests(unittest.TestCase):
    def test_dashboard_shell_sets_security_headers(self):
        response = dashboard()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertIn("frame-ancestors 'none'", response.headers["content-security-policy"])
        self.assertEqual(response.headers["x-frame-options"], "DENY")

    def test_dashboard_route_serves_the_static_ui(self):
        client = TestClient(app)
        response = client.get("/dashboard")
        self.assertEqual(response.status_code, 200)
        self.assertIn("BountyBastion Operations", response.text)
        for element_id in (
            "login-panel", "dashboard", "summary-cards", "status-chart", "queue-overview",
            "runs-section", "runs-body", "archive-filter", "category-filter", "agents-section",
            "jobs-body", "templates-section", "template-form", "template-list",
            "findings-section", "finding-search", "finding-status-filter", "findings-body",
            "findings-prev", "findings-next", "assets-section", "asset-search",
            "asset-type-filter", "assets-body", "assets-prev", "assets-next",
            "run-detail", "control-notice",
        ):
            self.assertIn(f'id="{element_id}"', response.text)

        for asset in ("dashboard.css", "dashboard.js", "favicon.svg"):
            with self.subTest(asset=asset):
                asset_response = client.get(f"/dashboard-assets/{asset}")
                self.assertEqual(asset_response.status_code, 200)

    def test_dashboard_api_rejects_missing_token(self):
        response = TestClient(app).get("/control/dashboard")
        self.assertEqual(response.status_code, 401)

    def test_dashboard_api_requires_admin_token(self):
        def request(token):
            return Request({
                "type": "http",
                "headers": [(b"authorization", f"Bearer {token}".encode())],
            })

        with self.assertRaises(HTTPException) as error:
            admin(request("wrong"))
        self.assertEqual(error.exception.status_code, 401)
        self.assertIsNone(admin(request("test")))

    def test_dashboard_api_returns_overview_when_authenticated(self):
        data = {"runs": [], "run_statuses": [], "recent_agent_jobs": []}
        with patch("app.db.dashboard_overview", return_value=data):
            response = TestClient(app).get(
                "/control/dashboard",
                headers={"Authorization": "Bearer test"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), data)

    def test_overview_returns_gateway_dashboard_data(self):
        data = {"runs": [], "run_statuses": [], "recent_agent_jobs": []}
        with patch("app.db.dashboard_overview", return_value=data):
            self.assertEqual(dashboard_overview(), data)

    def test_findings_api_requires_admin_token(self):
        response = TestClient(app).get("/control/dashboard/findings")
        self.assertEqual(response.status_code, 401)

    def test_findings_api_validates_status(self):
        response = TestClient(app).get(
            "/control/dashboard/findings?status=unknown",
            headers={"Authorization": "Bearer test"},
        )
        self.assertEqual(response.status_code, 400)

    def test_findings_api_returns_filtered_page(self):
        data = {"findings": [{"id": "finding-1"}], "total": 1, "limit": 10, "offset": 0}
        with patch("app.db.dashboard_findings", return_value=data) as get_findings:
            response = TestClient(app).get(
                "/control/dashboard/findings?status=validated&q=csrf&limit=10",
                headers={"Authorization": "Bearer test"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), data)
        get_findings.assert_called_once_with("validated", "csrf", 10, 0)

    def test_findings_route_returns_gateway_data(self):
        data = {"findings": [], "total": 0, "limit": 25, "offset": 0}
        with patch("app.db.dashboard_findings", return_value=data):
            self.assertEqual(dashboard_findings(None, "", 25, 0), data)

    def test_assets_api_requires_admin_token(self):
        response = TestClient(app).get("/control/dashboard/assets")
        self.assertEqual(response.status_code, 401)

    def test_assets_api_validates_run_id(self):
        response = TestClient(app).get(
            "/control/dashboard/assets?run_id=not-a-run-id",
            headers={"Authorization": "Bearer test"},
        )
        self.assertEqual(response.status_code, 400)

    def test_assets_api_returns_filtered_page(self):
        data = {"assets": [{"id": "asset-1"}], "total": 1, "unique_count": 1, "limit": 10, "offset": 0}
        run_id = "123e4567-e89b-42d3-a456-426614174000"
        with patch("app.db.dashboard_assets", return_value=data) as get_assets:
            response = TestClient(app).get(
                f"/control/dashboard/assets?q=example&asset_type=url&run_id={run_id}&limit=10",
                headers={"Authorization": "Bearer test"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), data)
        get_assets.assert_called_once_with("example", "url", run_id, 10, 0)

    def test_coverage_counts_completed_planned_workstreams_only(self):
        workstreams = {
            "recon": {"assets": ["https://example.test"]},
            "webapp": {"assets": ["https://example.test/app"]},
            "browser": {"assets": []},
        }
        jobs = [
            {"role": "recon", "task": "execute", "status": "completed"},
            {"role": "webapp", "task": "execute", "status": "running"},
        ]
        coverage = dashboard_coverage(workstreams, jobs)
        self.assertEqual(coverage["planned_workstreams"], 2)
        self.assertEqual(coverage["completed_workstreams"], 1)
        self.assertEqual(coverage["progress_percent"], 50)
        self.assertEqual([item["status"] for item in coverage["items"]], [
            "completed", "running", "not_planned",
        ])
        self.assertIn("does not mean", coverage["note"])

    def test_run_detail_rejects_malformed_and_unknown_ids(self):
        with self.assertRaises(HTTPException) as malformed:
            dashboard_run("not-a-run-id")
        self.assertEqual(malformed.exception.status_code, 404)

        run_id = "123e4567-e89b-42d3-a456-426614174000"
        with patch("app.db.dashboard_run", return_value=None):
            with self.assertRaises(HTTPException) as missing:
                dashboard_run(run_id)
        self.assertEqual(missing.exception.status_code, 404)

    def test_run_detail_returns_only_the_requested_run(self):
        run_id = "123e4567-e89b-42d3-a456-426614174000"
        data = {"run": {"id": run_id}, "jobs": [], "findings": [], "audit_events": [], "evidence": []}
        with patch("app.db.dashboard_run", return_value=data) as get_dashboard_run:
            result = dashboard_run(run_id)
        self.assertEqual(result["run"], data["run"])
        self.assertEqual(result["coverage"]["planned_workstreams"], 0)
        self.assertEqual(result["coverage"]["progress_percent"], 0)
        get_dashboard_run.assert_called_once_with(run_id)


if __name__ == "__main__":
    unittest.main()
