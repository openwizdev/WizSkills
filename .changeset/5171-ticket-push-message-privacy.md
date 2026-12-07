---
"build-ticket": patch
---

`ticket.py push` refuses outgoing commit messages that contain non-allowlisted email addresses or non-synthetic thread IDs before invoking `git push`.
