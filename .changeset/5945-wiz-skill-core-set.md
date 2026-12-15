---
"ask-wiz": patch
"install": minor
"wiz": minor
---

Add the `/wiz` entry skill (`skills/wiz/`), ship the nine-skill core manifest (`skills/install/core.json`), and update `install` to use the core set and default `~/.local/bin/openwiz` link when supported while keeping the existing path on older builds (openwizdev/OpenWiz#5945).
