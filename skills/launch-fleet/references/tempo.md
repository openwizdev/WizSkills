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
- **Max spend per hour:** non-negative decimal credit limit (`credits` suffix optional), checked offline against local spend over the trailing 60 minutes from:
  - local cost records (`LAUNCH_FLEET_COSTS`, or `costs.jsonl` / `tempo/costs.jsonl` under the fleet state folder) carrying either numeric `credits` or a `launch-fleet: cost` record line, and
  - local usage snapshots in `.openwiz/usage/history.v1.jsonl` (written by `openwiz usage --record`, never by invoking live usage probes from the gate), requiring a fresh current sample (`<= 15m` old), a comparable baseline at the hourly boundary (`now - 3600 ± 15m`), and the same plan period (no reset between baseline and current, matching window `resets_at` values, and no mid-hour balance increase).
  - Spend strictly above `Max spend per hour` holds the next start; spend at or below the limit is allowed.
- **Fail closed on unknown:** if `Max spend per hour` is set and a cost record or local usage snapshot is unreadable, missing, corrupt, `unavailable`, stale, lacks hourly boundary coverage, or crosses a plan reset, the reading is `unknown` and the gate holds. When only `Max agents` is set, spend and usage snapshots are not read and an unknown spend reading is ignored. Malformed `## Tempo` tables, duplicate sections/rows, unknown settings, or unreadable runs files also fail closed.

## Local events file

Each hold or release appends one JSON line to `tempo/events.jsonl` under the fleet's state folder (`LAUNCH_FLEET_STATE_DIR`, `OPENWIZ_STATE_DIR`, the parent of `LAUNCH_FLEET_RUNS`, `$XDG_STATE_HOME/launch-fleet`, or `~/.local/state/launch-fleet`):

```json
{"action":"raise","limit":{"max_agents":2},"reading":{"agents":2},"reason":"agent cap reached: 2 of 2 agents running","time":"2026-12-16T06:00:00Z"}
{"action":"lower","limit":{"max_agents":2},"reading":{"agents":1},"time":"2026-12-16T06:02:00Z"}
```

- `action` is `"raise"` on a hold and `"lower"` when a subsequent wake clears a prior hold.
- Writes acquire an exclusive file lock (`fcntl.flock`) before reading the tail and hold it through the append (`O_RDWR | O_CREAT | O_NOFOLLOW`, mode `0600`, seek to end, `fsync`), preventing duplicate `lower` rows under concurrent wakes while never truncating or overwriting existing bytes.
- Nothing is sent over the network in any path.
