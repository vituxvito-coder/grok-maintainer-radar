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
