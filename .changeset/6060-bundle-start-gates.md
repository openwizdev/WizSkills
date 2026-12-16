---
"launch-fleet": patch
---

Include `gates/__init__.py` and installed start gate modules in `skills/launch-fleet/scripts/loop.sh --bundle` when at least one gate module is installed, creating the runtime `gates/` directory while keeping bundles with no gate files byte-identical (openwizdev/OpenWiz#6060).
