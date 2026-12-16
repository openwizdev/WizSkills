---
"launch-fleet": minor
"review-ticket": patch
---

Open builder and reviewer briefs in `skills/launch-fleet/scripts/brief.py` with the approved spec's verbatim one-paragraph goal verified against its unticked SHA-256 hash, refusing edited specs and explicitly noting specs without a goal paragraph, and add the non-blocking `serves the goal` check in `skills/review-ticket/references/goal.md` (openwizdev/OpenWiz#5974).
