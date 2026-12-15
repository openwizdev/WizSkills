---
"launch-fleet": patch
---

Accept JSON-array `CHECKS` and repeatable `--check <name>` flags in `merge.py` and `queue.py`, and encode comma-bearing required CI check names as a JSON array in `session.py`, so repositories with commas in required check names (such as `WizSite`'s `Build, links, resources and privacy`) are no longer refused at merge admission (openwizdev/OpenWiz#5036).
