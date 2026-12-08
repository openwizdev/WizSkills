---
"launch-fleet": patch
---

Refuse `private/` file paths, non-synthetic `bx_*` sandbox IDs, and T3 `thread:project:*`/`mcp:<uuid>` IDs in `launch-fleet/scripts/context.py check` (openwizdev/OpenWiz#5218).
