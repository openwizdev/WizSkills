---
"launch-fleet": patch
---

Guard contract-hold release in `fleet.sh` against post-approval edits on standalone tickets (preserving KN13) and conflicting state labels (`needs-info`, `needs-triage`, `wontfix`, or the opposite ready label).
