import os
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

os.environ.setdefault("DATABASE_URL", "postgresql://test:test@localhost/test")
os.environ.setdefault("GATEWAY_ADMIN_TOKEN", "test")
os.environ.setdefault("AGENT_DISPATCH_TOKEN", "test")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gateway"))
from app import app
from tools import Scope, _require_run, current_role


RUN_ID = "123e4567-e89b-42d3-a456-426614174000"
HEADERS = {"Authorization": "Bearer test"}


class RunControlTests(unittest.TestCase):
    def test_pause_requests_boundary_stop_for_active_run(self):
        run = {"id": RUN_ID, "status": "testing"}
        with patch("app.db.get_run", return_value=run), patch(
            "app.db.request_run_control",
            return_value={"status": "pause_requested", "changed": True},
        ) as request_control:
            response = TestClient(app).post(f"/control/runs/{RUN_ID}/pause", headers=HEADERS)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "pause_requested")
        request_control.assert_called_once_with(RUN_ID, "pause")

    def test_resume_releases_hold_without_dispatching_automatically(self):
        with patch("app.db.get_run", return_value={"id": RUN_ID}), patch(
            "app.db.resume_run", return_value=True
        ):
            response = TestClient(app).post(f"/control/runs/{RUN_ID}/resume", headers=HEADERS)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "ready")
        self.assertIn("/dispatch", response.json()["next_action"])

    def test_paused_run_requires_dashboard_release_before_dispatch(self):
        run = {"id": RUN_ID, "status": "paused", "chat_id": "chat"}
        with patch("app.db.get_run", return_value=run):
            response = TestClient(app).post(
                f"/control/runs/{RUN_ID}/credentials",
                headers=HEADERS,
                json={"chat_id": "chat", "automation_confirmed": True},
            )
        self.assertEqual(response.status_code, 409)

    def test_control_endpoints_reject_invalid_run_state(self):
        with patch("app.db.get_run", return_value={"id": RUN_ID}), patch(
            "app.db.request_run_control", return_value=None
        ):
            response = TestClient(app).post(f"/control/runs/{RUN_ID}/cancel", headers=HEADERS)

        self.assertEqual(response.status_code, 409)

    def test_in_flight_specialist_tools_remain_available_until_boundary(self):
        run = {"id": RUN_ID, "status": "pause_requested", "scope_path": "/unused/scope.json"}
        role_token = current_role.set("recon")
        try:
            with patch("tools.db.get_run", return_value=run), patch(
                "tools.Scope.load", return_value=object()
            ):
                loaded, _ = _require_run(RUN_ID, {"recon"})
        finally:
            current_role.reset(role_token)
        self.assertEqual(loaded, run)

    def test_dispatch_returns_at_pause_boundary_without_starting_next_specialist(self):
        run = {
            "id": RUN_ID,
            "status": "planned",
            "workstreams": {
                role: {"assets": ["https://example.test"], "objective": "authorized test"}
                for role in ("recon", "webapp", "browser")
            },
            "scope_path": "/unused/scope.json",
        }
        with (
            patch("app.db.get_run", return_value=run),
            patch("app.tools.has_credential_grant", return_value=True),
            patch("app.db.start_dispatch", return_value=True),
            patch("app.db.completed_workstreams", return_value=set()),
            patch("app.db.apply_requested_run_control", side_effect=["testing", "paused"]),
            patch("app.db.list_findings", return_value=[]),
            patch("app.db.count_assets", return_value=0),
            patch("app.scope_json", return_value={}),
            patch("app.invoke_agent", new_callable=AsyncMock, return_value={}) as invoke,
        ):
            response = TestClient(app).post(f"/control/runs/{RUN_ID}/dispatch", headers=HEADERS)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "paused")
        self.assertEqual(invoke.await_count, 1)

    def test_resumed_dispatch_skips_completed_specialists(self):
        run = {
            "id": RUN_ID,
            "status": "planned",
            "workstreams": {
                role: {"assets": ["https://example.test"], "objective": "authorized test"}
                for role in ("recon", "webapp", "browser")
            },
            "scope_path": "/unused/scope.json",
        }
        with (
            patch("app.db.get_run", side_effect=[run, {**run, "status": "no_findings"}]),
            patch("app.tools.has_credential_grant", return_value=True),
            patch("app.db.start_dispatch", return_value=True),
            patch("app.db.completed_workstreams", return_value={"recon"}),
            patch("app.db.apply_requested_run_control", return_value="testing"),
            patch("app.db.list_findings", return_value=[]),
            patch("app.db.count_assets", return_value=0),
            patch("app.db.finish_dispatch", return_value=True),
            patch("app.scope_json", return_value={}),
            patch("app.invoke_agent", new_callable=AsyncMock, return_value={}) as invoke,
        ):
            response = TestClient(app).post(f"/control/runs/{RUN_ID}/dispatch", headers=HEADERS)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(invoke.await_count, 2)

    def test_archive_requires_terminal_run_and_restore_is_explicit(self):
        with patch("app.db.get_run", return_value={"id": RUN_ID}), patch(
            "app.db.archive_run", return_value=True
        ):
            archived = TestClient(app).post(f"/control/runs/{RUN_ID}/archive", headers=HEADERS)
        self.assertEqual(archived.status_code, 200)
        self.assertTrue(archived.json()["archived"])

        with patch("app.db.get_run", return_value={"id": RUN_ID}), patch(
            "app.db.restore_run", return_value=True
        ):
            restored = TestClient(app).post(f"/control/runs/{RUN_ID}/restore", headers=HEADERS)
        self.assertEqual(restored.status_code, 200)
        self.assertFalse(restored.json()["archived"])


if __name__ == "__main__":
    unittest.main()
