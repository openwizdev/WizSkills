---
"launch-fleet": patch
---

Accept contract-valid model-less `--provider <id> --reasoning-level <id>` flags in `session.py` (`FLAGS`, `rule()`, `review_choice()`, and `identities()`) and fail closed before opening a review claim if a resolved reviewer omits `--model` (`openwizdev/OpenWiz#5365`).
