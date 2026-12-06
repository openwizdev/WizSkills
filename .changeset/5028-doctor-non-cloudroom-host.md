---
"install": patch
---

Preserve `--host` and omit CloudRoom `--project`/`--answer-thread` flags (and guard missing fields) in `install/scripts/doctor.py` when suggesting `setup.py prepare` for non-CloudRoom hosts, and match harness sign-in guidance to the prepared host (#5028).

If setup reports a missing harness executable, doctor tells the user to install it and put it on PATH.
