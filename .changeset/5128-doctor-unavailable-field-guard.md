---
"install": patch
---

`install/scripts/doctor.py` now validates `harness`, `model` and `effort` individually with `shown()` before interpolating them into `harness_unavailable` guidance, so missing, blank or non-scalar values fall back to "the saved harness, model or effort" (openwizdev/OpenWiz#5128).
