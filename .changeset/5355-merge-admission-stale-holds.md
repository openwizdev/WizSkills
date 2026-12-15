---
"launch-fleet": patch
---

Admit standalone issues approved on their own without `ready-for-agent` and pull requests with an exact-head `VERDICT: APPROVE` whose head commit subject omits `green` in `fleet.sh`, while keeping unapproved, short-SHA, stale-head, and non-green holds intact.
