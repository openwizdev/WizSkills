---
"launch-fleet": patch
---

F6 owned-path reading now treats a bare `.changeset/` (or `.changeset`) bullet in any repository (the fleet's own repository or another repository named by `in`) as that ticket's own `.changeset/<number>-*` and `.changeset/<number>.*` files, preventing false collisions across unrelated changeset-carrying tickets.
