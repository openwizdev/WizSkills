---
"launch-fleet": patch
---

Restart a pull request's check-context pagination up to twice when `totalCount` changes between pages so ticket claims survive CI adding checks to another pull request mid-read.
