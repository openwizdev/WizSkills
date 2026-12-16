---
"launch-fleet": patch
---

Wire `ops-starts.py` `refused_families_for_commit` and `reviewer-order` into `session.py` so usage-limit review refusals on the current head advance to the next configured independent `Reviewer fall-back <n>` candidate (and fail closed when none remain) at both review start and merge admission.
