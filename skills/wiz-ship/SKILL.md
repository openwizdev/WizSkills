---
name: wiz-ship
description: "Ship an issue or written spec to parallel pull requests via to-spec, to-tickets and launch-fleet behind one yes/no consent card and openwiz receipt."
metadata:
  version: 0.1.0
---

# Wiz Ship (`/wiz-ship`)

Turn an issue or written spec into parallel pull requests behind one consent card. Compose existing skills by name and edit none of them (`to-spec`, `to-tickets`, `launch-fleet`, `review-ticket`, `huntr`, `hill-climb`, `wiz`).

**Source:** new, original to OpenWiz. Not adapted from Matt Pocock's skills.

## Guards

- **Read-only by default.** Inspecting inputs, previewing the plan, rendering the consent card, checking the tempo gate and running `openwiz receipt` write nothing and start nothing.
- **Exact `yes` gate.** Every post, issue, push or fleet start waits behind one card:
  `<N> tickets, <M> agents, on <host>, review by <family>: yes/no`
  Nothing starts unless the user replies with the exact lowercase `yes`.
- **No secret files.** Exclude `.env*`, `*credentials*` and token files (`*token*`, `auth.json`, `*.pem`, `*.key`, `.apptoken`) from every local scan; verify paths with `python3 -I "<this skill's folder>/scripts/ship.py" scan --path <path>`.
- **Tempo gate.** Always run the fleet's tempo gate before starting and surface any hold plainly; never bypass a hold or stop running agents.
- **No new loop.** After launch, the existing `fleet-check` catalog loop wakes the fleet; never create a new loop.
- **One-line receipt.** End every result with `wiz-ship: <what> · <counts> · <models>`.

## Steps

1. **Read the input safely.** Accept a GitHub issue or a local written spec. For local files, scan with `scripts/ship.py scan --path <path>` so no secret file or symlink to one is ever read.
2. **Prepare spec and tickets (by composition).**
   - If the input is a written spec or not yet a confirmed spec issue, follow [`to-spec`](../to-spec/SKILL.md) (after explicit `yes` before any issue write).
   - Follow [`to-tickets`](../to-tickets/SKILL.md) to produce and verify the ticket graph.
3. **Show one consent card and check the tempo gate.** Run:
   ```sh
   python3 -I "<this skill's folder>/scripts/ship.py" card --tickets <graph.json> [--host <host> | --state-file <state.json>] [--fleet docs/agents/fleet.md]
   ```
   Confirm `N` equals the tickets made and surface any tempo hold from `launch-fleet`'s tempo gate. Ask the user for `yes/no` and verify their answer with `scripts/ship.py consent --tickets <graph.json> --answer "<reply>"` (exit `0` only on exact `yes` with tempo clear; exit `3` stops with nothing started).
4. **Launch and wake via `fleet-check`.** Only after `consent` exits `0`, hand off to [`launch-fleet`](../launch-fleet/SKILL.md) to start only the admitted ready tickets. Rely on the existing `fleet-check` catalog loop for later wakes; create no new loop.
5. **End with the receipt.** Run `openwiz receipt <spec>` via:
   ```sh
   python3 -I "<this skill's folder>/scripts/ship.py" receipt --spec <spec>
   ```
   and end your reply with its one-line receipt: `wiz-ship: <what> · <counts> · <models>`.
