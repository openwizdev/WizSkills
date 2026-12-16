---
"launch-fleet": patch
---

Show a pull request whose head has no check runs and no status contexts at all as `no CI: <repo>#<n>: the repository runs no pull request checks` on every wake, instead of waiting silently as pending; it is still never reviewed or merged.
