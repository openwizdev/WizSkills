import argparse
import binascii
from contextlib import redirect_stdout
from datetime import datetime
import fcntl
from io import StringIO
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import records

SCHEMA = "openwiz.grill-picker.v1"
ANSWER = {"schema", "kind", "context", "chosen_option_ids", "at"}
CARD = {"schema", "kind", "context", "text", "options", "multi", "notes", "other"}
TIME = r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-5][0-9](\.[0-9]+)?Z"
require = records.require


def option_id(value):
    return isinstance(value, str) and re.fullmatch(records.IDENTIFIER, value)


def validate(card, context, payload, question):
    require(isinstance(card, dict) and card.keys() == CARD and card["schema"] == SCHEMA
            and card["kind"] == "card" and card["text"] == question["decides"]
            and all(type(card[key]) is bool for key in ("multi", "notes", "other")), "invalid picker card")
    require(records.compact(card["context"], sort_keys=True) == records.compact(context, sort_keys=True),
            "card context does not match the request")
    records.compact(card).encode("utf-8")
    options = card["options"]
    require(isinstance(options, list) and options, "missing picker options")
    ids = []
    for index, option in enumerate(options):
        require(isinstance(option, dict) and option.keys() == {"id", "text", "recommended"}
                and option_id(option["id"]) and option["id"] not in ids
                and isinstance(option["text"], str) and option["text"]
                and option["recommended"] is (index == 0), "invalid picker option")
        ids.append(option["id"])
    require(payload.isascii() and not any(byte < 32 for byte in payload),
            "picker answer must fit on one ASCII line")
    require(not any(found[1] for found in re.finditer(rb'"(?:[^"\\]|\\.)*"|( )', payload)),
            "picker answer must be compact JSON")
    answer = records.decode(payload)
    require(isinstance(answer, dict) and ANSWER <= answer.keys() <= ANSWER | {"notes", "other"}
            and answer["schema"] == SCHEMA and answer["kind"] == "answer"
            and records.compact(answer["context"], sort_keys=True) == records.compact(context, sort_keys=True),
            "invalid picker answer or context")
    records.compact(answer).encode("utf-8")
    chosen = answer["chosen_option_ids"]
    require(isinstance(chosen, list) and all(option_id(value) and value in ids for value in chosen)
            and len(chosen) == len(set(chosen)), "invalid picker selections")
    require("notes" not in answer or card["notes"] and isinstance(answer["notes"], str),
            "picker notes are not allowed or invalid")
    require("other" not in answer or card["other"] and isinstance(answer["other"], str) and answer["other"],
            "picker Other is not allowed or invalid")
    count = len(chosen) + ("other" in answer)
    require(count == 1 or count > 1 and card["multi"], "invalid picker choice count")
    at = answer["at"]
    require(isinstance(at, str) and re.fullmatch(TIME, at), "invalid picker submission time")
    datetime.fromisoformat(at[:19])


def match(grill, card, message):
    with tempfile.TemporaryDirectory() as folder:
        output = Path(folder) / "answer"
        with redirect_stdout(StringIO()):
            grill.match_answer(message, output)
        payload = output.read_bytes()
    context = records.decode(message.split(b"\n", 2)[1])
    require(context["request_kind"] == records.ROUND, "expected a grill round")
    current, wording = grill.proposal(context["request_id"])
    require(current["risk"] == "ordinary", "use the manual confirmation flow for this round")
    require(f'**Picker answer {context["question_id"]}:**' not in wording,
            "reconcile the existing picker reply before retrying")
    question = next(item for item in current["questions"] if item["id"] == context["question_id"])
    validate(card, context, payload, question)
    return context, current, wording, payload


def replacement(grill, context, record, wording, payload):
    question = context["question_id"]
    settled = set(records.saved_answers(wording, record["questions"])) | {question}
    ids = [item["id"] for item in record["questions"]]
    closed = ", ".join(item for item in ids if item in settled)
    pending = ", ".join(item for item in ids if item not in settled) or "none"
    reply = f"**Picker answer {question}:**\n> {payload.decode('ascii')}\n\nSettled: {closed}. Open: {pending}.\n"
    start = re.search(rf"^## Round {context['round']}$", grill.source, re.M).end()
    following = re.search(r"^## ", grill.source[start:], re.M)
    end = start + following.start() if following else len(grill.source)
    prefix = grill.source[:end]
    padding = "" if prefix.endswith("\n\n") else "\n" if prefix.endswith("\n") else "\n\n"
    return (prefix + padding + reply + ("\n" if following else "") + grill.source[end:]).encode()


def save(grill, context, record, wording, payload):
    root = Path(records.run(["git", "rev-parse", "--show-toplevel"]).decode().rstrip("\n")).resolve()
    target = root / grill.file
    git_dir = Path(records.run(["git", "rev-parse", "--absolute-git-dir"]).decode().rstrip("\n"))
    original, updated = grill.source.encode(), replacement(grill, context, record, wording, payload)
    with (git_dir / "grill-picker.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        require(target.resolve(strict=True) == target and stat.S_ISREG(target.lstat().st_mode),
                "expected a regular grill file in the private checkout")
        before = target.read_bytes()
        require(before in (original, updated), "local grill differs from the verified saved source")
        saved = grill.comment(context["comment_id"])[3]
        require(saved["fingerprint"] == record["fingerprint"] and saved["status"] == "open"
                and context["question_id"] not in saved["answered"], "request changed before saving")
        grill.verify_current(saved, context["comment_id"])
        grill.check_head()
        if before != updated:
            fd, temp = tempfile.mkstemp(dir=target.parent, prefix=".grill-picker-")
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(updated)
                    stream.flush()
                    os.fchmod(stream.fileno(), stat.S_IMODE(target.stat().st_mode))
                    os.fsync(stream.fileno())
                require(target.read_bytes() == original, "local grill changed before saving")
                os.replace(temp, target)
            finally:
                Path(temp).unlink(missing_ok=True)
        require(target.read_bytes() == updated, "saved reply could not be read back")
    print(f"verified saved reply {context['question_id']}")


def main():
    parser = argparse.ArgumentParser(description="Save one verified picker answer in the private grill checkout.")
    parser.add_argument("private_repo")
    parser.add_argument("pr", type=int)
    parser.add_argument("grill_file")
    parser.add_argument("card", type=Path)
    parser.add_argument("message", type=Path)
    args = parser.parse_args()
    try:
        grill = records.Grill(args.private_repo, args.pr, args.grill_file)
        matched = match(grill, records.decode(args.card.read_bytes()), args.message.read_bytes())
        save(grill, *matched)
    except records.Refusal as error:
        print(f"refused: {error}", file=sys.stderr)
        return 2
    except (KeyError, IndexError, TypeError, AttributeError, ValueError, binascii.Error, RecursionError,
            subprocess.SubprocessError, OSError):
        print("refused: required data or effect could not be verified", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
