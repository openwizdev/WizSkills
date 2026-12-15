---
"launch-fleet": patch
---

Admit exact repository-qualified `Part of OWNER/NAME#N` and `Refs OWNER/NAME#N` lines in `merge.py`'s `ticket_of()`, reading the pull request `body` outside Markdown fenced code blocks and failing closed on unqualified, inline, fenced, or ambiguous links.
