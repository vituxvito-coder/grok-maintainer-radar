import io
import json
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from unittest.mock import patch

from grok_issue_triage import github_api
from grok_issue_triage.cli import main
from grok_issue_triage.release_notes import (
    build_release_notes,
    classify_closed,
    clean_title,
    render_release_notes,
)

NOW = datetime(2026, 12, 26, tzinfo=timezone.utc)


def closed(number=1, title="Fix the crash", labels=(), reporter="user",
           closed_at="2026-12-24T00:00:00Z", **extra):
    issue = {"number": number, "title": title, "body": "",
             "html_url": f"https://x/issues/{number}",
             "labels": list(labels), "closed_at": closed_at,
             "state_reason": "completed", "reporter": reporter}
    issue.update(extra)
    return issue


def sections_of(notes):
    return {s["key"]: [i["number"] for i in s["items"]]
            for s in notes["sections"]}


class ClassifyTest(unittest.TestCase):
    def test_labels_outrank_the_heuristic(self):
        # Title screams bug; the maintainer labelled it a feature.
        issue = closed(title="Crash reporting for plugins",
                       labels=["enhancement"])
        self.assertEqual(classify_closed(issue), "feature")

    def test_namespaced_labels(self):
        self.assertEqual(
            classify_closed(closed(labels=["type: bug"])), "bug")
        self.assertEqual(
            classify_closed(closed(labels=["kind/documentation"])),
            "docs")

    def test_breaking_and_security_lead_their_category(self):
        self.assertEqual(
            classify_closed(closed(labels=["bug", "breaking-change"])),
            "breaking")
        self.assertEqual(
            classify_closed(closed(title="Patch CVE-2026-99999 in auth")),
            "security")
        self.assertEqual(
            classify_closed(closed(body="BREAKING CHANGE: config moved")),
            "breaking")

    def test_unlabelled_falls_back_to_heuristic(self):
        self.assertEqual(
            classify_closed(closed(title="App crashes on startup")),
            "bug")
        self.assertEqual(
            classify_closed(closed(title="How do I export data?")),
            "question")


class BuildTest(unittest.TestCase):
    def test_groups_and_orders_sections(self):
        notes = build_release_notes([
            closed(1, "Typo in README", ["documentation"]),
            closed(2, "Export to CSV", ["enhancement"]),
            closed(3, "Drop Python 3.9", ["breaking-change"]),
            closed(4, "Sync fails over 10MB", ["bug"]),
        ], now=NOW)
        self.assertEqual([s["key"] for s in notes["sections"]],
                         ["breaking", "feature", "bug", "docs"])
        self.assertEqual(notes["included"], 4)

    def test_closed_without_shipping_is_audited_not_announced(self):
        notes = build_release_notes([
            closed(1, "Real fix", ["bug"]),
            closed(2, "Same crash", ["duplicate"]),
            closed(3, "Music player", ["wontfix"],
                   state_reason="not_planned"),
            closed(4, "How do I export?", ["question"]),
            closed(5, "Old fix", ["bug"],
                   closed_at="2026-11-01T00:00:00Z"),
        ], now=NOW)
        self.assertEqual(sections_of(notes), {"bug": [1]})
        reasons = {e["number"]: e["reason"] for e in notes["excluded"]}
        self.assertEqual(reasons[2], "duplicate")
        self.assertIn("not planned", reasons[3])
        self.assertIn("question", reasons[4])
        self.assertIn("outside the 7-day window", reasons[5])

    def test_duplicate_titles_keep_the_first(self):
        notes = build_release_notes([
            closed(1, "[Bug] Sync fails", ["bug"]),
            closed(2, "Sync fails", ["bug"]),
        ], now=NOW)
        self.assertEqual(sections_of(notes), {"bug": [1]})
        self.assertIn("same title as #1", notes["excluded"][0]["reason"])

    def test_credits_reporters_not_maintainer_or_bots(self):
        notes = build_release_notes([
            closed(1, "Fix A", ["bug"], reporter="alice"),
            closed(2, "Fix B", ["bug"], reporter="maintainer"),
            closed(3, "Bump deps", ["dependencies"],
                   reporter="dependabot[bot]"),
        ], now=NOW, maintainer="maintainer")
        self.assertEqual(notes["contributors"], ["alice"])
        rendered = "\n".join(render_release_notes(notes))
        self.assertIn("thanks @alice", rendered)
        self.assertNotIn("@maintainer", rendered)
        self.assertNotIn("dependabot", rendered)

    def test_newest_first_within_a_section(self):
        notes = build_release_notes([
            closed(1, "Older fix", ["bug"],
                   closed_at="2026-12-21T00:00:00Z"),
            closed(2, "Newer fix", ["bug"],
                   closed_at="2026-12-25T00:00:00Z"),
        ], now=NOW)
        self.assertEqual(sections_of(notes), {"bug": [2, 1]})

    def test_empty_window_says_so(self):
        notes = build_release_notes([], now=NOW)
        rendered = "\n".join(render_release_notes(notes))
        self.assertIn("nothing to announce yet", rendered)
        self.assertNotIn("<details>", rendered)


