"""Release-notes draft from recently closed issues.

The weekly digest tells a maintainer what still needs them; this is the
other half of the week -- what actually shipped. Closed issues are
grouped into a draft that can be pasted into a GitHub release as-is.

Three choices keep the draft honest instead of merely tidy:

* **Labels outrank guessing.** A maintainer's own ``bug`` /
  ``enhancement`` / ``documentation`` labels are authoritative; the
  offline heuristic only classifies issues nobody labelled. No Grok
  call is spent re-reading issues that are already closed, so the
  draft is free and reproducible.
* **Not everything closed shipped.** Duplicates, wontfix / not-planned,
  invalid and answered questions are excluded -- but listed in a
  collapsed audit block, so a maintainer can see exactly what was left
  out and why before pasting.
* **Breaking and security changes lead.** They are pulled out of their
  category sections to the top, where release readers look first.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

# (key, heading) in reading order: what can break you, what protects
# you, then what is new, fixed, faster, documented, and the rest.
SECTIONS = (
    ("breaking", "🚨 Breaking changes"),
    ("security", "🔒 Security fixes"),
    ("feature", "✨ Features"),
    ("bug", "🐛 Bug fixes"),
    ("performance", "⚡ Performance"),
    ("docs", "📚 Documentation"),
    ("other", "🔧 Other changes"),
)

_LABEL_SECTIONS = {
    "breaking": "breaking", "breaking-change": "breaking",
    "breaking change": "breaking", "semver-major": "breaking",
    "security": "security", "vulnerability": "security",
    "cve": "security",
    "enhancement": "feature", "feature": "feature",
    "feature-request": "feature", "new-feature": "feature",
    "bug": "bug", "bugfix": "bug", "defect": "bug",
    "regression": "bug",
    "performance": "performance", "perf": "performance",
    "optimization": "performance",
    "documentation": "docs", "docs": "docs", "doc": "docs",
    "chore": "other", "maintenance": "other", "refactor": "other",
    "refactoring": "other", "ci": "other", "build": "other",
    "dependencies": "other", "test": "other", "tests": "other",
    "cleanup": "other", "internal": "other",
}

# Closed without shipping: never in the notes, always in the audit.
_EXCLUDED_LABELS = {
    "duplicate": "duplicate",
    "wontfix": "wontfix", "won't fix": "wontfix",
    "not-planned": "not planned", "not planned": "not planned",
    "invalid": "invalid",
    "question": "question (answered, not shipped)",
    "support": "question (answered, not shipped)",
    "stale": "closed as stale",
}

_CVE_RE = re.compile(r"\bCVE-\d{4}-\d{4,}\b", re.IGNORECASE)
_PREFIX_RE = re.compile(
    r"^\s*(?:\[[^\]]{1,30}\]\s*[:\-]?\s*"
    r"|(?:bug(?: report)?|feature(?: request)?|docs?|enhancement|"
    r"question|fix|feat|chore|perf|refactor)\s*:\s*)",
    re.IGNORECASE)


def _label_key(label: str) -> str:
    """Normalise a label for lookup: ``Type: Bug`` and ``kind/bug``
    both mean ``bug``; ``priority: high`` means nothing here."""
    key = str(label).strip().lower()
    for sep in (":", "/"):
        if sep in key:
            key = key.rsplit(sep, 1)[-1].strip()
    return key


def _labels(issue: dict) -> list[str]:
    return [_label_key(label) for label in issue.get("labels") or []]


def clean_title(title: str) -> str:
    """One paste-ready line: tracker prefixes (``[Bug]``, ``Feature
    request:``) stripped, whitespace collapsed, sentence case, no
    trailing full stop, Markdown link syntax neutralised."""
    text = " ".join(str(title or "").split())
    text = _PREFIX_RE.sub("", text, count=1)
    text = text.strip().rstrip(".").strip()
    if text:
        text = text[0].upper() + text[1:]
    return text.replace("[", "\\[").replace("]", "\\]")


def _exclusion_reason(issue: dict) -> str | None:
    if issue.get("duplicate_of"):
        return f"duplicate of #{issue['duplicate_of']}"
    if (issue.get("state_reason") or "") == "not_planned":
        return "closed as not planned"
    for label in _labels(issue):
        if label in _EXCLUDED_LABELS:
            return _EXCLUDED_LABELS[label]
    return None


def classify_closed(issue: dict) -> str:
    """Section key for a closed issue that shipped.

    Breaking/security signals win over category, maintainer labels win
    over the heuristic, and an unlabelled question classifies as
    ``question`` so the caller can exclude it from the notes.
    """
    labels = _labels(issue)
    title = issue.get("title") or ""
    body = issue.get("body") or ""
    if "breaking" in [_LABEL_SECTIONS.get(l) for l in labels] or \
            re.search(r"\bbreaking(?: change)?\b\s*[:\-]", title, re.I) or \
            re.search(r"(?m)^\s*BREAKING(?: CHANGE)?\s*:", body):
        return "breaking"
    if "security" in [_LABEL_SECTIONS.get(l) for l in labels] or \
            _CVE_RE.search(title) or _CVE_RE.search(body[:500]):
        return "security"
    for label in labels:
        if label in _LABEL_SECTIONS:
            return _LABEL_SECTIONS[label]
    prefix = _PREFIX_RE.match(title)
    if prefix:
        word = prefix.group(0).lower()
        if "feat" in word or "enhancement" in word:
            return "feature"
        if "bug" in word or word.strip().startswith("fix"):
            return "bug"
        if "doc" in word:
            return "docs"
        if "perf" in word:
            return "performance"
        if "question" in word:
            return "question"
    from .triage import offline_triage_issue
    return offline_triage_issue(issue, [])["category"]


def _closed_at(issue: dict) -> datetime | None:
    raw = issue.get("closed_at")
    if not raw:
        return None
    try:
        ts = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    return ts.replace(tzinfo=timezone.utc) if ts.tzinfo is None else ts


def build_release_notes(closed: list[dict], since_days: int = 7,
                        now: datetime | None = None,
                        maintainer: str | None = None,
                        version: str | None = None) -> dict:
    """Structured draft: sections of shipped issues, the excluded
    audit list, and the contributors worth thanking.

    Issues closed outside the window are excluded (and audited as
    such); issues with no ``closed_at`` (local exports) are included
    and sort last. Reporters are credited unless they are the
    maintainer or a bot.
    """
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=since_days)
    maintainer = (maintainer or "").lower()
    sections: dict[str, list[dict]] = {key: [] for key, _ in SECTIONS}
    excluded: list[dict] = []
    seen_titles: dict[str, int] = {}
    contributors: set[str] = set()

    for issue in sorted(closed, key=lambda i: i["number"]):
        number, title = issue["number"], clean_title(issue.get("title"))
        reason = _exclusion_reason(issue)
        closed_at = _closed_at(issue)
        if reason is None and closed_at is not None and closed_at < cutoff:
            reason = f"closed outside the {since_days}-day window"
        section = None
        if reason is None:
            section = classify_closed(issue)
            if section == "question":
                reason = "question (answered, not shipped)"
            elif title.lower() in seen_titles:
                reason = f"same title as #{seen_titles[title.lower()]}"
        if reason is not None:
            excluded.append({"number": number, "title": title,
                             "reason": reason})
            continue
        seen_titles[title.lower()] = number
        reporter = (issue.get("reporter") or issue.get("author") or
                    (issue.get("user") or {}).get("login") or "")
        credit = reporter if reporter and \
            reporter.lower() != maintainer and \
            not reporter.lower().endswith("[bot]") and \
            issue.get("author_type") != "Bot" else ""
        if credit:
            contributors.add(credit)
        sections[section].append({
            "number": number, "title": title,
            "url": issue.get("html_url") or issue.get("url") or "",
            "reporter": credit,
            "closed_at": issue.get("closed_at"),
            "_sort": closed_at or datetime.min.replace(
                tzinfo=timezone.utc),
        })

    out_sections = []
    for key, heading in SECTIONS:
        items = sorted(sections[key],
                       key=lambda i: (i["_sort"], i["number"]),
                       reverse=True)
        for item in items:
            del item["_sort"]
        if items:
            out_sections.append({"key": key, "title": heading,
                                 "items": items})
    included = sum(len(s["items"]) for s in out_sections)
    return {
        "version": version,
        "since_days": since_days,
        "total_closed": len(closed),
        "included": included,
        "sections": out_sections,
        "excluded": excluded,
        "contributors": sorted(contributors, key=str.lower),
    }


def render_release_notes(notes: dict, heading: str | None = None) -> list[str]:
    """Markdown lines for a built draft, ready to paste into a
    GitHub release (or embed at the end of the weekly digest)."""
    if heading is None:
        heading = "## What's changed" + (
            f" in {notes['version']}" if notes.get("version") else "")
    lines = [heading, ""]
    if not notes["included"]:
        lines.append(
            f"No issues were closed and shipped in the last "
            f"{notes['since_days']} days — nothing to announce yet.")
    else:
        lines.append(
            f"_{notes['included']} closed issue(s) shipped in the last "
            f"{notes['since_days']} days, grouped for the release notes. "
            f"Edit freely before publishing._")
        for section in notes["sections"]:
            lines += ["", f"### {section['title']}", ""]
            for item in section["items"]:
                credit = (f" — thanks @{item['reporter']}"
                          if item["reporter"] else "")
                lines.append(
                    f"- {item['title']} (#{item['number']}){credit}")
        if notes["contributors"]:
            thanks = ", ".join(f"@{c}" for c in notes["contributors"])
            lines += ["", f"Thanks to {thanks} for reporting and "
                          f"helping land these."]
    if notes["excluded"]:
        lines += ["", "<details>",
                  f"<summary>Not included ({len(notes['excluded'])}): "
                  f"duplicates, wontfix, questions and other "
                  f"closed-without-shipping issues</summary>", ""]
        for item in notes["excluded"]:
            lines.append(
                f"- #{item['number']} {item['title']} — {item['reason']}")
        lines += ["", "</details>"]
    return lines


def render_release_section(closed: list[dict], since_days: int = 7,
                           now: datetime | None = None,
                           maintainer: str | None = None) -> list[str]:
    """Digest-sized wrapper: build + render under a digest heading."""
    notes = build_release_notes(closed, since_days=since_days, now=now,
                                maintainer=maintainer)
    return render_release_notes(
        notes,
        heading=f"## Release-notes draft (closed in the last "
                f"{since_days} days)")
