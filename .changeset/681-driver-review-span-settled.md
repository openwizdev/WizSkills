---
"launch-fleet": patch
---

Close earlier records in a host-driver review span when a later `re-check sent` record in the same span is settled by a recorded `VERDICT:` and no live private driver run remains, so `fleet.sh` schedules the merge or fresh review instead of stalling on `no live private driver run for reviewer` (#681).
