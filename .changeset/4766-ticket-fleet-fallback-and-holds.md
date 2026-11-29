---
"build-ticket": patch
---

Fall back to the ticket repository's default-branch `docs/agents/fleet.md` in `ticket.py` when a cross-repo checkout lacks one, and refuse conflicting `held`, `needs-triage`, `ready-for-human`, and `wontfix` labels in `ticket.py read`.
