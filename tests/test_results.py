import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import HTTPException

os.environ.setdefault("DATABASE_URL", "postgresql://test:test@localhost/test")
os.environ.setdefault("GATEWAY_ADMIN_TOKEN", "test")
os.environ.setdefault("AGENT_DISPATCH_TOKEN", "test")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gateway"))
from app import agent_report, validate_result


class ResultTests(unittest.TestCase):
    def test_accepts_string_and_object_assets(self):
        with tempfile.TemporaryDirectory() as directory:
            scope_path = Path(directory) / "scope.json"
            scope_path.write_text(json.dumps({
                "schema_version": 1,
                "rules": [{"asset": "lab.example", "kind": "domain", "in_scope": True}],
            }))
            assets, findings = validate_result(
                {"id": "run", "scope_path": str(scope_path)},
                {"assets": [
                    "https://lab.example/login.php",
                    {"type": "url", "value": "https://lab.example/", "metadata": {"status": 200}},
                ], "findings": []},
            )
        self.assertEqual([asset["value"] for asset in assets], [
            "https://lab.example/login.php",
            "https://lab.example/",
        ])
        self.assertEqual(assets[0]["type"], "url")
        self.assertEqual(assets[1]["metadata"], {"status": 200})
        self.assertEqual(findings, [])

    def test_agent_report_requires_completed_job_and_report_ready_run(self):
        job = {"id": "123e4567-e89b-42d3-a456-426614174000", "run_id": "run", "status": "completed"}
        with patch("app.db.get_agent_job", return_value=job), \
             patch("app.run_or_404", return_value={"id": "run", "status": "testing"}):
            with self.assertRaises(HTTPException) as error:
                agent_report(job["id"], "chat")
        self.assertEqual(error.exception.status_code, 409)

        with patch("app.db.get_agent_job", return_value=job), \
             patch("app.run_or_404", return_value={"id": "run", "status": "awaiting_approval", "platform": "lab"}), \
             patch("app.db.list_findings", return_value=[{"report": {"submission": {"title": "Validated"}}}]):
            response = agent_report(job["id"], "chat")
        self.assertEqual(response["run_id"], "run")
        self.assertEqual(response["reports"][0]["submission"]["title"], "Validated")


class InvokeTests(unittest.IsolatedAsyncioTestCase):
    async def test_connect_retry_recovers_agent_startup(self):
        class Client:
            calls = 0

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return None

            async def post(self, *args, **kwargs):
                self.calls += 1
                if self.calls == 1:
                    raise httpx.ConnectError("starting")
                return SimpleNamespace(status_code=200, json=lambda: {"ok": True, "result": {"confidence": 0.1}})

        client = Client()
        with patch("app.httpx.AsyncClient", return_value=client), \
             patch("app.asyncio.sleep", new=AsyncMock()) as sleep, \
             patch("app.db.create_agent_job", return_value="job-id"), \
             patch("app.db.finish_agent_job") as finish:
            result = await __import__("app").invoke_agent("validator", "validate", "123e4567-e89b-42d3-a456-426614174000", {})
        self.assertEqual(result, {"confidence": 0.1})
        self.assertEqual(client.calls, 2)
        sleep.assert_awaited_once_with(5)
        finish.assert_called_once_with("job-id", "completed")


if __name__ == "__main__":
    unittest.main()
