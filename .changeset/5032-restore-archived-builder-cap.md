---
"launch-fleet": patch
---

Drop archived builder attempts in `session.py` `attempt_start()` when `launch-fleet: archived` or `launch-fleet: old builder archived` follows the latest start record, preventing restored sessions from leaking `--max` build-cap slots.
