---
"launch-fleet": patch
---

Execute ready merges before reporting review or re-check stops (#4756). Defer re-checks without starting duplicate reviewers. Track existing cross-repository review status and defer new cross-repository driver reviews until the fleet run map can manage them.
