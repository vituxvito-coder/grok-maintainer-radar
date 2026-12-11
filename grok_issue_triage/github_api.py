"""Minimal GitHub REST client (stdlib only).

Reads work unauthenticated on public repos; set GITHUB_TOKEN for private
repos, higher rate limits, and --apply-labels.
"""

from __future__ import annotations

import json
import os
import urllib.request

API = "https://api.github.com"


def _request(path: str, method: str = "GET", body: dict | None = None):
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "grok-issue-triage",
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
            })
            if len(issues) >= limit:
                break
        page += 1
    return issues


def apply_labels(repo: str, number: int, labels: list[str]) -> None:
    _request(f"/repos/{repo}/issues/{number}/labels", method="POST",
             body={"labels": labels})
