---
"launch-fleet": patch
---

Retry review dispatch immediately in `fleet.sh` after a first single-family usage-limit review refusal so fallback reviewers start without a 10-minute wait, while keeping the 10-minute backoff on repeated same-family, non-usage-limit, and re-check refusals.
