---
"build-ticket": patch
---

Support GitHub App installation tokens in `ticket.py author` via GraphQL viewer fallback and fall back to remote `docs/agents/fleet.md` in `ticket.py read`, `records`, and `post-receipt` when `--fleet-ref` is omitted outside a git checkout with `origin/main`. The code shipped in 0.7.0; this is its first note.
