import io
import json
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from unittest.mock import patch

from grok_issue_triage.pr_radar import (
    cluster_failing_checks,
    pr_staleness,
    pr_state,
    render_pr_section,
)

NOW = datetime(2026, 12, 12, tzinfo=timezone.utc)


def pr(number=1, created="2026-12-01T00:00:00Z", review=None,
       reviewed=None, reviewers=(), checks=(), draft=False, title="A PR"):
    return {"number": number, "title": title,
            "html_url": f"https://x/pull/{number}", "author": "someone",
            "draft": draft, "created_at": created,
            "requested_reviewers": list(reviewers),
            "latest_review_state": review, "last_review_at": reviewed,
            "checks": [{"name": name, "status": status,
                        "conclusion": conclusion}
                       for name, status, conclusion in checks]}


GREEN = (("ci / unit", "completed", "success"),)
RED = (("ci / unit", "completed", "failure"),)


class PrStateTest(unittest.TestCase):
    def test_waiting_on_each_party(self):
        self.assertEqual(pr_state(pr(checks=GREEN)), "review")
        self.assertEqual(pr_state(pr(review="APPROVED", checks=GREEN)),
                         "merge")
        self.assertEqual(
            pr_state(pr(review="CHANGES_REQUESTED", checks=GREEN)),
            "author")
        self.assertEqual(pr_state(pr(review="APPROVED", checks=RED)), "ci")
        self.assertEqual(pr_state(pr(draft=True, checks=RED)), "draft")

    def test_cancelled_and_skipped_are_not_failures(self):
        checks = (("a", "completed", "cancelled"),
                  ("b", "completed", "skipped"),
                  ("c", "in_progress", None))
        self.assertEqual(pr_state(pr(review="APPROVED", checks=checks)),
                         "merge")


class PrStalenessTest(unittest.TestCase):
    def test_unreviewed_old_pr_outranks_fresh_one(self):
        old = pr_staleness(pr(1, created="2026-11-20T00:00:00Z"), NOW)
        fresh = pr_staleness(pr(2, created="2026-12-11T00:00:00Z",
                                reviewers=("maintainer",)), NOW)
        self.assertGreater(old["score"], fresh["score"])
        self.assertIn("no review yet", old["reasons"])
        self.assertIn("no reviewer requested", old["reasons"])

    def test_approved_and_green_rotting_scores_high(self):
        s = pr_staleness(pr(review="APPROVED",
                            reviewed="2026-12-02T00:00:00Z",
                            checks=GREEN), NOW)
        self.assertEqual(s["state"], "merge")
        self.assertEqual(s["days_waiting"], 10.0)
        self.assertGreaterEqual(s["score"], 60)

    def test_waiting_counts_from_last_review_not_opening(self):
        s = pr_staleness(pr(created="2026-10-01T00:00:00Z",
                            review="CHANGES_REQUESTED",
                            reviewed="2026-12-10T00:00:00Z",
                            checks=GREEN), NOW)
        self.assertEqual(s["days_waiting"], 2.0)
        self.assertGreater(s["age_days"], 60)

    def test_many_failing_checks_are_summarised_not_dumped(self):
        checks = tuple((f"job-{i}", "completed", "failure")
                       for i in range(9))
        s = pr_staleness(pr(checks=checks), NOW)
        reason = [r for r in s["reasons"] if r.startswith("failing:")][0]
        self.assertIn("+6 more", reason)


class ClusterTest(unittest.TestCase):
    def test_shared_failure_clusters_singletons_stay_separate(self):
        prs = [pr(1, checks=RED), pr(2, checks=RED),
               pr(3, checks=(("lint", "completed", "failure"),)),
               pr(4, checks=RED, draft=True)]  # drafts don't count
        clusters = cluster_failing_checks(prs)
        self.assertEqual(clusters[0], {"check": "ci / unit", "count": 2,
                                       "pr_numbers": [1, 2]})
        self.assertEqual(clusters[1]["count"], 1)

    def test_section_names_the_broken_job(self):
        prs = [pr(n, checks=RED, title=f"PR {n}") for n in (1, 2, 3)]
        text = "\n".join(render_pr_section(prs, NOW))
        self.assertIn("one broken job, not 3 broken PRs", text)
        self.assertIn("failing CI: **3**", text)

    def test_empty_section(self):
        self.assertIn("No open pull requests",
                      "\n".join(render_pr_section([], NOW)))


