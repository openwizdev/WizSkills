---
"launch-fleet": patch
---

Allow one open pull request per repository on multi-repo tickets in `fleet.sh` so companion pull requests across distinct repositories route reviews, claims, merges, and re-test recovery instead of deadlocking on `more than one open pull request`.
