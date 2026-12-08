---
"launch-fleet": patch
---

Fail closed in `fleet.sh` `foreign_checks()` on non-404 HTTP, timeout, empty, and rate-limit errors instead of misclassifying them as a missing `docs/agents/fleet.md` and false not-due review withdrawals.
