---
"launch-fleet": patch
---

Tighten the presence tests in `check/test_presence.py` and `skills/launch-fleet/scripts/test-session.py` to record a `catches:` regression statement on every presence test and test P1–P5 at the model handoff and session side-effect boundaries instead of source grepping or call-shape pinning (openwizdev/OpenWiz#5928).
