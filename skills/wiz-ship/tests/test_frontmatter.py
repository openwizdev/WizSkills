from pathlib import Path
import re
import unittest


SKILL_DIR = Path(__file__).resolve().parents[1]
SKILL_MD = SKILL_DIR / 'SKILL.md'
OPENAI_YAML = SKILL_DIR / 'agents' / 'openai.yaml'
ORIGINAL_SOURCE = (
    '**Source:** new, original to OpenWiz. '
    'Not adapted from Matt Pocock\'s skills.'
)


class WizShipMetadataTests(unittest.TestCase):
    def test_frontmatter_uses_only_allowed_keys_and_version_0_1_0(self):
        text = SKILL_MD.read_text(encoding='utf-8')
        self.assertRegex(
            text,
            r'\A---\nname: wiz-ship\ndescription: [^\n]+\nmetadata:\n  version: 0\.1\.0\n---\n',
            'catches: wiz-ship frontmatter drifting from name, description, metadata.version 0.1.0',
        )
        front = text.split('\n---\n', 1)[0].splitlines()[1:]
        desc_line = [line for line in front if line.startswith('description: ')][0]
        desc_value = desc_line.split('description: ', 1)[1].strip().strip('"').strip("'")
        self.assertLessEqual(
            len(desc_value),
            180,
            'catches: description exceeding the 180-character frontmatter limit',
        )
        self.assertNotIn(
            'not available yet',
            desc_value.lower(),
            'catches: stale stub description remaining in wiz-ship SKILL.md',
        )

    def test_skill_body_composes_existing_skills_and_enforces_safety_rules(self):
        body = SKILL_MD.read_text(encoding='utf-8').split('\n---\n', 1)[1]
        self.assertNotIn(
            'Not built yet: say so and stop.',
            body,
            'catches: stub placeholder body remaining after building wiz-ship',
        )
        self.assertIn(
            ORIGINAL_SOURCE,
            body.splitlines(),
            'catches: missing required ORIGINAL source line in wiz-ship SKILL.md',
        )
        for required in (
            '../to-spec/SKILL.md',
            '../to-tickets/SKILL.md',
            '../launch-fleet/SKILL.md',
            'fleet-check',
            'openwiz receipt',
            'yes/no',
            'tempo',
            '.env*',
            '*credentials*',
            'wiz-ship:',
        ):
            self.assertIn(
                required,
                body,
                f'catches: wiz-ship SKILL.md omitting required rule or composition reference {required!r}',
            )

    def test_openai_yaml_has_valid_codex_interface_without_stub_text(self):
        text = OPENAI_YAML.read_text(encoding='utf-8')
        lines = [line for line in text.splitlines() if line.strip()]
        self.assertEqual(
            len(lines),
            3,
            'catches: openai.yaml adding disallowed keys beyond display_name and short_description',
        )
        self.assertEqual(lines[0], 'interface:', 'catches: openai.yaml not opening with interface:')
        self.assertTrue(
            re.fullmatch(r'  display_name: "[^"]+"', lines[1]),
            'catches: malformed interface.display_name in openai.yaml',
        )
        self.assertTrue(
            re.fullmatch(r'  short_description: "[^"]+"', lines[2]),
            'catches: malformed interface.short_description in openai.yaml',
        )
        self.assertNotIn(
            'not available yet',
            text.lower(),
            'catches: stale stub wording remaining in openai.yaml',
        )


if __name__ == '__main__':
    unittest.main()
