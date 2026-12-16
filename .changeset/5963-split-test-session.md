---
"launch-fleet": patch
---

Split `skills/launch-fleet/scripts/test-session.py` by test class into `test-session.py` (100 tests) and `test-session-2.py` (62 tests) so `check/run.py` runs both suites in parallel on the `launch-fleet` shard (openwizdev/OpenWiz#5963).
