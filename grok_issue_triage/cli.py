"""Command line interface.

Examples:
    grok-issue-triage owner/repo                 # Grok engine (XAI_API_KEY)
    grok-issue-triage owner/repo --apply-labels  # also write labels back
    grok-issue-triage owner/repo --digest        # digest incl. PR radar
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
from .github_api import (apply_labels, fetch_maintainer_comments,
                         fetch_open_issues, fetch_open_prs)
from .pr_radar import pr_staleness, render_pr_section
from .radar import weekly_digest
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

    include_prs = (args.prs or args.digest) and not args.no_prs
    want_voice = args.voice or bool(args.voice_file)
    voice_comments: list = []
    prs: list[dict] | None = None
    if args.demo:
        issues, repo_label = SAMPLE_ISSUES, "example/project (demo data)"
        engine = "offline" if args.engine == "auto" else args.engine
        if include_prs:
            prs = sample_prs()
        if want_voice:
            voice_comments = SAMPLE_MAINTAINER_COMMENTS
    elif args.from_json:
        payload = json.loads(Path(args.from_json).read_text())
        if isinstance(payload, dict):  # {"issues": [...], "pull_requests": [...]}
            issues = payload.get("issues", [])
            if include_prs:
                prs = payload.get("pull_requests", [])
        else:  # plain issue list, as before
            issues = payload
            if include_prs:
                prs = []
        if want_voice and isinstance(payload, dict):
            voice_comments = payload.get("maintainer_comments", [])
        repo_label, engine = args.repo or "local export", args.engine
    elif args.repo:
        issues = fetch_open_issues(args.repo, limit=args.limit)
        if include_prs:
            prs = fetch_open_prs(args.repo, limit=args.limit)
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
    if args.json:
        if prs is None and voice_profile is None:
            # unchanged shape for existing consumers
            output = json.dumps(results, indent=2, ensure_ascii=False)
        else:
            payload = {"issues": results}
            if prs is not None:
                payload["pull_requests"] = [pr_staleness(pr) for pr in prs]
            if voice_profile is not None:
                payload["voice"] = voice_profile
            output = json.dumps(payload, indent=2, ensure_ascii=False)
    elif args.digest:
        output = weekly_digest(results, issues, repo_label, prs=prs)
    elif args.html:
        output = render_html(results, repo_label)
    else:
        output = render_markdown(results, repo_label)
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
