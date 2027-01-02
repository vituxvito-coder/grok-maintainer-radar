"""First-response radar: baseline learning, waiting detection, bands,
the GitHub fetch behind it, and the CLI wiring."""

import io
import json
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from unittest import mock

from grok_issue_triage import github_api
from grok_issue_triage.cli import main
from grok_issue_triage.first_response import (
    build_first_response, format_hours, learn_baseline,
    render_first_response_section)

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)


def ts(days_ago=0, hours_ago=0):
    return (NOW - timedelta(days=days_ago, hours=hours_ago)) \
        .strftime("%Y-%m-%dT%H:%M:%SZ")


def issue(number, age_days, replied=False, reporter="alice", comments=0):
    return {"number": number, "title": f"Issue {number}",
            "html_url": f"https://github.com/o/r/issues/{number}",
            "created_at": ts(days_ago=age_days), "comments": comments,
            "reporter": reporter, "maintainer_replied": replied}


def history(*hours):
    return [{"response_hours": h} for h in hours]


class BaselineTest(unittest.TestCase):
    def test_median_and_percentiles(self):
        baseline = learn_baseline(history(2, 4, 6, 8, 8, 10, 14, 26,
                                          50, 96))
        self.assertTrue(baseline["usable"])
        self.assertEqual(baseline["sample_count"], 10)
        self.assertEqual(baseline["median_hours"], 9)
        self.assertEqual(baseline["p90_hours"], 50)

    def test_thin_history_is_not_usable(self):
        baseline = learn_baseline(history(1, 2, 3))
        self.assertFalse(baseline["usable"])
        self.assertEqual(baseline["sample_count"], 3)

    def test_timestamps_and_garbage(self):
        records = [
            {"created_at": ts(days_ago=2),
             "first_response_at": ts(days_ago=1)},      # 24h
            {"created_at": ts(days_ago=1),
             "first_response_at": ts(days_ago=2)},      # reply first?!
            {"created_at": "not-a-date",
             "first_response_at": ts()},
            {"response_hours": -5},
            {"response_hours": "soon"},
        ] + history(1, 2, 3, 4, 5)
        baseline = learn_baseline(records)
        self.assertEqual(baseline["sample_count"], 6)  # junk dropped
        self.assertEqual(baseline["median_hours"], 3.5)

    def test_format_hours(self):
        self.assertEqual(format_hours(0.5), "30m")
        self.assertEqual(format_hours(9), "9h")
        self.assertEqual(format_hours(50), "2.1d")


class WaitingTest(unittest.TestCase):
    def test_only_explicitly_unanswered_count(self):
        issues = [
            issue(1, 5, replied=False),
            issue(2, 5, replied=True),
            {"number": 3, "title": "unknown", "created_at": ts(5)},
            issue(4, 5, replied=False, reporter="maintainer"),
        ]
        data = build_first_response(issues, history(8, 8, 8, 8, 8),
                                    maintainer="maintainer", now=NOW)
        self.assertEqual([w["number"] for w in data["waiting"]], [1])
        self.assertEqual(data["known"], 3)  # #3 carried no data

    def test_first_response_at_implies_replied(self):
        old = issue(1, 5, replied=None)
        old["first_response_at"] = ts(days_ago=4)
        data = build_first_response([old], [], now=NOW)
        self.assertEqual(data["waiting"], [])
        self.assertEqual(data["known"], 1)

    def test_ratio_bands_against_usual(self):
        # Usual = 12h. Waits: 6h fresh, 18h due, 30h overdue,
        # 3d critical.
        issues = [issue(1, 0.25), issue(2, 0.75), issue(3, 1.25),
                  issue(4, 3)]
        data = build_first_response(issues, history(12, 12, 12, 12, 12),
                                    now=NOW)
        bands = {w["number"]: w["band"] for w in data["waiting"]}
        self.assertEqual(bands, {1: "fresh", 2: "due", 3: "overdue",
                                 4: "critical"})
        ratios = {w["number"]: w["ratio"] for w in data["waiting"]}
        self.assertEqual(ratios[4], 6.0)
        self.assertEqual(data["overdue"], 2)

    def test_absolute_bands_without_baseline(self):
        issues = [issue(1, 0.5), issue(2, 2), issue(3, 5), issue(4, 10)]
        data = build_first_response(issues, history(1, 2), now=NOW)
        bands = {w["number"]: w["band"] for w in data["waiting"]}
        self.assertEqual(bands, {1: "fresh", 2: "due", 3: "overdue",
                                 4: "critical"})
        self.assertTrue(all(w["ratio"] is None
                            for w in data["waiting"]))

    def test_worst_wait_first_and_priority_boost(self):
        issues = [issue(1, 3), issue(2, 9), issue(3, 9)]
        results = [{"number": 3, "priority": "P0"}]
        data = build_first_response(issues, history(9, 9, 9, 9, 9),
                                    now=NOW, results=results)
        self.assertEqual([w["number"] for w in data["waiting"]],
                         [3, 2, 1])  # P0 breaks the 9d tie upward

    def test_render_section(self):
        issues = [issue(1, 9, comments=3), issue(2, 0.5)]
        data = build_first_response(issues, history(9, 9, 9, 9, 9),
                                    now=NOW)
        data["waiting"][0]["draft"] = "Thanks — looking into it."
        text = "\n".join(render_first_response_section(data))
        self.assertIn("median 9h", text)
        self.assertIn("Waiting: **2**", text)
        self.assertIn("#1 Issue 1 — waiting 9.0d, 24.0× your usual "
                      "· 3 comment(s), none from you", text)
        self.assertIn("**#1** — Thanks — looking into it.", text)

    def test_render_nobody_waiting_and_no_data(self):
        data = build_first_response([issue(1, 1, replied=True)],
                                    history(9, 9, 9, 9, 9), now=NOW)
        self.assertIn("Nobody is waiting",
                      "\n".join(render_first_response_section(data)))
        empty = build_first_response(
            [{"number": 1, "title": "x", "created_at": ts(1)}], [],
            now=NOW)
        self.assertIn("No first-response data",
                      "\n".join(render_first_response_section(empty)))


