"""Minimal GitHub REST client (stdlib only).

Reads work unauthenticated on public repos; set GITHUB_TOKEN for private
repos, higher rate limits, and --apply-labels.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

API = "https://api.github.com"


def _request(path: str, method: str = "GET", body: dict | None = None):
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "grok-maintainer-radar",
    }
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = json.dumps(body).encode() if body is not None else None
    if data:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(f"{API}{path}", data=data,
                                 headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=30) as resp:
        raw = resp.read().decode()
        return json.loads(raw) if raw else None


def fetch_open_issues(repo: str, limit: int = 50) -> list[dict]:
    """Open issues for ``owner/name``, oldest first, pull requests excluded."""
    issues: list[dict] = []
    page = 1
    while len(issues) < limit:
        batch = _request(
            f"/repos/{repo}/issues?state=open&sort=created&direction=asc"
            f"&per_page=100&page={page}")
        if not batch:
            break
        for item in batch:
            if "pull_request" in item:  # the issues API also returns PRs
                continue
            issues.append({
                "number": item["number"],
                "title": item["title"],
                "body": item.get("body") or "",
                "html_url": item["html_url"],
                "labels": [label["name"] for label in item.get("labels", [])],
                "created_at": item.get("created_at"),
                "comments": item.get("comments", 0),
                "reporter": (item.get("user") or {}).get("login", ""),
            })
            if len(issues) >= limit:
                break
        page += 1
    return issues


def fetch_closed_issues(repo: str, since_days: int = 7,
                        limit: int = 100,
                        now: datetime | None = None) -> list[dict]:
    """Issues closed within the last ``since_days`` days, newest first.

    Feeds the release-notes draft. Pull requests are excluded (the
    issues API returns them too). Pages are sorted by last update, so
    paging stops as soon as a whole page predates the window -- a
    long-lived repo's full closed history is never crawled for a
    one-week draft. ``state_reason`` (completed / not_planned) and the
    reporter ride along: the draft excludes not-planned closures and
    credits the people who reported what shipped.
    """
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=since_days)
    issues: list[dict] = []
    page = 1
    while len(issues) < limit:
        batch = _request(
            f"/repos/{repo}/issues?state=closed&sort=updated"
            f"&direction=desc&per_page=100&page={page}")
        if not batch:
            break
        page_in_window = False
        for item in batch:
            updated = item.get("updated_at") or ""
            if updated >= cutoff.strftime("%Y-%m-%dT%H:%M:%SZ"):
                page_in_window = True
            if "pull_request" in item:
                continue
            closed_at = item.get("closed_at") or ""
            if closed_at < cutoff.strftime("%Y-%m-%dT%H:%M:%SZ"):
                continue
            user = item.get("user") or {}
            issues.append({
                "number": item["number"],
                "title": item["title"],
                "body": item.get("body") or "",
                "html_url": item["html_url"],
                "labels": [label["name"]
                           for label in item.get("labels", [])],
                "created_at": item.get("created_at"),
                "closed_at": item.get("closed_at"),
                "state_reason": item.get("state_reason"),
                "reporter": user.get("login", ""),
                "author_type": user.get("type", ""),
            })
            if len(issues) >= limit:
                break
        if not page_in_window or len(batch) < 100:
            break
        page += 1
    return issues


def _optional(path: str):
    """GET that returns None instead of raising (best-effort enrichment)."""
    try:
        return _request(path)
    except (urllib.error.URLError, TimeoutError, ValueError):
        return None


def _pr_checks(repo: str, sha: str) -> list[dict]:
    """Check runs + legacy commit statuses for a head SHA, unified.

    Actions report through check-runs; older CI (Travis, Circle, ...)
    reports through commit statuses. The radar clusters failures by
    name, so both sources land in one ``{name, status, conclusion}``
    shape. A name present in both keeps the check-run entry.
    """
    checks: dict[str, dict] = {}
    combined = _optional(f"/repos/{repo}/commits/{sha}/status")
    for status in (combined or {}).get("statuses", []):
        state = status.get("state") or ""
        checks[status["context"]] = {
            "name": status["context"],
            "status": "completed" if state != "pending" else "pending",
            "conclusion": {"success": "success", "failure": "failure",
                           "error": "error"}.get(state),
        }
    for page in range(1, 4):  # up to 300 check runs; monorepos have many
        runs = _optional(
            f"/repos/{repo}/commits/{sha}/check-runs"
            f"?per_page=100&page={page}")
        batch = (runs or {}).get("check_runs", [])
        for run in batch:
            checks[run["name"]] = {"name": run["name"],
                                   "status": run.get("status"),
                                   "conclusion": run.get("conclusion")}
        if len(batch) < 100:
            break
    return sorted(checks.values(), key=lambda c: c["name"])


def _pr_review_state(repo: str, number: int) -> tuple[str | None, str | None]:
    """(latest decisive review state, last review timestamp).

    The decisive state is the newest APPROVED / CHANGES_REQUESTED
    review; plain comments update the activity timestamp without
    deciding anything, and dismissed reviews decide nothing either.
    """
    reviews = []
    for page in range(1, 6):  # oldest first; the latest review decides
        batch = _optional(
            f"/repos/{repo}/pulls/{number}/reviews"
            f"?per_page=100&page={page}") or []
        reviews.extend(batch)
        if len(batch) < 100:
            break
    decisive = None
    last_at = None
    for review in reviews:
        state = (review.get("state") or "").upper()
        if state == "DISMISSED":
            continue
        if review.get("submitted_at"):
            last_at = review["submitted_at"]
        if state in ("APPROVED", "CHANGES_REQUESTED"):
            decisive = state
    return decisive, last_at


def _enrich_pr(repo: str, item: dict) -> dict:
    review_state, last_review_at = _pr_review_state(repo, item["number"])
    sha = (item.get("head") or {}).get("sha")
    return {
        "number": item["number"],
        "title": item["title"],
        "html_url": item["html_url"],
        "author": (item.get("user") or {}).get("login", ""),
        "draft": bool(item.get("draft")),
        "created_at": item.get("created_at"),
        "updated_at": item.get("updated_at"),
        "labels": [label["name"] for label in item.get("labels", [])],
        "requested_reviewers": [
            r["login"] for r in item.get("requested_reviewers", [])],
        "latest_review_state": review_state,
        "last_review_at": last_review_at,
        "checks": _pr_checks(repo, sha) if sha else [],
    }


def fetch_open_prs(repo: str, limit: int = 50) -> list[dict]:
    """Open PRs for ``owner/name``, oldest first, with radar enrichment.

    Each PR carries its latest decisive review state, last review
    activity, requested reviewers, and unified check results -- the
    inputs :mod:`grok_issue_triage.pr_radar` scores. Enrichment is
    best-effort: a failed reviews/checks call degrades to "unknown"
    for that PR instead of sinking the whole digest. Enrichment calls
    run 8-wide; sequential per-PR calls make a 50-PR digest crawl.
    """
    items: list[dict] = []
    page = 1
    while len(items) < limit:
        batch = _request(
            f"/repos/{repo}/pulls?state=open&sort=created&direction=asc"
            f"&per_page=100&page={page}")
        if not batch:
            break
        items.extend(batch)
        page += 1
    items = items[:limit]
    if not items:
        return []
    with ThreadPoolExecutor(max_workers=8) as pool:
        return list(pool.map(lambda item: _enrich_pr(repo, item), items))


# Commenters who count as "the maintainer side" for first response.
# author_association is GitHub's own label; the named maintainer also
# counts even on repos where their association reads NONE (e.g. they
# commented before joining the org).
_MAINTAINER_ASSOCIATIONS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})


def _first_maintainer_reply(repo: str, number: int,
                            maintainer: str) -> str | None:
    """Timestamp of the first maintainer-side comment, or None.

    Comments come oldest first, so the scan stops at the first hit;
    at most 300 comments are read. A maintainer reply buried past
    comment 300 on an otherwise unanswered thread is rare enough that
    "still waiting" is the safer error -- and the digest says how
    many comments it saw. Bots never count as a first response.
    """
    for page in range(1, 4):
        batch = _optional(
            f"/repos/{repo}/issues/{number}/comments"
            f"?per_page=100&page={page}") or []
        for item in batch:
            user = item.get("user") or {}
            if user.get("type") == "Bot" or \
                    str(user.get("login", "")).endswith("[bot]"):
                continue
            if (user.get("login") or "").lower() == maintainer or \
                    item.get("author_association") \
                    in _MAINTAINER_ASSOCIATIONS:
                return item.get("created_at")
        if len(batch) < 100:
            break
    return None


def fetch_first_response(repo: str, open_issues: list[dict],
                         maintainer: str | None = None,
                         history_limit: int = 30) -> dict:
    """First-response data for the digest: who is still waiting, and
    how long a first reply usually takes on this repo.

    Returns ``{"issues": [...], "history": [...]}`` -- copies of the
    open issues enriched with ``maintainer_replied`` /
    ``first_response_at``, plus recent history records
    (``created_at`` + ``first_response_at``) for the baseline in
    :mod:`grok_issue_triage.first_response`.

    History comes from the most recent issues (open ones already
    checked ride along free; closed ones fill the sample up to
    ``history_limit`` responded issues). Per-issue comment scans run
    8-wide and are best-effort: a failed scan reads as "no reply
    found", never as a crashed digest. Issues with zero comments
    need no scan at all -- nobody has replied, by definition.
    """
    maintainer = (maintainer or repo.split("/")[0]).lower()

    def enrich(issue: dict) -> dict:
        issue = dict(issue)
        if not issue.get("comments"):
            issue["maintainer_replied"] = False
            issue["first_response_at"] = None
            return issue
        first = _first_maintainer_reply(repo, issue["number"], maintainer)
        issue["maintainer_replied"] = first is not None
        issue["first_response_at"] = first
        return issue

    if open_issues:
        with ThreadPoolExecutor(max_workers=8) as pool:
            enriched = list(pool.map(enrich, open_issues))
    else:
        enriched = []
    history = [
        {"number": i["number"], "created_at": i.get("created_at"),
         "first_response_at": i["first_response_at"]}
        for i in enriched
        if i.get("first_response_at")
        and (i.get("reporter") or "").lower() != maintainer
    ]
    if len(history) < history_limit:
        open_numbers = {i["number"] for i in enriched}
        candidates = []
        for page in range(1, 3):  # most recent ~200 issues is plenty
            batch = _optional(
                f"/repos/{repo}/issues?state=all&sort=created"
                f"&direction=desc&per_page=100&page={page}") or []
            for item in batch:
                if "pull_request" in item \
                        or item["number"] in open_numbers \
                        or not item.get("comments"):
                    continue
                reporter = (item.get("user") or {}).get("login", "")
                if reporter.lower() == maintainer:
                    continue
                candidates.append({
                    "number": item["number"],
                    "created_at": item.get("created_at"),
                    "comments": item.get("comments", 0),
                    "reporter": reporter,
                })
            if len(batch) < 100 or len(candidates) >= 60:
                break
        # Scan a bounded slice: enough to fill the sample even if
        # half the recent threads never got a reply either.
        scan = candidates[:max(0, (history_limit - len(history)) * 2)]
        if scan:
            with ThreadPoolExecutor(max_workers=8) as pool:
                checked = list(pool.map(enrich, scan))
            for issue in checked:
                if issue.get("first_response_at"):
                    history.append({
                        "number": issue["number"],
                        "created_at": issue.get("created_at"),
                        "first_response_at": issue["first_response_at"],
                    })
                if len(history) >= history_limit:
                    break
    return {"issues": enriched, "history": history[:history_limit]}


def apply_labels(repo: str, number: int, labels: list[str]) -> None:
    _request(f"/repos/{repo}/issues/{number}/labels", method="POST",
             body={"labels": labels})


def fetch_maintainer_comments(repo: str, maintainer: str | None = None,
                              limit: int = 100) -> list[dict]:
    """The maintainer's own recent issue comments, newest first.

    These are the voice samples :mod:`grok_issue_triage.voice` learns
    from. ``maintainer`` defaults to the repo owner (right for personal
    projects; pass the login for org repos). Scans at most 500 recent
    comments so a busy repo doesn't turn voice learning into a crawl;
    bot comments never count as the maintainer's voice.
    """
    maintainer = (maintainer or repo.split("/")[0]).lower()
    found: list[dict] = []
    for page in range(1, 6):
        batch = _request(
            f"/repos/{repo}/issues/comments?sort=created&direction=desc"
            f"&per_page=100&page={page}")
        if not batch:
            break
        for item in batch:
            user = item.get("user") or {}
            if user.get("type") == "Bot" or \
                    (user.get("login") or "").lower() != maintainer:
                continue
            found.append({
                "body": item.get("body") or "",
                "author": user.get("login", ""),
                "created_at": item.get("created_at"),
                "html_url": item.get("html_url", ""),
            })
            if len(found) >= limit:
                return found
        if len(batch) < 100:
            break
    return found
