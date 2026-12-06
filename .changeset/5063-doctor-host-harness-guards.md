---
"install": patch
---

`install/scripts/doctor.py` now falls back to guided setup instead of printing a `setup.py prepare` preview when a saved field is blank, non-scalar, credential-shaped or holds a control or line-break character (openwizdev/OpenWiz#5063).

Harness sign-in and "not offered" guidance no longer echo a saved host, harness, model or effort that is missing, blank, credential-shaped or holds any Unicode control, format or line-break character; it names "the chosen harness" or "the prepared host" instead, and says "in CloudRoom" only for a CloudRoom host.
