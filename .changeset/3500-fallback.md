---
"launch-fleet": minor
---

When a role's choice hits a usage limit, `host.py start` moves new launches to the next entry of the role's fallback list and back after the reset, with one scroll-only quota card each way; with every entry at a limit the start waits, and running jobs are never moved.
