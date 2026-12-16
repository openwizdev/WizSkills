---
"launch-fleet": minor
---

`skills/launch-fleet/scripts/brief.py` now refuses a builder, fresh, reviewer or re-check brief without `--spec` and `--spec-hash`, instead of skipping the goal check; `session.py` passes the spec body and the digest from its latest plan approval for every reviewer brief it requests, and the `builders.md` and `reviews.md` call lines pass them too (openwizdev/OpenWiz#6001).
