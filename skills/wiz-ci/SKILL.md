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

- **Read-only by default.** Measuring, scanning, checking and previewing write nothing to GitHub. Every push, rerun, post, issue, draft PR or fleet start needs the user's exact `yes` to that action; the draft PR's `yes` is also bound to its `--preview-id`.
- **Never read or touch secret files.** Exclude `.env*`, `*credentials*`, `*secret*`, `*token*`, `*.pem`, `*.key`, `.npmrc`, `.netrc`, and `hosts.yml` from every scan and diff.
- **Never cheat the benchmark.** Never disable, skip, or delete a test or job; never narrow a trigger, ignore a failure, touch a protected path or raise a timeout. `check-diff` refuses every change outside the short list below. Never work around a refusal: report it and drop the experiment.
- **Composition.** Follow [`hill-climb`](../hill-climb/SKILL.md) for isolated branch-per-experiment rounds, keeping the incumbent on ties or failures, and recording every tried experiment.

## What the gate allows

It compares the whole workflow at both commits, with the npm lockfiles and test settings beside it. It passes only edits to existing `.github/workflows` files that:

- add an `actions/cache` step after the checkout step, with path `~/.npm/_cacache` and a key holding `${{ hashFiles('package-lock.json') }}`. npm checks what it installs from that folder against the lockfile's hashes. Pin the step by tag, or by a commit the file already uses. Every package in every npm lockfile needs a hash and a public npm address, and the job may install only with `npm ci`;
- split one `npx` or `pnpm exec` `jest` or `vitest run` command, or `npx playwright test` with 1.65.0 or newer in `package-lock.json`, into a full shard set: `matrix:`, then on its own line `<name>: [1, 2, ... N]`, and ` --shard=${{ matrix.<name> }}/N`, as the last step of the job. Coverage is refused, because each shard checks a threshold alone;
- lower the timeout of a step. A job timeout is refused: it cancels the job instead of failing it.

Every other cache is refused, `cache:` on a setup action included: the gate has no proof that a pnpm, Cargo, yarn, pip, Go, NuGet or browser folder is checked again once it is cached. Comments must stay as they are; only a version comment (`# v4.2.0`) on a new cache step may be added.

`path-filters` and hand-made `test-splitting` run fewer checks on some changes, so they never pass the gate. Describe them to the user as ideas instead of running them.

**What it cannot see.** Tell the user when one of these may apply:

- commands inside package scripts, other scripts and actions, such as a script that installs a package by name, and npm settings from a runner or container image;
- coverage switched on in a script or an unusual settings file;
- a job that publishes its own package under a public registry's name;
- whether run times and test results were typed in honestly, or whether a person typed `yes`.

## Workflow

`<climb>` below is `python3 -I <this skill's folder>/scripts/ci_climb.py`.

1. **Measure baseline.** Use the last `N` (at least 3) successful runs of one workflow on the base branch, from `gh run list --json` on the user's own login. `<workflow>` is its display name, not its file name. Write each run's results from its logs or reports to `<baseline-tests.json>`: `{"<databaseId>/<attempt>": {"passed_tests": [names], "skipped_tests": [names], "failed_tests": 0}}`. Never guess a count.
   `gh run list --workflow <workflow> --branch <base branch> --status success --limit <N> --json databaseId,attempt,workflowName,status,conclusion,startedAt,updatedAt,headSha,headBranch | <climb> baseline --workflow <workflow> --base-branch <base branch> --max-experiments <K> --models <models> --limit <N> --test-results <baseline-tests.json> --ledger <ledger.json>`
   Stop if it refuses.
2. **Scan safely.** `<climb> scan --repo .` lists files without secrets, and the protected paths.
3. **Try up to `K` experiments.** Run `git fetch <remote>`, commit each one locally on its own branch, then check it before any push:
   `<climb> check-diff --repo . --base <remote>/<base branch> --head <experiment branch> --ledger <ledger.json>`
   Add `--protected-path <path>` for each path the user protects; the ledger remembers it.
4. **Push and measure on `yes`.** Show the diff and ask: `Push <branch> to <remote> and run <workflow> 3 times: yes/no`. Only on exact `yes`, push that commit, then use `gh run rerun <id>` after each run finishes. If the workflow does not run on that branch, stop. Save every attempt from 1, slow ones too, with `gh run view <id> --attempt <n> --json <the fields above>`, and write `<candidate.json>`: `{"id": "<name>", "branch": "<branch>", "strategy": "caching" or "sharding", "runs": [the saved attempts]}`. Key its test results `<databaseId>/<attempt>`.
5. **Apply the keep rule.**
   `<climb> evaluate --ledger <ledger.json> --candidate <candidate.json> --test-results <candidate-tests.json>`
   It keeps a candidate only within `K`, with a passing check of the measured commit, and 10% or more under the baseline median over at least 3 runs with an identical set of tests passed and skipped, and none failed.
6. **Preview, then open one draft PR only on `yes`.** `<climb> draft-pr --ledger <ledger.json> --repo <owner/name> --remote <remote>` prints the title, body, timing spread and `preview_id`. Show them. A shard set renames the job's check, so say so if branch protection may require it. Only after exact `yes`, run `git fetch <remote>`, then this, and then the `gh pr create --draft` command it prints:
   `<climb> draft-pr --ledger <ledger.json> --repo <owner/name> --checkout . --remote <remote> --confirm yes --preview-id <id> --body-out <new-body.md>`
   It refuses if the last fetch does not show the measured commit on the pushed branch, or `<remote>` is not `<owner/name>` on github.com. Afterwards, compare `gh pr view <number> --json headRefOid` with the printed `expected_head`. If they differ, tell the user that the draft holds an unchecked commit.
7. **Receipt.** End every result with one line:
   `wiz-ci: <what> · <counts> · <models>`
