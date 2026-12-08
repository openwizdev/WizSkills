---
"launch-fleet": patch
---

`context.py check` now also refuses quoted password assignments with leading spaces when no space precedes the opening quote (such as `password=" ..."` and compact JSON `"password":" ..."`).
