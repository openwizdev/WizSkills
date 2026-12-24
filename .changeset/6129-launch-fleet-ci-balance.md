---
"launch-fleet": patch
---

Rebalance `check/launch-fleet-shards.map` across all 1,095 `test.sh` groups, mark five slow groups heavy for early worker scheduling, skip the identical empty-cache run-1 reference duplicate in `gi1_pair`, and rebalance `COMMAND_GROUPS['launch-fleet']` (openwizdev/OpenWiz#6129). The code shipped in 0.7.0; this is its first note.
