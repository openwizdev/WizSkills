---
"review-ticket": minor
---

A `Class: guard` blocker still open at a re-check stays open for a fresh, stronger builder and is never logged: `review.py check` refuses a logged one, and `review.py follow-up --logged` takes `--class` and refuses `guard` (openwizdev/OpenWiz#6072).
