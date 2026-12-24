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
    def test_frontmatter_uses_only_allowed_keys_and_a_plain_version(self):
        text = SKILL_MD.read_text(encoding='utf-8')
        self.assertTrue(text.startswith('---\nname: wiz-ship\n'), 'catches: wiz-ship frontmatter missing or misnamed')
        self.assertRegex(text, (
            r"\A---\nname: wiz-ship\ndescription: [^\n]+\n"
            r"metadata:\n  version: [0-9]+\.[0-9]+\.[0-9]+\n---\n"
        ))
        body = text.split("\n---\n", 1)[1]
        self.assertTrue(body.strip(), 'catches: wiz-ship frontmatter with no instructions under it')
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

    def test_skill_shows_one_card_before_any_issue_writes_and_binds_consent_inputs(self):
        body = SKILL_MD.read_text(encoding='utf-8').split('\n---\n', 1)[1]
        self.assertNotIn(
            'after explicit `yes` before any issue write',
            body,
            'catches: R1 separate pre-card yes for to-spec before the single consent card',
        )
        self.assertIn(
            'proposed graph',
            body.lower(),
            'catches: R1 invoking to-tickets issue creation before showing the consent card',
        )
        card_pos = body.index('scripts/ship.py" card')
        to_tickets_pos = body.index('../to-tickets/SKILL.md')
        self.assertLess(
            card_pos,
            to_tickets_pos,
            'catches: R1 running to-tickets writes before the consent card step',
        )
        self.assertIn(
            '--plan-digest',
            body,
            'catches: R3 consent command failing to bind consent to the previewed plan',
        )
        consent_lines = [line for line in body.splitlines() if 'ship.py" consent' in line or 'ship.py consent' in line]
        self.assertEqual(len(consent_lines), 1, 'catches: R3 missing documented consent command')
        self.assertIn(
            '--host',
            consent_lines[0],
            'catches: R3 documented consent command dropping required host/state-file flags',
        )
        self.assertIn(
            '--fleet',
            consent_lines[0],
            'catches: R3 documented consent command dropping custom fleet path',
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
