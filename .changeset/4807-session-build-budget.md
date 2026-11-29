---
"launch-fleet": patch
---

Release build-cap slots in `session.py` when tickets merge or close, reap all finished builders before checking the cap, and preserve the original start timestamp across separate `start checked` records on restore.
