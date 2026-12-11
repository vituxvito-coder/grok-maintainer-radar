"""Core triage logic.

Two engines share one output schema:

* ``grok``   -- sends each issue to the xAI Grok API (OpenAI-compatible
  ``POST https://api.x.ai/v1/chat/completions``) and asks for strict JSON.
* ``offline`` -- a deterministic keyword heuristic. It exists so the demo,
  the tests and CI run with no API key and no network. It is a fallback,
  not a replacement for the model.

Every issue comes back as a dict with: number, title, url, category
(bug / feature / question / docs / other), priority (P0..P3), labels,
duplicate_of (issue number or None), summary (one line) and confidence.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request

XAI_BASE_URL = os.environ.get("XAI_BASE_URL", "https://api.x.ai/v1")
DEFAULT_MODEL = os.environ.get("GROK_MODEL", "grok-4")

CATEGORIES = ("bug", "feature", "question", "docs", "other")
PRIORITIES = ("P0", "P1", "P2", "P3")

SYSTEM_PROMPT = """You are an expert open-source maintainer triaging GitHub issues.
For the issue you are given, reply with ONLY a JSON object, no markdown fences:
{
  "category": "bug" | "feature" | "question" | "docs" | "other",
  "priority": "P0" | "P1" | "P2" | "P3",
  "labels": ["short-kebab-case", "..."],
  "duplicate_of": <issue number of the earlier issue this duplicates, or null>,
  "summary": "one sentence a maintainer can scan in 3 seconds",
  "confidence": 0.0
}
Priority guide: P0 = crash, data loss, security, blocks everyone.
P1 = broken for many users or no workaround. P2 = real but narrow or has a
workaround. P3 = nice-to-have, cosmetic, or unclear.
Only set duplicate_of when the issue is clearly the same report as one of the
earlier issues listed in the prompt; otherwise null."""


# --------------------------------------------------------------------------
# Grok engine
# --------------------------------------------------------------------------

def grok_triage_issue(issue: dict, earlier: list[dict], api_key: str,
                      model: str = DEFAULT_MODEL, timeout: int = 60) -> dict:
    """Triage one issue with the Grok API. Raises on transport/parse errors."""
    earlier_lines = "\n".join(
        f"#{e['number']}: {e['title']}" for e in earlier[-50:]
    ) or "(none)"
    user_prompt = (
        f"Earlier open issues (for duplicate detection):\n{earlier_lines}\n\n"
        f"Issue #{issue['number']}: {issue['title']}\n\n"
        f"{(issue.get('body') or '').strip()[:4000]}"
    )
    payload = json.dumps({
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0,
    }).encode()
    req = urllib.request.Request(
        f"{XAI_BASE_URL}/chat/completions",
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode())
    content = data["choices"][0]["message"]["content"]
    return _normalise(issue, _parse_json_object(content), engine=f"grok:{model}")


BATCH_SYSTEM_PROMPT = SYSTEM_PROMPT + """
You will receive several issues at once. Reply with ONLY a JSON array with one
object per issue, in the same order, each object also carrying "number" set to
that issue's number. No markdown fences, no commentary."""


def grok_triage_batch(chunk: list[dict], earlier: list[dict], api_key: str,
                      model: str = DEFAULT_MODEL, timeout: int = 120) -> list[dict]:
    """Triage a chunk of issues in ONE Grok call.

    Raises on transport/parse errors; callers fall back to per-issue calls.
    """
    earlier_lines = "\n".join(
        f"#{e['number']}: {e['title']}" for e in earlier[-50:]
    ) or "(none)"
    blocks = []
    for issue in chunk:
        body = (issue.get('body') or '').strip()[:2000]
        blocks.append(f"Issue #{issue['number']}: {issue['title']}\n{body}")
    user_prompt = (
        f"Earlier open issues (for duplicate detection):\n{earlier_lines}\n\n"
        + "\n\n---\n\n".join(blocks)
    )
    payload = json.dumps({
        "model": model,
        "messages": [
            {"role": "system", "content": BATCH_SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0,
    }).encode()
    req = urllib.request.Request(
        f"{XAI_BASE_URL}/chat/completions",
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode())
    content = data["choices"][0]["message"]["content"]
    rows = _parse_json_array(content)
    by_number = {r.get("number"): r for r in rows if isinstance(r, dict)}
    if len(by_number) != len(chunk) or any(
            i["number"] not in by_number for i in chunk):
        raise ValueError("batch response did not cover every issue")
    return [_normalise(i, by_number[i["number"]], engine=f"grok:{model}")
            for i in chunk]


def _parse_json_array(text: str) -> list:
    """Parse a JSON array, tolerating markdown fences and surrounding prose."""
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.S)
    try:
        rows = json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\[.*\]", text, flags=re.S)
        if not match:
            raise ValueError(f"model did not return a JSON array: {text[:200]!r}")
        rows = json.loads(match.group(0))
    if not isinstance(rows, list):
        raise ValueError("model did not return a JSON array")
    return rows


def _parse_json_object(text: str) -> dict:
    """Parse a JSON object, tolerating markdown fences and surrounding prose."""
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.S)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, flags=re.S)
        if not match:
            raise ValueError(f"model did not return JSON: {text[:200]!r}")
        return json.loads(match.group(0))


# --------------------------------------------------------------------------
# Offline heuristic engine (demo / tests / CI, no key needed)
# --------------------------------------------------------------------------

_BUG_WORDS = ("crash", "error", "exception", "traceback", "broken", "fails",
              "failure", "bug", "regression", "not working", "500", "hangs",
              "freeze", "data loss", "security", "vulnerability")
