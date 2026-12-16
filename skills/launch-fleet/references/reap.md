# Builder leases and bot pull requests

Run these helpers from the launch-fleet folder. The caller supplies one tracker ticket and the pull request that closes it. Run one wake at a time per claim. Neither command schedules itself.

```sh
python3 -I scripts/lease.py demo/work 7
python3 -I scripts/reap.py demo/work 7 demo/code 9
```

Both read the tracker's default-branch `docs/agents/fleet.md`. Without a standalone `Reap: on` line they print `dry run` and write nothing. An unreadable file or ambiguous setting stops the operation. To enable writes, the project owner adds these lines outside code fences.

```text
Reap: on
Reap missed beats: 3
```

The count is a positive integer. Its default of three [status.py](../scripts/status.py) intervals of ten minutes matches the [status claim lifetime](../../../contracts/agent-status.v1.md). Use the default heartbeat interval. The GitHub identity table's Record authors row lists trusted authors, including any eligible bot login with its `[bot]` suffix.

Run lease.py after the builder starts and after each beat. It records the [lease](records.md#records) on the open, ready ticket using the start time or the working builder note's later GitHub edit time. Polling alone never extends it. A new beat updates the same lease. A competing claim, an asking or finished builder, a partial read or a shorter proposed lease stops the write.

Run reap.py after refreshing the lease. The deadline is inclusive. The pull request must be unmerged, authored by the listed builder bot (GitHub type Bot), under the same owner and linked by one `Closes demo/work#7` line (or `Closes #7` within the tracker). A checked branch must match. A human or unrelated bot returns `ineligible`. A fresh lease returns `fresh`.

The helper posts one warning with the expiry, ticket, claim and head. It rechecks the heartbeat and pull request before closing, verifies closure and withdraws that exact start to return the ticket to the [fleet queue](../scripts/fleet.sh). It edits the warning into the reap record. No branch is deleted. Reopen the pull request to resume.

On a nonzero exit, check the warning, pull request state and ticket first. Repeat the same invocation for the same unchanged claim and head to resume a partial operation. A completed retry prints `already reaped`. If a beat or head changed during the operation, reconcile the warning before taking further action. GitHub cannot atomically close a pull request and update a separate ticket.
