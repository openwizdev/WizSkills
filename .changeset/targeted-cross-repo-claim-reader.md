---
"launch-fleet": patch
---

`fleet.sh claim owner/repo#N <comment-id>` now reads only the linked ticket(s) and their parent spec for same-owner cross-repository pull requests instead of scanning all open specs and single issues, while keeping cross-owner refusals and all approval, exact-head, and older-claim guards intact.
