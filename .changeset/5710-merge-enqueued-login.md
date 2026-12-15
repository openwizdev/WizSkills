---
"launch-fleet": patch
---

Use `enqueued_login(added)` in `skills/launch-fleet/scripts/merge.py` `tied()` and `retried()` so App-enqueued `AddedToMergeQueueEvent` records with `enqueuer: null` and a `Bot` `actor` do not stall in `pending:` (openwizdev/OpenWiz#5710).
