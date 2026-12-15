#!/usr/bin/env python3
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
WIZ_DIR = ROOT / 'skills' / 'wiz'
WIZ_SCRIPT = WIZ_DIR / 'scripts' / 'wiz.py'
WIZ_SKILL = WIZ_DIR / 'SKILL.md'
INSTALL_DIR = ROOT / 'skills' / 'install'
CORE_JSON = INSTALL_DIR / 'core.json'
INSTALL_SKILL = INSTALL_DIR / 'SKILL.md'
INSTALL_TEACH = INSTALL_DIR / 'teach.md'
SKILL_NAME = re.compile(r'[a-z0-9]+(?:-[a-z0-9]+)*')
EXPECTED_CORE = [
    'wiz',
    'install',
    'setup',
    'grill',
    'to-spec',
    'to-tickets',
    'launch-fleet',
    'build-ticket',
    'review-ticket',
]


def run_wiz(*args):
    return subprocess.run(
        [sys.executable, '-I', str(WIZ_SCRIPT), *args],
        capture_output=True,
        text=True,
        timeout=15,
    )


def make_fake_openwiz(directory, help_text, market_code=0, market_stdout='[]', log_path=None):
    script = directory / 'openwiz'
    body = (
        f'#!{sys.executable}\n'
        'import json, pathlib, sys\n'
        f'HELP = {help_text!r}\n'
        f'CODE = {market_code!r}\n'
        f'OUT = {market_stdout!r}\n'
        f'LOG = {str(log_path) if log_path else ""!r}\n'
        'if LOG:\n'
        '    with open(LOG, "a", encoding="utf-8") as fh:\n'
        '        fh.write(json.dumps(sys.argv[1:]) + "\\n")\n'
        'if sys.argv[1:] == ["--help"]:\n'
        '    sys.stdout.write(HELP)\n'
        '    sys.exit(0)\n'
        'if len(sys.argv) >= 4 and sys.argv[1:4] == ["market", "search", "--json"]:\n'
        '    sys.stdout.write(OUT)\n'
        '    sys.exit(CODE)\n'
        'sys.stderr.write("unexpected argv: " + repr(sys.argv[1:]) + "\\n")\n'
        'sys.exit(99)\n'
    )
    script.write_text(body, encoding='utf-8')
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script


