---
name: wiz-review
description: "Run a read-only cross-model PR review from two other model families, merge findings into one report, and post one PR comment only on exact yes."
metadata:
  version: 0.1.0
---

# Wiz Review (`/wiz-review`)

Run a read-only cross-model review on a pull request (by PR number or the current branch) using two reviewers from model families other than the author's, composing [`review-ticket`](../review-ticket/SKILL.md) by reference without editing any existing skill.

**Source:** new, original to OpenWiz. Not adapted from Matt Pocock's skills.

## Guards

- **Read-only by default.** Inspecting the PR, selecting reviewers, running both parallel reviews, merging findings, and previewing the comment write nothing to git or GitHub. Never push, edit files, or merge.
- **Exact `yes` to post.** Posting one PR comment requires the user's exact `yes` bound to the previewed `--digest` from `post-gate`. Any other reply refuses and posts nothing.
- **Exclude secret files from every scan.** Never read, diff, or pass `.env*`, `*credentials*`, `*secret*`, `*token*`, `*.pem`, `*.key`, `.npmrc`, `.netrc`, or `hosts.yml` to any reviewer or script.
- **Plain same-family label.** When only one model family is installed, run the review and label `same-family review` plainly in the report and receipt.

## Workflow

1. **Resolve the target and filter secrets.** Take a PR number or resolve the current branch's PR with `gh pr view [<pr>] --json number,url,headRefName,baseRefName,commits,files`. Identify the author's model family from the PR commits or current session, and filter changed files before scanning:
   `gh pr view [<pr>] --json files --jq '.files[].path' | python3 -I <this skill's folder>/scripts/merge_findings.py filter-files --input -`
2. **Pick two reviewers from other model families.** Pipe `openwiz models list --json` into `select-reviewers` (which also checks reviewer CLIs on `PATH`):
   `openwiz models list --json | python3 -I <this skill's folder>/scripts/merge_findings.py select-reviewers --author-family <family> --models -`
   Stop if zero models and CLIs are available. If only one family is installed, proceed with `same-family review` set.
3. **Run two parallel, read-only reviews.** Dispatch both chosen reviewers in parallel against the filtered PR diff using [`review-ticket`](../review-ticket/SKILL.md)'s read-only check lens (standards, spec/intent, error paths, security, and concrete repro commands). Neither reviewer edits code, pushes, or posts. Collect each reviewer's JSON (`reviewer`, `family`, `findings` with `severity`, `file`, `line`/`start_line`+`end_line`, `claim`, `why`, optional `repro`).
4. **Merge and dedupe findings.** Dedupe by file, line range, and claim into one report:
   `python3 -I <this skill's folder>/scripts/merge_findings.py merge --target "PR #<N>" --author-family <family> --input <r1.json> --input <r2.json> --output <merged.json>`
   Pass `--same-family` whenever step 2 returned `"same_family": true`.
5. **Preview, then post one PR comment only on `yes`.** Show the merged report (severity, `file:line`, why, repro command where one exists, and `same-family review` banner when applicable) and run the preview gate:
   `python3 -I <this skill's folder>/scripts/merge_findings.py post-gate --report <merged.json> --repo <owner/repo> --pr <N>`
   Only after the user answers exact `yes`, approve with the matching `--digest` and run the single emitted `gh pr comment` command:
   `python3 -I <this skill's folder>/scripts/merge_findings.py post-gate --report <merged.json> --repo <owner/repo> --pr <N> --confirm yes --digest <preview_digest> --body-out <new-comment.md>`
6. **Receipt.** End every result with one line:
   `wiz-review: <what> · <counts> · <models>`
