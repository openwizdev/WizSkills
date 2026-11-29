---
"launch-fleet": patch
---

Evaluate only the latest check run per check name in `session.py` and `merge.py` (failing closed on ambiguous reruns), and paginate `statusCheckRollup` contexts in `merge.py` while keeping the pull request head pinned across pages.