class CleanTitleTest(unittest.TestCase):
    def test_strips_tracker_prefixes(self):
        self.assertEqual(clean_title("[Bug] sync fails."),
                         "Sync fails")
        self.assertEqual(clean_title("Feature request: dark mode"),
                         "Dark mode")
        self.assertEqual(clean_title("docs: fix the install guide"),
                         "Fix the install guide")

    def test_neutralises_markdown_links(self):
        self.assertEqual(clean_title("Fix [link](http://x) rendering"),
                         "Fix \\[link\\](http://x) rendering")


class FetchClosedTest(unittest.TestCase):
    def test_window_prs_and_paging_stop(self):
        calls = []

        def item(number, closed_at, updated_at, pr=False):
            row = {"number": number, "title": f"Issue {number}",
                   "body": "", "html_url": f"https://x/{number}",
                   "labels": [{"name": "bug"}],
                   "created_at": "2026-12-01T00:00:00Z",
                   "closed_at": closed_at, "updated_at": updated_at,
                   "state_reason": "completed",
                   "user": {"login": "alice", "type": "User"}}
            if pr:
                row["pull_request"] = {"url": "https://x/pull"}
            return row

        pages = {
            1: [item(1, "2026-12-25T00:00:00Z", "2026-12-25T00:00:00Z"),
                item(2, "2026-12-24T00:00:00Z", "2026-12-24T00:00:00Z",
                     pr=True),
                # closed long ago, only commented on recently
                item(3, "2026-10-01T00:00:00Z", "2026-12-24T00:00:00Z")],
        }

        def fake_request(path, method="GET", body=None):
            calls.append(path)
            page = int(path.rsplit("page=", 1)[1])
            return pages.get(page, [])

        with patch.object(github_api, "_request",
                          side_effect=fake_request):
            found = github_api.fetch_closed_issues(
                "o/r", since_days=7, now=NOW)
        self.assertEqual([i["number"] for i in found], [1])
        self.assertEqual(found[0]["reporter"], "alice")
        self.assertEqual(found[0]["labels"], ["bug"])
        self.assertEqual(len(calls), 1)  # short page: no page 2 crawl


class CliReleaseNotesTest(unittest.TestCase):
    def run_cli(self, argv):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(main(argv), 0)
        return out.getvalue()

    def test_demo_release_notes_standalone(self):
        text = self.run_cli(["--demo", "--release-notes",
                             "--release-version", "v2.4.0"])
        self.assertIn("## What's changed in v2.4.0", text)
        self.assertIn("### 🚨 Breaking changes", text)
        self.assertIn("Export to CSV (#90)", text)
        self.assertIn("Not included (3)", text)
        self.assertNotIn("Maintainer radar", text)

    def test_demo_digest_ends_with_draft(self):
        text = self.run_cli(["--demo", "--digest"])
        self.assertIn("## Release-notes draft (closed in the last "
                      "7 days)", text)
        self.assertLess(text.index("Pull requests"),
                        text.index("Release-notes draft"))
        self.assertLess(text.index("Release-notes draft"),
                        text.index("Generated by"))

    def test_no_release_notes_opts_out(self):
        text = self.run_cli(["--demo", "--digest", "--no-release-notes"])
        self.assertNotIn("Release-notes draft", text)

    def test_demo_json_carries_release_notes(self):
        payload = json.loads(self.run_cli(
            ["--demo", "--digest", "--json"]))
        notes = payload["release_notes"]
        self.assertEqual(notes["included"], 6)
        self.assertEqual(len(notes["excluded"]), 3)
        self.assertIn("data-fan", notes["contributors"])

    def test_plain_json_shape_unchanged(self):
        payload = json.loads(self.run_cli(["--demo", "--json"]))
        self.assertIsInstance(payload, list)


if __name__ == "__main__":
    unittest.main()
