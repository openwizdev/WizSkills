---
"launch-fleet": patch
---

Close finished non-driver review records whose commit already has a recorded `VERDICT:` when thread discovery succeeded and no thread matches `review:<key>:<start>`, so `fleet.sh` schedules the merge or fresh independent review instead of deadlocking on `no thread matches review` (openwizdev/OpenWiz#5312).
