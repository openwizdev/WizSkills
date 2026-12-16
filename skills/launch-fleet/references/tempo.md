# Tempo gate

The tempo gate (`scripts/gates/tempo.py`) drops into the launch-fleet start-gates seam (`scripts/gates/__init__.py`) and holds new starts when the fleet is at its agent cap or over its hourly credit spend limit. It never stops, signals, or edits a running agent, and it makes no network calls.

## Policy table in `docs/agents/fleet.md`

Add an optional `## Tempo` section to the project's `docs/agents/fleet.md`. When `## Tempo` is absent (the default), the gate returns `ok()` immediately without running `openwiz`, reading cost records, or writing events, keeping the start path byte-identical.

```markdown
## Tempo

| Setting | Value |
| --- | --- |
| Max agents | 2 |
| Max spend per hour | 10 credits |
```

- **Max agents:** non-negative integer cap on live agents across all hosts, read from the local runs file (`LAUNCH_FLEET_RUNS`, or `runs.json` / `runs-*.json` in the fleet state folder). Entries with `"stopped": true` are not counted. Starts admitted earlier in the same wake count toward the cap. When active agents equal or exceed `Max agents`, the next start is held and waits for the next wake.
- **Max spend per hour:** non-negative decimal credit limit (`credits` suffix optional), checked against local spend over the trailing 60 minutes from:
  - local cost records (`LAUNCH_FLEET_COSTS`, or `costs.jsonl` / `tempo/costs.jsonl` under the fleet state folder) carrying either numeric `credits` or a `launch-fleet: cost` record line, and
  - usage readings from `openwiz usage --json` (`openwiz.usage.v1`) paired with `.openwiz/usage/history.v1.jsonl` (14-day history).
  - Spend strictly above `Max spend per hour` holds the next start; spend at or below the limit is allowed.
- **Fail closed on unknown:** if `Max spend per hour` is set and a cost record, usage reading, or usage history is unreadable, missing, corrupt, `unavailable`, or timed out, the reading is `unknown` and the gate holds. When only `Max agents` is set, spend and usage readings are not queried and an unknown spend reading is ignored. Malformed `## Tempo` tables, duplicate sections/rows, unknown settings, or unreadable runs files also fail closed.

## Local events file

Each hold or release appends one JSON line to `tempo/events.jsonl` under the fleet's state folder (`LAUNCH_FLEET_STATE_DIR`, `OPENWIZ_STATE_DIR`, the parent of `LAUNCH_FLEET_RUNS`, `$XDG_STATE_HOME/launch-fleet`, or `~/.local/state/launch-fleet`):

```json
{"action":"raise","limit":{"max_agents":2},"reading":{"agents":2},"reason":"agent cap reached: 2 of 2 agents running","time":"2026-12-16T06:00:00Z"}
{"action":"lower","limit":{"max_agents":2},"reading":{"agents":1},"time":"2026-12-16T06:02:00Z"}
```

- `action` is `"raise"` on a hold and `"lower"` when a subsequent wake clears a prior hold.
- Writes are strictly local and append-only (`O_APPEND | O_NOFOLLOW`, mode `0600`, file-locked); existing bytes are never truncated or overwritten.
- Nothing is sent over the network in any path.
