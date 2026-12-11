# grok-maintainer-radar

**A radar for open-source maintainers, powered by Grok. It doesn't just
label your issues — it tells you which ones are about to hurt.**

Every maintainer knows the feeling: 200 open issues, a few are on fire, some
are duplicates, some have been silently rotting for a month, and one thread
is heating up into a pile-on. Sorting that out by hand eats the exact hours
you wanted to spend building.

`grok-maintainer-radar` hands the reading to [Grok](https://x.ai) and gives
you back decisions:

- **Triage** — category (bug / feature / question / docs), priority
  (P0 crash-and-data-loss down to P3 nice-to-have), suggested labels,
  duplicate detection, one-line summary per issue.
- **Backlog risk radar** — age × silence × priority scored 0–100, so a P1
  that arrived on a busy day can't rot unnoticed for a month.
- **Heat detection** — comment volume plus frustrated language flags the
  threads that need a human reply *before* they turn into a pile-on.
- **Suggested first replies** — a sendable draft per issue, including the
  polite duplicate-closure message, instead of typing it the 100th time.
- **Weekly digest** — the whole backlog on one page: urgent, stale,
  heating up, closable duplicates.
- **Batch mode** — `--batch 20` sends 20 issues per Grok call for large
  backlogs, with automatic per-issue fallback if a batch response
  doesn't parse.
- **GitHub Action included** — schedule the digest weekly and read it in
  your workflow summary; optionally write labels back automatically.

![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![Dependencies](https://img.shields.io/badge/dependencies-none-brightgreen)
![Tests](https://img.shields.io/badge/tests-14%20passing-brightgreen)
![License](https://img.shields.io/badge/license-MIT-green)

## See it in 10 seconds (no key, no install)

```bash
git clone https://github.com/vituxvito-coder/grok-maintainer-radar
cd grok-maintainer-radar
python3 -m grok_issue_triage --demo --digest
```

```markdown
# Maintainer radar — weekly digest for example/project (demo data)

Open backlog: **6** issues · urgent (P0/P1): **3** · stale ≥30d: **0** ·
heating up: **2** · closable duplicates: **1**

## Highest backlog risk (don't let these rot)

- **79.2** (critical) #101 App crashes on startup after v2.3 update. — P0, 21d old, 23 comments
- **53.4** (high) #106 Sync fails with 500 error when file is over 10MB. — P1, 10d old, 14 comments

## Heating up — reply before it piles on

- 🔥 heat 70 #101 App crashes on startup after v2.3 update.
- 🔥 heat 66 #106 Sync fails with 500 error when file is over 10MB.

## Close as duplicate (one glance each)

- #102 → #101 Crash on startup since 2.3
```

Static demo page: [`docs/index.html`](docs/index.html) ·
Sample report: [`examples/sample-report.md`](examples/sample-report.md) ·
Sample digest: [`examples/sample-digest.md`](examples/sample-digest.md)

## Run it on a real repo with Grok

```bash
export XAI_API_KEY=xai-...        # from https://console.x.ai
python3 -m grok_issue_triage owner/repo            # ranked triage report
python3 -m grok_issue_triage owner/repo --digest   # weekly radar digest
python3 -m grok_issue_triage owner/repo --replies  # + suggested first replies
python3 -m grok_issue_triage owner/repo --html -o radar.html
python3 -m grok_issue_triage owner/repo --json     # machine-readable
```

Each issue goes to the Grok API (`POST https://api.x.ai/v1/chat/completions`,
model `grok-4` by default, `--model` / `GROK_MODEL` to change) with the
earlier open issues in context, so duplicates point backwards to the
canonical report. Replies are strict JSON, validated against the schema
before they reach your report.

Write labels back (needs `GITHUB_TOKEN` with issues write access):

```bash
GITHUB_TOKEN=ghp_... python3 -m grok_issue_triage owner/repo --apply-labels
```

## Or let GitHub Actions run it weekly

```yaml
# .github/workflows/radar.yml in your repo
name: Maintainer radar
on:
  schedule:
    - cron: "0 9 * * 1"   # Mondays 09:00 UTC
  workflow_dispatch:
jobs:
  radar:
    runs-on: ubuntu-latest
    permissions:
      issues: write
    steps:
      - uses: vituxvito-coder/grok-maintainer-radar@main
        with:
          xai-api-key: ${{ secrets.XAI_API_KEY }}
          apply-labels: "true"
```

The digest lands in the workflow run summary every Monday.

## Two engines, one schema

| Engine | When | How |
|---|---|---|
| `grok` | `XAI_API_KEY` set (default) | Grok reads title + body, returns strict JSON |
| `offline` | `--demo`, tests, CI, no key | deterministic heuristic + title-overlap duplicate detection |

The offline engine exists so the demo and tests run anywhere with zero
setup. It is a fallback, not the point: the point is that Grok understands
"black window then it closes" is the same crash as #101, and that a thread
full of "any update???" needs a reply today — a keyword list only
approximates that.

## Design choices

- **Zero dependencies.** Python 3.10+ standard library only.
- **Read-only by default.** Labels are written only with `--apply-labels`.
- **Oldest first**, so duplicates always point at the earlier report.
- **Tolerant parsing** of model JSON (fences/prose), strict schema after.
- **Secrets in env vars only** — `XAI_API_KEY`, `GITHUB_TOKEN`.

## Tests

```bash
python3 -m unittest discover -s tests -v   # 12 tests
```

Classification, duplicate detection, JSON parsing, report ranking, backlog
risk scoring, heat detection, suggested replies, digest sections.

## Roadmap

- [ ] Batch mode: one Grok call for N issues (latency + cost)
- [ ] Grok-drafted replies in the maintainer's own voice (learned from
      past comments)
- [ ] PR radar: stale reviews, failing-CI clusters, merge-risk flags
- [ ] Release-notes draft generated from closed issues each week

## Why I'm building this on Grok

Maintainer work is reading-comprehension at volume: long, messy,
duplicate-heavy, emotionally loaded text that has to come back as clean
decisions. I maintain projects myself and I want an assistant that reads
the whole backlog every week and only surfaces what needs *me*. This repo
is that tool, built in the open, and the roadmap is where it goes next.

## License

MIT — see [LICENSE](LICENSE).
