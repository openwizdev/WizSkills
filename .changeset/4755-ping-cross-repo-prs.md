---
"launch-fleet": patch
---

Skip closed and merged sibling pull requests when resolving `reviewer`/`fixer` ping targets in `ping.py`, keep multi-ticket sibling pull requests from aborting valid single-ticket resolution, and fall back to the tracker repository's `docs/agents/fleet.md` only when a sibling repository returns HTTP 404.
