"""First-response radar: the issues nobody has answered yet.

Backlog risk ranks how dangerous an issue is to ignore, but an issue
usually dies earlier and quieter: the reporter never got a first reply
at all, so they stop checking back. This module lists open issues with
no maintainer comment yet and ages them against the maintainer's *own*
usual first-response time, learned from recent history -- "waiting 3
days" only means something relative to how this repo normally runs. A
repo that answers in an hour has a problem at 3 days; a repo that
answers weekly does not.

Deterministic throughout: the baseline is a median over past
first-response times, the bands are ratios of that median, and the
only model call anywhere near this section is the optional draft
wording for the oldest waiters (see
:mod:`grok_issue_triage.voice`), attached by the CLI.

Input shape (plain dicts, like the rest of the tool):

* open issues carry ``maintainer_replied`` (True / False / absent =
  unknown) and optionally ``first_response_at``; unknown is never
  reported as waiting -- an export that doesn't say is not evidence
  nobody replied.
* history records carry ``created_at`` + ``first_response_at`` (or a
  precomputed ``response_hours``).

Fetching lives in :mod:`grok_issue_triage.github_api`; the digest in
:mod:`grok_issue_triage.radar` embeds :func:`render_first_response_section`.
"""

from __future__ import annotations

import math
import statistics
from datetime import datetime, timezone

MIN_SAMPLES = 5   # below this the "usual" response time is a guess
# Band edges as multiples of the usual (median) first-response time.
_RATIO_BANDS = ((4.0, "critical"), (2.0, "overdue"), (1.0, "due"))
# With no usable baseline, fall back to absolute waits (hours) and say so.
_ABSOLUTE_BANDS = ((168.0, "critical"), (72.0, "overdue"), (24.0, "due"))


def _parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        ts = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None
    return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)


def _hours_between(start: str | None, end: datetime) -> float | None:
    ts = _parse_ts(start)
    if ts is None:
        return None
    return max(0.0, (end - ts).total_seconds() / 3600)


def _percentile(sorted_values: list[float], pct: float) -> float:
    """Nearest-rank percentile; exact and explainable at small n."""
    rank = max(1, math.ceil(pct / 100 * len(sorted_values)))
    return sorted_values[min(rank, len(sorted_values)) - 1]


def response_hours(record: dict) -> float | None:
    """One history record's first-response time in hours, if knowable."""
    if record.get("response_hours") is not None:
        try:
            hours = float(record["response_hours"])
        except (TypeError, ValueError):
            return None
        return hours if hours >= 0 else None
    created = _parse_ts(record.get("created_at"))
    replied = _parse_ts(record.get("first_response_at"))
    if created is None or replied is None or replied < created:
        return None
    return (replied - created).total_seconds() / 3600


def learn_baseline(history: list[dict]) -> dict:
    """The maintainer's usual first-response time from recent history.

    Median is the headline (one holiday week shouldn't redefine
    "usual"); p75/p90 ride along so the digest can show the spread.
    Fewer than MIN_SAMPLES usable records and the baseline is reported
    as too thin instead of pretending -- bands then fall back to
    absolute waits.
    """
    hours = sorted(h for h in (response_hours(r) for r in history or [])
                   if h is not None)
    n = len(hours)
    if not n:
        return {"sample_count": 0, "usable": False}
    return {
        "sample_count": n,
        "usable": n >= MIN_SAMPLES,
        "median_hours": round(statistics.median(hours), 2),
        "p75_hours": round(_percentile(hours, 75), 2),
        "p90_hours": round(_percentile(hours, 90), 2),
    }


def _band(wait_hours: float, ratio: float | None) -> str:
    edges = _RATIO_BANDS if ratio is not None else _ABSOLUTE_BANDS
    value = ratio if ratio is not None else wait_hours
    for edge, band in edges:
        if value >= edge:
            return band
    return "fresh"


def waiting_entry(issue: dict, baseline: dict, now: datetime,
                  result: dict | None = None) -> dict:
    """Score one unanswered issue: wait, ratio to usual, band."""
    wait = _hours_between(issue.get("created_at"), now) or 0.0
    median = baseline.get("median_hours") if baseline.get("usable") \
        else None
    # A median of minutes would make every ratio astronomical; floor
    # the divisor at an hour so "usual" stays a human-scale yardstick.
    ratio = round(wait / max(median, 1.0), 2) if median else None
    band = _band(wait, ratio)
    if ratio is not None:
        # Saturating curve: 1x usual ~22, 2x ~39, 4x ~63, 8x ~86 --
        # a 24x wait still outranks a 13x one instead of both pinning
        # at 100.
        score = 100.0 * (1 - math.exp(-ratio / 4))
    else:
        score = min(100.0, wait / 168 * 100)
    if result and result.get("priority") in ("P0", "P1"):
        score = min(100.0, score + 10)
    if result and result.get("duplicate_of"):
        # Still owed a reply (the pointer to the canonical thread),
        # but the reporter can already read the answer there.
        score *= 0.5
    return {
        "number": issue["number"],
        "title": issue.get("title", ""),
        "url": issue.get("html_url", ""),
        "reporter": issue.get("reporter", ""),
        "comments": int(issue.get("comments") or 0),
        "wait_hours": round(wait, 1),
        "wait_days": round(wait / 24, 1),
        "ratio": ratio,
        "band": band,
        "score": round(score, 1),
    }


