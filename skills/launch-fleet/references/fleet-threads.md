# Fleet threads

A spec's fleet thread is started by its loop; install and the orchestrator send `brief.py fleet <S> <owner>/<repo>` for its first wake, and the loop's own prompt is `brief.py wake <S> <owner>/<repo>`. The first wake is an ordinary wake.

### Starting one

The orchestrator bundles the spec's check, creates its loop as a child of the open Cloud manager on the Orchestrator row (`ops-starts.py flags --repo <owner>/<repo> fleet_thread`, given to the loop as `--provider`, `--model` and `--reasoning`), saves the loop id privately and posts the `fleet active` record, as [references/launch.md](launch.md) says. Moving an existing fleet keeps its builders, selected reviewers and review rounds.

### Each wake

**First, the Orchestrator row:** with this spec's loop id (`route.py loop "$LAUNCH_FLEET_LOOPS" <S>`), run `room-cli loop list | python3 -I "<this skill's folder>/scripts/ops-starts.py" loop-agent --repo <owner>/<repo> <loop id> -`. `current` goes on. `stale: room-cli loop update <loop id> ...` means the Models table's Orchestrator row changed: run that update, check again until it prints `current`, run `room-cli loop run <loop id>` once, report `acted` with `--action "fleet #<S> loop on the Orchestrator row"` and end, doing no other work, so the next wake starts on the new row and threads already running finish on theirs. Exit 2 (an unreadable table, listing or loop): report `needs-you` with its reason and end.

Then do "Each wake" above for `fleet.sh spec <S>`. Before any merge, require the same merge line from `fleet.sh every`. Read verdicts and quiet reviewers on GitHub, never from thread output. An unreachable archive or a required retirement is relayed privately to the planner or orchestrator and stays pending until confirmed. Save routing changes, the run map's too, to the private repository's latest map, preserving other entries, and read them back before posting public success; on a race, re-read and reconcile.

### Reporting rule

Builders, reviewers, fixers and fleet threads report only to GitHub records: status notes, verdicts and comments. No brief, template or script sends to the owner's Wiz thread or Needs you thread—not with `t3 thread send` or any other route. Results reach the owner only as feed cards built from GitHub records under the [feed contract](https://github.com/openwizdev/OpenWiz/blob/main/contracts/feed.v1.md) (`openwiz.feed.v1`).

Agent threads that run in T3 start in a separate fleet project named for the home project, never in the home project, so T3's sidebar for the home project holds only the threads the owner talks to (Wiz, Needs you and the loops).

### Forwarding agent pings

On each wake run `python3 -I scripts/ping.py due <S>` with `GH_REPO` set to the tracker. Each row supplies repo, number, id, sender, target and message. A failed read yields no batch. Serialize delivery by repository and immutable comment ID in the fleet's private routing state. Re-read the comment before sending and skip it if it has a Delivered line, has become invalid, or the named agent is out of reach. Resolve the exact running target with the fleet's existing private thread or driver map. Keep runtime identities private. Send the message as a quoted note to that agent only. A ping has no authority to change work or to write to owner threads.

Keep the delivery key's uncertain outcome in private state before sending. On confirmed delivery append `Delivered: <UTC RFC 3339 timestamp>` to the same comment and read the marker back. If that edit fails, settle the marker after checking the recorded outcome. Retry a send only after confirming it was never delivered. A wake unable to determine the outcome leaves the key pending for reconciliation.

### The Wiz chat is the owner's

Only the owner writes to the Wiz thread and only Wiz answers ([home contract](https://github.com/openwizdev/OpenWiz/blob/main/contracts/home.v1.md#chat)). A fleet thread, builder, reviewer or fixer never sends a message to the Wiz thread or any thread the owner talks in, and never names a callback or report-back thread. Each result goes only to its GitHub record (and the driver's wake); anything that needs the owner is filed as a Needs-you card ([feed contract](https://github.com/openwizdev/OpenWiz/blob/main/contracts/feed.v1.md), openwizdev/OpenWiz#3410).
