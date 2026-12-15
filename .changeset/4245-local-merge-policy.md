---
"install": patch
"launch-fleet": patch
---

Make the local first-fleet launch preview state `session.py`'s default automatic merge policy, add `--no-merge` for a build-and-review-only local run carried through launch and resume, and bind the previewed merge policy into `first_fleet.py launch --confirm` (openwizdev/OpenWiz#4245).
