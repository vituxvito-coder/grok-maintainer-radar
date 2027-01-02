"""The radar layer: what triage alone doesn't tell a maintainer.

Triage answers "what is this issue?". The radar answers the questions that
actually burn maintainers out:

* **Backlog risk** -- which open issues are quietly rotting? Age, silence
  and priority combine into a risk score so nothing P1 sits untouched for
  a month because it arrived on a busy day.
* **Heat** -- which issues are heating up (many comments, frustrated tone)
  and need a human reply before they turn into a pile-on?
* **Suggested first replies** -- a draft the maintainer can send in one
  click instead of writing the same "thanks, can you share a repro?" for
  the hundredth time.
* **First-response radar** -- who never got a first reply at all, aged
  against the maintainer's own usual response time (see
  :mod:`grok_issue_triage.first_response`).
* **Weekly digest** -- the whole backlog on one page: what came in, what
  is urgent, what is stale, what can be closed as duplicate, and a
  release-notes draft from what closed this week (see
  :mod:`grok_issue_triage.release_notes`).
"""

from __future__ import annotations

from datetime import datetime, timezone

_PRIORITY_WEIGHT = {"P0": 4.0, "P1": 3.0, "P2": 1.5, "P3": 0.5}
_FRUSTRATION_WORDS = ("still broken", "any update", "bump", "frustrated",
                      "unacceptable", "months", "ignored", "please respond",
                      "!!!", "wtf", "terrible")


def _age_days(issue: dict, now: datetime) -> float:
    created = issue.get("created_at")
    if not created:
        return 0.0
    try:
        ts = datetime.fromisoformat(created.replace("Z", "+00:00"))
    except ValueError:
        return 0.0
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return max(0.0, (now - ts).total_seconds() / 86400)


def backlog_risk(result: dict, issue: dict, now: datetime | None = None) -> dict:
    """Score how dangerous it is to keep ignoring this issue (0-100)."""
    now = now or datetime.now(timezone.utc)
    age = _age_days(issue, now)
    comments = int(issue.get("comments") or 0)
    score = _PRIORITY_WEIGHT[result["priority"]] * 12
    score += min(age, 60) * 0.6                     # rotting
    score += min(comments, 30) * 0.8                # people waiting
    if result["duplicate_of"]:
        score *= 0.25                               # closable, low risk
    score = round(min(score, 100.0), 1)
    band = ("critical" if score >= 70 else "high" if score >= 45
            else "medium" if score >= 25 else "low")
    return {"number": result["number"], "risk": score, "band": band,
            "age_days": round(age, 1), "comments": comments}


def heat(result: dict, issue: dict) -> dict:
    """Detect issues heating up: comment volume + frustrated language."""
    text = f"{issue['title']}\n{issue.get('body') or ''}".lower()
    signals = [w for w in _FRUSTRATION_WORDS if w in text]
    comments = int(issue.get("comments") or 0)
    score = min(comments * 4, 60) + len(signals) * 15
    if result["priority"] in ("P0", "P1"):
        score += 10
    return {"number": result["number"], "heat": min(score, 100),
            "signals": signals,
            "needs_reply": score >= 40}


_REPLY_TEMPLATES = {
    "bug": ("Thanks for the report — sorry you're hitting this. "
            "Could you share your version, OS, and the smallest steps that "
            "reproduce it? That turns this from a guess into a fix."),
    "feature": ("Thanks for the idea. To help us judge priority: what are "
                "you trying to do today that this would unblock, and how "
                "are you working around it right now?"),
    "question": ("Good question — adding a short answer here so the next "
                 "person searching finds it too. If this doesn't cover "
                 "your case, tell us what you tried and what happened."),
    "docs": ("Thanks for catching this. Docs fixes are very welcome as a "
             "small PR if you're up for it; otherwise we'll fold it into "
             "the next docs pass."),
    "other": ("Thanks for opening this. Could you add a bit more detail "
              "on what you expected versus what happened?"),
}


