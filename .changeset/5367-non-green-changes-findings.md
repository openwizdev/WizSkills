---
"launch-fleet": patch
---

Route exact-head `VERDICT: CHANGES` verdicts on ready pull requests to `findings` even when the head commit subject omits `green`, while keeping WIP non-`green`-subject heads quiet (`openwizdev/OpenWiz#5367`).
