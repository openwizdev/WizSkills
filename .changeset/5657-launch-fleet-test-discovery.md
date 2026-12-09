---
"launch-fleet": patch
---

Enable `unittest discover` for `skills/launch-fleet/tests/` in `check/run.py` so new `launch-fleet` test modules can be added in separate files without conflicting at the end of `skills/launch-fleet/scripts/test-session.py` or in `check/run.py` (openwizdev/OpenWiz#5657).