class DigestIntegrationTest(unittest.TestCase):
    def test_digest_gains_pr_section_only_when_prs_passed(self):
        from grok_issue_triage.radar import weekly_digest
        from grok_issue_triage.triage import triage_issues
        issues = [{"number": 1, "title": "Crash on startup", "body": "",
                   "html_url": "https://x/1"}]
        results = triage_issues(issues, engine="offline")
        plain = weekly_digest(results, issues, "example/project", NOW)
        self.assertNotIn("Pull requests", plain)
        with_prs = weekly_digest(results, issues, "example/project", NOW,
                                 prs=[pr(7, checks=RED)])
        self.assertIn("Pull requests — who is waiting on whom", with_prs)
        self.assertIn("Failing CI, clustered by check", with_prs)


class FetchPrsTest(unittest.TestCase):
    def test_fetch_unifies_reviews_and_both_check_sources(self):
        from grok_issue_triage import github_api

        def fake_request(path, method="GET", body=None):
            if "/pulls?state=open" in path:
                if "&page=1" in path:
                    return [{"number": 7, "title": "Fix it",
                             "html_url": "https://x/pull/7",
                             "user": {"login": "contributor"},
                             "draft": False,
                             "created_at": "2026-12-01T00:00:00Z",
                             "updated_at": "2026-12-05T00:00:00Z",
                             "labels": [], "requested_reviewers": [],
                             "head": {"sha": "abc123"}}]
                return []
            if path.endswith("/reviews?per_page=100&page=1"):
                return [
                    {"state": "COMMENTED",
                     "submitted_at": "2026-12-02T00:00:00Z"},
                    {"state": "APPROVED",
                     "submitted_at": "2026-12-03T00:00:00Z"},
                    {"state": "DISMISSED",
                     "submitted_at": "2026-12-04T00:00:00Z"},
                ]
            if path.endswith("/commits/abc123/status"):
                return {"statuses": [
                    {"context": "legacy-ci", "state": "failure"},
                    {"context": "ci / unit", "state": "failure"}]}
            if "/check-runs" in path:
                if "&page=1" in path:
                    return {"check_runs": [
                        {"name": "ci / unit", "status": "completed",
                         "conclusion": "success"}]}
                return {"check_runs": []}
            raise AssertionError(f"unexpected path {path}")

        with patch.object(github_api, "_request", side_effect=fake_request):
            prs = github_api.fetch_open_prs("example/project", limit=10)
        self.assertEqual(len(prs), 1)
        self.assertEqual(prs[0]["latest_review_state"], "APPROVED")
        # Dismissed review must not move the activity timestamp.
        self.assertEqual(prs[0]["last_review_at"], "2026-12-03T00:00:00Z")
        checks = {c["name"]: c["conclusion"] for c in prs[0]["checks"]}
        # Check-run entry wins over the legacy status of the same name.
        self.assertEqual(checks, {"legacy-ci": "failure",
                                  "ci / unit": "success"})
        self.assertEqual(pr_state(prs[0]), "ci")


class CliTest(unittest.TestCase):
    def run_cli(self, argv):
        from grok_issue_triage.cli import main
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(argv)
        self.assertEqual(code, 0)
        return out.getvalue()

    def test_demo_digest_shows_pr_radar(self):
        text = self.run_cli(["--demo", "--digest"])
        self.assertIn("Pull requests — who is waiting on whom", text)
        self.assertIn("one broken job, not 3 broken PRs", text)
        self.assertIn("waiting on review", text)
        self.assertIn("ready to merge: **1**", text)

    def test_no_prs_flag_restores_issue_only_digest(self):
        text = self.run_cli(["--demo", "--digest", "--no-prs"])
        self.assertNotIn("Pull requests", text)

    def test_json_shape_unchanged_without_prs_wrapped_with(self):
        plain = json.loads(self.run_cli(["--demo", "--json"]))
        self.assertIsInstance(plain, list)
        wrapped = json.loads(self.run_cli(["--demo", "--json", "--prs"]))
        self.assertEqual(len(wrapped["issues"]), 6)
        self.assertEqual(len(wrapped["pull_requests"]), 7)
        states = {p["number"]: p["state"]
                  for p in wrapped["pull_requests"]}
        self.assertEqual(states[201], "review")
        self.assertEqual(states[202], "merge")
        self.assertEqual(states[205], "draft")


if __name__ == "__main__":
    unittest.main()
