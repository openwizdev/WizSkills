from pathlib import Path
import re
import unittest


SOURCE_LINE = "**Source:** new, original to OpenWiz. Not adapted from Matt Pocock's skills."


class WizReviewFrontmatterTest(unittest.TestCase):
    def test_frontmatter_codex_source_and_safety_contract(self):
        root = Path(__file__).resolve().parents[1]
        skill = root / "SKILL.md"
        self.assertTrue(skill.is_file(), "catches: missing SKILL.md for wiz-review")
        text = skill.read_text(encoding="utf-8")
        match = re.match(
            r"\A---\nname: wiz-review\ndescription: ([^\n]+)\nmetadata:\n  version: [0-9]+\.[0-9]+\.[0-9]+\n---\n",
            text,
        )
        self.assertIsNotNone(
            match,
            "catches: frontmatter drifts from name, description, metadata.version",
        )
        raw_desc = match.group(1).strip()
        desc = raw_desc[1:-1] if len(raw_desc) >= 2 and raw_desc[0] == raw_desc[-1] and raw_desc[0] in "\"'" else raw_desc
        self.assertLessEqual(len(desc), 180, "catches: description exceeds 180 chars")
        body = text[match.end():]
        self.assertNotIn("Not built yet", body, "catches: stub placeholder left in SKILL.md")
        self.assertIn(SOURCE_LINE, body.splitlines(), "catches: missing required OpenWiz source line")
        for needle in (
            "../review-ticket/SKILL.md",
            "openwiz models list --json",
            "same-family review",
            "merge_findings.py",
            "select-reviewers",
            "filter-files",
            "post-gate",
            "preview_digest",
            "yes",
            ".env*",
            "*credentials*",
            "*token*",
            "wiz-review: <what> · <counts> · <models>",
        ):
            self.assertIn(needle, body, f"catches: SKILL.md drops required contract detail {needle!r}")

        codex_path = root / "agents" / "openai.yaml"
        self.assertTrue(codex_path.is_file(), "catches: missing agents/openai.yaml")
        codex = codex_path.read_text(encoding="utf-8")
        self.assertNotIn("not available yet", codex.lower(), "catches: stub Codex short_description left behind")
        self.assertRegex(
            codex,
            r'\Ainterface:\n  display_name: "Wiz Review"\n  short_description: "[^"\n]{10,120}"\n?\Z',
            "catches: openai.yaml carries disallowed keys or invalid format",
        )