class FetchTest(unittest.TestCase):
    def test_fetch_enriches_open_and_learns_history(self):
        comments = {
            # #1: only other users + a bot -> still waiting
            1: [{"user": {"login": "bob", "type": "User"},
                 "author_association": "NONE",
                 "created_at": ts(days_ago=4)},
                {"user": {"login": "ci[bot]", "type": "Bot"},
                 "author_association": "NONE",
                 "created_at": ts(days_ago=4)}],
            # #2: collaborator answered -> first response found
            2: [{"user": {"login": "carol", "type": "User"},
                 "author_association": "COLLABORATOR",
                 "created_at": ts(days_ago=1)}],
            # #7 (closed history): owner answered after a day
            7: [{"user": {"login": "owner", "type": "User"},
                 "author_association": "OWNER",
                 "created_at": ts(days_ago=9)}],
        }

        def fake_request(path, method="GET", body=None):
            if "/comments" in path:
                number = int(path.split("/issues/")[1].split("/")[0])
                return comments.get(number, [])
            if "state=all" in path:
                return [
                    {"number": 7, "comments": 2,
                     "created_at": ts(days_ago=10),
                     "user": {"login": "dave"}},
                    {"number": 8, "comments": 1,  # maintainer's own
                     "created_at": ts(days_ago=10),
                     "user": {"login": "owner"}},
                    {"number": 9, "comments": 1,  # a PR, not an issue
                     "created_at": ts(days_ago=10),
                     "user": {"login": "erin"},
                     "pull_request": {"url": "x"}},
                ]
            raise AssertionError(path)

        open_issues = [
            {"number": 1, "title": "a", "comments": 2,
             "created_at": ts(days_ago=5), "reporter": "alice"},
            {"number": 2, "title": "b", "comments": 1,
             "created_at": ts(days_ago=2), "reporter": "bob"},
            {"number": 3, "title": "c", "comments": 0,
             "created_at": ts(days_ago=1), "reporter": "erin"},
        ]
        with mock.patch.object(github_api, "_request", fake_request):
            data = github_api.fetch_first_response(
                "owner/repo", open_issues)
        by_number = {i["number"]: i for i in data["issues"]}
        self.assertFalse(by_number[1]["maintainer_replied"])
        self.assertTrue(by_number[2]["maintainer_replied"])
        self.assertFalse(by_number[3]["maintainer_replied"])
        # History: responded open #2 (24h) + closed #7 (24h);
        # maintainer-authored #8 and PR #9 never scanned.
        self.assertEqual(sorted(h["number"] for h in data["history"]),
                         [2, 7])


class CliFirstResponseTest(unittest.TestCase):
    def run_cli(self, argv):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(main(argv), 0)
        return out.getvalue()

    def test_demo_digest_has_section_and_drafts(self):
        text = self.run_cli(["--demo", "--digest"])
        self.assertIn("## First response — still waiting", text)
        self.assertIn("median 9h", text)
        self.assertIn("#105", text)
        self.assertIn("24.0× your usual", text)
        self.assertIn("### Draft first replies", text)
        self.assertLess(text.index("First response"),
                        text.index("Pull requests"))

    def test_no_first_response_opts_out(self):
        text = self.run_cli(["--demo", "--digest",
                             "--no-first-response"])
        self.assertNotIn("First response", text)

    def test_demo_json_carries_first_response(self):
        payload = json.loads(self.run_cli(["--demo", "--digest",
                                           "--json"]))
        first = payload["first_response"]
        self.assertTrue(first["baseline"]["usable"])
        self.assertEqual(first["waiting"][0]["number"], 105)
        self.assertIn("draft", first["waiting"][0])
        self.assertEqual(first["waiting"][0]["draft_source"],
                         "template")

    def test_plain_report_flag_adds_section(self):
        text = self.run_cli(["--demo", "--first-response"])
        self.assertIn("## First response — still waiting", text)


if __name__ == "__main__":
    unittest.main()
