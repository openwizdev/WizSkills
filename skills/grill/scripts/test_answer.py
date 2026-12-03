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
    def prepare(self, source=fixtures.ROUND, **fields):
        self.target = self.root / fixtures.FILE
        self.target.parent.mkdir(parents=True, exist_ok=True)
        self.target.write_bytes(source.encode())
        self.write_state(source=self.encoded(source))
        request = self.publish()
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
        inserted = b"**Picker answer N2:**\n> " + payload + b"\n\nSettled: N1, N2. Open: none.\n\n"
        self.assertEqual(saved, left + inserted + separator + right)
        quoted = next(line for line in saved.splitlines() if line.startswith(b"> {"))
        self.assertEqual(json.loads(quoted[2:]), self.answer)
        self.assertEqual(other.read_bytes(), original)
        self.assertEqual(self.state()["writes"], 1)
        self.assertEqual(self.invoke(payload).returncode, 0)
        self.assertEqual(self.target.read_bytes(), saved)


def load_tests(loader, suite, pattern):
    return unittest.TestSuite(PickerAnswer(name) for name in loader.getTestCaseNames(PickerAnswer)
                              if name not in fixtures.Records.__dict__)


if __name__ == "__main__":
    unittest.main()
