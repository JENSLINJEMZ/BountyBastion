import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gateway"))
from platforms import _rule, _web_rules, parse_program_url, PlatformError


class PlatformTests(unittest.TestCase):
    def test_bugcrowd_web_category_becomes_testable_domain(self):
        rules = [_rule("api.example.com", True, "website")]
        self.assertEqual(_web_rules(rules)[0]["kind"], "domain")

    def test_url_wildcard_and_cidr_shapes(self):
        self.assertEqual(_rule("https://example.com/api", True)["kind"], "url")
        self.assertEqual(_rule("*.example.com", True)["kind"], "wildcard")
        self.assertEqual(_rule("10.0.0.0/24", True)["kind"], "cidr")

    def test_program_url_parser_rejects_credential_and_query_tricks(self):
        self.assertEqual(parse_program_url("https://hackerone.com/example")["platform"], "hackerone")
        with self.assertRaises(PlatformError):
            parse_program_url("https://user:pass@hackerone.com/example")
        with self.assertRaises(PlatformError):
            parse_program_url("https://hackerone.com/example?next=evil.test")


if __name__ == "__main__":
    unittest.main()
