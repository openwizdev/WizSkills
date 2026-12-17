from pathlib import Path
import unittest


class StubTest(unittest.TestCase):
    def test_stub(self):
        """catches: an absent stub, extra metadata or instructions that start work."""
        skill = Path(__file__).resolve().parents[1] / "SKILL.md"
        self.assertTrue(skill.is_file(), "wiz-review needs SKILL.md")
        text = skill.read_text(encoding="utf-8")
        self.assertRegex(text, (
            r"\A---\nname: wiz-review\ndescription: [^\n]+\n"
            r"metadata:\n  version: 0\.1\.0\n---\n"
        ))
        body = text.split("\n---\n", 1)[1]
        self.assertEqual(body.strip(), (
            "Not built yet: say so and stop.\n\n"
            "**Source:** new, original to OpenWiz. Not adapted from Matt Pocock's skills."
        ))
