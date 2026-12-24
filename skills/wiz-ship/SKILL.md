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

- **Read-only by default.** Scanning inputs, drafting the proposed graph, rendering the consent card, previewing the tempo gate and running `openwiz receipt` write nothing, create no issues and start nothing.
- **One exact `yes` gate.** Before any post, issue, push or fleet start, show one card:
  `<N> tickets, <M> agents, on <host>, review by <family>: yes/no`
  Nothing is created or started unless the user replies with verbatim lowercase `yes` (no extra spaces or punctuation) bound to the previewed plan digest.
- **No secret files.** Exclude `.env*`, `*credentials*` and token files (`*token*`, `auth.json`, `*.pem`, `*.key`, `.apptoken`) from every local scan and input; verify paths with `python3 -I "<this skill's folder>/scripts/ship.py" scan --path <path>`.
- **Tempo gate.** Check `launch-fleet`'s tempo gate in an isolated read-only preview for the card, then against live state only after exact `yes`; surface every hold plainly and never bypass a hold or stop running agents.
- **No new loop.** After launch, the existing `fleet-check` catalog loop wakes the fleet; never create a new loop.
- **One-line receipt.** End every result with `wiz-ship: <what> · <counts> · <models>`.

## Steps

1. **Read the input safely.** Accept a GitHub issue or a local written spec. For local files, scan with `scripts/ship.py scan --path <path>` so no secret file or symlink to one is ever read.
2. **Prepare a read-only proposed graph.** Draft the local proposed graph (`graph.json`) using `to-spec` and `to-tickets` planning rules without creating issues, posting comments, pushing or launching agents.
3. **Show one consent card and check the tempo gate.** Run:
   ```sh
   python3 -I "<this skill's folder>/scripts/ship.py" card --tickets <graph.json> [--host <host> | --state-file <state.json>] [--fleet docs/agents/fleet.md] [--agents <M>]
   ```
   Confirm `N` equals the tickets proposed, `M` equals the admitted agents, and surface any tempo hold. If it prints `Nothing can start`, report the reason and stop without asking; a cycle is refused, so fix the graph. Otherwise ask the user for `yes/no` and verify the reply with the same inputs and preview digest:
   ```sh
   python3 -I "<this skill's folder>/scripts/ship.py" consent --tickets <graph.json> [--host <host> | --state-file <state.json>] [--fleet docs/agents/fleet.md] [--agents <M>] --plan-digest <digest> --answer "<reply>"
   ```
   Exit `0` requires verbatim `yes`, an unchanged plan digest, an unheld tempo gate and at least one ticket that can start; exit `3` stops with zero issue calls and nothing started.
4. **Create, reconcile and launch via `fleet-check`.** Only after `consent` exits `0`, compose [`to-spec`](../to-spec/SKILL.md) (if needed) and [`to-tickets`](../to-tickets/SKILL.md) to create and approve the tickets, reconcile the created graph against the approved card (reconfirming if spec, counts, host, review family or limits changed), then hand off to [`launch-fleet`](../launch-fleet/SKILL.md) to start only the admitted tickets. Rely on the existing `fleet-check` catalog loop for later wakes; create no new loop.
5. **End with the receipt.** Run `openwiz receipt <spec>` via:
   ```sh
   python3 -I "<this skill's folder>/scripts/ship.py" receipt --spec <spec>
   ```
   and end your reply with its one-line receipt: `wiz-ship: <what> · <counts> · <models>`. `records complete` means every record was read; only the merged count says what is done.
