# Checking the spec's goal

Read this during the Spec check of [step 2](../SKILL.md#2-run-three-checks-apart) so reviews keep each pull request anchored to what the user originally asked for (OpenWiz #4923). It adds one review item; it changes nothing about when a finding blocks.

## The review item

Add one check against the approved spec's goal paragraph:

- **serves the goal: yes or no, with the line**

Read the verbatim one-paragraph goal that opens your reviewer brief (`skills/launch-fleet/scripts/brief.py` quotes it byte for byte from the approved spec after verifying the spec's unticked SHA-256 hash). Compare the pull request's actual diff against that goal and point to the concrete `file:line` that supports your answer:

- `serves the goal: yes — <file>:<line> (<how the change advances the approved goal>)`
- `serves the goal: no — <file>:<line> (<how the change drifts from or works against the approved goal>)`

When the brief says the approved spec has no goal paragraph, record `serves the goal: n/a (approved spec has no goal paragraph)` instead of inventing one.

## Grading

A `"no"` is a finding, not a block.

- Record it under `Spec` as `[polish]` and file a follow-up issue, never holding the verdict on its own.
- Only the blocker rules of [step 3](../SKILL.md#3-grade) (`User path:` on a real-user break or `Risk:` on security, privacy or data loss) and [the verdict format](verdict.md) can block a pull request; if the drift also causes one of those independently, grade that defect on its own evidence.

## Examples

Synthetic `yes` note (no finding):

```md
serves the goal: yes — `src/export.rs:48` (refuses to overwrite an existing cookbook export, matching the spec's goal).
```

Synthetic `no` finding (polish, non-blocking):

```md
- **R2 [polish]** `src/export.rs:92` (Spec) serves the goal: no — `src/export.rs:92` adds a telemetry toggle that does not serve the spec's goal of safe cookbook export. Fix: drop the unasked toggle or move it to its own spec. Polish issue: #58.
```
