# Offline egress audit

Run `python3 -I tools/egress-audit/audit.py` to check the WizSkills ledger. Run `python3 -I check/run.py --shard rules` for the synthetic proofs and the production check. CI already runs `rules` for every pull request, including one that only changes a skill.

This copy comes from [OpenWiz at 87fea7a](https://github.com/openwizdev/OpenWiz/tree/87fea7ac8425193b8a9bd53dee6784a57bfed762/tools/egress-audit). It scans the shipped scripts under `skills/` and uses a local copy of the [telemetry reason policy](https://github.com/openwizdev/OpenWiz/blob/87fea7ac8425193b8a9bd53dee6784a57bfed762/contracts/telemetry.v1.md#egress-allow-list-reasons). The audit reads source as text. It makes no network request and writes no file.

Each row in `allowed.json` names a path, operation and source fingerprint. Before adding a row, check the source and what authorizes the request. Use `owner-started: <operation>` for work the owner starts or `opt-in: <settings row>` for a contract setting that gates the request. File a separate OpenWiz issue with `needs-triage` for any breach. Use `breach: #<issue>` to keep it visible in CI output. The gate fails on missing, stale, malformed or duplicate rows and on an unreadable source or ledger.

The scanner recognizes literal network calls and the existing GitHub, browser and configured driver boundaries. It resolves straight-line Python command bindings, returned vectors and starred prefixes, and records shell GitHub commands whose subcommand comes from an expansion. For new network clients or opaque command wrappers, extend the scanner and prove the new form with synthetic source. See [the static audit in OpenWiz](https://github.com/openwizdev/OpenWiz/pull/4690).