def build_first_response(issues: list[dict],
                         history: list[dict] | None = None,
                         maintainer: str | None = None,
                         now: datetime | None = None,
                         results: list[dict] | None = None) -> dict:
    """Waiting list + baseline, worst wait first.

    An issue counts as waiting only when ``maintainer_replied`` is
    explicitly False and the reporter isn't the maintainer (your own
    tracking issue is not waiting on you). ``known`` counts how many
    open issues carried first-response data at all, so renderers can
    distinguish "nobody is waiting" from "no data".
    """
    now = now or datetime.now(timezone.utc)
    baseline = learn_baseline(history or [])
    result_by_number = {r["number"]: r for r in results or []}
    maintainer = (maintainer or "").lower()
    known = 0
    waiting = []
    for issue in issues or []:
        replied = issue.get("maintainer_replied")
        if replied is None and issue.get("first_response_at"):
            replied = True
        if replied is None:
            continue
        known += 1
        if replied:
            continue
        if maintainer and \
                (issue.get("reporter") or "").lower() == maintainer:
            continue
        waiting.append(waiting_entry(
            issue, baseline, now, result_by_number.get(issue["number"])))
    waiting.sort(key=lambda w: (-w["score"], -w["wait_hours"],
                                w["number"]))
    counts = {band: 0 for band in ("fresh", "due", "overdue", "critical")}
    for entry in waiting:
        counts[entry["band"]] += 1
    return {"baseline": baseline, "known": known,
            "waiting": waiting, "by_band": counts,
            "overdue": counts["overdue"] + counts["critical"]}


def format_hours(hours: float) -> str:
    """Human-scale duration: 45m / 6h / 2.1d."""
    if hours < 1:
        return f"{max(1, round(hours * 60))}m"
    if hours < 48:
        return f"{hours:.0f}h" if hours == int(hours) else f"{hours:.1f}h"
    return f"{hours / 24:.1f}d"


def describe_baseline(baseline: dict) -> str:
    n = baseline.get("sample_count", 0)
    if not baseline.get("usable"):
        return (f"only {n} past first response(s) to learn from — "
                f"need {MIN_SAMPLES}+ for a usual response time, "
                "so waits below use absolute bands (due ≥1d, "
                "overdue ≥3d, critical ≥7d)")
    return (f"your usual first reply: median "
            f"{format_hours(baseline['median_hours'])} "
            f"(p90 {format_hours(baseline['p90_hours'])}, learned "
            f"from {n} recent issues)")


def render_first_response_section(data: dict, top: int = 5) -> list[str]:
    """Markdown lines for the digest section (no trailing blank).

    ``data`` is :func:`build_first_response` output; waiting entries
    may carry a ``draft`` (attached by the CLI for the oldest few),
    rendered under the list as edit-before-sending drafts.
    """
    lines = ["## First response — still waiting for a first reply", ""]
    if not data.get("known"):
        lines.append("No first-response data for the open backlog "
                     "(exports can add `maintainer_replied` per issue).")
        return lines
    waiting = data["waiting"]
    lines.append(f"_{describe_baseline(data['baseline'])}_")
    lines.append("")
    if not waiting:
        lines.append("Nobody is waiting — every open issue has had a "
                     "first maintainer reply. 🎉")
        return lines
    by = data["by_band"]
    lines.append(
        f"Waiting: **{len(waiting)}** · critical: **{by['critical']}** · "
        f"overdue: **{by['overdue']}** · due: **{by['due']}** · "
        f"fresh: **{by['fresh']}**")
    lines.append("")
    for entry in waiting[:top]:
        ratio = (f", {entry['ratio']:.1f}× your usual"
                 if entry["ratio"] is not None else "")
        comments = (f" · {entry['comments']} comment(s), none from you"
                    if entry["comments"] else "")
        lines.append(
            f"- **{entry['score']}** ({entry['band']}) "
            f"#{entry['number']} {entry['title']} — waiting "
            f"{format_hours(entry['wait_hours'])}{ratio}{comments}")
    if len(waiting) > top:
        lines.append(f"- …and {len(waiting) - top} more waiting")
    drafts = sorted((w for w in waiting if w.get("draft")),
                    key=lambda w: -w["wait_hours"])
    if drafts:
        lines += ["", "### Draft first replies (oldest waits — "
                      "edit before sending)", ""]
        for entry in drafts:
            lines.append(f"**#{entry['number']}** — {entry['draft']}")
            lines.append("")
        lines.pop()  # no trailing blank; caller joins sections
    return lines
