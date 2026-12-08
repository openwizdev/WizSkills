---
"review-ticket": patch
---

Paginate check-runs (and read commit statuses when absent from check-runs) in `review.py require_green`, and keep unclosed `[blocking]` findings open in `open_blockers` even when an earlier report punctuated its check tag.
