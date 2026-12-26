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
- **PR radar** — every open PR labelled by who it is waiting on
  (reviewer / author / CI / nobody, it's approved and green), review
  staleness scored 0–100, and failing checks clustered by name across
  PRs, so one broken job doesn't read as twelve broken contributions.
- **Suggested first replies, in your voice** — a sendable draft per issue,
  including the polite duplicate-closure message, written the way *you*
  write: the tool learns your greeting, sign-off, length and punctuation
  from your past comments instead of sounding like a bot.
- **Weekly digest** — the whole backlog on one page: urgent, stale,
  heating up, closable duplicates.
- **Release-notes draft** — the digest ends with what shipped: issues
  closed this week grouped breaking / security / features / bug fixes /
  performance / docs, reporters thanked, ready to paste into a GitHub
  release. Duplicates, wontfix and answered questions never reach the
  notes — they sit in a collapsed audit block so you can see exactly
  what was left out, and why.
- **Batch mode** — `--batch 20` sends 20 issues per Grok call for large
  backlogs, with automatic per-issue fallback if a batch response
  doesn't parse.
- **GitHub Action included** — schedule the digest weekly and read it in
  your workflow summary; optionally write labels back automatically.

![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![Dependencies](https://img.shields.io/badge/dependencies-none-brightgreen)
![Tests](https://img.shields.io/badge/tests-62%20passing-brightgreen)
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

- **79.5** (critical) #101 App crashes on startup after v2.3 update. — P0, 22d old, 23 comments
- **53.7** (high) #106 Sync fails with 500 error when file is over 10MB. — P1, 11d old, 14 comments

## Heating up — reply before it piles on

- 🔥 heat 70 #101 App crashes on startup after v2.3 update.
- 🔥 heat 66 #106 Sync fails with 500 error when file is over 10MB.

## Close as duplicate (one glance each)

- #102 → #101 Crash on startup since 2.3

## Pull requests — who is waiting on whom

Open PRs: **7** · waiting on review: **1** (1 stale ≥7d) · ready to merge: **1** · failing CI: **3** · waiting on author: **1** · drafts: **1**

### Stale waits (longest silence first)

- **63.2** (high) #201 Fix startup crash on Windows — waiting on review, 16d · no review yet; no reviewer requested
- **53.0** (high) #202 Add dark mode toggle — waiting on merge, 6d · approved and green, waiting to merge

### Failing CI, clustered by check

- `ci / integration (windows)` failing on 3 PR(s): #203, #206, #207 — one broken job, not 3 broken PRs
```

Static demo page: [`docs/index.html`](docs/index.html) ·
Sample report: [`examples/sample-report.md`](examples/sample-report.md) ·
Sample digest: [`examples/sample-digest.md`](examples/sample-digest.md)

## Run it on a real repo with Grok

```bash
export XAI_API_KEY=xai-...        # from https://console.x.ai
python3 -m grok_issue_triage owner/repo            # ranked triage report
python3 -m grok_issue_triage owner/repo --digest   # weekly digest, PR radar
                                                   # + release-notes draft
python3 -m grok_issue_triage owner/repo --release-notes  # just the draft
python3 -m grok_issue_triage owner/repo --release-notes --since-days 14 \
    --release-version v1.2.0                       # wider window, named release
python3 -m grok_issue_triage owner/repo --prs      # add PR radar to the report / JSON
python3 -m grok_issue_triage owner/repo --replies  # + suggested first replies
python3 -m grok_issue_triage owner/repo --voice    # replies in your voice
python3 -m grok_issue_triage --demo --replies --voice   # see it, no key
python3 -m grok_issue_triage owner/repo --html -o radar.html
python3 -m grok_issue_triage owner/repo --json     # machine-readable
```

Each issue goes to the Grok API (`POST https://api.x.ai/v1/chat/completions`,
model `grok-4` by default, `--model` / `GROK_MODEL` to change) with the
earlier open issues in context, so duplicates point backwards to the
canonical report. Replies are strict JSON, validated against the schema
before they reach your report.

The digest includes the PR radar by default (`--no-prs` leaves it out);
`--prs` adds it to the plain report, and to `--json` as a
`pull_requests` array alongside `issues` (plain `--json` keeps its
original list shape). PR scoring is deterministic — review state, check
runs and legacy commit statuses from the GitHub API, no Grok call — so
it costs nothing per PR beyond the API reads.

The digest likewise ends with a release-notes draft from issues closed
in the last 7 days (`--since-days N` widens it, `--no-release-notes`
leaves it out; `--release-notes` prints only the draft, no triage and
no Grok call, so it works in the exact week your backlog hits zero).
Classification is deterministic and label-first — your own `bug` /
`enhancement` / `documentation` labels outrank the heuristic, breaking
and security changes are pulled to the top, and closed-without-shipping
issues (duplicate, wontfix / not-planned, invalid, answered questions)
are excluded into a collapsed audit block instead of silently dropped
or, worse, announced. `--json` carries the same draft as a structured
`release_notes` object (sections, excluded list, contributors).

### Replies in your voice

`--voice` reads your own recent issue comments (repo owner by default,
`--maintainer LOGIN` for org repos; or `--voice-file samples.json` /
a text file with comments separated by `---` lines) and learns the
profile deterministically: greeting, sign-off, typical length,
contraction / emoji / exclamation / question rates, "I" vs "we".
Bots, one-liners, quoted text and code fences don't count as voice,
and with fewer than three usable comments it says so and leaves the
plain templates alone rather than guessing.

With a Grok key, Grok drafts each reply from the issue, the triage
verdict, the profile and a few representative past comments as style
examples (style only — the prompt forbids copying their facts; a
duplicate draft that loses the canonical issue number is rejected).
Offline, the template reply is restyled to the same profile. Either
way the source is named per reply (`grok-voice` / `template-voice` /
`template`), the learned profile is printed above the drafts and
included in `--json` as `voice`, and nothing is ever posted for you —
drafts wait for a human to read, edit and send.

```markdown
_voice: learned from 5 maintainer comments · concise (~27 words) ·
opens with "Hey" (100%) · signs off "Cheers, Sam" · usually asks a
question · no emoji · rarely uses "!"_

**#102** — Hey — thanks for reporting — this is the same issue as
#101, so I'm closing this one to keep the discussion in one place.
Please follow #101 for updates.

Cheers, Sam
```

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
- **Deterministic where Grok adds nothing.** PR staleness, CI
  clustering and release-notes grouping are arithmetic over API state
  and your own labels, so they run free and identically in demo, tests,
  and production — no model call is spent re-reading closed issues.

## Tests

```bash
python3 -m unittest discover -s tests -v   # 62 tests
```

Classification, duplicate detection, JSON parsing, report ranking, backlog
risk scoring, heat detection, suggested replies, digest sections, PR
waiting-on states, review-staleness scoring, failing-CI clustering, the
GitHub enrichment parsing behind them, voice learning (greeting/sign-off
detection, bot and quote filtering, sample selection), offline voice
restyling, Grok voice drafting with its quality-check fallback,
release-notes grouping (label-first classification, breaking/security
lead, closed-without-shipping audit, reporter credits, title cleaning),
the closed-issue window fetch, and the CLI wiring for all of it.

## Roadmap

- [x] Batch mode: one Grok call for N issues (latency + cost)
- [x] Grok-drafted replies in the maintainer's own voice (learned from
      past comments)
- [x] PR radar: stale reviews, failing-CI clusters, ready-to-merge flags
- [x] Release-notes draft generated from closed issues each week
- [ ] First-response radar: issues still waiting for a first maintainer
      reply, aged against your own usual response time

## Why I'm building this on Grok

Maintainer work is reading-comprehension at volume: long, messy,
duplicate-heavy, emotionally loaded text that has to come back as clean
decisions. I maintain projects myself and I want an assistant that reads
the whole backlog every week and only surfaces what needs *me*. This repo
is that tool, built in the open, and the roadmap is where it goes next.

## License

MIT — see [LICENSE](LICENSE).
