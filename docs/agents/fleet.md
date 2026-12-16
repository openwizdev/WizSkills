# Fleet settings

WizSkills changes use the ticket and approved plan in [OpenWiz](https://github.com/openwizdev/OpenWiz/issues). The builder and reviewer work as individual agents.

## Builder

| Setting | Value | `room-cli thread spawn` flag |
| --- | --- | --- |
| Harness | Claude Code | `--provider claude-code` |
| Model | Opus 5.5 | `--model claude-opus-5-5` |
| Effort | High | `--reasoning-level high` |

## Builder for small tickets

| Setting | Value | `room-cli thread spawn` flag |
| --- | --- | --- |
| Harness | Codex | `--provider codex` |
| Model | Sol 6.1 | `--model gpt-6.1-sol` |
| Effort | High | `--reasoning-level high` |

## Reviewer for Claude-built

| Setting | Value | `room-cli thread spawn` flag |
| --- | --- | --- |
| Harness | Codex | `--provider codex` |
| Model | Sol 6.1 | `--model gpt-6.1-sol` |
| Effort | High | `--reasoning-level high` |

## Reviewer for GPT-built

| Setting | Value | `room-cli thread spawn` flag |
| --- | --- | --- |
| Harness | Claude Code | `--provider claude-code` |
| Model | Opus 5.5 | `--model claude-opus-5-5` |
| Effort | High | `--reasoning-level high` |

New assignments follow the current orchestrator ruling. Existing agents keep their assignments. The reviewer is always from the other family. Source for the default tables: [OpenWiz fleet settings](https://github.com/openwizdev/OpenWiz/blob/main/docs/agents/fleet.md).

## Supporting edits

Every ticket may make these edits beside its owned paths without asking:

1. **Its own changeset** under `.changeset/`, naming only the skills its owned paths change.
2. **Updates to byte-identical carried copies** of a file it owns.

Only its own lines. The pull request lists each use with its kind and path, and the reviewer checks it. Still ask first for any contract, workflow, dependency, protected guard, or anything outside these two kinds. Source: the lead, under the lean context approval ([private record](https://github.com/jparker2006/ClosedWiz/issues/3065#issuecomment-7135622282)).

## Protected paths

A protected grant is the bot's exact grant comment plus the owner's live 👍 reaction (with no edit to the comment after the reaction); nothing else counts. A deleted and reposted comment never inherits a reaction, and adding a reaction does not re-run CI on its own. Grants for any path outside this list work as before.

- `tools/egress-audit/allowed.json`

## Test commands

Locally, run only the shards your change can affect (`python3 check/run.py --shard <name>`, named by `check/select.py` or `--list`) and the red/green proof; never the full suite locally. CI's `check` at the exact head is the full run, for builders and reviewers alike.

Run `python3 check/run.py` at the repository root, or `python3 check/run.py --shard <name>[,<name>...]` for the shards `python3 check/run.py --list` names ([check shards contract](../../contracts/check-shards.v1.md)). The hosted workflow runs one job per listed shard with `TEST_JOBS=2` (on a pull request, only the shards `check/select.py` picks for its changed files; merge groups and pushes to `main` run every shard), installing the pinned test-only browser tools only in the shards whose skill names `playwright-core`, the changeset and comment gates in their own job, and the context budget check in another (on a pull request, no skill's `SKILL.md` grows above its base without the `context-increase` label). Source: [WizSkills CI](../../.github/workflows/ci.yml).

Evidence (red and green runs, logs, screenshots, review captures) goes in the pull request's description or comments, never in the tree.

## CI checks

| Check | Runs | Required by fleet on |
| --- | --- | --- |
| `check` | Passes only when every job passed: one job per shard from `run.py --list` (skill rules, standalone check and every skill suite; on a pull request, every shard `check/select.py` selects), the shard list job, the gates job and the context budget job; on pull requests, merge groups and pushes to `main` | Pull requests and merge groups to `main` at the exact proposed head |

## Standing merge rules

The fleet verifies the selected other-family reviewer's APPROVE and a passing `check` at the same PR head. `main` merges through GitHub's merge queue: the fleet runs `python3 -I "<launch-fleet's folder>/scripts/merge.py" merge openwizdev/WizSkills <P> <commit> <checks> "<the APPROVE and the plan approval it relies on>" --ticket openwizdev/OpenWiz#<N>`, with this file's required checks comma-separated. It enqueues the PR pinned to the approved head (`enqueuePullRequest` with `expectedHeadOid`) and records `merge queued` only after it reads the queue entry back. The queue tests the PR against the current `main` and merges it.

While the merge queue is on, a move of `main` is never a reason to merge `main` in or re-test an approved PR. Its builder merges `main` in only when the PR conflicts with `main`, or when the queue removes it for a failed merge group. After such a removal, `merge.py` records `merge blocked` for that head, and the fleet, not the orchestrator, tells the builder to merge `main` in and hand back a new head for a re-check ([launch-fleet's reviews](../../skills/launch-fleet/references/reviews.md)). The builder waits for that message.

While `merge.py` prints `base rule: no merge queue`, the queue is not on yet: the fleet admits the merge with `PUT /repos/openwizdev/WizSkills/pulls/<number>/merge` and `sha` set to the approved head, then reads the result back. The re-test guard still applies here: the fleet merges only while `fleet.sh every` still prints a fresh `merge` line for that head, and a `re-test` line instead means a re-test on the latest `main`.

Jake's release and publication decisions are separate. Sources: orchestrator setup ruling, 2026-11-19, under spec [openwizdev/OpenWiz#1141](https://github.com/openwizdev/OpenWiz/issues/1141) ([private record](https://github.com/jparker2006/ClosedWiz/issues/3065#issuecomment-6998365073)), and [the merge queue spec](https://github.com/openwizdev/OpenWiz/issues/2134).

## GitHub identity

| Setting | Value |
| --- | --- |
| Record authors | `openwiz[bot]`, `jparker2006` |

Source: [OpenWiz GitHub identity settings](https://github.com/openwizdev/OpenWiz/blob/main/docs/agents/fleet.md#github-identity) and the verified fallback account.
