---
name: state-hunt
description: Find a codebase's implicit state machines, model and check each, and file only bugs proven by a failing test. Use to hunt order-of-steps bugs: races, double starts, stuck states.
version: 0.1.0
---

# state-hunt

One invocation is **one hunt** at one pinned commit of the project. It ends
with every checked model saved, every proven bug filed and every other lead
recorded as unproven. Area-by-area hunts are huntr's and one known bug is
[diagnose](../diagnose/SKILL.md)'s. It works like one [huntr](../huntr/SKILL.md) slice and
borrows huntr's guards, issue form and gate; it adds no settings of its own.

Read the project's instructions, glossary and huntr settings
(`docs/agents/huntr.md`: issue form, never-list, gate), then
[the state-model contract](../../contracts/state-model.v1.md): the model
format you write and the report you read.

## Guards

- **Never write the fix.** You model, check, prove and file. The fleet's
  builder makes the change, and commits your failing test with it.
- **No failing test, no filing.** A counterexample is only a lead.
- **The code wins.** When a model disagrees with the code, fix the model.
  Never bend the code, or a test, to fit the model.
- **Privacy and approval** are huntr's: public records hold technical facts
  and synthetic values only, and nothing you file starts itself.
- **No new tool.** The checker is in this skill and needs only Node: no
  dependency, network or shell. A project that already has TLA+ and its TLC
  checker (MIT licensed) may check the same machine there instead, opt-in;
  never require or install them.

## 1. Find

First recheck every model already in the project's `docs/state-models/`
(steps 2 and 3): move its pinned commit and cites to your pin, and fix what
the code changed. Then look where implicit state machines hide:

- status fields and enums;
- labels and comment records used as states (for example `ready-for-agent`,
  `held`, or a `launch-fleet:` line);
- files on disk that mark progress (locks, leases, receipts, markers);
- retry counters and timeouts;
- anything with more than one writer.

List each candidate with its states, its transitions and who writes it. Rank
by transitions and writers, most first, and take them in that order.

**Done when** the ranked list is in the hunt's evidence, at the pinned commit.

## 2. Model

Write one `openwiz.state-model.v1` JSON model per machine. Every action
cites its file and lines at the pinned commit. Keep domains small: two
tickets, one retry, three labels are usually enough to show an ordering bug.
State each invariant as what must never happen ("never started twice") and
each stuck-state rule through `final`. Beside the model, write what you
abstracted away (collapsed values, skipped writers, assumed atomic steps):
a reader must be able to tell what an `ok` does not cover.

**Done when** each cite, read at the pin, shows the guard and effect modelled.

## 3. Check

```sh
node <installed-state-hunt>/scripts/check.mjs <model.json> > <report.json>
```

| Exit | Report | Do |
| --- | --- | --- |
| 0 | `ok` | Record the states explored and keep the model. |
| 1 | `counterexample` | Check the trace against the code. A step the code can't take is a model bug: fix the model and rerun. Otherwise go to step 4. |
| 2 | `invalid` | Fix the model by its `reason` and rerun. |
| 3 | `bound-reached` | **No result, never ok.** Shrink the model or raise `bound`, say which and why, and rerun. A machine still at exit 3 is recorded as unchecked. |

A missing checker or Node is an environment failure: record the machine as
unchecked and never read the model as passing.

## 4. Prove

For each counterexample, write a test at a public seam (a command, an API
or the project's own test seam) that drives the code through the trace's
steps in order and fails on the pinned code at its own assertion, for the
trace's reason. Run it and keep the red output. Keep the test as a patch in
the hunt's evidence, never as a commit: main never carries a failing test.

No failing test, for any reason (no seam, can't reproduce, the trace needs a
fault you can't inject): record the trace and model as an **unproven lead**
in the hunt's evidence and file nothing.

## 5. File

Search issues and pull requests for the same behaviour first; link a
duplicate instead of filing. Then file one issue per proven bug in the
project's huntr issue form, labelled `huntr` and `needs-triage`, holding the
trace, the model (or its path and commit) and the failing test as a patch,
with synthetic values only. Read the issue and its labels back. huntr's gate
approves it or not; never mark it ready yourself.

A security bug follows huntr's quiet-proposal rule: `needs-triage` only, no
`huntr` label, no exploit details, trace or reproducer in public; those stay
private until the verified merge.

## 6. Keep

Save every checked model under the project's `docs/state-models/`, as
`<machine>.json` with its abstraction notes beside it, through the project's
usual change route, so the next hunt rechecks it. End with one report: per
machine its model path, result and states explored; then **proven** (with
issue links), **unproven leads**, **unchecked** and why. A hunt that finds
nothing says so, with the states explored.

**Source:** new, original to OpenWiz. Not adapted from Matt Pocock's skills.
