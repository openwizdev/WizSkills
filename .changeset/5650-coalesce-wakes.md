---
"launch-fleet": minor
---

Coalesce webhook wakes: `scripts/events.py wake` lets a burst of GitHub's messages within `LAUNCH_FLEET_WAKE_WINDOW` seconds (default 600; `0` keeps one thread per message) start one thread, with one trailing wake for what it held.
