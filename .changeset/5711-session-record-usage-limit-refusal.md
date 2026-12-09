---
"launch-fleet": patch
---

Record `launch-fleet: review refused <head>: <family> usage limit` in `skills/launch-fleet/scripts/session.py` (and mark usage-limit refusals on `skills/launch-fleet/scripts/host.py` stdout without leaking raw driver text) so review fallback advances to the next configured independent family on the next pass (openwizdev/OpenWiz#5711).
