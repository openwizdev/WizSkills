---
"launch-fleet": patch
---

Isolate per-PR merge refusals in `skills/launch-fleet/scripts/session.py` `Session.merge()` so one blocked or held pull request does not prevent later approved, green pull requests in the same pass from merging, and handle `fleet.sh`'s exact-head queue-receipt drop recovery merge line (skipping `self.green()` and `merge.py admit` while still enforcing `self.approval()` and `self.batch()`) (openwizdev/OpenWiz#5716).
