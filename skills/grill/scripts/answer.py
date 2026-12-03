import argparse
import binascii
from contextlib import redirect_stdout
from datetime import datetime
from io import StringIO
from pathlib import Path
import re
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
    require(payload.isascii() and not any(byte < 32 or byte == 127 for byte in payload),
            "picker answer must fit on one ASCII line")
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
    question = next(item for item in current["questions"] if item["id"] == context["question_id"])
    validate(card, context, payload, question)
    return context, current, wording, payload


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
        match(grill, records.decode(args.card.read_bytes()), args.message.read_bytes())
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
