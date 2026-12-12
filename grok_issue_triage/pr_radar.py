"""PR radar: pull requests rot the same way issues do, just quieter.

An issue backlog at least complains. A pull request waiting three weeks
for a first review says nothing -- the contributor just leaves. This
module answers the three questions a maintainer actually has about the
open-PR pile:

* **Who is each PR waiting on?** Reviewer, author, CI, or nobody (it is
  approved and green and simply has not been merged). The fix differs
  completely per answer, so a flat "old PRs" list is useless.
* **Which waits have gone stale?** Days since the last review activity
  (or since opening, if nobody has reviewed yet), scored 0-100 with the
  reasons spelled out. Approved-and-green PRs rot fastest in score
  terms: merging them is minutes of work blocking finished code.
* **Is CI broken, or is it one broken job?** Failing checks clustered
  by name across all open PRs, so one flaky job failing on 12 PRs reads
  as one problem to fix, not twelve broken contributions.

Pure functions over plain dicts -- no network, no Grok call. Fetching
lives in :mod:`grok_issue_triage.github_api`; the digest in
:mod:`grok_issue_triage.radar` embeds :func:`render_pr_section`.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone

# Check conclusions that mean "this needs fixing". ``cancelled`` and
# ``skipped`` are deliberately absent: a cancelled run is usually a
# superseded push, not a broken contribution.
FAILING_CONCLUSIONS = frozenset(
    {"failure", "timed_out", "action_required", "startup_failure", "error"})
PENDING_STATES = frozenset({"queued", "in_progress", "pending", "waiting",
                            "requested"})

# How much a day of waiting matters, by who is being waited on. A day
# waiting on a reviewer costs contributor goodwill; a day waiting on the
# author mostly costs the author.
_WAIT_WEIGHT = {"merge": 3.0, "review": 2.2, "ci": 1.2, "author": 0.8,
                "draft": 0.2}
# Flat urgency added before age: an approved, green PR is finished work
# sitting unmerged, which outranks a fresh PR nobody has looked at.
_WAIT_BASE = {"merge": 35.0, "review": 20.0, "ci": 15.0, "author": 5.0,
              "draft": 0.0}


def _parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        ts = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None
    return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)


def _days_since(value: str | None, now: datetime) -> float | None:
    ts = _parse_ts(value)
    if ts is None:
        return None
    return max(0.0, (now - ts).total_seconds() / 86400)


def failing_checks(pr: dict) -> list[str]:
    """Names of failing checks on one PR, de-duplicated, sorted."""
    names = {c["name"] for c in pr.get("checks") or []
             if (c.get("conclusion") or "") in FAILING_CONCLUSIONS}
    return sorted(names)


def pending_checks(pr: dict) -> list[str]:
    names = {c["name"] for c in pr.get("checks") or []
             if (c.get("status") or "") in PENDING_STATES
             and not c.get("conclusion")}
    return sorted(names)


def pr_state(pr: dict) -> str:
    """Who this PR is waiting on: draft / ci / author / merge / review.

    Order matters. A draft is not waiting on anyone yet. Failing CI
    blocks everything downstream, including an approval. Changes
    requested puts the ball with the author even if CI is green.
    Approved with nothing failing is waiting only on the merge button.
    Everything else is waiting on a reviewer.
    """
    if pr.get("draft"):
        return "draft"
    if failing_checks(pr):
        return "ci"
    review = (pr.get("latest_review_state") or "").upper()
    if review == "CHANGES_REQUESTED":
        return "author"
    if review == "APPROVED":
        return "merge"
    return "review"


def pr_staleness(pr: dict, now: datetime | None = None) -> dict:
    """Score how stale one PR's wait is (0-100), with reasons.

    ``days_waiting`` counts from the last review activity when there is
    any, else from opening -- "nobody has ever looked" and "looked once
    three weeks ago" are the same silence from the contributor's side.
    """
    now = now or datetime.now(timezone.utc)
    state = pr_state(pr)
    age = _days_since(pr.get("created_at"), now) or 0.0
    since_review = _days_since(pr.get("last_review_at"), now)
    waiting = since_review if since_review is not None else age

    score = _WAIT_BASE[state] + min(waiting, 30) * _WAIT_WEIGHT[state]
    failing = failing_checks(pr)
    if failing:
        score += min(len(failing), 4) * 3
    if state == "review" and not pr.get("requested_reviewers"):
        score += 8  # nobody is even assigned to look
    score = round(min(score, 100.0), 1)
    band = ("critical" if score >= 70 else "high" if score >= 45
            else "medium" if score >= 25 else "low")

    reasons = []
    if state == "merge":
        reasons.append("approved and green, waiting to merge")
    elif state == "review":
        reasons.append("no review yet" if since_review is None
                       else "review went quiet")
        if not pr.get("requested_reviewers"):
            reasons.append("no reviewer requested")
    elif state == "author":
        reasons.append("changes requested, waiting on author")
    elif state == "draft":
        reasons.append("draft")
    if failing:
        shown = ", ".join(failing[:3])
        if len(failing) > 3:
            shown += f", +{len(failing) - 3} more"
        reasons.append("failing: " + shown)
    pending = pending_checks(pr)
    if pending and state != "ci":
        reasons.append(f"{len(pending)} check(s) still running")

    return {"number": pr["number"], "title": pr.get("title", ""),
            "url": pr.get("html_url", ""), "author": pr.get("author", ""),
            "state": state, "waiting_on": state, "score": score,
            "band": band, "age_days": round(age, 1),
            "days_waiting": round(waiting, 1),
            "failing_checks": failing, "reasons": reasons}


def cluster_failing_checks(prs: list[dict]) -> list[dict]:
    """Group failing checks by name across PRs, biggest cluster first.

    One entry per check name: how many open PRs it is failing on and
    which ones. A cluster covering most of the pile is infrastructure;
    a singleton is that PR's own problem.
    """
    by_check: dict[str, list[int]] = defaultdict(list)
    for pr in prs:
        if pr.get("draft"):
            continue
        for name in failing_checks(pr):
            by_check[name].append(pr["number"])
    clusters = [{"check": name, "count": len(numbers),
                 "pr_numbers": sorted(numbers)}
                for name, numbers in by_check.items()]
    return sorted(clusters, key=lambda c: (-c["count"], c["check"]))


def pr_summary(prs: list[dict], now: datetime | None = None) -> dict:
    """Counts by waiting-on state plus the stale-review headline number."""
    now = now or datetime.now(timezone.utc)
    scored = [pr_staleness(pr, now) for pr in prs]
    counts = {state: 0 for state in _WAIT_WEIGHT}
    for s in scored:
        counts[s["state"]] += 1
    return {"open": len(prs), "by_state": counts,
            "stale_reviews": sum(
                1 for s in scored
                if s["state"] == "review" and s["days_waiting"] >= 7),
            "ready_to_merge": counts["merge"],
            "failing_ci": counts["ci"]}


def render_pr_section(prs: list[dict], now: datetime | None = None,
                      top: int = 5) -> list[str]:
    """Markdown lines for the digest's PR section (no trailing blank)."""
    now = now or datetime.now(timezone.utc)
    if not prs:
        return ["## Pull requests", "", "No open pull requests. 🎉"]
    summary = pr_summary(prs, now)
    by = summary["by_state"]
    lines = [
        "## Pull requests — who is waiting on whom",
        "",
        f"Open PRs: **{summary['open']}** · waiting on review: "
        f"**{by['review']}** ({summary['stale_reviews']} stale ≥7d) · "
        f"ready to merge: **{by['merge']}** · failing CI: **{by['ci']}** · "
        f"waiting on author: **{by['author']}** · drafts: **{by['draft']}**",
        "",
    ]
    scored = sorted((pr_staleness(pr, now) for pr in prs
                     if not pr.get("draft")),
                    key=lambda s: -s["score"])
    if scored:
        lines += ["### Stale waits (longest silence first)", ""]
        for s in scored[:top]:
            lines.append(
                f"- **{s['score']}** ({s['band']}) #{s['number']} "
                f"{s['title']} — waiting on {s['waiting_on']}, "
                f"{s['days_waiting']:.0f}d"
                + (f" · {'; '.join(s['reasons'])}" if s["reasons"] else ""))
    clusters = cluster_failing_checks(prs)
    if clusters:
        lines += ["", "### Failing CI, clustered by check", ""]
        shared = [c for c in clusters if c["count"] >= 2]
        singletons = [c for c in clusters if c["count"] == 1]
        for c in shared[:8]:
            prs_list = ", ".join(f"#{n}" for n in c["pr_numbers"])
            hint = (" — one broken job, not "
                    f"{c['count']} broken PRs" if c["count"] >= 3 else "")
            lines.append(f"- `{c['check']}` failing on {c['count']} "
                         f"PR(s): {prs_list}{hint}")
        if len(shared) > 8:
            lines.append(f"- …and {len(shared) - 8} more shared "
                         "failing check(s)")
        if singletons:
            lines.append(
                f"- {len(singletons)} check(s) failing on a single PR "
                "each — those PRs' own problem, not infrastructure")
    return lines
