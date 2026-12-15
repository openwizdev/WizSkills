---
"launch-fleet": patch
---

The public-write check (`context.py check`) now refuses PEM private key blocks, JWTs and bearer tokens, GitLab `glpat-` tokens and password assignments.
