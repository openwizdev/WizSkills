---
review-ticket: patch
---

Stop duplicate review admission and posting in `review.py` when a record-author comment already carries a standalone unfenced `VERDICT: APPROVE|CHANGES at <sha>` matching the current head by 7..40-character SHA prefix (#4695).
