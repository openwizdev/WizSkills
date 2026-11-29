---
"launch-fleet": patch
---

Skip closed and merged sibling pull requests when resolving reviewer and fixer ping names. An open multi-ticket sibling with the same active name still makes it ambiguous. Use the tracker's `docs/agents/fleet.md` when a sibling returns HTTP 404 for that file.
