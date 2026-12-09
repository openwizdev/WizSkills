# First-run quick grill

After Start or resume and the role call, map the repo’s decisions and pick
the smallest useful outcome. Keep only the decisions that outcome needs. The
install's first fleet may set a shorter cap than an empty frontier; name the
remainder and leave it unsettled.

Follow the [first-ten contract](https://github.com/openwizdev/OpenWiz/blob/e57cd9db61c1d79e03af778d8f708e8afb1a3dd4/contracts/first-ten.v1.md#budgets).
Show the two-minute target before asking. It runs from the first question
through confirmation. Show and save `quick_grill_budget_seconds: 120` outside
the saved round body. Keep asking for explicit replies if the target passes.

In the onboarding chat, show one round of up to three plain questions with
stable IDs, options and one recommendation each. Ask only independent
questions with settled prerequisites. Say that one yes accepts the round’s
recommendations and that the user can choose differently by ID. Save exact
replies and settled and open IDs as [usual](records.md). Clarify skips or
ambiguous replies under the same ID. A cockpit reply applies to its locator.

Show a separate summary for confirmation. List one to three concrete tickets
marked `S`, with disjoint paths and no blockers. Shrink larger ideas and name
deferred work as undecided. Pause if the cut is infeasible or a decision is
open. A round yes settles its questions. Confirm only after saving explicit
acceptance of the latest summary. The install's first fleet may accept a
short summary that names an unasked remainder; that yes covers only that
short grill. Keep the usual correction and recovery
steps. On a failed read or uncertain save, reconcile the same private record.

## Synthetic examples

### Notebook

```markdown
# Grill: Notebook (2099-01-01)

**Private.** Status: **open**. Feeds: the first fleet.
quick_grill_budget_seconds: 120

## Round 1
Risk: ordinary
**N1 - What order should notes use?** Choose date or title order.
➡️ Use date order so recent notes are easy to find.
**N2 - What should export produce?** Choose plain text or HTML.
➡️ Use plain text so any editor can open it.
**N3 - What belongs in the guide?** Choose a one-command example or a tutorial.
➡️ Use a one-command example so readers can try it immediately.

**Reader:**
> Yes

Settled: N1, N2, N3. Open: none.

## Summary
Risk: ordinary
1. S — Sort by date in notes.py.
2. S — Export plain text in export.py.
3. S — Add a one-command example in README.md.

**Reader:**
> Yes, that's aligned.
```

### Reading list

```markdown
# Grill: Reading list (2099-01-01)

**Private.** Status: **open**. Feeds: the first fleet.
quick_grill_budget_seconds: 120

## Round 1
Risk: ordinary
**R1 - Where should we start?** Choose a local unread filter or work toward sharing.
➡️ Add the unread filter first so the existing list is easier to use.

**Reader:**
> Yes

Settled: R1. Open: none.

## Summary
Risk: ordinary
1. S — Filter unread entries in reading.py.
2. Deferred and undecided — accounts and sharing.
```
