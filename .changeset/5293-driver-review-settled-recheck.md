---
"launch-fleet": patch
---

Close finished host-driver review records whose commit already has a recorded `VERDICT:` when no live private driver run remains, so `fleet.sh` schedules a fresh reviewer or merge instead of deadlocking on `no live private driver run for reviewer` (openwizdev/OpenWiz#5293).
