---
"build-ticket": patch
---

Detect GitHub rate limits in `ticket.py read` (exiting 3 with the pool reset time) and fall back to REST before failing.
