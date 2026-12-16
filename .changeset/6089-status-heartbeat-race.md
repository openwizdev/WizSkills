---
"launch-fleet": patch
---

Preserve concurrent claiming status-note updates (such as `asking` to `working` resumes or `step` updates) during `status.py` heartbeats without re-adding `needs-info`, and refresh `ok_at` after the initial synchronous heartbeat in `status.py run`.
