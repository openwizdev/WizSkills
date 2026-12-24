from pathlib import Path
import re
import unittest


class FrontmatterTest(unittest.TestCase):
    def test_skill_frontmatter_and_codex_interface(self):
        skill_dir = Path(__file__).resolve().parents[1]
        skill = skill_dir / "SKILL.md"
        self.assertTrue(skill.is_file(), "catches: missing wiz-hunt SKILL.md")
        text = skill.read_text(encoding="utf-8")
        self.assertRegex(
            text,
            r"\A---\nname: wiz-hunt\ndescription: [^\n]+\nmetadata:\n  version: [0-9]+\.[0-9]+\.[0-9]+\n---\n",
            "catches: frontmatter with extra keys, wrong name, or wrong version",
        )
        front, body = text.split("\n---\n", 1)
        desc_match = re.search(r"^description:\s*(.+)$", front, re.M)
        self.assertIsNotNone(desc_match, "catches: missing description in wiz-hunt frontmatter")
        desc = desc_match.group(1).strip().strip('"')
        self.assertLessEqual(len(desc), 180, "catches: wiz-hunt description exceeding 180 characters")
        self.assertNotIn("Not built yet", body, "catches: wiz-hunt still left as unavailable stub")
        self.assertIn(
            "**Source:** new, original to OpenWiz. Not adapted from Matt Pocock's skills.",
            body,
            "catches: missing original source line in wiz-hunt SKILL.md",
        )
        self.assertIn(
            "wiz-hunt: <what> · <counts> · <models>",
            body,
            "catches: missing required wiz-hunt summary line format",
        )
        self.assertIn("huntr", body, "catches: missing huntr fleet loop controller boundary")

        codex = skill_dir / "agents" / "openai.yaml"
        self.assertTrue(codex.is_file(), "catches: missing Codex agents/openai.yaml")
        yaml_text = codex.read_text(encoding="utf-8")
        self.assertRegex(
            yaml_text,
            r'\Ainterface:\n  display_name: "Wiz Hunt"\n  short_description: "[^"\n]+"\n\Z',
            "catches: invalid Codex openai.yaml interface keys",
        )
        self.assertNotIn("not available yet", yaml_text.lower(), "catches: stale stub short_description in openai.yaml")


if __name__ == "__main__":
    unittest.main()
