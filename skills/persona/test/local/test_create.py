import contextlib
import errno
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "fixtures"
SKILL = HERE.parents[1] / "SKILL.md"
SLUG = "syn-quill-relay"
NAMES = ("persona.json", "theme.json")
SAMPLES = {
    "message": {"framing": "Relay ready.", "facts": "2 tasks completed. \r\n",
                "next_command": "Next: openwiz show 'sample run'\n"},
    "error": {"framing": "The relay paused.", "facts": "  Draft unreadable.\n",
              "next_command": "Next: openwiz show --json\n"},
}


def files(folder):
    return {path.name: path.read_bytes() for path in folder.iterdir()}


class Create(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        root = Path(scratch.name)
        self.draft = root / SLUG
        self.draft.mkdir()
        for name in NAMES:
            shutil.copyfile(FIXTURES / name, self.draft / name)
        self.sample_path = root / "samples.json"
        self.sample_path.write_text(json.dumps(SAMPLES), encoding="utf-8")
        self.home = root / "project"
        self.home.mkdir()
        self.saved = self.home / ".openwiz" / "personas"
        self.source = root / "openwiz"
        for fixture, relative in (
            ("check_personas.txt", "tools/personas/check_personas.py"),
            ("persona.v1.schema.json", "contracts/persona.v1.schema.json"),
            ("schema_validator.txt", "contracts/fixtures/value-meter/test_fixtures.py"),
        ):
            target = self.source / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(FIXTURES / fixture, target)

    def script(self):
        self.assertTrue(SKILL.is_file(), "The persona skill has no local preview/save flow")
        block = re.search(r"^## Verify and save\n.*?^\x60\x60\x60bash\n(.*?)^\x60\x60\x60$",
                          SKILL.read_text(encoding="utf-8"), re.M | re.S)
        self.assertIsNotNone(block, "The local flow has no callable preview/save command")
        return block[1]

    def arguments(self, operation, decision="", digest="", originality="original"):
        return [operation, str(self.source), str(self.home), str(self.draft),
                str(self.sample_path), originality, decision, digest]

    def run_entry(self, operation, **options):
        return subprocess.run(["bash", "-c", self.script(), "persona", *self.arguments(operation, **options)],
                              capture_output=True, text=True, check=False)

    def preview(self):
        result = self.run_entry("preview")
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def refuse(self, operation, message, **options):
        result = self.run_entry(operation, **options)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertEqual(result.stderr, message + "\n")

    def test_preview_then_save_writes_published_pack(self):
        preview = self.preview()
        self.assertEqual(preview["id"], "custom:" + SLUG)
        self.assertEqual(preview["samples"], SAMPLES)
        self.assertEqual(preview["persona"], json.loads((self.draft / "persona.json").read_bytes()))
        self.assertEqual(preview["theme"], json.loads((self.draft / "theme.json").read_bytes()))
        self.assertFalse(self.saved.exists())
        self.refuse("save", "Save requires the owner's explicit yes.", decision="no", digest=preview["digest"])
        self.refuse("save", "Draft changed or was not previewed. Preview it again.", decision="yes")
        self.assertFalse(self.saved.exists())
        result = self.run_entry("save", decision="yes", digest=preview["digest"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["id"], "custom:" + SLUG)
        self.assertEqual(files(self.saved / SLUG), files(self.draft))
        checked = subprocess.run([sys.executable, "-I", str(self.source / "tools/personas/check_personas.py"),
                                  str(self.saved)], capture_output=True, text=True, check=False)
        self.assertEqual((checked.returncode, checked.stdout), (0, "persona packs: 1 valid\n"))

    def test_refuses_originality_and_invalid_pack_shapes(self):
        for review, why in (
            ("trademark", "Use an original persona without a trademarked name or copied likeness."),
            ("imitation", "Use an original local voice without imitating or cloning anyone."),
            ("uncertain", "Originality is unclear. Revise the draft before previewing."),
        ):
            with self.subTest(review=review):
                self.refuse("preview", why, originality=review)
        persona = self.draft / "persona.json"
        complete = persona.read_bytes()
        for content in (
            complete.replace(b'"tone":', b'"tools": ["override"], "tone":'),
            complete.replace(b'"tone":', b'"tone": "duplicate", "tone":'),
            complete.replace(b'formant-steady', b'example-unreviewed'),
        ):
            with self.subTest(content=content):
                persona.write_bytes(content)
                self.refuse("preview", "The persona or theme failed published-format validation."
                            if b'formant-steady' in content else "Choose a reviewed original local voice.")
        self.assertFalse(self.saved.exists())

    def test_changed_draft_or_incomplete_read_cannot_save_and_retries_cleanly(self):
        original = (self.draft / "theme.json").read_bytes()
        digest = self.preview()["digest"]
        (self.draft / "theme.json").unlink()
        self.refuse("save", "Could not read or save the persona pack.", decision="yes", digest=digest)
        self.assertFalse(self.saved.exists())
        (self.draft / "theme.json").write_bytes(original + b"\n")
        self.refuse("save", "Draft changed or was not previewed. Preview it again.", decision="yes", digest=digest)
        self.assertFalse(self.saved.exists())
        new = self.preview()
        self.assertNotEqual(new["digest"], digest)
        result = self.run_entry("save", decision="yes", digest=new["digest"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(files(self.saved / SLUG), files(self.draft))

    def test_duplicate_and_partial_write_preserve_existing_pack(self):
        keep = self.saved / "existing"
        keep.mkdir(parents=True)
        (keep / "notes").write_bytes(b"already saved")
        digest = self.preview()["digest"]
        source = self.script().split("<<'PERSONA_PY'\n", 1)[1].rsplit("\nPERSONA_PY", 1)[0]
        args = self.arguments("save", decision="yes", digest=digest)
        with patch.object(sys, "argv", ["-", *args]), patch.object(os, "fsync") as sync:
            sync.side_effect = [None, OSError(errno.ENOSPC, "fixture disk full")]
            with contextlib.redirect_stderr(io.StringIO()) as error, self.assertRaises(SystemExit) as stop:
                exec(compile(source, "persona entry point", "exec"), {"__name__": "__main__"})
        self.assertEqual(stop.exception.code, 1)
        self.assertEqual(error.getvalue(), "Could not read or save the persona pack.\n")
        self.assertFalse((self.saved / SLUG).exists())
        self.assertEqual(sorted(path.name for path in self.saved.iterdir()), [".save-lock", "existing"])
        self.assertEqual(files(keep), {"notes": b"already saved"})
        result = self.run_entry("save", decision="yes", digest=digest)
        self.assertEqual(result.returncode, 0, result.stderr)
        before = files(self.saved / SLUG)
        (self.draft / "persona.json").write_bytes(before["persona.json"] + b"\n")
        altered = self.preview()["digest"]
        self.refuse("save", "A local pack already uses this id. Choose another id.",
                    decision="yes", digest=altered)
        self.assertEqual(files(self.saved / SLUG), before)
        self.assertEqual(files(keep), {"notes": b"already saved"})


if __name__ == "__main__":
    unittest.main()
