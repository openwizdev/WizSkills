# Skills

One folder for each skill: `skills/<name>/SKILL.md`, its `agents/openai.yaml`, and its own scripts, tests and resources. Run `npm ci --ignore-scripts` once (it installs Changesets, which the release tests need), then `python3 check/run.py` checks the rules below, then the standalone check and every skill's own suites.

| Skill |
| --- |
| [`agent-issue`](agent-issue/SKILL.md) |
| [`agent-pr`](agent-pr/SKILL.md) |
| [`ask-wiz`](ask-wiz/SKILL.md) |
| [`build-ticket`](build-ticket/SKILL.md) |
| [`close-the-loop`](close-the-loop/SKILL.md) |
| [`diagnose`](diagnose/SKILL.md) |
| [`drivers`](drivers/SKILL.md) |
| [`dream-cycle`](dream-cycle/SKILL.md) |
| [`feedback`](feedback/SKILL.md) |
| [`ghost`](ghost/SKILL.md) |
| [`grill`](grill/SKILL.md) |
| [`handoff`](handoff/SKILL.md) |
| [`hill-climb`](hill-climb/SKILL.md) |
| [`home`](home/SKILL.md) |
| [`huntr`](huntr/SKILL.md) |
| [`image`](image/SKILL.md) |
| [`install`](install/SKILL.md) |
| [`jev`](jev/SKILL.md) |
| [`keys`](keys/SKILL.md) |
| [`launch-fleet`](launch-fleet/SKILL.md) |
| [`research`](research/SKILL.md) |
| [`review-ticket`](review-ticket/SKILL.md) |
| [`role-call`](role-call/SKILL.md) |
| [`settings`](settings/SKILL.md) |
| [`setup`](setup/SKILL.md) |
| [`son-of-anton`](son-of-anton/SKILL.md) |
| [`to-spec`](to-spec/SKILL.md) |
| [`to-tickets`](to-tickets/SKILL.md) |
| [`triage`](triage/SKILL.md) |
| [`wait-what`](wait-what/SKILL.md) |
| [`wayfind`](wayfind/SKILL.md) |
| [`where-are-we`](where-are-we/SKILL.md) |
| [`wiz`](wiz/SKILL.md) |
| [`wiz-ci`](wiz-ci/SKILL.md) |
| [`wiz-hunt`](wiz-hunt/SKILL.md) |
| [`wiz-review`](wiz-review/SKILL.md) |
| [`wiz-ship`](wiz-ship/SKILL.md) |
| [`write-driver`](write-driver/SKILL.md) |

## Rules

- **Layout:** `skills/` holds only this file and skill folders, each named in lowercase and hyphens and holding its `SKILL.md`.
- **Frontmatter:** Use the [Agent Skills keys](https://agentskills.io/specification). Require `name` (the folder name), `description` (up to 180 characters) and `metadata:` with `version: 0.2.0` (your SemVer) indented two spaces. Optional top-level keys are `license`, `compatibility` and `allowed-tools`. Keep each value on one line.
- **Codex:** `agents/openai.yaml` holds only `interface.display_name` and `interface.short_description`; only `ask-wiz` also has `policy.allow_implicit_invocation: false`.
- **Notice:** a skill listed in `SOURCE_LINES` in `check/run.py` carries its source line exactly, on a line of its own, and never Matt Pocock's notice; every other skill keeps his copyright and MIT notice word for word in its sibling `NOTICE.md`, and its `SKILL.md` ends with a credit line linking that file.
- **Links:** every relative Markdown link resolves inside the package, and there are no symlinks inside `skills/`: plugin installs may drop them.
- **Manifest:** `.claude-plugin/plugin.json` lists exactly these skills, sorted by name; `.claude-plugin/marketplace.json` holds one `openwiz` plugin with source `./`.
- **Standalone:** every relative link, script path, import and file read in a skill resolves to a file inside the package (`check/standalone.py`).