def suggested_reply(result: dict, voice: dict | None = None) -> str:
    """Template first reply; with a learned ``voice`` profile (see
    :mod:`grok_issue_triage.voice`) the same substance is restyled to
    the maintainer's greeting, sign-off, length and punctuation."""
    if result["duplicate_of"]:
        reply = (f"Thanks for reporting — this is the same issue as "
                 f"#{result['duplicate_of']}, so I'm closing this one to "
                 f"keep the discussion in one place. Please follow "
                 f"#{result['duplicate_of']} for updates.")
        return _in_voice(reply, voice)
    reply = _REPLY_TEMPLATES[result["category"]]
    if result["priority"] == "P0":
        reply += (" This is on our urgent list — we'll update here as soon "
                  "as we have a fix or a workaround.")
    return _in_voice(reply, voice)


def _in_voice(reply: str, voice: dict | None) -> str:
    if not voice:
        return reply
    from .voice import apply_voice
    return apply_voice(reply, voice)


def weekly_digest(results: list[dict], issues: list[dict], repo: str,
                  now: datetime | None = None,
                  prs: list[dict] | None = None,
                  closed: list[dict] | None = None,
                  since_days: int = 7,
                  maintainer: str | None = None,
                  first_response: dict | None = None) -> str:
    """One-page digest. Pass ``prs`` to embed the PR radar section,
    ``closed`` (recently closed issues) to end with a release-notes
    draft, and ``first_response`` (built by
    :mod:`grok_issue_triage.first_response`) for the still-waiting
    section; ``None`` (the default for all) keeps the issue-only
    digest byte-identical for existing consumers."""
    now = now or datetime.now(timezone.utc)
    by_number = {i["number"]: i for i in issues}
    risks = sorted((backlog_risk(r, by_number[r["number"]], now)
                    for r in results), key=lambda x: -x["risk"])
    heats = [heat(r, by_number[r["number"]]) for r in results]
    hot = [h for h in heats if h["needs_reply"]]
    stale = [x for x in risks if x["age_days"] >= 30]
    dupes = [r for r in results if r["duplicate_of"]]
    urgent = [r for r in results if r["priority"] in ("P0", "P1")]
    result_by_number = {r["number"]: r for r in results}

    lines = [
        f"# Maintainer radar — weekly digest for {repo}",
        "",
        f"Open backlog: **{len(results)}** issues · urgent (P0/P1): "
        f"**{len(urgent)}** · stale ≥30d: **{len(stale)}** · "
        f"heating up: **{len(hot)}** · closable duplicates: **{len(dupes)}**",
        "",
        "## Highest backlog risk (don't let these rot)",
        "",
    ]
    for x in risks[:5]:
        r = result_by_number[x["number"]]
        lines.append(
            f"- **{x['risk']}** ({x['band']}) #{x['number']} {r['summary']} "
            f"— {r['priority']}, {x['age_days']:.0f}d old, "
            f"{x['comments']} comments")
    if hot:
        lines += ["", "## Heating up — reply before it piles on", ""]
        for h in sorted(hot, key=lambda h: -h["heat"]):
            r = result_by_number[h["number"]]
            lines.append(f"- 🔥 heat {h['heat']} #{h['number']} {r['summary']}")
    if dupes:
        lines += ["", "## Close as duplicate (one glance each)", ""]
        for r in dupes:
            lines.append(f"- #{r['number']} → #{r['duplicate_of']} {r['title']}")
    if first_response is not None:
        from .first_response import render_first_response_section
        lines += [""] + render_first_response_section(first_response)
    if prs is not None:
        from .pr_radar import render_pr_section
        lines += [""] + render_pr_section(prs, now)
    if closed is not None:
        from .release_notes import render_release_section
        lines += [""] + render_release_section(
            closed, since_days=since_days, now=now,
            maintainer=maintainer)
    lines += [
        "",
        "---",
        "Generated by [grok-maintainer-radar]"
        "(https://github.com/vituxvito-coder/grok-maintainer-radar).",
        "",
    ]
    return "\n".join(lines)
