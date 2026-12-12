---
"launch-fleet": minor
"setup": minor
"install": patch
---

Show when OpenWiz is running a fleet, with zero prompt changes. `session.py run` prints one presence line first (`OpenWiz <version> · fleet #<spec> in <repository> · driver <name> · <harness> builds, <harness> reviews`) and one last, and with a visible `| Run card | on |` row in `docs/agents/fleet.md`'s new `## Presence` table it posts one collapsible "Orchestrated by OpenWiz" run card on each pull request it sends to review, edited in place and never duplicated (`scripts/card.py`). Setup's `fleet.md` template carries the row and `settings.py check` holds it to exactly `on` or `off`; a project with no row gets no card. The new `contracts/presence.v1.md` fixes the line, the card and five tested rules: driver requests and reviewer briefs are byte-identical with the card on, off or absent, every signal is written by code from facts it read, nothing is hidden, no harness setting is written and no commit is touched.
