---
"launch-fleet": patch
---

Track each admitted ticket's observed run identity and state in the tempo gate so retrying a stopped ticket with an unchanged stopped runs entry counts once and releases only on a new run or state transition (openwizdev/OpenWiz#6061).
