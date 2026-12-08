---
"write-driver": patch
---

Point the key-host section of `write-driver` at the author's own repository's standalone key-host entry file instead of an OpenWiz `hosts.json` row, and accept `--key-host-file` / `--key-host` in `write_driver.py` (`copy`, `kit`, and `lesson expired-login`) while keeping existing `hosts.json` behaviour.
