---
"launch-fleet": patch
---

Count a GitHub check run left not completed as passed only when `completedAt` is a real time and its check suite is `COMPLETED`/`SUCCESS`, or as failed when a terminal failure conclusion has a real `completedAt`, across `checks.py`, `session.py`, `merge.py`, `queue.py`, and `fleet.sh`.
