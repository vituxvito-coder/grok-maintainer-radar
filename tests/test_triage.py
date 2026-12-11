import unittest

from grok_issue_triage.report import render_markdown
from grok_issue_triage.triage import (
    _parse_json_object,
    offline_triage_issue,
    triage_issues,
)

ISSUES = [
    {"number": 1, "title": "App crashes on startup after update",
     "body": "Crashes for all users.", "html_url": "https://x/1"},
    {"number": 2, "title": "Crash on startup since update",
     "body": "Same here.", "html_url": "https://x/2"},
    {"number": 3, "title": "Feature request: dark mode",
     "body": "Please add a dark theme.", "html_url": "https://x/3"},
    {"number": 4, "title": "How do I export to CSV?",
     "body": "Help?", "html_url": "https://x/4"},
]


class OfflineEngineTest(unittest.TestCase):
    def test_categories_and_priorities(self):
        results = triage_issues(ISSUES, engine="offline")
        by_number = {r["number"]: r for r in results}
        self.assertEqual(by_number[1]["category"], "bug")
        self.assertEqual(by_number[1]["priority"], "P0")
        self.assertEqual(by_number[3]["category"], "feature")
        self.assertEqual(by_number[4]["category"], "question")

    def test_duplicate_detection_points_backwards(self):
        results = triage_issues(ISSUES, engine="offline")
        by_number = {r["number"]: r for r in results}
        self.assertEqual(by_number[2]["duplicate_of"], 1)
        self.assertIsNone(by_number[1]["duplicate_of"])

    def test_labels_include_category(self):
        result = offline_triage_issue(ISSUES[2], [])
        self.assertIn("feature", result["labels"])


class ParseTest(unittest.TestCase):
    def test_plain_json(self):
        self.assertEqual(_parse_json_object('{"a": 1}'), {"a": 1})

    def test_fenced_json(self):
        self.assertEqual(_parse_json_object('```json\n{"a": 1}\n```'), {"a": 1})

    def test_json_with_prose(self):
        self.assertEqual(
            _parse_json_object('Here you go: {"a": 1} hope it helps'),
            {"a": 1})


class ReportTest(unittest.TestCase):
    def test_report_ranks_p0_first(self):
        results = triage_issues(ISSUES, engine="offline")
        report = render_markdown(results, "example/project")
        self.assertIn("Handle first", report)
        self.assertLess(report.index("#1"), report.index("#3"))
        self.assertIn("duplicates #1", report)


if __name__ == "__main__":
    unittest.main()


class RadarTest(unittest.TestCase):
    def test_backlog_risk_ranks_old_urgent_first(self):
        from datetime import datetime, timezone
        from grok_issue_triage.radar import backlog_risk
        now = datetime(2026, 12, 12, tzinfo=timezone.utc)
        old_p0 = {"number": 1, "priority": "P0", "duplicate_of": None}
        new_p3 = {"number": 2, "priority": "P3", "duplicate_of": None}
        r_old = backlog_risk(old_p0, {"created_at": "2026-10-01T00:00:00Z",
                                      "comments": 20}, now)
        r_new = backlog_risk(new_p3, {"created_at": "2026-12-11T00:00:00Z",
                                      "comments": 0}, now)
        self.assertGreater(r_old["risk"], r_new["risk"])
        self.assertEqual(r_old["band"], "critical")

    def test_duplicate_risk_is_discounted(self):
        from grok_issue_triage.radar import backlog_risk
        dup = {"number": 2, "priority": "P0", "duplicate_of": 1}
        plain = {"number": 3, "priority": "P0", "duplicate_of": None}
        issue = {"created_at": "2026-11-01T00:00:00Z", "comments": 5}
        self.assertLess(backlog_risk(dup, issue)["risk"],
                        backlog_risk(plain, issue)["risk"])

    def test_heat_flags_frustration(self):
        from grok_issue_triage.radar import heat
        result = {"number": 1, "priority": "P1"}
        issue = {"title": "Still broken after months!!!",
                 "body": "any update? please respond", "comments": 12}
        h = heat(result, issue)
        self.assertTrue(h["needs_reply"])
        self.assertIn("still broken", h["signals"])

    def test_suggested_reply_for_duplicate(self):
        from grok_issue_triage.radar import suggested_reply
        reply = suggested_reply({"category": "bug", "priority": "P1",
                                 "duplicate_of": 42})
        self.assertIn("#42", reply)

    def test_weekly_digest_sections(self):
        from grok_issue_triage.radar import weekly_digest
        results = triage_issues(ISSUES, engine="offline")
        digest = weekly_digest(results, ISSUES, "example/project")
        self.assertIn("weekly digest", digest)
        self.assertIn("Highest backlog risk", digest)
        self.assertIn("Close as duplicate", digest)


class BatchModeTest(unittest.TestCase):
    """--batch: one Grok call per chunk, per-issue fallback on bad JSON."""

    def _mock_response(self, content):
        import io, json as _json
        payload = _json.dumps(
            {"choices": [{"message": {"content": content}}]}).encode()
        return io.BytesIO(payload)

    def test_batch_one_call_for_chunk(self):
        import json as _json
        from unittest.mock import patch
        from grok_issue_triage.triage import triage_issues
        issues = [
            {"number": 1, "title": "Crash on startup", "body": "", "url": "u1"},
            {"number": 2, "title": "Add dark mode", "body": "", "url": "u2"},
        ]
        rows = [
            {"number": 1, "category": "bug", "priority": "P0",
             "labels": ["bug"], "duplicate_of": None,
             "summary": "Crash.", "confidence": 0.9},
            {"number": 2, "category": "feature", "priority": "P2",
             "labels": ["feature"], "duplicate_of": None,
             "summary": "Dark mode.", "confidence": 0.8},
        ]
        calls = []
        def fake_urlopen(req, timeout=None):
            calls.append(req)
            return self._mock_response(_json.dumps(rows))
        with patch("grok_issue_triage.triage.urllib.request.urlopen",
                   side_effect=fake_urlopen):
            results = triage_issues(issues, engine="grok", api_key="k",
                                    batch_size=20)
        self.assertEqual(len(calls), 1)
        self.assertEqual([r["priority"] for r in results], ["P0", "P2"])

    def test_batch_falls_back_per_issue(self):
        import json as _json
        from unittest.mock import patch
        from grok_issue_triage.triage import triage_issues
        issues = [
            {"number": 1, "title": "Crash on startup", "body": "", "url": "u1"},
            {"number": 2, "title": "Add dark mode", "body": "", "url": "u2"},
        ]
        single = {"category": "bug", "priority": "P1", "labels": ["bug"],
                  "duplicate_of": None, "summary": "x.", "confidence": 0.7}
        responses = ["not json at all",
                     _json.dumps(single), _json.dumps(single)]
        def fake_urlopen(req, timeout=None):
            return self._mock_response(responses.pop(0))
        with patch("grok_issue_triage.triage.urllib.request.urlopen",
                   side_effect=fake_urlopen):
            results = triage_issues(issues, engine="grok", api_key="k",
                                    batch_size=20)
        self.assertEqual(len(results), 2)
        self.assertEqual(responses, [])
