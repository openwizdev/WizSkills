---
"build-ticket": patch
---

Add optional `--ticket-repo` and `--pr-repo` checks to `build-ticket/scripts/complete.py` so cross-repository pull requests require a fully qualified `Closes <ticket-repo>#<N>` line (openwizdev/OpenWiz#5103).
