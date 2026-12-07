---
"build-ticket": patch
---

Add optional `--ticket-repo`, `--pr-repo`, and `--ticket-number` checks to `build-ticket/scripts/complete.py` so cross-repository pull requests require a fully qualified `Closes <ticket-repo>#<N>` line matching the expected ticket number (openwizdev/OpenWiz#5103).
