---
"launch-fleet": patch
---

Stop repeated claim-withdraw loops and surface failed `fleet.sh claim` exits in `session.py`. A failed withdrawal edit no longer hides the claim error or skips withdrawing the batch's other unlaunched claims.
