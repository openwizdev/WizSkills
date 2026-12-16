# Re-checks and the final check

Read this when `review.py pin` prints `review re-check`, `review final` or `review log-and-merge`. Each pull request gets **one review plus one re-check** (1 + 1, the project's review-loops contract, v2), at most one fresh round and its final check. The fresh round never resets the 1 + 1.

A re-check reads only:

- **the open blockers** `pin` names, at the new head;
- **the code changed since `last read`:** `git diff <last read> <head>`. If the builder merged `main` in, judge only what changes this pull request's own work. Code unchanged since your last read is not reviewed again.

A re-check never opens new narrow cases. In the changed code a new real-user path or a new security, privacy or data-loss risk still blocks, as a new finding numbered from `next id`; anything else there is polish.

**Late findings never block.** A new finding whose `file:line` sits on a line unchanged since the **first** verdict's head is late ([verdict format](verdict.md#late)), even in a file the change edits elsewhere; a line past the file's end, or in a file it can't read by line, counts as changed. Only lateness is measured from the first verdict: what you review is still the code changed since `last read`. It carries a `Late:` line saying why the first review missed it, is graded `[pre-existing]`, is filed with `review.py follow-up` and ends `Pre-existing issue: #<n>.`; it never blocks and costs no round. There is no real-user-path exception: a late `User path:` blocker or a late polish finding is refused. **The one exception:** a security, privacy or data-loss risk you find in unchanged code stays `[blocking]`, with its `Late:` and `Risk:` lines. With any held back, the report carries, as its own paragraph before `Checked:`, `<n> findings on unchanged code held back as pre-existing.` `review.py check` refuses a late finding without `Late:`, a late `[blocking]` finding without `Risk:`, a `Risk:` line on any finding not graded `[blocking]`, `Late:` or `[pre-existing]` anywhere else, and a missing or wrong held-back line; when it accepts a re-check with late findings, its result reads `report ok; late: <n>; held back: <n>`. It reads this pull request's own changes since `last read` and since the first verdict with git in your checkout, fetching a missing commit from `origin`, so a large `main` merge never hits GitHub's file limit; it refuses only when it can't read them: naming the commit when a commit is missing, or naming the revisions and Git's own failure when the diff itself fails (for example `no merge base` after `main`'s history was replaced). On either refusal, post nothing and ask on the ticket.

1. **Read the builder's answers** since your last report, from record authors only. Each open id was fixed, or disputed once with evidence.
2. **Give every earlier id one status,** in id order, in place of its finding:

   | Status | When |
   | --- | --- |
   | `resolved at <short commit>: <how you checked>` | It is fixed |
   | `withdrawn: <why the builder's evidence holds>` | The dispute convinced you |
   | `still open after the re-check: <why>` (or `after the final check`) | The fix didn't fix it |
   | `disputed, kept: <why the evidence doesn't hold>` | The dispute didn't convince you |
   | `still open after the re-check: <why>. Logged as follow-up #<issue>.` | A `User path:` blocker still open, logged |
   | `Polish issue: #<issue>.` | A polish finding, already filed |
   | `Pre-existing issue: #<issue>.` | A pre-existing finding, already filed; it keeps its grade |

   An open or logged blocker restates its `User path:` or `Risk:` line under it. An open blocker waiting only on another owner's evidence keeps its id, names that owner and the event it needs, and closes like any other.
3. **Run the three checks on the changed code** under the rule above.
4. **Mark every ruling again,** keeping earlier marks; a newly overturned one takes the next id.
5. **Close the loop.** Each blocker still open after the re-check (still open, `disputed, kept`, or new in the changed code):
   - with a `User path:` line is **logged** only when its class is not `guard`: file it with `review.py follow-up ... --logged re-check --user-path "<its line>" --class <its class word>` (or `--logged "final check"`), and end its status `Logged as follow-up #<issue>.` A logged blocker is not open.
   - with a `Risk:` line, or `Class: guard`, stays open, is never logged, and goes to one fresh, stronger builder: `Next: a fresh, stronger builder fixes R2 once, then one final check.` At the final check it parks for Jake: `Next: park R2 as a decision for Jake.` A guard that lets through what it can't recognise is fixed before merge, not after: `review.py follow-up --logged` refuses `--class guard` and a finding file with a `Class: guard` line.
   - with nothing open: `Next: none open. It merges by the project's merge rules.`
6. **Post** as in step 4 of the skill. The second paragraph starts `Re-check of <the open ids> and the code changed since <short commit>, by <harness, model, effort>. CI green on this commit: <checks>.`, or `Final check of ...` after the fresh round. `review.py check` refuses a builder line at a re-check, an unlogged `User path:` blocker that is not `Class: guard`, a logged `Risk:` or `Class: guard` blocker, a dropped or renumbered id, and a late finding that is neither `[pre-existing]` nor a `Risk:` blocker.

**Jake's answer to a parked finding** is a record author's `**Orchestrator decision:**` after the park report, naming exactly the parked ids and the head they parked at. With none, `pin` keeps the park stop.

- `fix once more: R2 at <parked head>. Why: ...`: the builder pushes a new green head, and `pin` prints `review final` there. Check it as a final check: the parked ids and the code changed since.
- `log and merge: R2 at <parked head>. Polish issues: #<n>. Why: ...`: `pin` prints `review log-and-merge` at the parked head itself. Post one report at that head that grades each parked id `[polish]` with the status `Polish issue: #<n>.` from the decision, then `APPROVE` and `Next: none open. It merges by the project's merge rules.`

If `main` is merged in after your `APPROVE` and changes what you approved, `pin` starts a short re-check of that change: your `APPROVE` held only for the commit it named.

Synthetic re-check of the skill's example, after the builder fixed R1 at `9e8d7c6` and changed the export error:

```md
VERDICT: APPROVE at 9e8d7c6b5a4f3e2d1c0b9a8f7e6d5c4b3a2f1e0d

Re-check of R1 and the code changed since 4b1f0c9, by Codex, Sol 6.2, Medium. CI green on this commit: build, test.

Intent: `pantry export` writes the whole cookbook to one zip and refuses to overwrite an existing file.

- **R1 [blocking]** resolved at 9e8d7c6: R1's command now prints `3`, and `cookbook.zip` is unchanged.
  Class: files
- **R2 [polish]** Polish issue: #58.
- **R3 [polish]** `src/export.rs:52` (Sweep) The new error says "file exist". Fix: "file exists". Polish issue: #60.

- **Ruling 1** upheld: the importer reads `photos/` in every export (`src/import.rs:14`).

Disproved: 1 candidate findings dropped.

Checked: R1 and `git diff 4b1f0c9 9e8d7c6` with the three checks. Ran: R1's command (prints `3`); `cargo test` (33 passed).

Next: none open. It merges by the project's merge rules.
```
