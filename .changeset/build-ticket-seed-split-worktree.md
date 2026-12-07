---
"build-ticket": patch
---

`ticket.py push --seed-from` now verifies the seed prefix exists as a tree in the pinned commit and runs `git subtree split` against a temporary work-tree containing that prefix, fixing Git 2.48+ failures when checked out on the split branch where the prefix directory is absent from the working tree.
