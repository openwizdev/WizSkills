---
"launch-fleet": patch
---

Add a drop-in `scripts/gates/` folder: `fleet.sh` runs each `gates/<name>.py` `check(start)` before printing a `start` line, and a hold (or a gate error) prints the start as held until the next wake. With no gate file the output is unchanged.
