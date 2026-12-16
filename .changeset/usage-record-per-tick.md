---
"launch-fleet": patch
---

Run `openwiz usage --record` once per home fleet tick in `skills/launch-fleet/scripts/loop.sh` with bounded timeout and fail-open continuation on refusal or read failure (openwizdev/OpenWiz#4190).
