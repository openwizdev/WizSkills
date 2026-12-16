---
name: role-call
description: Ping the configured channel and record who replies present. Use at the start of a grill, before any question.
metadata:
  version: 1.0.1
---

# Role call

For Slack, copy [channel.json](channel.json) to `.openwiz/role-call.json` in the project root. Keep it private. Set `channel_id` and add a list of `{"id","name"}` members to `mentions`.

Run `python3 -I "<this skill's folder>/scripts/channel.py" role-call` from that root. Empty output means skip. On error, fix the settings before posting.

1. Post the payload's `text` once in its `channel`, preserving its mentions.
2. Save replies as `[{"user","text"},…]`. Run the same script with `roster --replies <file>`. Only `present` counts.
3. Wait until everyone is present or the caller marks them absent. Before asking, save the roster under `## Present`.

**Source:** new, original to OpenWiz. Not adapted from Matt Pocock's skills.
