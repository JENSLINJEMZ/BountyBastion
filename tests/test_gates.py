import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gateway"))
from gates import approval_allowed, validation_status


class GateTests(unittest.TestCase):
    def test_validation_requires_score_and_reproduction(self):
        self.assertEqual(validation_status(0.95, True), "validated")
        self.assertEqual(validation_status(0.95, False), "needs_review")
        self.assertEqual(validation_status(0.84, True), "needs_review")
        with self.assertRaises(ValueError):
            validation_status(1.1, True)

    def test_approval_requires_challenge_chat_status_and_reports(self):
        run = {"status": "awaiting_approval", "chat_id": "42", "approval_challenge": "0123456789abcdef"}
        findings = [{"status": "validated", "confidence": 0.9, "report": {"title": "draft"}}]
        self.assertTrue(approval_allowed(run, findings, "0123456789abcdef", "42"))
        self.assertFalse(approval_allowed(run, findings, "wrong", "42"))
        self.assertFalse(approval_allowed(run, findings, "0123456789abcdef", "43"))
        self.assertFalse(approval_allowed({**run, "status": "testing"}, findings, "0123456789abcdef", "42"))
        self.assertFalse(approval_allowed(run, [], "0123456789abcdef", "42"))
        self.assertFalse(approval_allowed(run, [{**findings[0], "status": "needs_review"}], "0123456789abcdef", "42"))


if __name__ == "__main__":
    unittest.main()
