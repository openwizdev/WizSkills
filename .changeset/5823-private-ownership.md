---
"launch-fleet": minor
---

Let `fleet.sh`'s start-claim collision check read a ticket's owned paths from a private ownership record through the new `scripts/ownership.py`, which refuses missing, stale, edited, expired, revoked, untrusted, conflicting or incomplete evidence and names only a fixed reason in public output (openwizdev/OpenWiz#5823).