class WizSkillTests(unittest.TestCase):

    def test_quick_fix_runs_directly_without_fleet_card_banner_or_hook(self):
        for count in (0, 1, 2):
            with self.subTest(files=count):
                proc = run_wiz('decide', '--files', str(count))
                self.assertEqual(proc.returncode, 0, proc.stderr)
                data = json.loads(proc.stdout)
                self.assertEqual(data, {
                    'mode': 'quick-fix',
                    'card': None,
                    'handoff': None,
                    'banner': False,
                    'hook': False,
                })

    def test_three_file_or_split_task_offers_fleet_card_and_launch_fleet_handoff(self):
        cases = [
            (['decide', '--files', '3'], 'about 3 tickets: run it as a fleet? yes/no'),
            (['decide', '--files', '5', '--tickets', '4'], 'about 4 tickets: run it as a fleet? yes/no'),
            (['decide', '--files', '2', '--split', '--tickets', '3'], 'about 3 tickets: run it as a fleet? yes/no'),
            (['decide', '--files', '1', '--split'], 'about 2 tickets: run it as a fleet? yes/no'),
        ]
        for argv, expected_card in cases:
            with self.subTest(argv=argv):
                proc = run_wiz(*argv)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                data = json.loads(proc.stdout)
                self.assertEqual(data, {
                    'mode': 'fleet-offer',
                    'card': expected_card,
                    'handoff': 'launch-fleet',
                    'banner': False,
                    'hook': False,
                })

    def test_decide_rejects_invalid_arguments_closed(self):
        for argv in (
            ['decide', '--files', '-1'],
            ['decide', '--files', 'abc'],
            ['decide', '--files', '3', '--tickets', '0'],
            ['decide', '--files', '3', '--tickets', '-2'],
        ):
            with self.subTest(argv=argv):
                proc = run_wiz(*argv)
                self.assertEqual(proc.returncode, 2)
                self.assertEqual(proc.stdout, '')

    def test_market_skips_silently_when_openwiz_omits_market_or_is_missing(self):
        with tempfile.TemporaryDirectory(prefix='wiz-no-market-') as tmp:
            root = Path(tmp)
            log = root / 'calls.jsonl'
            fake = make_fake_openwiz(
                root,
                'Usage: openwiz <COMMAND>\n\nCommands:\n  ls      List threads\n  fleet   Run fleet\n  help    Show help\n',
                market_code=99,
                log_path=log,
            )
            proc = run_wiz('market', '--openwiz', str(fake), '--query', 'linear sync')
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stderr, '')
            self.assertEqual(json.loads(proc.stdout), {'available': False, 'skipped': True, 'results': []})
            calls = [json.loads(line) for line in log.read_text(encoding='utf-8').splitlines()]
            self.assertEqual(calls, [['--help']])

            prose_log = root / 'prose-calls.jsonl'
            prose_dir = root / 'prose'
            prose_dir.mkdir()
            prose_fake = make_fake_openwiz(
                prose_dir,
                'Usage: openwiz <COMMAND>\nOpenWiz coordinates your market ready agents.\n\nCommands:\n  ls      List threads\n',
                market_code=99,
                log_path=prose_log,
            )
            prose_proc = run_wiz('market', '--openwiz', str(prose_fake), '--query', 'linear')
            self.assertEqual(prose_proc.returncode, 0, prose_proc.stderr)
            self.assertEqual(json.loads(prose_proc.stdout), {'available': False, 'skipped': True, 'results': []})
            prose_calls = [json.loads(line) for line in prose_log.read_text(encoding='utf-8').splitlines()]
            self.assertEqual(prose_calls, [['--help']])

            missing = run_wiz('market', '--openwiz', str(root / 'absent-openwiz'), '--query', 'linear')
            self.assertEqual(missing.returncode, 0, missing.stderr)
            self.assertEqual(missing.stderr, '')
            self.assertEqual(json.loads(missing.stdout), {'available': False, 'skipped': True, 'results': []})

    def test_market_searches_when_openwiz_lists_market_and_fails_closed_on_errors(self):
        with tempfile.TemporaryDirectory(prefix='wiz-market-') as tmp:
            root = Path(tmp)
            log = root / 'calls.jsonl'
            payload = json.dumps([{'name': 'linear-driver', 'summary': 'Synthetic driver'}])
            help_text = 'Usage: openwiz <COMMAND>\n\nCommands:\n  ls      List threads\n  market  Search the market\n'
            fake = make_fake_openwiz(root, help_text, market_code=0, market_stdout=payload, log_path=log)

            for query in ('github review', "-x 'quoted' query"):
                with self.subTest(query=query):
                    proc = run_wiz('market', '--openwiz', str(fake), '--query', query)
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                    self.assertEqual(json.loads(proc.stdout), {
                        'available': True,
                        'skipped': False,
                        'results': [{'name': 'linear-driver', 'summary': 'Synthetic driver'}],
                    })
            calls = [json.loads(line) for line in log.read_text(encoding='utf-8').splitlines()]
            self.assertEqual(calls, [
                ['--help'],
                ['market', 'search', '--json', '--', 'github review'],
                ['--help'],
                ['market', 'search', '--json', '--', "-x 'quoted' query"],
            ])

            empty = run_wiz('market', '--openwiz', str(fake), '--query', '   ')
            self.assertEqual(empty.returncode, 2)
            self.assertEqual(empty.stdout, '')

            bad_dir = root / 'bad'
            bad_dir.mkdir()
            bad_json = make_fake_openwiz(bad_dir, help_text, market_code=0, market_stdout='not-json')
            bad_proc = run_wiz('market', '--openwiz', str(bad_json), '--query', 'linear')
            self.assertNotEqual(bad_proc.returncode, 0)
            self.assertEqual(bad_proc.stdout, '')

            err_dir = root / 'err'
            err_dir.mkdir()
            err_bin = make_fake_openwiz(err_dir, help_text, market_code=5, market_stdout='{}')
            err_proc = run_wiz('market', '--openwiz', str(err_bin), '--query', 'linear')
            self.assertNotEqual(err_proc.returncode, 0)
            self.assertEqual(err_proc.stdout, '')

    def test_wiz_skill_md_and_registration_match_contract(self):
        text = WIZ_SKILL.read_text(encoding='utf-8')
        self.assertIn('\nname: wiz\n', text)
        self.assertIn("**Source:** new, original to OpenWiz. Not adapted from Matt Pocock's skills.", text)
        self.assertIn('about <N> tickets: run it as a fleet? yes/no', text)
        self.assertIn('launch-fleet', text)
        self.assertIn('openwiz market search --json', text)
        self.assertRegex(text, r'(?i)no banner')
        self.assertRegex(text, r'(?i)no hook')
        self.assertTrue((WIZ_DIR / 'agents' / 'openai.yaml').is_file())
        plugin = json.loads((ROOT / '.claude-plugin' / 'plugin.json').read_text(encoding='utf-8'))
        self.assertIn('./skills/wiz', plugin['skills'])
        self.assertIn('| [`wiz`](wiz/SKILL.md) |', (ROOT / 'skills' / 'README.md').read_text(encoding='utf-8'))
        self.assertIn('| `wiz` |', (ROOT / 'skills' / 'ask-wiz' / 'SKILL.md').read_text(encoding='utf-8'))
        for rel in ('.agents/skills/wiz', '.claude/skills/wiz'):
            link = ROOT / rel
            self.assertTrue(link.is_symlink(), rel)
            self.assertEqual(os.readlink(link), '../../skills/wiz')

    def test_core_json_matches_b1_contract_and_all_listed_skills_exist(self):
        self.assertTrue(CORE_JSON.is_file())
        self.assertFalse(CORE_JSON.is_symlink())
        data = json.loads(CORE_JSON.read_text(encoding='utf-8'))
        self.assertEqual(set(data.keys()), {'schema', 'skills'})
        self.assertEqual(data['schema'], 'openwiz.core-skills.v1')
        self.assertEqual(data['skills'], EXPECTED_CORE)
        self.assertEqual(len(set(data['skills'])), len(data['skills']))
        for name in data['skills']:
            self.assertIsNotNone(SKILL_NAME.fullmatch(name))
            self.assertTrue((ROOT / 'skills' / name / 'SKILL.md').is_file(), name)

    def test_install_skill_supports_core_set_and_default_link_with_older_build_fallback(self):
        text = INSTALL_SKILL.read_text(encoding='utf-8')
        teach = INSTALL_TEACH.read_text(encoding='utf-8')
        path_line = next(line for line in text.splitlines() if line.startswith('- **Read JSON and exit codes'))
        for token in ('~/.local/bin/openwiz', '--no-link', 'path_command', '<root>/current/openwiz'):
            self.assertIn(token, path_line)
        step4 = text[text.index('## 4. '):text.index('## 5. ')]
        for token in ('core.json', '--skill', '--all', 'not_shipped'):
            self.assertIn(token, step4)
        self.assertRegex(step4, r'(?i)older build')
        install_done = teach[teach.index('## Install done'):teach.index('## Where agents run')]
        self.assertIn('~/.local/bin/openwiz', install_done)
        self.assertIn('<path_command>', install_done)

        blocks = re.findall(r'```sh\n(.*?)```', step4, re.S)
        self.assertEqual(len(blocks), 2)
        reader_match = re.search(r"python3 -I -c '([\s\S]*?)' <private file>", blocks[0])
        self.assertIsNotNone(reader_match)
        reader_code = reader_match.group(1)

        with tempfile.TemporaryDirectory(prefix='wiz-install-reader-') as tmp:
            root = Path(tmp)
            agent_dir = root / 'agent-skills'
            src_sha = 'a' * 40
            for name in ('wiz', 'install'):
                d = agent_dir / name
                d.mkdir(parents=True)
                (d / '.openwiz-skill').write_text(f'openwiz.skill-copy.v1\n{src_sha}\n', encoding='utf-8')

            new_payload = root / 'new.json'
            new_payload.write_text(json.dumps({
                'outcome': 'partial',
                'source': src_sha,
                'skills': ['wiz', 'install'],
                'not_shipped': ['review-ticket'],
                'canonical': str(root / 'canonical'),
                'harnesses': [{'id': 'claude', 'state': 'installed', 'path': str(agent_dir), 'skipped': []}],
                'canonical_skipped': [],
            }), encoding='utf-8')
            proc_new = subprocess.run([sys.executable, '-I', '-c', reader_code, str(new_payload)],
                                      capture_output=True, text=True, check=True)
            self.assertIn('not_shipped: review-ticket', proc_new.stdout)
            self.assertIn('outcome: partial, 2 skills', proc_new.stdout)

            old_payload = root / 'old.json'
            old_payload.write_text(json.dumps({
                'outcome': 'installed',
                'source': src_sha,
                'skills': ['wiz', 'install'],
                'canonical': str(root / 'canonical'),
                'harnesses': [{'id': 'claude', 'state': 'installed', 'path': str(agent_dir), 'skipped': []}],
                'canonical_skipped': [],
            }), encoding='utf-8')
            proc_old = subprocess.run([sys.executable, '-I', '-c', reader_code, str(old_payload)],
                                      capture_output=True, text=True, check=True)
            self.assertNotIn('not_shipped:', proc_old.stdout)
            self.assertIn('outcome: installed, 2 skills', proc_old.stdout)


if __name__ == '__main__':
    unittest.main()
