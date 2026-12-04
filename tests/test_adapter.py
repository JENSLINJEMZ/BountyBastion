import importlib.util
import os
import unittest
from pathlib import Path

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
        self.assertEqual(adapter.extract_result("prefix {\"findings\": []}"), {"findings": []})

    def test_bare_fallback_uses_final_object(self):
        self.assertEqual(adapter.extract_result("{\"debug\": true} {\"findings\": []}"), {"findings": []})

    def test_no_json_is_rejected(self):
        with self.assertRaises(ValueError):
            adapter.extract_result("not json")


if __name__ == "__main__":
    unittest.main()
