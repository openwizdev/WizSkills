import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_records as fixtures

SCRIPT = Path(__file__).with_name("answer.py")
SCHEMA = "openwiz.grill-picker.v1"


class PickerAnswer(fixtures.Records):
    def prepare(self, source=fixtures.ROUND, request_id="round-one", **fields):
        self.target = self.root / fixtures.FILE
        self.target.parent.mkdir(parents=True, exist_ok=True)
        self.target.write_bytes(source.encode())
        self.write_state(source=self.encoded(source))
        request = self.publish(request_id)
        ctx = json.loads(Path(self.contextual(request, b"")).read_bytes().splitlines()[1])
        self.card = dict(schema=SCHEMA, kind="card", context=ctx, text="Which export?",
                         options=[dict(id="text", text="Use text.", recommended=True),
                                  dict(id="pdf", text="Use PDF.", recommended=False)],
                         multi=True, notes=True, other=True)
        self.answer = dict(schema=SCHEMA, kind="answer", context=ctx, chosen_option_ids=["pdf", "text"],
                           at="2099-01-01T00:00:05.042Z", notes="  café\t\r\n\n\u2028 ",
                           other=" α\r\n ") | fields
        self.message = self.root / "message"
        self.card_path = self.root / "card.json"
        self.request = request
        return source.encode()

    def invoke(self, payload=None):
        self.card_path.write_text(json.dumps(self.card), encoding="utf-8")
        if payload is None:
            payload = json.dumps(self.answer, separators=(",", ":")).encode()
        self.contextual(self.request, payload)
        return subprocess.run(
            [sys.executable, "-I", str(SCRIPT), fixtures.REPO, "7", fixtures.FILE,
             str(self.card_path), str(self.message)], cwd=self.root, capture_output=True,
            env=os.environ | {"FIXTURE": str(self.fixture),
                              "PATH": str(self.root) + os.pathsep + os.environ["PATH"]},
        )

    def test_existing_grill_writes_exact_answer_to_latest_round_and_keeps_other_replies(self):
        older = fixtures.ROUND + "\n**Previous reply:**\n> Prior N2 reply\n\nSettled: N2. Open: N1.\n\n"
        current = fixtures.ROUND.split("## Round 1", 1)[1]
        source = older + "## Round 2" + current + "\n**Earlier reply:**\n> Existing N1 reply\n\nSettled: N1. Open: N2.\n\n## Glossary\n\nKeep me.\n"
        original = self.prepare(source)
        other = self.target.with_name("2099-01-02-notebook.md")
        other.write_bytes(original)
        payload = json.dumps(self.answer, separators=(",", ":")).encode()
        result = self.invoke(payload)
        self.assertEqual(result.returncode, 0, result.stderr)
        saved = self.target.read_bytes()
        separator = b"\n## Glossary"
        left, right = original.split(separator)
        inserted = b"**Picker answer N2:**\n> " + payload + b"\n\nSettled: N1, N2. Open: none.\n"
        self.assertEqual(saved, left + b"\n" + inserted + separator + right)
        quoted = next(line for line in saved.splitlines() if line.startswith(b"> {"))
        self.assertEqual(json.loads(quoted[2:]), self.answer)
        self.assertEqual(other.read_bytes(), original)
        self.assertEqual(self.state()["writes"], 1)
        self.assertEqual(self.invoke(payload).returncode, 0)
        self.assertEqual(self.target.read_bytes(), saved)
        self.write_state(source=self.encoded(saved.decode()))
        advanced = self.call("advance", "81", "N1", "N2")
        self.assertEqual(advanced.returncode, 0, advanced.stderr)
        progress = json.loads(self.state()["comments"][0]["body"].splitlines()[1])
        self.assertEqual((progress["answered"], progress["status"]), (["N1", "N2"], "resolved"))
        self.assertEqual(self.invoke().returncode, 2)
        self.assertEqual(self.target.read_bytes(), saved)

    def test_incomplete_and_duplicate_request_reads_leave_file_unchanged_then_retry(self):
        original = self.prepare()
        good = self.state()["comments"]
        for comments in (None, good + [good[0] | {"id": 82}]):
            with self.subTest(comments=comments):
                self.write_state(comments=comments)
                result = self.invoke()
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(self.target.read_bytes(), original)
                self.assertEqual(self.state()["writes"], 1)
        self.write_state(comments=good)
        result = self.invoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        saved = self.target.read_bytes()
        self.assertEqual(saved.count(b"**Picker answer N2:**"), 1)
        self.assertEqual(self.invoke().returncode, 0)
        self.assertEqual(self.target.read_bytes(), saved)

    def test_malformed_answer_and_changed_working_copy_settle_nothing(self):
        original = self.prepare()
        good = json.dumps(self.answer, separators=(",", ":")).encode()
        breaks = [
            good.replace(b'"kind":"answer"', b'"kind":"answer","kind":"answer"'),
            good.replace(b'00:00:05', b'00:00:60'),
            good.replace(b'"pdf","text"', b'"pdf","pdf"'),
            good.replace(b'"pdf","text"', b'"missing"'),
            good.replace(b'"question_id":"N2"', b'"question_id":"N1"'),
            json.dumps(self.answer | {"notes": "\ud800"}).encode(),
        ]
        for payload in breaks:
            with self.subTest(payload=payload):
                self.assertEqual(self.invoke(payload).returncode, 2)
                self.assertEqual(self.target.read_bytes(), original)
        self.card["multi"] = False
        self.assertEqual(self.invoke().returncode, 2)
        self.assertEqual(self.target.read_bytes(), original)
        self.card["multi"] = True
        changed = original + b"\n## Glossary\n\nA local edit.\n"
        self.target.write_bytes(changed)
        self.assertEqual(self.invoke().returncode, 2)
        self.assertEqual(self.target.read_bytes(), changed)
        self.assertEqual(self.state()["writes"], 1)

    def test_nonordinary_rounds_go_through_manual_confirmation(self):
        for risk in ("live", "release", "publish", "unknown"):
            with self.subTest(risk=risk):
                self.write_state(comments=[], writes=0)
                source = fixtures.ROUND.replace("Risk: ordinary", f"Risk: {risk}")
                original = self.prepare(source, request_id=f"round-{risk}")
                result = self.invoke()
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(b"risk is unknown" if risk == "unknown" else b"manual confirmation", result.stderr)
                self.assertEqual(self.target.read_bytes(), original)
                self.assertEqual(self.state()["writes"], 1)


def load_tests(loader, suite, pattern):
    return unittest.TestSuite(PickerAnswer(name) for name in loader.getTestCaseNames(PickerAnswer)
                              if name not in fixtures.Records.__dict__)


if __name__ == "__main__":
    unittest.main()
