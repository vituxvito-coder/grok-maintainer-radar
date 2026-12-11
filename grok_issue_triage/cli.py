"""Command line interface.

Examples:
    grok-issue-triage owner/repo                 # Grok engine (XAI_API_KEY)
    grok-issue-triage owner/repo --apply-labels  # also write labels back
    grok-issue-triage --demo                     # sample data, no key needed
    grok-issue-triage --from-json issues.json    # triage a local export
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .github_api import apply_labels, fetch_open_issues
from .radar import suggested_reply, weekly_digest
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
    parser.add_argument("--replies", action="store_true",
                        help="append a suggested first reply per issue")
    parser.add_argument("--html", action="store_true",
                        help="print a standalone HTML report")
    parser.add_argument("--json", action="store_true",
                        help="print JSON instead of the Markdown report")
    parser.add_argument("-o", "--output", metavar="FILE",
                        help="write the report to FILE instead of stdout")
    parser.add_argument("--version", action="version",
                        version=f"grok-issue-triage {__version__}")
    args = parser.parse_args(argv)

    if args.demo:
        issues, repo_label = SAMPLE_ISSUES, "example/project (demo data)"
        engine = "offline" if args.engine == "auto" else args.engine
    elif args.from_json:
        issues = json.loads(Path(args.from_json).read_text())
        repo_label, engine = args.repo or "local export", args.engine
    elif args.repo:
        issues = fetch_open_issues(args.repo, limit=args.limit)
        repo_label, engine = args.repo, args.engine
    else:
        parser.error("give a repo (owner/name), --demo, or --from-json FILE")

    if not issues:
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

    if args.replies:
        for r in results:
            r["suggested_reply"] = suggested_reply(r)
    if args.json:
        output = json.dumps(results, indent=2, ensure_ascii=False)
    elif args.digest:
        output = weekly_digest(results, issues, repo_label)
    elif args.html:
        output = render_html(results, repo_label)
    else:
        output = render_markdown(results, repo_label)
        if args.replies:
            output += "\n## Suggested first replies\n\n" + "\n\n".join(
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
