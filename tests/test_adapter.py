import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("AGENT_ROLE", "validator")
os.environ.setdefault("AGENT_DISPATCH_TOKEN", "test")
os.environ.setdefault("NVIDIA_MODEL", "test-model")
path = Path(__file__).resolve().parents[1] / "agents" / "adapter.py"
spec = importlib.util.spec_from_file_location("agent_adapter", path)
adapter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(adapter)


class AdapterTests(unittest.TestCase):
    def test_marked_json(self):
        result = adapter.extract_result("noise\n<<<RESULT_JSON>>>\n{\"confidence\": 0.9}\n<<<END_RESULT_JSON>>>")
        self.assertEqual(result, {"confidence": 0.9})

    def test_bare_json_fallback(self):
        self.assertEqual(adapter.extract_result("☤ Hermes\n{\"findings\": []}"), {"findings": []})

    def test_bare_fallback_uses_final_object(self):
        self.assertEqual(adapter.extract_result("☤ Hermes\n{\"debug\": true} {\"findings\": []}"), {"findings": []})

    def test_budget_exit_keeps_complete_marked_result(self):
        process = SimpleNamespace(
            returncode=1,
            stdout="<<<RESULT_JSON>>>\n{\"reports\": []}\n<<<END_RESULT_JSON>>>",
            stderr="iteration budget reached",
        )
        with patch.object(adapter, "refresh_gateway"), patch.object(adapter.subprocess, "run", return_value=process):
            result = adapter.run_agent({"task": "report", "run_id": "123e4567-e89b-42d3-a456-426614174000", "input": {}})
        self.assertEqual(result, {"reports": []})

    def test_provider_failure_is_not_reported_as_missing_json(self):
        process = SimpleNamespace(returncode=0, stdout="provider is still unavailable", stderr="")
        with patch.object(adapter, "refresh_gateway"), patch.object(adapter.subprocess, "run", return_value=process), patch.object(adapter.time, "sleep"):
            with self.assertRaisesRegex(RuntimeError, "temporarily unavailable"):
                adapter.run_agent({"task": "report", "run_id": "123e4567-e89b-42d3-a456-426614174000", "input": {}})

    def test_provider_retry_only_before_tool_calls(self):
        failed = SimpleNamespace(returncode=0, stdout="provider is still unavailable\n0 tool calls", stderr="")
        succeeded = SimpleNamespace(returncode=0, stdout="☤ Hermes\n<<<RESULT_JSON>>>{\"reports\": []}<<<END_RESULT_JSON>>>", stderr="")
        with patch.object(adapter, "refresh_gateway"), patch.object(adapter.subprocess, "run", side_effect=[failed, succeeded]) as run, patch.object(adapter.time, "sleep"):
            result = adapter.run_agent({"task": "report", "run_id": "123e4567-e89b-42d3-a456-426614174000", "input": {}})
        self.assertEqual(result, {"reports": []})
        self.assertEqual(run.call_count, 2)

    def test_tool_role_enables_only_bounty_toolset(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(adapter, "HOME", Path(directory)), patch("shutil.copyfile"), patch.object(adapter, "ROLE", "recon"):
                adapter.configure()
            config = (Path(directory) / "config.yaml").read_text()
            self.assertIn("cli: [bounty]", config)
            self.assertIn("url: http://mcp-gateway:8000/mcp/", config)

    def test_prompt_json_is_never_used_as_agent_result(self):
        text = 'Query: TASK_INPUT_JSON: {"confidence": 0.9}\nHermes could not start\nGoodbye! ☤'
        with self.assertRaises(ValueError):
            adapter.extract_result(text)

    def test_no_json_is_rejected(self):
        with self.assertRaises(ValueError):
            adapter.extract_result("not json")


if __name__ == "__main__":
    unittest.main()
