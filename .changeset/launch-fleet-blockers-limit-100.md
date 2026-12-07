---
"launch-fleet": patch
---

Raise `fleet.sh` `ISSUE_FACTS` `blockedBy` limit from 20 to 100 (matching `to-tickets/check-links.sh`) so tickets with 21-100 blockers no longer fail with `look #<N>: more than 20 blockers`.
