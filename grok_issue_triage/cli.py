"""Command line interface.

Examples:
    grok-issue-triage owner/repo                 # Grok engine (XAI_API_KEY)
    grok-issue-triage owner/repo --apply-labels  # also write labels back
    grok-issue-triage owner/repo --digest        # digest incl. first-
                                                 # response + PR radar
                                                 # + release-notes draft
    grok-issue-triage owner/repo --release-notes # just the draft, paste-ready
    grok-issue-triage --demo                     # sample data, no key needed
    grok-issue-triage --from-json issues.json    # triage a local export
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import __version__
from .first_response import (build_first_response,
                             render_first_response_section)
from .github_api import (apply_labels, fetch_closed_issues,
                         fetch_first_response, fetch_maintainer_comments,
                         fetch_open_issues, fetch_open_prs)
from .pr_radar import pr_staleness, render_pr_section
from .radar import weekly_digest
from .release_notes import build_release_notes, render_release_notes
from .voice import (describe_voice, draft_reply, learn_voice,
                    select_voice_samples)
from .report import render_html, render_markdown
from .triage import DEFAULT_MODEL, triage_issues

SAMPLE_ISSUES = [
    {"number": 101, "title": "App crashes on startup after v2.3 update",
     "body": "Since updating, the app crashes immediately on launch for all "
             "users on Windows. Reinstalling does not help.",
     "html_url": "https://github.com/example/project/issues/101",
     "created_at": "2026-11-20T09:00:00Z", "comments": 23},
    {"number": 102, "title": "Crash on startup since 2.3",
     "body": "Same as others report: black window then it closes.",
     "html_url": "https://github.com/example/project/issues/102"},
    {"number": 103, "title": "Feature request: dark mode for the dashboard",
     "body": "Please add a dark theme option, working at night is painful.",
     "html_url": "https://github.com/example/project/issues/103"},
    {"number": 104, "title": "How do I export my data to CSV?",
     "body": "I looked in settings but cannot find an export button. Help?",
     "html_url": "https://github.com/example/project/issues/104"},
    {"number": 105, "title": "Typo in README installation section",
     "body": "The README says 'pip instal' instead of 'pip install'.",
     "html_url": "https://github.com/example/project/issues/105"},
    {"number": 106, "title": "Sync fails with 500 error when file is over 10MB",
     "body": "Uploading anything larger than 10MB returns a 500 error and "
             "the file never appears on other devices.",
     "html_url": "https://github.com/example/project/issues/106",
     "created_at": "2026-12-01T09:00:00Z", "comments": 14},
]


# Demo maintainer voice: short, "Hey —", contractions, no emoji,
# signs off "Cheers, Sam". --demo --replies --voice drafts like this.
SAMPLE_MAINTAINER_COMMENTS = [
    "Hey — thanks for the report. Which version are you on, and does it "
    "still happen with a fresh config? That'll tell us where to look.\n\n"
    "Cheers, Sam",
    "Hey, good catch. I can't reproduce it on macOS, so could you share "
    "the exact steps? A tiny repro repo would be perfect.\n\nCheers, Sam",
    "Hey — this one's a duplicate of the startup thread, so I'll close "
    "it here and keep everything in one place. Please follow that one "
    "for updates.\n\nCheers, Sam",
    "Hey, thanks for suggesting this. What are you trying to do today "
    "that it'd unblock? That helps me judge where it sits in the queue."
    "\n\nCheers, Sam",
    "Hey — docs fix is welcome as a small PR if you're up for it. "
    "Otherwise I'll fold it into the next docs pass.\n\nCheers, Sam",
]


def sample_issues(now: datetime | None = None) -> list[dict]:
    """Demo backlog dated relative to today, so the digest shows the
    same mix whenever it runs: the two hot threads already have the
    maintainer in them, while a docs typo has waited 9 days for a
    first reply and a fresh question is still inside the usual
    response time (see sample_first_response_history)."""
    now = now or datetime.now(timezone.utc)
    # number -> (age in days, maintainer already replied?)
    shape = {101: (6, True), 102: (5, False), 103: (3, False),
             104: (0.5, False), 105: (9, False), 106: (2, True)}
    issues = []
    for sample in SAMPLE_ISSUES:
        issue = dict(sample)
        age_days, replied = shape[issue["number"]]
        created = now - timedelta(days=age_days)
        issue["created_at"] = created.strftime("%Y-%m-%dT%H:%M:%SZ")
        issue.setdefault("comments", 3 if issue["number"] == 102 else 0)
        issue["reporter"] = "demo-user"
        issue["maintainer_replied"] = replied
        issue["first_response_at"] = (
            (created + timedelta(hours=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
            if replied else None)
        issues.append(issue)
    return issues


def sample_first_response_history(
        now: datetime | None = None) -> list[dict]:
    """Demo history: this maintainer usually answers in ~9 hours
    (median), with a long tail -- so a 9-day wait reads as 24x the
    usual, not just "old"."""
    now = now or datetime.now(timezone.utc)
    history = []
    for idx, hours in enumerate(
            (2, 4, 6, 8, 8, 10, 14, 26, 50, 96)):
        created = now - timedelta(days=30 - idx * 2)
        history.append({
            "number": 60 + idx,
            "created_at": created.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "first_response_at": (created + timedelta(hours=hours))
            .strftime("%Y-%m-%dT%H:%M:%SZ"),
        })
    return history


def load_voice_file(path: str) -> list:
    """Voice samples from a local file: a JSON list of strings (or
    comment dicts), or plain text with comments separated by a line
    containing only ``---``."""
    text = Path(path).read_text()
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return [chunk.strip() for chunk in text.split("\n---\n")
                if chunk.strip()]
    return payload if isinstance(payload, list) else []


def sample_prs(now: datetime | None = None) -> list[dict]:
    """Demo PRs with dates relative to today, so the demo digest shows
    the same stale/ready/failing mix whenever it is run: one PR nobody
    has reviewed in 16 days, one approved-and-green rotting unmerged,
    and one flaky check failing across three PRs at once."""
    now = now or datetime.now(timezone.utc)

    def days_ago(days: float) -> str:
        return (now - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def pr(number, title, author, created, reviewers=(), review=None,
           reviewed=None, checks=(), draft=False):
        return {"number": number, "title": title,
                "html_url": f"https://github.com/example/project/pull/{number}",
                "author": author, "draft": draft,
                "created_at": days_ago(created),
                "requested_reviewers": list(reviewers),
                "latest_review_state": review,
                "last_review_at": days_ago(reviewed) if reviewed else None,
                "checks": [{"name": name, "status": "completed",
                            "conclusion": conclusion}
                           for name, conclusion in checks]}

    flaky = ("ci / integration (windows)", "failure")
    green = (("ci / unit", "success"),)
    return [
        pr(201, "Fix startup crash on Windows", "new-contributor", 16,
           checks=green),
        pr(202, "Add dark mode toggle", "regular", 9,
           reviewers=("maintainer",), review="APPROVED", reviewed=6,
           checks=green),
        pr(203, "Bump sync chunk size to 16MB", "regular", 5,
           reviewers=("maintainer",), checks=(flaky,)),
        pr(204, "Document the CSV export endpoint", "docs-fan", 3,
           reviewers=("maintainer",), review="CHANGES_REQUESTED",
           reviewed=2, checks=green),
        pr(205, "WIP: rewrite the sync engine", "maintainer", 12,
           checks=(flaky,), draft=True),
        pr(206, "Pin flaky integration test retries", "ci-helper", 1,
           reviewers=("maintainer",), checks=(flaky,)),
        pr(207, "Update the CI cache key", "ci-helper", 2,
           reviewers=("maintainer",), checks=(flaky,)),
    ]


def sample_closed_issues(now: datetime | None = None) -> list[dict]:
    """Demo closed issues, dated relative to today: one of each shipped
    section plus the three closures that must NOT reach the release
    notes (duplicate, wontfix, answered question)."""
    now = now or datetime.now(timezone.utc)

    def days_ago(days: float) -> str:
        return (now - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def closed(number, title, labels, reporter, days,
               state_reason="completed", body=""):
        return {"number": number, "title": title, "body": body,
                "html_url":
                    f"https://github.com/example/project/issues/{number}",
                "labels": labels, "closed_at": days_ago(days),
                "state_reason": state_reason, "reporter": reporter}

    return [
        closed(88, "Drop support for Python 3.9",
               ["breaking-change"], "maintainer", 1),
        closed(89, "Fix token leak in debug logs (CVE-2026-12345)",
               ["security"], "security-researcher", 2),
        closed(90, "Feature request: export to CSV",
               ["enhancement"], "data-fan", 2),
        closed(91, "[Bug] Sync fails on files over 10MB",
               ["bug"], "power-user", 3),
        closed(92, "Speed up cold start by caching the index",
               ["performance"], "maintainer", 4),
        closed(93, "Typo in README installation section",
               ["documentation"], "docs-fan", 5),
        closed(94, "Crash on startup since 2.3",
               ["duplicate"], "new-user", 3),
        closed(95, "Add a built-in music player",
               ["wontfix"], "dreamer", 4, state_reason="not_planned"),
        closed(96, "How do I export my data?",
               ["question"], "new-user", 1),
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="grok-issue-triage",
        description="Let Grok do the first pass over your GitHub issues: "
                    "category, priority, labels, duplicates, one-line summary.")
    parser.add_argument("repo", nargs="?",
                        help="GitHub repo as owner/name")
    parser.add_argument("--demo", action="store_true",
                        help="run on built-in sample issues (no key, no network)")
    parser.add_argument("--from-json", metavar="FILE",
                        help="triage issues from a local JSON file instead")
    parser.add_argument("--engine", choices=("auto", "grok", "offline"),
                        default="auto",
                        help="auto = Grok if XAI_API_KEY is set, else offline")
    parser.add_argument("--model", default=DEFAULT_MODEL,
                        help=f"Grok model id (default: {DEFAULT_MODEL})")
    parser.add_argument("--batch", type=int, default=1, metavar="N",
                        help="issues per Grok API call (default 1; try 20 "
                             "for large backlogs)")
    parser.add_argument("--limit", type=int, default=50,
                        help="max open issues to triage (default: 50)")
    parser.add_argument("--apply-labels", action="store_true",
                        help="write the suggested labels back to GitHub "
                             "(needs GITHUB_TOKEN with issues write access)")
    parser.add_argument("--digest", action="store_true",
                        help="print the weekly maintainer digest instead "
                             "of the full triage report")
    parser.add_argument("--prs", action="store_true",
                        help="include the PR radar (stale reviews, "
                             "failing-CI clusters); on by default "
                             "with --digest")
    parser.add_argument("--no-prs", action="store_true",
                        help="leave the PR radar out of the digest")
    parser.add_argument("--release-notes", action="store_true",
                        help="print only a paste-ready release-notes "
                             "draft from recently closed issues "
                             "(on by default at the end of --digest)")
    parser.add_argument("--no-release-notes", action="store_true",
                        help="leave the release-notes draft out of "
                             "the digest")
    parser.add_argument("--first-response", action="store_true",
                        help="include the first-response radar "
                             "(issues with no maintainer reply yet, "
                             "aged against your usual response time, "
                             "drafts for the oldest); on by default "
                             "with --digest")
    parser.add_argument("--no-first-response", action="store_true",
                        help="leave the first-response radar out of "
                             "the digest")
    parser.add_argument("--since-days", type=int, default=7, metavar="N",
                        help="release-notes window: issues closed in "
                             "the last N days (default: 7)")
    parser.add_argument("--release-version", metavar="VERSION",
                        help="version name for the release-notes "
                             "heading, e.g. v1.2.0")
    parser.add_argument("--replies", action="store_true",
                        help="append a suggested first reply per issue")
    parser.add_argument("--voice", action="store_true",
                        help="draft replies in the maintainer's own voice, "
                             "learned from their past comments (implies "
                             "--replies; drafts only, never posts)")
    parser.add_argument("--maintainer", metavar="LOGIN",
                        help="whose comments teach the voice "
                             "(default: repo owner)")
    parser.add_argument("--voice-file", metavar="FILE",
                        help="learn the voice from local samples instead: "
                             "JSON list, or text split by --- lines")
    parser.add_argument("--html", action="store_true",
                        help="print a standalone HTML report")
    parser.add_argument("--json", action="store_true",
                        help="print JSON instead of the Markdown report")
    parser.add_argument("-o", "--output", metavar="FILE",
                        help="write the report to FILE instead of stdout")
    parser.add_argument("--version", action="version",
                        version=f"grok-issue-triage {__version__}")
    args = parser.parse_args(argv)

    if args.since_days < 1:
        parser.error("--since-days must be at least 1")
    if args.release_notes and args.no_release_notes:
        parser.error("--release-notes and --no-release-notes conflict")
    if args.first_response and args.no_first_response:
        parser.error("--first-response and --no-first-response conflict")
    include_prs = (args.prs or args.digest) and not args.no_prs
    include_release = (args.release_notes or args.digest) \
        and not args.no_release_notes
    include_first = (args.first_response or args.digest) \
        and not args.no_first_response
    want_voice = args.voice or bool(args.voice_file)
    voice_comments: list = []
    prs: list[dict] | None = None
    closed: list[dict] | None = None
    first_history: list[dict] | None = None
    if args.demo:
        issues = sample_issues()
        repo_label = "example/project (demo data)"
        engine = "offline" if args.engine == "auto" else args.engine
        if include_prs:
            prs = sample_prs()
        if include_release:
            closed = sample_closed_issues()
        if include_first:
            first_history = sample_first_response_history()
        if want_voice:
            voice_comments = SAMPLE_MAINTAINER_COMMENTS
    elif args.from_json:
        payload = json.loads(Path(args.from_json).read_text())
        if isinstance(payload, dict):  # {"issues": [...], "pull_requests": [...],
            issues = payload.get("issues", [])  #  "closed_issues": [...]}
            if include_prs:
                prs = payload.get("pull_requests", [])
            if include_release:
                closed = payload.get("closed_issues", [])
            if include_first:
                first_history = payload.get("first_response_history", [])
        else:  # plain issue list, as before
            issues = payload
            if include_prs:
                prs = []
            if include_release:
                closed = []
            if include_first:
                first_history = []
        if want_voice and isinstance(payload, dict):
            voice_comments = payload.get("maintainer_comments", [])
        repo_label, engine = args.repo or "local export", args.engine
    elif args.repo:
        issues = fetch_open_issues(args.repo, limit=args.limit)
        if include_first:
            try:
                fetched = fetch_first_response(
                    args.repo, issues, maintainer=args.maintainer)
                issues = fetched["issues"]
                first_history = fetched["history"]
            except Exception as exc:
                if args.first_response and not args.digest:
                    print(f"error: could not fetch first-response "
                          f"data ({exc})", file=sys.stderr)
                    return 2
                print(f"warning: could not fetch first-response "
                      f"data ({exc}); digest has no first-response "
                      "section", file=sys.stderr)
        if include_prs:
            prs = fetch_open_prs(args.repo, limit=args.limit)
        if include_release:
            try:
                closed = fetch_closed_issues(
                    args.repo, since_days=args.since_days,
                    limit=max(args.limit, 100))
            except Exception as exc:
                if args.release_notes and not args.digest:
                    # The draft is the whole request; failing loudly
                    # beats printing an empty one.
                    print(f"error: could not fetch closed issues "
                          f"({exc})", file=sys.stderr)
                    return 2
                print(f"warning: could not fetch closed issues "
                      f"({exc}); digest has no release-notes draft",
                      file=sys.stderr)
        if want_voice and not args.voice_file:
            try:
                voice_comments = fetch_maintainer_comments(
                    args.repo, maintainer=args.maintainer)
            except Exception as exc:  # voice is best-effort, triage isn't
                print(f"warning: could not fetch maintainer comments "
                      f"({exc}); replies stay plain templates",
                      file=sys.stderr)
        repo_label, engine = args.repo, args.engine
    else:
        parser.error("give a repo (owner/name), --demo, or --from-json FILE")

    maintainer = args.maintainer or (
        args.repo.split("/")[0] if args.repo else
        "maintainer" if args.demo else None)
    if args.release_notes and not args.digest:
        # Draft only: no triage, no Grok call, works with an empty
        # backlog -- shipping week is exactly when the backlog is empty.
        notes = build_release_notes(
            closed or [], since_days=args.since_days,
            maintainer=maintainer, version=args.release_version)
        output = (json.dumps({"release_notes": notes}, indent=2,
                             ensure_ascii=False)
                  if args.json else
                  "\n".join(render_release_notes(notes)))
        if args.output:
            Path(args.output).write_text(output + "\n")
            print(f"wrote {args.output} "
                  f"({notes['included']} shipped issues)",
                  file=sys.stderr)
        else:
            print(output)
        return 0

    if not issues and not prs:
        print("No open issues. Nothing to triage. 🎉")
        return 0

    try:
        results = triage_issues(issues, engine=engine, model=args.model,
                                batch_size=max(1, args.batch))
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.apply_labels:
        if not args.repo:
            print("error: --apply-labels needs a repo", file=sys.stderr)
            return 2
        for r in results:
            apply_labels(args.repo, r["number"], r["labels"])
        print(f"labels applied to {len(results)} issues", file=sys.stderr)

    voice_profile = None
    if args.voice_file:
        voice_comments = load_voice_file(args.voice_file)
    if want_voice:
        voice_profile = learn_voice(voice_comments)
    if args.replies or want_voice:
        profile = voice_profile or {"sample_count": 0, "usable": False}
        samples = select_voice_samples(voice_comments)
        issue_by_number = {i["number"]: i for i in issues}
        use_grok = engine == "grok" or (
            engine == "auto" and bool(os.environ.get("XAI_API_KEY")))
        for r in results:
            reply, source = draft_reply(
                r, issue_by_number.get(r["number"], {}), profile, samples,
                use_grok=use_grok, model=args.model)
            r["suggested_reply"] = reply
            r["reply_source"] = source
    first_data = None
    if first_history is not None:
        first_data = build_first_response(
            issues, first_history, maintainer=maintainer,
            results=results)
        # Draft the nudge for the oldest waits through the same
        # reply/voice machinery as --replies (Grok only for wording,
        # template otherwise); bounded to three so a big backlog
        # doesn't turn the digest into a drafting bill.
        profile = voice_profile or {"sample_count": 0, "usable": False}
        samples = select_voice_samples(voice_comments)
        result_by_number = {r["number"]: r for r in results}
        issue_by_number = {i["number"]: i for i in issues}
        use_grok = engine == "grok" or (
            engine == "auto" and bool(os.environ.get("XAI_API_KEY")))
        oldest = sorted(first_data["waiting"],
                        key=lambda w: -w["wait_hours"])[:3]
        for entry in oldest:
            result = result_by_number.get(entry["number"])
            if result is None:
                continue
            draft, source = draft_reply(
                result, issue_by_number.get(entry["number"], {}),
                profile, samples, use_grok=use_grok, model=args.model)
            entry["draft"] = draft
            entry["draft_source"] = source
    if args.json:
        if prs is None and voice_profile is None and closed is None \
                and first_data is None:
            # unchanged shape for existing consumers
            output = json.dumps(results, indent=2, ensure_ascii=False)
        else:
            payload = {"issues": results}
            if prs is not None:
                payload["pull_requests"] = [pr_staleness(pr) for pr in prs]
            if closed is not None:
                payload["release_notes"] = build_release_notes(
                    closed, since_days=args.since_days,
                    maintainer=maintainer,
                    version=args.release_version)
            if first_data is not None:
                payload["first_response"] = first_data
            if voice_profile is not None:
                payload["voice"] = voice_profile
            output = json.dumps(payload, indent=2, ensure_ascii=False)
    elif args.digest:
        output = weekly_digest(results, issues, repo_label, prs=prs,
                               closed=closed,
                               since_days=args.since_days,
                               maintainer=maintainer,
                               first_response=first_data)
    elif args.html:
        output = render_html(results, repo_label)
    else:
        output = render_markdown(results, repo_label)
        if first_data is not None:
            output += "\n" + "\n".join(
                render_first_response_section(first_data)) + "\n"
        if prs is not None:
            output += "\n" + "\n".join(render_pr_section(prs)) + "\n"
    if (args.replies or want_voice) and not args.json and not args.html:
        heading = ("\n## Suggested first replies"
                   + (" (in your voice)" if want_voice else "") + "\n\n")
        if voice_profile is not None:
            heading += f"_{describe_voice(voice_profile)}_\n\n"
        output += heading + "\n\n".join(
            f"**#{r['number']}** — {r['suggested_reply']}"
            for r in results) + "\n"
    if args.output:
        Path(args.output).write_text(output + "\n")
        print(f"wrote {args.output} ({len(results)} issues)", file=sys.stderr)
    else:
        print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
