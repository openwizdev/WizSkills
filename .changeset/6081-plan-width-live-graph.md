---
"to-tickets": patch
---

Read ticket and external blocker state for `plan_approval` width checks from a verified `openwiz.plan-links.v1` `--graph` read instead of trusting `CLOSED` draft rows, refuse unverifiable external blocker states under `--drafts`, and update `skills/to-tickets/records.md` to pass `--graph graph.json` directly (openwizdev/OpenWiz#6081).
