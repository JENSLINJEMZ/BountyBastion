import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gateway"))
from scope import Scope, ScopeError


class ScopeTests(unittest.TestCase):
    def setUp(self):
        self.scope = Scope([
            {"asset": "example.com", "in_scope": True},
            {"asset": "*.example.org", "in_scope": True},
            {"asset": "https://example.net/api", "kind": "url", "in_scope": True},
            {"asset": "https://example.net/api/private", "kind": "url", "in_scope": False},
            {"asset": "10.0.0.0/24", "kind": "cidr", "in_scope": True},
        ])

    def assertDenied(self, url):
        with self.assertRaises(ScopeError, msg=url):
            self.scope.check_url(url)

    def test_exact_and_wildcard_domains(self):
        self.assertEqual(self.scope.check_url("https://example.com/a"), "https://example.com/a")
        self.assertEqual(self.scope.check_url("https://a.example.org/"), "https://a.example.org/")
        self.assertDenied("https://example.org/")
        self.assertDenied("https://badexample.com/")
        self.assertDenied("https://example.com.evil.test/")

    def test_exclusion_and_path_boundaries(self):
        self.assertDenied("https://example.net/api/private/users")
        self.assertDenied("https://example.net/other")
        self.assertDenied("https://example.net/api/%2e%2e/private")
        self.assertDenied("https://example.net/api%5cprivate")

    def test_transport_and_url_safety(self):
        self.assertDenied("ftp://example.com/")
        self.assertDenied("https://user:pass@example.com/")
        self.assertDenied("https://example.com:8443/")
        self.assertDenied("http://10.0.0.300/")
        self.assertEqual(self.scope.check_url("http://10.0.0.8/status"), "http://10.0.0.8/status")
        self.assertDenied("http://10.0.1.8/")

    def test_wildcard_enumeration_seed_is_not_an_http_apex_exception(self):
        self.assertEqual(self.scope.check_enumeration_domain("example.org"), "example.org")
        self.assertEqual(self.scope.check_workstream_asset("*.example.org"), "*.example.org")
        self.assertDenied("https://example.org/")
        with self.assertRaises(ScopeError):
            self.scope.check_enumeration_domain("evil.test")

    def test_filters_without_returning_rejected_assets(self):
        self.assertEqual(self.scope.filter_hosts(["a.example.org", "evil.test"]), ["a.example.org"])


if __name__ == "__main__":
    unittest.main()
