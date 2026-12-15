"""Offline tests for retell_insurance_setup.py's Retell list calls.

Run: python3 -m unittest test_setup   (no network, no key: `call` is replaced)
"""
import pathlib
import re
import unittest
import urllib.parse
from unittest import mock

import retell_insurance_setup as S

HERE = pathlib.Path(__file__).resolve().parent


class FakeCall:
    """Stands in for S.call; returns queued pages and records (method, path, query, body)."""

    def __init__(self, pages):
        self.pages = list(pages)
        self.seen = []

    def __call__(self, method, path, body=None):
        base, _, qs = path.partition("?")
        self.seen.append((method, base, dict(urllib.parse.parse_qsl(qs)), body))
        return self.pages.pop(0)


class TestPaged(unittest.TestCase):
    def test_follows_pagination_key_as_query_param(self):
        f = FakeCall([{"items": [1, 2], "has_more": True, "pagination_key": "k1"},
                      {"items": [3], "has_more": False}])
        with mock.patch.object(S, "call", f):
            self.assertEqual(S.paged("POST", "/v2/x", {"a": 1}), [1, 2, 3])
        self.assertEqual(f.seen[0][2], {"limit": "1000"})
        self.assertEqual(f.seen[1][2], {"limit": "1000", "pagination_key": "k1"})
        self.assertEqual([s[3] for s in f.seen], [{"a": 1}, {"a": 1}])

    def test_missing_items_is_an_error_not_empty(self):
        with mock.patch.object(S, "call", FakeCall([[{"version": 1}]])):
            with self.assertRaises(SystemExit):
                S.paged("GET", "/list-agent-versions/a")

    def test_has_more_without_key_stops(self):
        with mock.patch.object(S, "call", FakeCall([{"items": [], "has_more": True}])):
            with self.assertRaises(SystemExit):
                S.paged("GET", "/x")

    def test_repeated_key_stops(self):
        page = {"items": [1], "has_more": True, "pagination_key": "same"}
        with mock.patch.object(S, "call", FakeCall([page, page, page])):
            with self.assertRaises(SystemExit):
                S.paged("GET", "/x")


class TestReplacementEndpoints(unittest.TestCase):
    def test_phone_numbers_use_post_v2(self):
        f = FakeCall([{"items": [{"phone_number": "+15550000000"}], "has_more": False}])
        with mock.patch.object(S, "call", f):
            self.assertEqual(len(S.list_phone_numbers()), 1)
        self.assertEqual(f.seen[0][:2], ("POST", "/v2/list-phone-numbers"))

    def test_agent_versions_use_list_agent_versions(self):
        f = FakeCall([{"items": [{"version": 9, "is_published": True},
                                 {"version": 10, "is_published": False}],
                       "has_more": False}])
        with mock.patch.object(S, "call", f):
            vs = S.list_agent_versions("agent_x")
        self.assertEqual(f.seen[0][:2], ("GET", "/list-agent-versions/agent_x"))
        self.assertEqual(S.version_summary(vs), (10, 9))

    def test_version_summary_none_published(self):
        self.assertEqual(S.version_summary([{"version": 0, "is_published": False}]), (0, None))
        self.assertEqual(S.version_summary([]), (None, None))

    def test_agents_still_post_v2_with_voice_filter(self):
        f = FakeCall([{"items": [], "has_more": False}])
        with mock.patch.object(S, "call", f):
            S.list_agents()
        self.assertEqual(f.seen[0][:2], ("POST", "/v2/list-agents"))
        self.assertEqual(f.seen[0][3]["filter_criteria"]["channel"]["value"], "voice")

    def test_show_live_reads_numbers_through_post(self):
        f = FakeCall([{"items": [], "has_more": False}])
        with mock.patch.object(S, "call", f), mock.patch("builtins.print"):
            S.show_live({"agent_id": "agent_x", "llm_id": "llm_x"})
        self.assertEqual(f.seen[0][:2], ("POST", "/v2/list-phone-numbers"))


class TestNoRemovedEndpoint(unittest.TestCase):
    def test_source_calls_no_removed_or_legacy_path(self):
        src = (HERE / "retell_insurance_setup.py").read_text()
        calls = re.findall(r'call\(\s*"(?:GET|POST|PATCH|DELETE)",\s*f?"([^"?]+)', src)
        calls += re.findall(r'paged\(\s*"(?:GET|POST)",\s*f?"([^"?]+)', src)
        self.assertTrue(calls)
        for path in calls:
            self.assertFalse(re.match(r"/get-(chat-)?agent-versions", path), path)
            # every list-* call is versioned, except list-agent-versions (its replacement)
            if re.match(r"/list-", path):
                self.assertTrue(path.startswith("/list-agent-versions/"), path)
        self.assertNotIn('call("GET", "/v2/list-phone-numbers")', src)


if __name__ == "__main__":
    unittest.main()
