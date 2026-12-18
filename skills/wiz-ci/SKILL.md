---
name: wiz-ci
description: "Climb CI workflow speedups using hill-climb's method: baseline median, isolated branch experiments, >=10% gain over >=3 runs with identical tests, draft PR only on yes."
metadata:
  version: 0.1.0
---

# Wiz CI (`/wiz-ci`)

Run a disciplined CI speedup climb on one workflow by composing [`hill-climb`](../hill-climb/SKILL.md) by reference without editing any existing skill.

**Source:** new, original to OpenWiz. Not adapted from Matt Pocock's skills.

## Guards

- **Read-only by default.** Measuring the baseline, scanning non-secret files, checking diffs, and previewing the winning draft PR write nothing to GitHub. Every push, post, issue, draft PR, or fleet start requires the user's exact `yes` bound to the current `--preview-id`.
- **Never read or touch secret files.** Exclude `.env*`, `*credentials*`, `*secret*`, `*token*`, `*.pem`, `*.key`, `.npmrc`, `.netrc`, and `hosts.yml` from every scan and diff.
- **Never cheat the benchmark.** Never disable, skip, or delete a test; never touch a repository's protected paths (such as `docs/agents/fleet.md` Protected paths); never raise, remove, or obscure a timeout to win.
- **Composition.** Follow [`hill-climb`](../hill-climb/SKILL.md) for isolated branch-per-experiment rounds, keeping the incumbent on ties or failures, and recording every tried experiment.

## Workflow

1. **Measure baseline.** Read the last `N` successful runs of one workflow using `gh run list --json` on the user's own login, collect each selected run's passed test set and count into `<baseline-tests.json>` keyed by `databaseId`, and join them into the ledger:
   `gh run list --workflow <workflow> --status success --limit <N> --json databaseId,workflowName,status,conclusion,startedAt,updatedAt,headSha,headBranch | python3 -I <this skill's folder>/scripts/ci_climb.py baseline --workflow <workflow> --limit <N> --input - --test-results <baseline-tests.json> --ledger <ledger.json>`
   Stop if fewer than `N` successful runs exist, any selected run lacks test identities, or records are ambiguous.
2. **Scan safely.** List candidate files while excluding secrets and loading protected paths:
   `python3 -I <this skill's folder>/scripts/ci_climb.py scan --repo .`
3. **Run up to `K` experiments.** Put each experiment on its own branch (never the default branch), testing one concrete change from: `caching`, `sharding`, `path-filters`, or `test-splitting`. Before measuring, gate its diff:
   `python3 -I <this skill's folder>/scripts/ci_climb.py check-diff --repo . --diff <experiment.diff>`
4. **Apply the keep rule.** Evaluate each candidate against the ledger's baseline and record it in the same ledger:
   `python3 -I <this skill's folder>/scripts/ci_climb.py evaluate --ledger <ledger.json> --candidate <candidate.json>`
   Keep a candidate only when it stays within `K`, has matching workflow/branch/revision provenance, and beats the baseline median by 10% or more over at least 3 runs with an identical set of tests passed and the exact same test count (zero skipped, dropped, or failed tests).
5. **Preview, then open one draft PR only on `yes`.** Show the winning branch, speedup, test-parity proof, and `preview_id`:
   `python3 -I <this skill's folder>/scripts/ci_climb.py draft-pr --ledger <ledger.json>`
   Only after the user answers `yes`, emit the approved `gh pr create --draft` argv bound to that exact `preview_id`, push the winning branch, and run that draft PR command:
   `python3 -I <this skill's folder>/scripts/ci_climb.py draft-pr --ledger <ledger.json> --confirm yes --preview-id <id> --body-out <new-body.md>`
6. **Receipt.** End every result with one line:
   `wiz-ci: <what> · <counts> · <models>`
