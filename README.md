# grok-issue-triage

**Let Grok do the first pass over your GitHub issues, so maintainers don't have to.**

A popular repo gets a flood of issues every day: bugs, feature requests,
questions, duplicates. A maintainer has to read every one, classify it, label
it, and guess what matters most. `grok-issue-triage` hands that first pass to
[Grok](https://x.ai): for every open issue it decides

- **Category** — bug / feature / question / docs / other
- **Priority** — P0 (crash, data loss, security) down to P3 (nice-to-have)
- **Labels** — ready to apply back to GitHub with one flag
- **Duplicates** — which earlier issue this one repeats
- **Summary** — one sentence you can scan in 3 seconds

…and prints a single ranked report: what to handle first, and what you can
close as a duplicate after a glance.

[![CI](https://github.com/vituxvito-coder/grok-issue-triage/actions/workflows/ci.yml/badge.svg)](https://github.com/vituxvito-coder/grok-issue-triage/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![Dependencies](https://img.shields.io/badge/dependencies-none-brightgreen)
![License](https://img.shields.io/badge/license-MIT-green)

## See it in 10 seconds (no key, no install)

```bash
git clone https://github.com/vituxvito-coder/grok-issue-triage
cd grok-issue-triage
python3 -m grok_issue_triage --demo
```

Output (full sample in [`examples/sample-report.md`](examples/sample-report.md)):

```markdown
# Issue triage — example/project (demo data)

6 open issues triaged by `offline-heuristic`. bug: 3 · docs: 1 · feature: 1 ·
question: 1 · P0: 2 · P1: 1 · P2: 2 · P3: 1 · duplicates: 1

## Handle first

- 🔴 **P0** #101 App crashes on startup after v2.3 update. `bug` `priority:high`
- 🔴 **P0** #102 Crash on startup since 2.3. `bug` `duplicate` ⤴ dup of #101
- 🟠 **P1** #106 Sync fails with 500 error when file is over 10MB. `bug`
```

There's also a static demo page in [`docs/index.html`](docs/index.html).

## Use it on a real repo with Grok

```bash
export XAI_API_KEY=xai-...        # from https://console.x.ai
python3 -m grok_issue_triage owner/repo
```

That fetches the repo's open issues from the GitHub API and sends each one to
the Grok API (`POST https://api.x.ai/v1/chat/completions`, model `grok-4` by
default, override with `--model` or `GROK_MODEL`), asking for strict JSON:
category, priority, labels, duplicate pointer, one-line summary, confidence.
Earlier issues are included in the prompt so duplicates point backwards to
the original report.

More options:

```bash
# write the suggested labels back to GitHub (needs GITHUB_TOKEN)
GITHUB_TOKEN=ghp_... python3 -m grok_issue_triage owner/repo --apply-labels

# machine-readable output, or save the report
python3 -m grok_issue_triage owner/repo --json
python3 -m grok_issue_triage owner/repo -o triage-report.md

# triage a local export instead of calling GitHub
python3 -m grok_issue_triage --from-json issues.json
```

Or install it: `pip install .` gives you the `grok-issue-triage` command.

## Two engines, one schema

| Engine | When | How |
|---|---|---|
| `grok` | `XAI_API_KEY` is set (default) | Grok reads title + body, returns strict JSON |
| `offline` | `--demo`, tests, CI, no key | deterministic keyword heuristic + title-overlap duplicate detection |

The offline engine exists so the demo and the test suite run anywhere with
zero setup. It is a fallback, not a replacement for the model — the whole
point of the tool is that Grok understands "black window then it closes" is
the same crash as #101, and a keyword list doesn't.

## Design choices

- **Zero dependencies.** Python 3.10+ standard library only — clone and run.
- **Read-only by default.** Labels are only written with `--apply-labels`.
- **Oldest first.** Issues are triaged in creation order so a duplicate
  always points at the earlier, canonical report.
- **Tolerant parsing.** Model replies are parsed even if wrapped in markdown
  fences or prose; categories/priorities are validated against the schema
  before they reach the report.
- **Secrets stay in env vars.** `XAI_API_KEY` and `GITHUB_TOKEN` are read
  from the environment, never from files or arguments.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

7 tests cover category/priority classification, duplicate detection,
JSON parsing tolerance, and report ranking. CI runs them on Python 3.10
and 3.12 plus a demo smoke test.

## Roadmap

- [ ] GitHub Action wrapper: triage new issues on `issues: opened`
- [ ] Batch mode: one Grok call for N issues to cut latency and cost
- [ ] Suggested first reply draft for questions and duplicates
- [ ] `--since` incremental runs with a local state file

## Why Grok

Triage is a reading-comprehension job at volume: long, messy, duplicate-heavy
text where the answer has to come back as clean structured data. That's
exactly the shape of work I want to build more of on Grok — this repo is the
first piece, and the roadmap above is where it goes next.

## License

MIT — see [LICENSE](LICENSE).
