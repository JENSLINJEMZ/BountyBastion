import asyncio
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gateway"))
from platforms import _rule, _web_rules, fetch_scope, parse_program_url, submit_report, PlatformError


class PlatformTests(unittest.TestCase):
    def test_bugcrowd_web_category_becomes_testable_domain(self):
        rules = [_rule("api.example.com", True, "website")]
        self.assertEqual(_web_rules(rules)[0]["kind"], "domain")

    def test_url_wildcard_and_cidr_shapes(self):
        self.assertEqual(_rule("https://example.com/api", True)["kind"], "url")
        self.assertEqual(_rule("*.example.com", True)["kind"], "wildcard")
        self.assertEqual(_rule("10.0.0.0/24", True)["kind"], "cidr")

    def test_lab_scope_is_exact_host_and_offline(self):
        with patch.dict(os.environ, {"LAB_TARGET_HOSTS": "lab.example"}):
            parsed, rules = asyncio.run(fetch_scope("https://lab.example/login.php", None))
            self.assertEqual(parsed["platform"], "lab")
            self.assertEqual(parsed["handle"], "lab.example")
            self.assertEqual(len(rules), 1)
            self.assertEqual(rules[0]["asset"], "lab.example")
            self.assertEqual(rules[0]["kind"], "domain")
            self.assertTrue(rules[0]["in_scope"])
            with self.assertRaises(PlatformError):
                parse_program_url("https://other.example/login.php")
        with self.assertRaisesRegex(PlatformError, "external submission"):
            asyncio.run(submit_report({"platform": "lab"}, {}, None))

    def test_program_url_parser_rejects_credential_and_query_tricks(self):
        self.assertEqual(parse_program_url("https://hackerone.com/example")["platform"], "hackerone")
        with self.assertRaises(PlatformError):
            parse_program_url("https://user:pass@hackerone.com/example")
        with self.assertRaises(PlatformError):
            parse_program_url("https://hackerone.com/example?next=evil.test")


if __name__ == "__main__":
    unittest.main()
