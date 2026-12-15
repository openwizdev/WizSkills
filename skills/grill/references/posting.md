# Post one grill question

From the project root, run `python3 -I "<installed-role-call>/scripts/channel.py" role-call` before the first question.
On success with empty output, ask the first question directly in the current conversation, or to the fleet counterpart. Keep this check silent and use the same path for later questions and the alignment summary.
On a read error, ask to fix the project settings before posting.
On success with a payload, follow [role-call](../../role-call/SKILL.md) from its posting step using that payload, then use the steps below for Slack. Run the formatter from the same project root each time.

1. Write the one saved question to a private file. It has one `➡️` line.
2. Run `python3 -I "<installed-role-call>/scripts/channel.py" question --id <ID> --body-file <file>`.
   Fleet mode adds `--answers counterpart`.
3. Post the printed `text` as one message in `channel`. One message is one question. Do not combine questions, and do not add a mention the text does not already contain.
4. When `answers_from` is `thread`, the answer is a reply to that message. Save that reply as the exact reply. When `answers_from` is `counterpart`, the orchestrator or spec decides, and a thread reply settles nothing.
5. The alignment summary is its own message. Run the same script with `summary --body-file <file>`. Its thread reply is the acceptance. Fleet mode posts no summary, because it does not confirm.
