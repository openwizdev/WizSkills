---
"launch-fleet": patch
---

Handle a null or non-string pull request body in `reap.py` by refusing with `wrong ticket link` before any write instead of reporting an incomplete operation (openwizdev/OpenWiz#6151).
