---
"launch-fleet": patch
---

Execute ready merges in `session.py` before raising collected review or re-check stops (#4756), defer `re-check` lines without starting duplicate reviewers, and route cross-repository pull-request review claims, edits, starts, and status tracking to the pull request's repository using the home repository's record authors.
