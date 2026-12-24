from pathlib import Path
import re
import unittest


SKILL_DIR = Path(__file__).resolve().parents[1]
SOURCE_LINE = "**Source:** new, original to OpenWiz. Not adapted from Matt Pocock's skills."


class WizCiFrontmatterTest(unittest.TestCase):
    def test_frontmatter_codex_and_composition(self):
        skill = SKILL_DIR / "SKILL.md"
        self.assertTrue(skill.is_file(), "catches: missing SKILL.md for wiz-ci")
        text = skill.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("---\nname: wiz-ci\n"), "catches: frontmatter missing or misnamed")
        self.assertRegex(text, (
            r"\A---\nname: wiz-ci\ndescription: [^\n]+\n"
            r"metadata:\n  version: [0-9]+\.[0-9]+\.[0-9]+\n---\n"
        ))
        body = text.split("\n---\n", 1)[1]
        desc = re.search(r"^description: (.+)$", text, re.M).group(1).strip().strip('"').strip("'")
        self.assertLessEqual(len(desc), 180, "catches: description exceeds 180 chars")
        self.assertNotIn("Not built yet", body, "catches: stub placeholder left in SKILL.md")
        self.assertIn(SOURCE_LINE, body.splitlines(), "catches: missing required OpenWiz source line")
        for needle in (
            "[`hill-climb`]",
            "gh run list --json",
            "--test-results",
            "evaluate --ledger",
            "--max-experiments",
            "--base <remote>/<base branch> --head <experiment branch> --ledger",
            "git fetch <remote>",
            "--checkout",
            "headRefOid",
            "What it cannot see",
            "`Push <branch> to <remote>",
            "\"runs\": [the saved attempts]",
            "never pass the gate",
            "--preview-id",
            "10%",
            "at least 3 runs",
            "identical set of tests passed",
            "draft PR",
            "`yes`",
            ".env*",
            "*credentials*",
            "wiz-ci:",
            "scripts/ci_climb.py",
        ):
            self.assertIn(needle, body, f"catches: SKILL.md drops required contract detail {needle!r}")

        codex = (SKILL_DIR / "agents/openai.yaml").read_text(encoding="utf-8")
        self.assertNotIn("not available yet", codex.lower(), "catches: stub Codex short_description left behind")
        self.assertRegex(
            codex,
            r'\Ainterface:\n  display_name: "Wiz CI"\n  short_description: "[^\n]+"\n\Z',
            "catches: openai.yaml carries disallowed keys or invalid format",
        )
