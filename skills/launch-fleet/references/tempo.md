# Tempo gate

The tempo gate (`scripts/gates/tempo.py`) drops into the launch-fleet start-gates seam (`scripts/gates/__init__.py`) and holds new starts when the fleet is at its agent cap or over its hourly credit spend limit. It never stops, signals, or edits a running agent, spawns no subprocesses, and makes no network calls.

## Policy table in `docs/agents/fleet.md`

Add an optional `## Tempo` section to the project's `docs/agents/fleet.md`. When `## Tempo` is absent (the default), the gate returns `ok()` immediately without reading runs, usage history, or cost records, and without writing events, keeping the start path byte-identical.

```markdown
## Tempo

| Setting | Value |
| --- | --- |
| Max agents | 2 |
| Max spend per hour | 10 credits |
```

- **Max agents:** non-negative integer cap on live agents across all hosts, read from the local runs file (`LAUNCH_FLEET_RUNS`, or `runs.json` / `runs-*.json` in the fleet state folder). Entries with `"stopped": true` are not counted. Pending admissions from earlier starts in the same wake are retained across runs-file refreshes and reconciled once they appear live or stopped so each ticket counts once. When active plus pending agents equal or exceed `Max agents`, the next start is held and waits for the next wake.
- **Max spend per hour** sets a non-negative decimal credit limit (the `credits` suffix is optional). The gate holds new starts until a local timestamped cost feed exists and covers the last hour. Usage history never supplies or changes this reading. The cost writer currently posts comments only, so setting a spend limit without a local feed holds every new start.
  - Set `LAUNCH_FLEET_COSTS` to the feed path, or put `costs.jsonl` or `tempo/costs.jsonl` in the fleet state folder. Each JSON line needs a timestamp and either `credits` or a `launch-fleet: cost` record. Coverage requires a valid row at or before the hour’s start and a valid row no more than 900 seconds old at the check. Set `LAUNCH_FLEET_TEMPO_MAX_AGE` to a positive whole number of seconds to change that freshness window, capped at 3600 seconds. An unset or invalid value uses 900 seconds. Future rows cannot establish coverage. A zero-credit row can mark a boundary.
  - The gate sums costs from the last 60 minutes, including both endpoints. Spend above the limit holds the start. Spend at or below it passes.
- **Fail closed on unknown** means a missing, empty, unreadable, corrupt or incomplete feed holds the start with an `unknown` reading. With only `Max agents` set, the gate skips spend checks. Malformed `## Tempo` tables, duplicate sections/rows, unknown settings, or unreadable runs files also fail closed.

## Local events file

Each hold or release appends one JSON line to `tempo/events.jsonl` under the fleet's state folder (`LAUNCH_FLEET_STATE_DIR`, `OPENWIZ_STATE_DIR`, the parent of `LAUNCH_FLEET_RUNS`, `$XDG_STATE_HOME/launch-fleet`, or `~/.local/state/launch-fleet`):

```json
{"action":"raise","limit":{"max_agents":2},"reading":{"agents":2},"reason":"agent cap reached: 2 of 2 agents running","time":"2026-12-16T06:00:00Z"}
{"action":"lower","limit":{"max_agents":2},"reading":{"agents":1},"time":"2026-12-16T06:02:00Z"}
```

- `action` is `"raise"` on a hold and `"lower"` when a subsequent wake clears a prior hold.
- Writes acquire an exclusive file lock (`fcntl.flock`) before reading the tail and hold it through the append (`O_RDWR | O_CREAT | O_NOFOLLOW`, mode `0600`, seek to end, `fsync`), preventing duplicate `lower` rows under concurrent wakes while never truncating or overwriting existing bytes.
- Nothing is sent over the network in any path.
