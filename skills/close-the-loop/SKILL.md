---
name: close-the-loop
description: Write a big recap per pillar from stored transcripts and close every ask, promise, decision or question in the ledger, sending nothing. Use for a period's close-out.
metadata:
  version: 0.2.0
---

# Close the loop

One run covers one period. It reads the owner's stored transcripts and pillars, writes one recap per pillar, gives every item exactly one closed state, and ends with the ledger's unresolved count. Records follow the [context engine contract](https://github.com/openwizdev/OpenWiz/blob/main/contracts/context-engine.v1.md).

**Never** send a message, post a comment, react or approve your own draft. The only outward step is creating a Ticketed issue with `gh issue create --repo <pillar repo>`; `gh issue list` and `gh issue view <number>` with `--repo <pillar repo>` only read. All judging happens in this harness; make no other model call.

`C="python3 -I <this skill's folder>/scripts/close.py"`; `<plugins>` is the owner's WizPlugins checkout (its `context/store` and `context/ledger`). Exit 1 is a refusal with reasons on stdout and nothing written; exit 3 means the store or ledger could not be read: stop and tell the owner.

## 1. Read

`$C read --plugins <plugins> --start <UTC> --end <UTC>` prints the pillars and the period's transcript records. No pillars: ask the owner for them and stop. Ask once for the repository each pillar's tickets go to; never guess one.

## 2. Recap each pillar

Write one `recap` per pillar for the period. A quiet pillar, with no items this period, may have none; no transcripts means `recaps: []`. Make it big and contextual: who asked what, when, what happened since and why it matters. Keep the detail; never cut context to stay short. Cite every transcript message it draws on, including each item's messages.

## 3. Close every item

Find each ask, promise, decision and question. Give it a stable `id` and exactly one state:

| State | When | Fields |
| --- | --- | --- |
| Done | It already happened | `proof`: one `link` or saved `record` |
| Ticketed | It is work | `issue` in the pillar's repository, created with `gh issue create` |
| Decide | The owner must choose | `question` and your `recommendation` |
| Reply | Someone waits on an answer | `draft`, `approval: "pending"`, `sent_by_engine: false` |
| Drop | It needs nothing | `reason` |

Before creating an issue, search the pillar's repository for one already open on the item (`gh issue list --repo <pillar repo> --state open --search <words>`) and reuse it.

## 4. Store and count

Write the run file outside any Git work tree:

```json
{"schema": "openwiz.close-the-loop.run.v1",
 "period": {"start": "2031-01-01T00:00:00Z", "end": "2031-01-08T00:00:00Z"},
 "repos": {"<pillar>": "<owner>/<repo>"},
 "recaps": [<recap records>],
 "items": [{"pillar": "<pillar>", "kind": "ask|promise|decision|question",
            "citations": [<source, conversation, message_id>], "record": <ledger-item>}],
 "commands": [["gh", "issue", "create", "--repo", "<owner>/<repo>", ...]]}
```

`commands` lists every command the run ran besides `close.py`; `--repo <owner>/<repo>` follows `create`, `list` or `view <number>`. Then `$C write --run <file> --plugins <plugins>`. It checks the whole run, writes nothing on any refusal, skips records already stored identically and ends `unresolved: <n> (<ids>)`. Fix each refusal and rerun; an identical rerun is safe. `needs the owner:` means a stored item or recap would change: show the owner both and write only after they choose.

Done when `write` prints `unresolved:`. Report that line, the recaps and every Decide and Reply for the owner.

**Source:** new, original to OpenWiz. Not adapted from Matt Pocock's skills.
