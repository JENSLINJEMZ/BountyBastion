import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gateway"))
from tempmail import members, normalize_message


class TempMailTests(unittest.TestCase):
    def test_supports_list_and_hydra_collections(self):
        self.assertEqual(members([{"id": 1}]), [{"id": 1}])
        self.assertEqual(members({"hydra:member": [{"id": 2}]}), [{"id": 2}])

    def test_normalizes_and_truncates_message(self):
        result = normalize_message({
            "id": "m1",
            "from": {"address": "noreply@example.com"},
            "subject": "Confirm your account",
            "createdAt": "2026-01-01T00:00:00Z",
            "text": "x" * 25,
            "attachments": [{"filename": "proof.html", "contentType": "text/html", "size": 12}],
        }, body_limit=10)
        self.assertEqual(result["from"], "noreply@example.com")
        self.assertEqual(result["body"], "x" * 10)
        self.assertTrue(result["truncated"])
        self.assertNotIn("html", result)

    def test_html_fallback_stays_bounded(self):
        result = normalize_message({"html": ["<p>one</p>", "<p>two</p>"]}, body_limit=100)
        self.assertIn("one", result["body"])
        self.assertIn("two", result["body"])


if __name__ == "__main__":
    unittest.main()