_FEATURE_WORDS = ("feature request", "please add", "would be nice", "support for",
                  "enhancement", "proposal", "add option", "allow")
_QUESTION_WORDS = ("how do", "how to", "why does", "is it possible", "question",
                   "help", "confused", "?")
_DOCS_WORDS = ("documentation", "docs", "readme", "typo", "example missing")
_URGENT_WORDS = ("crash", "data loss", "security", "vulnerability", "all users",
                 "production down", "cannot start", "won't start")


def offline_triage_issue(issue: dict, earlier: list[dict]) -> dict:
    text = f"{issue['title']}\n{issue.get('body') or ''}".lower()
    if any(w in text for w in _BUG_WORDS):
        category = "bug"
    elif any(w in text for w in _FEATURE_WORDS):
        category = "feature"
    elif any(w in text for w in _DOCS_WORDS):
        category = "docs"
    elif any(w in text for w in _QUESTION_WORDS):
        category = "question"
    else:
        category = "other"

    if any(w in text for w in _URGENT_WORDS):
        priority = "P0"
    elif category == "bug":
        priority = "P1"
    elif category in ("feature", "docs"):
        priority = "P2"
    else:
        priority = "P3"

    duplicate_of = _find_duplicate(issue, earlier)
    labels = [category]
    if duplicate_of:
        labels.append("duplicate")
    if priority in ("P0", "P1"):
        labels.append("priority:high")

    return _normalise(issue, {
        "category": category,
        "priority": priority,
        "labels": labels,
        "duplicate_of": duplicate_of,
        "summary": issue["title"].strip().rstrip(".") + ".",
        "confidence": 0.55,
    }, engine="offline-heuristic")


def _tokens(title: str) -> set[str]:
    stop = {"the", "a", "an", "is", "in", "on", "of", "to", "when", "with",
            "and", "or", "for", "it", "this", "that"}
    tokens = set()
    for t in re.findall(r"[a-z0-9]+", title.lower()):
        if t in stop or len(t) <= 2:
            continue
        if t.endswith("es") and len(t) > 4:      # crashes -> crash
            t = t[:-2]
        elif t.endswith("s") and len(t) > 3:     # fails -> fail
            t = t[:-1]
        tokens.add(t)
    return tokens


def _find_duplicate(issue: dict, earlier: list[dict]) -> int | None:
    mine = _tokens(issue["title"])
    if not mine:
        return None
    best, best_score = None, 0.0
    for other in earlier:
        theirs = _tokens(other["title"])
        if not theirs:
            continue
        # Overlap coefficient: a short duplicate title ("Crash on startup")
        # should still match the longer original it repeats.
        score = len(mine & theirs) / min(len(mine), len(theirs))
        if score > best_score:
            best, best_score = other["number"], score
    return best if best_score >= 0.6 else None


# --------------------------------------------------------------------------
# Shared
# --------------------------------------------------------------------------

def _normalise(issue: dict, raw: dict, engine: str) -> dict:
    category = raw.get("category") if raw.get("category") in CATEGORIES else "other"
    priority = raw.get("priority") if raw.get("priority") in PRIORITIES else "P2"
    labels = [str(x).strip().lower().replace(" ", "-")
              for x in (raw.get("labels") or []) if str(x).strip()][:6]
    if category not in labels:
        labels.insert(0, category)
    dup = raw.get("duplicate_of")
    if not isinstance(dup, int) or dup == issue["number"]:
        dup = None
    try:
        confidence = max(0.0, min(1.0, float(raw.get("confidence", 0.5))))
    except (TypeError, ValueError):
        confidence = 0.5
    return {
        "number": issue["number"],
        "title": issue["title"],
        "url": issue.get("html_url") or issue.get("url") or "",
        "category": category,
        "priority": priority,
        "labels": labels,
        "duplicate_of": dup,
        "summary": str(raw.get("summary") or issue["title"]).strip(),
        "confidence": round(confidence, 2),
        "engine": engine,
    }


def triage_issues(issues: list[dict], engine: str = "auto",
                  api_key: str | None = None,
                  model: str = DEFAULT_MODEL,
                  batch_size: int = 1) -> list[dict]:
    """Triage a list of issues oldest-first so duplicates point backwards.

    With ``batch_size > 1`` and the Grok engine, issues go out in chunks of
    that many per API call; a chunk whose response does not parse cleanly
    falls back to one call per issue, so output schema never changes.
    """
    ordered = sorted(issues, key=lambda i: i["number"])
    api_key = api_key or os.environ.get("XAI_API_KEY")
    if engine == "auto":
        engine = "grok" if api_key else "offline"
    if engine == "grok" and not api_key:
        raise RuntimeError(
            "XAI_API_KEY is not set. Get a key at https://console.x.ai "
            "or run with --engine offline / --demo.")
    results: list[dict] = []
    earlier: list[dict] = []
    step = batch_size if (engine == "grok" and batch_size > 1) else 1
    for start in range(0, len(ordered), step):
        chunk = ordered[start:start + step]
        if engine == "grok" and step > 1:
            try:
                results.extend(grok_triage_batch(chunk, earlier, api_key, model))
            except Exception:
                for issue in chunk:
                    results.append(
                        grok_triage_issue(issue, earlier, api_key, model))
                    earlier.append(issue)
                continue
        elif engine == "grok":
            results.append(grok_triage_issue(chunk[0], earlier, api_key, model))
        else:
            results.append(offline_triage_issue(chunk[0], earlier))
        earlier.extend(chunk)
    return results
