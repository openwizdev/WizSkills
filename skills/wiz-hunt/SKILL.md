---
name: wiz-hunt
description: "Run a read-only defensive code review on authorized local source paths with parallel reviewers, secret exclusions, neutral reporting, and exact per-post consent."
metadata:
  version: 0.1.0
---

# Wiz Hunt (`/wiz-hunt`)

Run a read-only defensive code review on local source in a repository and path scope the user has authorized. [`huntr`](../huntr/SKILL.md) remains the fleet loop controller; `/wiz-hunt` never creates loops, modifies code, or runs autonomous offensive workflows.

**Source:** new, original to OpenWiz. Not adapted from Matt Pocock's skills.

## Guards

- **Authorized local scope only.** Inspect only the repository and paths the user explicitly authorized. Refuse traversal (`..`), absolute paths outside the repository, and symlinks leaving the authorized scope.
- **Exclude secret files.** Never open or quote `.env*`, `*credentials*`, token files, private keys, or dotfiles holding secrets.
- **Strictly defensive and read-only.** Use only read-only source inspection and safe, offline synthetic correctness checks. Exploit reproduction, target interaction, and autonomous offensive workflows are out of scope.
- **Evidence and neutral wording.** Every reported finding cites file, line, source evidence, and suggested remediation. Drop unsupported findings and keep wording factual and neutral.
- **Exact per-post consent and existing gates.** Never post an issue, push, or start a fleet without the user's exact `yes` for that individual post; keep every existing approval gate for external actions.

## Steps

1. **Resolve scope and shards.** Run `python3 -I <this skill's folder>/scripts/wiz_hunt.py scope --repo <repo> --path <rel>... [--reviewers <1..6>]` (3 reviewers by default, at most 6). Stop on refusal.
2. **Review in parallel.** Assign shards to independent reviewers within the authorized files to look for `correctness`, `defensive-security`, and `concurrency-resource` issues. Compose [`diagnose`](../diagnose/SKILL.md), [`review-ticket`](../review-ticket/SKILL.md), and [`triage`](../triage/SKILL.md) only within this read-only defensive scope.
3. **Verify, deduplicate, and report.** Run `python3 -I <this skill's folder>/scripts/wiz_hunt.py report --repo <repo> --path <rel>... --input <candidates.json> --what <label> [--out <report.json>]`. It verifies file/line source evidence inside authorized non-secret files, drops unsupported or non-neutral entries, merges duplicates, and formats the summary.
4. **Optional issue post.** If the user asks to file a finding as an issue, run `python3 -I <this skill's folder>/scripts/wiz_hunt.py preview --report <report.json> --finding <id> --destination <owner/repo>` to preview the exact payload and destination-bound `preview_digest`, ask for exact `yes` for that single post, and verify consent with `python3 -I <this skill's folder>/scripts/wiz_hunt.py consent --report <report.json> --finding <id> --digest <preview_digest> --destination <owner/repo> --answer <reply> [--ledger <consent.json>]` before any write.
5. **Finish** with the exact summary line:
   `wiz-hunt: <what> · <counts> · <models>`
