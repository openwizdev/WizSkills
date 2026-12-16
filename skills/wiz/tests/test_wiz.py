#!/usr/bin/env python3
import copy
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[3]
WIZ_DIR = ROOT / 'skills' / 'wiz'
WIZ_SCRIPT = WIZ_DIR / 'scripts' / 'wiz.py'
WIZ_SKILL = WIZ_DIR / 'SKILL.md'
WIZ_AUDIT_REF = WIZ_DIR / 'references' / 'audit.md'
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


def make_fake_openwiz(
    directory,
    help_text,
    market_code=0,
    market_stdout='[]',
    log_path=None,
    agent_help=None,
    agent_help_code=0,
    help_sleep=0.0,
    market_sleep=0.0,
):
    script = directory / 'openwiz'
    body = (
        f'#!{sys.executable}\n'
        'import json, sys, time\n'
        f'HELP = {help_text!r}\n'
        f'AGENT_HELP = {agent_help!r}\n'
        f'AGENT_CODE = {agent_help_code!r}\n'
        f'HELP_SLEEP = {help_sleep!r}\n'
        f'MARKET_SLEEP = {market_sleep!r}\n'
        f'CODE = {market_code!r}\n'
        f'OUT = {market_stdout!r}\n'
        f'LOG = {str(log_path) if log_path else ""!r}\n'
        'if LOG:\n'
        '    with open(LOG, "a", encoding="utf-8") as fh:\n'
        '        fh.write(json.dumps(sys.argv[1:]) + "\\n")\n'
        'if sys.argv[1:] == ["help", "--agent"]:\n'
        '    if HELP_SLEEP:\n'
        '        time.sleep(HELP_SLEEP)\n'
        '    if AGENT_HELP is not None:\n'
        '        sys.stdout.write(AGENT_HELP)\n'
        '        sys.exit(AGENT_CODE)\n'
        '    sys.stderr.write("unknown command: help --agent\\n")\n'
        '    sys.exit(2)\n'
        'if sys.argv[1:] == ["--help"]:\n'
        '    if HELP_SLEEP:\n'
        '        time.sleep(HELP_SLEEP)\n'
        '    sys.stdout.write(HELP)\n'
        '    sys.exit(0)\n'
        'if len(sys.argv) >= 4 and sys.argv[1:4] == ["market", "search", "--json"]:\n'
        '    if MARKET_SLEEP:\n'
        '        time.sleep(MARKET_SLEEP)\n'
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
            self.assertEqual(calls, [['help', '--agent'], ['--help']])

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
            self.assertEqual(prose_calls, [['help', '--agent'], ['--help']])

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
                ['help', '--agent'],
                ['--help'],
                ['market', 'search', '--json', '--', 'github review'],
                ['help', '--agent'],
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

    def test_r1_market_probe_reads_agent_catalogue_and_openwiz_usage_layout(self):
        with self.subTest('skill-md-names-agent-catalogue'):
            self.assertIn('openwiz help --agent', WIZ_SKILL.read_text(encoding='utf-8'))
        payload = json.dumps([{'name': 'cal-sync', 'summary': 'Synthetic calendar tool'}])
        catalogue_with_market = json.dumps({
            'schema': 'openwiz.cli.v1',
            'kind': 'catalogue',
            'commands': [
                {'name': 'ls', 'argv': ['ls']},
                {'name': 'market.search', 'argv': ['market', 'search']},
            ],
        })
        catalogue_without_market = json.dumps({
            'schema': 'openwiz.cli.v1',
            'kind': 'catalogue',
            'commands': [
                {'name': 'ls', 'argv': ['ls'], 'rules': ['Does not call market search.']},
                {'name': 'help.agent', 'argv': ['help', '--agent']},
            ],
        })
        usage_with_market = (
            'openwiz: CloudRoom inventory and approved fleet actions.\n\n'
            'Usage:\n'
            '  openwiz ls [-l] [--json]\n'
            '  openwiz market search <need> [--json]\n'
            '  openwiz help --agent\n'
        )
        usage_without_market = (
            'openwiz: CloudRoom inventory and approved fleet actions.\n\n'
            'Usage:\n'
            '  openwiz ls [-l] [--json]\n'
            '  openwiz help --agent\n\n'
            'Market search is not shipped in this build.\n'
        )
        with tempfile.TemporaryDirectory(prefix='wiz-r1-') as tmp:
            root = Path(tmp)
            with self.subTest('agent-catalogue-present'):
                d = root / 'cat-yes'
                d.mkdir()
                log = d / 'calls.jsonl'
                fake = make_fake_openwiz(
                    d, usage_without_market, market_code=0, market_stdout=payload,
                    log_path=log, agent_help=catalogue_with_market,
                )
                proc = run_wiz('market', '--openwiz', str(fake), '--query', 'calendar sync')
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(json.loads(proc.stdout), {
                    'available': True,
                    'skipped': False,
                    'results': [{'name': 'cal-sync', 'summary': 'Synthetic calendar tool'}],
                })
                calls = [json.loads(line) for line in log.read_text(encoding='utf-8').splitlines()]
                self.assertEqual(calls, [
                    ['help', '--agent'],
                    ['market', 'search', '--json', '--', 'calendar sync'],
                ])

            with self.subTest('agent-catalogue-absent-skips-without-fallback'):
                d = root / 'cat-no'
                d.mkdir()
                log = d / 'calls.jsonl'
                fake = make_fake_openwiz(
                    d, usage_with_market, market_code=99,
                    log_path=log, agent_help=catalogue_without_market,
                )
                proc = run_wiz('market', '--openwiz', str(fake), '--query', 'calendar sync')
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(json.loads(proc.stdout), {'available': False, 'skipped': True, 'results': []})
                calls = [json.loads(line) for line in log.read_text(encoding='utf-8').splitlines()]
                self.assertEqual(calls, [['help', '--agent']])

            with self.subTest('usage-layout-present-fallback'):
                d = root / 'usage-yes'
                d.mkdir()
                log = d / 'calls.jsonl'
                fake = make_fake_openwiz(
                    d, usage_with_market, market_code=0, market_stdout=payload, log_path=log,
                )
                proc = run_wiz('market', '--openwiz', str(fake), '--query', 'calendar sync')
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(json.loads(proc.stdout), {
                    'available': True,
                    'skipped': False,
                    'results': [{'name': 'cal-sync', 'summary': 'Synthetic calendar tool'}],
                })
                calls = [json.loads(line) for line in log.read_text(encoding='utf-8').splitlines()]
                self.assertEqual(calls, [
                    ['help', '--agent'],
                    ['--help'],
                    ['market', 'search', '--json', '--', 'calendar sync'],
                ])

            with self.subTest('usage-layout-absent-fallback'):
                d = root / 'usage-no'
                d.mkdir()
                log = d / 'calls.jsonl'
                fake = make_fake_openwiz(d, usage_without_market, market_code=99, log_path=log)
                proc = run_wiz('market', '--openwiz', str(fake), '--query', 'calendar sync')
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(json.loads(proc.stdout), {'available': False, 'skipped': True, 'results': []})
                calls = [json.loads(line) for line in log.read_text(encoding='utf-8').splitlines()]
                self.assertEqual(calls, [['help', '--agent'], ['--help']])

    def test_r2_install_step4_treats_not_shipped_as_partial_not_done_with_recovery(self):
        text = INSTALL_SKILL.read_text(encoding='utf-8')
        step4 = text[text.index('## 4. '):text.index('## 5. ')]
        prose_line = next(line for line in step4.splitlines() if line.startswith('`<private file>`'))
        done_line = next(line for line in step4.splitlines() if line.startswith('Done when '))

        with self.subTest('step4-prose-checks-not-shipped'):
            self.assertRegex(prose_line, r'no `not_shipped:`')
            self.assertRegex(prose_line, r'A `not_shipped:` line')
            self.assertRegex(prose_line, r'(?i)partial.*not complete|not announce')
            self.assertRegex(prose_line, r'(?i)update|upgrade|release build')
        with self.subTest('step4-done-when-checks-not-shipped'):
            self.assertRegex(done_line, r'not_shipped:')
            self.assertRegex(done_line, r'(?i)partial')

        blocks = re.findall(r'```sh\n(.*?)```', step4, re.S)
        reader_code = re.search(r"python3 -I -c '([\s\S]*?)' <private file>", blocks[0]).group(1)
        with tempfile.TemporaryDirectory(prefix='wiz-r2-partial-') as tmp:
            root = Path(tmp)
            codex_dir = root / 'codex-skills'
            src_sha = 'b' * 40
            shipped = [s for s in EXPECTED_CORE if s != 'wiz']
            for name in shipped:
                d = codex_dir / name
                d.mkdir(parents=True)
                (d / '.openwiz-skill').write_text(f'openwiz.skill-copy.v1\n{src_sha}\n', encoding='utf-8')
            payload = root / 'b1-missing-wiz.json'
            payload.write_text(json.dumps({
                'schema': 'openwiz.skills-install.v1',
                'outcome': 'partial',
                'source': src_sha,
                'skills': shipped,
                'not_shipped': ['wiz'],
                'canonical': str(root / 'canonical'),
                'harnesses': [{'id': 'codex', 'state': 'installed', 'path': str(codex_dir), 'skipped': []}],
                'canonical_skipped': [],
            }), encoding='utf-8')
            proc = subprocess.run([sys.executable, '-I', '-c', reader_code, str(payload)],
                                  capture_output=True, text=True, check=True)
            self.assertIn(f'installed: codex {codex_dir}', proc.stdout)
            self.assertIn('not_shipped: wiz', proc.stdout)
            self.assertIn('outcome: partial, 8 skills', proc.stdout)
            self.assertNotIn('missing:', proc.stdout)

    def test_r3_market_search_budget_exceeds_60s_while_help_probe_stays_short(self):
        spec = importlib.util.spec_from_file_location('wiz_module', WIZ_SCRIPT)
        wiz_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(wiz_mod)
        with self.subTest('default-timeouts'):
            self.assertGreaterEqual(getattr(wiz_mod, 'DEFAULT_SEARCH_TIMEOUT', 0), 75)
            self.assertGreater(getattr(wiz_mod, 'DEFAULT_HELP_TIMEOUT', 0), 0)
            self.assertLessEqual(getattr(wiz_mod, 'DEFAULT_HELP_TIMEOUT', 999), 15)

        catalogue = json.dumps({
            'schema': 'openwiz.cli.v1',
            'kind': 'catalogue',
            'commands': [{'name': 'market.search', 'argv': ['market', 'search']}],
        })
        payload = json.dumps([{'name': 'cal-sync', 'summary': 'Synthetic calendar tool'}])
        with tempfile.TemporaryDirectory(prefix='wiz-r3-') as tmp:
            root = Path(tmp)
            with self.subTest('search-exceeds-help-timeout-under-default-search-budget'):
                d = root / 'slow-search'
                d.mkdir()
                fake = make_fake_openwiz(
                    d, '', market_code=0, market_stdout=payload,
                    agent_help=catalogue, market_sleep=0.5,
                )
                proc = run_wiz(
                    'market', '--openwiz', str(fake), '--query', 'calendar sync',
                    '--help-timeout', '0.25',
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(json.loads(proc.stdout), {
                    'available': True,
                    'skipped': False,
                    'results': [{'name': 'cal-sync', 'summary': 'Synthetic calendar tool'}],
                })

            with self.subTest('hung-help-probe-uses-short-help-timeout-and-skips'):
                d = root / 'hung-help'
                d.mkdir()
                fake = make_fake_openwiz(
                    d, '', market_code=0, market_stdout=payload,
                    agent_help=catalogue, help_sleep=2.5,
                )
                started = time.monotonic()
                proc = run_wiz(
                    'market', '--openwiz', str(fake), '--query', 'calendar sync',
                    '--help-timeout', '0.2', '--timeout', '5',
                )
                elapsed = time.monotonic() - started
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertLess(elapsed, 1.5)
                self.assertEqual(json.loads(proc.stdout), {'available': False, 'skipped': True, 'results': []})

            with self.subTest('hung-search-fails-closed-on-search-timeout'):
                d = root / 'hung-search'
                d.mkdir()
                fake = make_fake_openwiz(
                    d, '', market_code=0, market_stdout=payload,
                    agent_help=catalogue, market_sleep=2.5,
                )
                proc = run_wiz(
                    'market', '--openwiz', str(fake), '--query', 'calendar sync',
                    '--help-timeout', '1', '--timeout', '0.2',
                )
                self.assertEqual(proc.returncode, 1)
                self.assertEqual(proc.stdout, '')
                self.assertIn('timed out', proc.stderr)

            with self.subTest('invalid-timeouts-rejected-closed'):
                for flag in ('--timeout', '--help-timeout'):
                    for bad in ('0', '-1', 'nan', 'inf'):
                        proc = run_wiz('market', '--openwiz', str(root / 'absent'), '--query', 'x', flag, bad)
                        self.assertEqual(proc.returncode, 2, (flag, bad, proc.stderr))
                        self.assertEqual(proc.stdout, '')


AUDIT_BANNED_PHRASES = (
    'vs', 'vs.', 'versus', 'saved vs', 'compared to', 'compared with',
    'single agent', 'single-agent', 'baseline', 'counterfactual',
    'faster than', 'cheaper than', 'better than', 'instead of a',
)

AUDIT_SEND_PATTERNS = (
    r'\bcurl\b', r'\bwget\b', r'\burllib\b', r'\bhttp\.client\b',
    r'\brequests\b', r'\bsocket\b', r'\bgh\s+(?:api|issue|pr)\b',
)

AUDIT_COMPLETE_FIXTURE = {
    'schema': 'openwiz.audit.v1',
    'kind': 'report',
    'measured_at': '2026-12-15T12:00:00Z',
    'scope': 'this-machine',
    'sent': False,
    'sections': {
        'context_trimmed': {
            'state': 'measured',
            'value': 2100,
            'unit': 'tokens',
            'method': 'utf8-bytes-div-4-ceil',
            'label': 'estimate',
            'source': 'context-apply-records',
            'applied': [
                {'agent': 'claude-code', 'applied_at': '2026-12-10T09:30:00Z', 'before': 9000, 'after': 7400},
                {'agent': 'claude-code', 'applied_at': '2026-12-12T16:05:00Z', 'before': 7400, 'after': 6900},
            ],
        },
        'usage': {
            'state': 'measured',
            'value': 9,
            'unit': 'readings',
            'method': 'usage-history-14d',
            'source': 'usage-history',
            'window': {'days': 14, 'from': '2026-12-01T12:00:00Z', 'to': '2026-12-15T12:00:00Z'},
            'lanes': [
                {'lane': 'local:claude:demo', 'readings': 6, 'windows': [
                    {'label': '5h', 'readings': 6, 'latest_used_percent': 12, 'max_used_percent': 71,
                     'last_checked_at': '2026-12-15T11:00:00Z'},
                    {'label': 'weekly', 'readings': 4, 'latest_used_percent': 30, 'max_used_percent': 30,
                     'last_checked_at': '2026-12-15T11:00:00Z'},
                ]},
                {'lane': 'local:codex:demo', 'readings': 3, 'windows': [
                    {'label': 'weekly', 'readings': 3, 'latest_used_percent': 0, 'max_used_percent': 40.5,
                     'last_checked_at': '2026-12-14T08:00:00Z'},
                ]},
            ],
        },
        'waste_avoided': {
            'state': 'measured',
            'value': 4,
            'unit': 'events',
            'method': 'receipt-event-count',
            'source': 'fleet-receipts',
            'receipts': 2,
            'counts': {'duplicate_starts': 1, 'unapproved_agents': 0, 'left_running': 0, 'caught_before_merge': 3},
        },
        'spend': {
            'state': 'measured',
            'value': 1234.5,
            'unit': 'credits',
            'method': 'metered-cost-sum',
            'source': 'fleet-cost-records',
            'metered_count': 2,
            'unmetered_count': 1,
            'tickets': [
                {'repository': 'example-org/example-repo', 'ticket': 11, 'state': 'metered', 'credits': 1000, 'reason': None},
                {'repository': 'example-org/example-repo', 'ticket': 12, 'state': 'metered', 'credits': 234.5, 'reason': None},
                {'repository': 'example-org/example-repo', 'ticket': 13, 'state': 'unmetered', 'credits': None, 'reason': 'no-cost-record'},
            ],
        },
    },
    'footer': 'Measured on this machine. Nothing was sent.',
}

AUDIT_ALL_UNKNOWN_FIXTURE = {
    'schema': 'openwiz.audit.v1',
    'kind': 'report',
    'measured_at': '2026-12-15T12:00:00Z',
    'scope': 'this-machine',
    'sent': False,
    'sections': {
        'context_trimmed': {'state': 'unknown', 'reason': 'no-before-state'},
        'usage': {'state': 'unknown', 'reason': 'no-records'},
        'waste_avoided': {'state': 'unknown', 'reason': 'incomplete-read'},
        'spend': {'state': 'unknown', 'reason': 'unmetered'},
    },
    'footer': 'Measured on this machine. Nothing was sent.',
}


def banned_phrases_in(text):
    found = []
    for phrase in AUDIT_BANNED_PHRASES:
        end = r'(?!\w)' if phrase[-1].isalnum() else r'(?=$|\s|[,.;:!?)\]])'
        if re.search(r'(?i)(?<!\w)' + re.escape(phrase) + end, text):
            found.append(phrase)
    return found


def catches(reason):
    def mark(fn):
        fn.catches = reason
        return fn
    return mark


def make_fake_audit_openwiz(
    directory,
    help_text,
    audit_code=0,
    audit_stdout='{}',
    log_path=None,
    agent_help=None,
    agent_help_code=0,
    help_sleep=0.0,
    audit_sleep=0.0,
):
    script = directory / 'openwiz'
    body = (
        f'#!{sys.executable}\n'
        'import json, sys, time\n'
        f'HELP = {help_text!r}\n'
        f'AGENT_HELP = {agent_help!r}\n'
        f'AGENT_CODE = {agent_help_code!r}\n'
        f'HELP_SLEEP = {help_sleep!r}\n'
        f'AUDIT_SLEEP = {audit_sleep!r}\n'
        f'CODE = {audit_code!r}\n'
        f'OUT = {audit_stdout!r}\n'
        f'LOG = {str(log_path) if log_path else ""!r}\n'
        'if LOG:\n'
        '    with open(LOG, "a", encoding="utf-8") as fh:\n'
        '        fh.write(json.dumps(sys.argv[1:]) + "\\n")\n'
        'if sys.argv[1:] == ["help", "--agent"]:\n'
        '    if HELP_SLEEP:\n'
        '        time.sleep(HELP_SLEEP)\n'
        '    if AGENT_HELP is not None:\n'
        '        sys.stdout.write(AGENT_HELP)\n'
        '        sys.exit(AGENT_CODE)\n'
        '    sys.stderr.write("unknown command: help --agent\\n")\n'
        '    sys.exit(2)\n'
        'if sys.argv[1:] == ["--help"]:\n'
        '    if HELP_SLEEP:\n'
        '        time.sleep(HELP_SLEEP)\n'
        '    sys.stdout.write(HELP)\n'
        '    sys.exit(0)\n'
        'if sys.argv[1:] == ["audit", "--json"]:\n'
        '    if AUDIT_SLEEP:\n'
        '        time.sleep(AUDIT_SLEEP)\n'
        '    sys.stdout.write(OUT)\n'
        '    sys.exit(CODE)\n'
        'sys.stderr.write("unexpected argv: " + repr(sys.argv[1:]) + "\\n")\n'
        'sys.exit(99)\n'
    )
    script.write_text(body, encoding='utf-8')
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script


class AuditRouteTests(unittest.TestCase):

    def run_audit_route(self, path_prefix=None, omit_openwiz=False, extra_args=(), cwd=None):
        self.assertTrue(WIZ_AUDIT_REF.is_file(), 'skills/wiz/references/audit.md is missing')
        blocks = re.findall(r'```sh\n(.*?)```', WIZ_AUDIT_REF.read_text(encoding='utf-8'), re.S)
        self.assertEqual(len(blocks), 1, 'expected one runnable sh block in skills/wiz/references/audit.md')
        env = {'PATH': os.environ.get('PATH', '/usr/bin:/bin')}
        if omit_openwiz:
            kept = [p for p in env['PATH'].split(os.pathsep) if p and not (Path(p) / 'openwiz').exists()]
            env['PATH'] = os.pathsep.join(kept)
        if path_prefix is not None:
            env['PATH'] = str(path_prefix) + os.pathsep + env['PATH']
        argv = ['sh', '-eu', '-s', '--', *extra_args] if extra_args else ['sh', '-eu']
        return subprocess.run(argv, input=blocks[0], env=env, cwd=cwd, capture_output=True, text=True, timeout=15)

    @catches('catches: missing /wiz audit route line in SKILL.md, missing references/audit.md, comparison claims, or a send step')
    def test_wiz_skill_routes_audit_to_reference_without_comparison_or_send(self):
        skill_text = WIZ_SKILL.read_text(encoding='utf-8')
        self.assertRegex(skill_text, r'(?m)/wiz audit.*references/audit\.md')
        self.assertTrue(WIZ_AUDIT_REF.is_file(), 'skills/wiz/references/audit.md must exist')
        ref_text = WIZ_AUDIT_REF.read_text(encoding='utf-8')
        for token in (
            'openwiz help --agent',
            'openwiz --help',
            'openwiz audit --json',
            'contracts/audit.v1.md',
            'Measured on this machine. Nothing was sent.',
            'method',
            'source',
            'unknown',
        ):
            self.assertIn(token, ref_text)
        self.assertEqual(banned_phrases_in(ref_text), [], 'comparison phrase found in audit.md')
        for pat in AUDIT_SEND_PATTERNS:
            self.assertIsNone(re.search(pat, ref_text), f'unexpected network/send pattern {pat} in audit.md')

    @catches('catches: /wiz audit dropping method/source labels, rounding numbers up, or skipping the help gate on the complete fixture')
    def test_audit_complete_fixture_quotes_every_number_with_method_and_source(self):
        catalogue = json.dumps({
            'schema': 'openwiz.cli.v1',
            'kind': 'catalogue',
            'commands': [{'name': 'ls', 'argv': ['ls']}, {'name': 'audit', 'argv': ['audit']}],
        })
        help_usage = (
            'openwiz: CloudRoom inventory and approved fleet actions.\n\n'
            'Usage:\n'
            '  openwiz ls [-l] [--json]\n'
            '  openwiz audit [--json]\n'
        )
        help_commands = 'Usage: openwiz <COMMAND>\n\nCommands:\n  ls     List threads\n  audit  Local audit\n'
        payload = json.dumps(AUDIT_COMPLETE_FIXTURE)
        reordered = copy.deepcopy(AUDIT_COMPLETE_FIXTURE)
        reordered['sections'] = {k: reordered['sections'][k] for k in sorted(reordered['sections'])}
        reordered['sections']['usage']['window']['days'] = 14.0
        with tempfile.TemporaryDirectory(prefix='wiz-audit-complete-') as tmp:
            root = Path(tmp)
            cases = [
                ('agent-catalogue', catalogue, '', payload, [['help', '--agent'], ['audit', '--json']]),
                ('help-usage-fallback', None, help_usage, payload, [['help', '--agent'], ['--help'], ['audit', '--json']]),
                ('help commands space', None, help_commands, json.dumps(reordered),
                 [['help', '--agent'], ['--help'], ['audit', '--json']]),
            ]
            for name, agent_help, help_text, out_json, expected_calls in cases:
                with self.subTest(case=name):
                    d = root / name
                    d.mkdir()
                    log = d / 'calls.jsonl'
                    make_fake_audit_openwiz(d, help_text, audit_code=0, audit_stdout=out_json,
                                            log_path=log, agent_help=agent_help)
                    proc = self.run_audit_route(path_prefix=d)
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                    self.assertEqual(proc.stderr, '')
                    calls = [json.loads(line) for line in log.read_text(encoding='utf-8').splitlines()]
                    self.assertEqual(calls, expected_calls)
                    out = proc.stdout
                    for needle in (
                        'Context trimmed:', '2100 tokens', 'estimate', 'utf8-bytes-div-4-ceil', 'context-apply-records',
                        'Usage:', '9 readings', '14 days', 'usage-history-14d', 'usage-history',
                        'local:claude:demo', '12%', '71%', '30%', 'local:codex:demo', '0%', '40.5%',
                        'Waste avoided:', '4 events', '2 receipts', 'duplicate starts: 1',
                        'unapproved agents: 0', 'left running: 0', 'caught before merge: 3',
                        'receipt-event-count', 'fleet-receipts',
                        'Spend:', '1234.5 credits', '2 metered tickets', '1 unmetered ticket',
                        'metered-cost-sum', 'fleet-cost-records',
                    ):
                        self.assertIn(needle, out)
                    self.assertNotIn('1235', out)
                    self.assertNotIn('41%', out)
                    positions = [out.index(h) for h in ('Context trimmed:', 'Usage:', 'Waste avoided:', 'Spend:')]
                    self.assertEqual(positions, sorted(positions))
                    self.assertEqual(out.splitlines()[-1], 'Measured on this machine. Nothing was sent.')
                    self.assertEqual(banned_phrases_in(out), [])

    @catches('catches: /wiz audit showing unknown sections as 0, dropping their reasons, or estimating missing values')
    def test_audit_all_unknown_fixture_shows_reasons_and_never_zero(self):
        catalogue = json.dumps({
            'schema': 'openwiz.cli.v1',
            'kind': 'catalogue',
            'commands': [{'name': 'audit', 'argv': ['audit']}],
        })
        payload = json.dumps(AUDIT_ALL_UNKNOWN_FIXTURE)
        with tempfile.TemporaryDirectory(prefix='wiz-audit-unknown-') as tmp:
            root = Path(tmp)
            make_fake_audit_openwiz(root, '', audit_code=0, audit_stdout=payload, agent_help=catalogue)
            proc = self.run_audit_route(path_prefix=root)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stderr, '')
            out = proc.stdout
            self.assertNotIn('0', out)
            for section, reason in (
                ('Context trimmed:', 'no-before-state'),
                ('Usage:', 'no-records'),
                ('Waste avoided:', 'incomplete-read'),
                ('Spend:', 'unmetered'),
            ):
                line = next((ln for ln in out.splitlines() if ln.startswith(section)), None)
                self.assertIsNotNone(line, f'missing section line for {section}')
                self.assertIn('unknown', line)
                self.assertIn(reason, line)
            self.assertEqual(out.splitlines()[-1], 'Measured on this machine. Nothing was sent.')
            self.assertEqual(banned_phrases_in(out), [])

    @catches('catches: /wiz audit invoking openwiz audit or fabricating an estimate when audit is not listed or openwiz is missing')
    def test_audit_unavailable_says_not_available_and_runs_nothing_else(self):
        catalogue_without = json.dumps({
            'schema': 'openwiz.cli.v1',
            'kind': 'catalogue',
            'commands': [{'name': 'ls', 'argv': ['ls'], 'rules': ['Does not call audit.']}],
        })
        help_with_audit = 'Usage:\n  openwiz audit [--json]\n'
        help_without = 'Usage: openwiz <COMMAND>\n\nCommands:\n  ls      List threads\n'
        help_prose_only = (
            'Usage: openwiz <COMMAND>\n'
            'Audit is not shipped in this build.\n\n'
            'Commands:\n  ls      List threads\n'
        )
        with tempfile.TemporaryDirectory(prefix='wiz-audit-unavail-') as tmp:
            root = Path(tmp)
            cases = [
                ('cat-omits', catalogue_without, help_with_audit, [['help', '--agent']]),
                ('help-omits', None, help_without, [['help', '--agent'], ['--help']]),
                ('help-prose-only', None, help_prose_only, [['help', '--agent'], ['--help']]),
            ]
            for name, agent_help, help_text, expected_calls in cases:
                with self.subTest(case=name):
                    d = root / name
                    d.mkdir()
                    log = d / 'calls.jsonl'
                    make_fake_audit_openwiz(d, help_text, audit_code=99, audit_stdout='{}',
                                            log_path=log, agent_help=agent_help)
                    proc = self.run_audit_route(path_prefix=d)
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                    self.assertEqual(proc.stderr, '')
                    self.assertRegex(proc.stdout, r'(?i)not available')
                    self.assertNotIn('Context trimmed:', proc.stdout)
                    calls = [json.loads(line) for line in log.read_text(encoding='utf-8').splitlines()]
                    self.assertEqual(calls, expected_calls)

            with self.subTest(case='openwiz-missing'):
                proc = self.run_audit_route(omit_openwiz=True)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(proc.stderr, '')
                self.assertRegex(proc.stdout, r'(?i)not available')

            with self.subTest(case='hung-help-probe-times-out-and-says-not-available'):
                d = root / 'hung-help'
                d.mkdir()
                catalogue_with = json.dumps({'schema': 'openwiz.cli.v1', 'kind': 'catalogue',
                                             'commands': [{'name': 'audit', 'argv': ['audit']}]})
                make_fake_audit_openwiz(d, '', audit_code=99, agent_help=catalogue_with, help_sleep=2.0)
                started = time.monotonic()
                proc = self.run_audit_route(path_prefix=d, extra_args=('--help-timeout', '0.2', '--timeout', '5'))
                self.assertLess(time.monotonic() - started, 1.5)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(proc.stderr, '')
                self.assertRegex(proc.stdout, r'(?i)not available')

    @catches('catches: /wiz audit exiting 0 on audit errors, accepting malformed/sent reports, timing out silently, or mutating local files on retry')
    def test_audit_fails_closed_on_command_errors_and_malformed_reports(self):
        catalogue = json.dumps({
            'schema': 'openwiz.cli.v1',
            'kind': 'catalogue',
            'commands': [{'name': 'audit', 'argv': ['audit']}],
        })

        def mutated(fn):
            doc = copy.deepcopy(AUDIT_COMPLETE_FIXTURE)
            fn(doc)
            return json.dumps(doc)

        bad_cases = [
            ('nonzero-exit', 5, json.dumps(AUDIT_COMPLETE_FIXTURE)),
            ('empty-stdout', 0, ''),
            ('invalid-json', 0, 'not-json'),
            ('duplicate-key', 0, json.dumps(AUDIT_ALL_UNKNOWN_FIXTURE).replace(
                '"sent": false', '"sent": false, "sent": false')),
            ('non-finite', 0, json.dumps(AUDIT_COMPLETE_FIXTURE).replace('1234.5', 'NaN')),
            ('overflowed-number', 0, json.dumps(AUDIT_COMPLETE_FIXTURE).replace('1234.5', '1e400')),
            ('sent-true', 0, mutated(lambda d: d.__setitem__('sent', True))),
            ('missing-method', 0, mutated(lambda d: d['sections']['spend'].pop('method'))),
            ('missing-source', 0, mutated(lambda d: d['sections']['usage'].pop('source'))),
            ('unknown-with-value', 0, mutated(lambda d: d['sections'].__setitem__(
                'spend', {'state': 'unknown', 'reason': 'unmetered', 'value': 0}))),
            ('unknown-without-reason', 0, mutated(lambda d: d['sections'].__setitem__(
                'usage', {'state': 'unknown'}))),
            ('mismatched-waste-total', 0, mutated(lambda d: d['sections']['waste_avoided'].__setitem__('value', 99))),
        ]
        with tempfile.TemporaryDirectory(prefix='wiz-audit-errors-') as tmp:
            root = Path(tmp)
            for name, code, out_text in bad_cases:
                with self.subTest(case=name):
                    d = root / name
                    d.mkdir()
                    make_fake_audit_openwiz(d, '', audit_code=code, audit_stdout=out_text, agent_help=catalogue)
                    proc = self.run_audit_route(path_prefix=d)
                    self.assertNotEqual(proc.returncode, 0, f'{name} unexpectedly succeeded')
                    self.assertEqual(proc.stdout, '', f'{name} leaked stdout on error')
                    self.assertTrue(proc.stderr.strip(), f'{name} wrote no diagnostic to stderr')

            with self.subTest(case='failed-read-preserves-local-data-and-retry-succeeds'):
                d = root / 'retry-safe'
                d.mkdir()
                saved = d / 'existing-record.json'
                saved.write_text('{"keep":true}\n', encoding='utf-8')
                make_fake_audit_openwiz(d, '', audit_code=2, audit_stdout='', agent_help=catalogue)
                failed = self.run_audit_route(path_prefix=d, cwd=d)
                self.assertEqual(failed.returncode, 1)
                self.assertEqual(failed.stdout, '')
                self.assertEqual(saved.read_text(encoding='utf-8'), '{"keep":true}\n')
                make_fake_audit_openwiz(d, '', audit_code=0, audit_stdout=json.dumps(AUDIT_COMPLETE_FIXTURE), agent_help=catalogue)
                retried = self.run_audit_route(path_prefix=d, cwd=d)
                self.assertEqual(retried.returncode, 0, retried.stderr)
                self.assertEqual(saved.read_text(encoding='utf-8'), '{"keep":true}\n')
                self.assertIn('Spend: 1234.5 credits', retried.stdout)

            with self.subTest(case='hung-audit-fails-closed-on-timeout'):
                d = root / 'hung-audit'
                d.mkdir()
                make_fake_audit_openwiz(d, '', audit_code=0, audit_stdout=json.dumps(AUDIT_COMPLETE_FIXTURE),
                                        agent_help=catalogue, audit_sleep=2.0)
                proc = self.run_audit_route(path_prefix=d, extra_args=('--help-timeout', '1', '--timeout', '0.2'))
                self.assertEqual(proc.returncode, 1)
                self.assertEqual(proc.stdout, '')
                self.assertIn('timed out', proc.stderr)

            with self.subTest(case='invalid-timeouts-rejected-closed'):
                for flag in ('--timeout', '--help-timeout'):
                    for bad in ('0', '-1', 'nan', 'inf'):
                        proc = self.run_audit_route(omit_openwiz=True, extra_args=(flag, bad))
                        self.assertEqual(proc.returncode, 2, (flag, bad, proc.stderr))
                        self.assertEqual(proc.stdout, '')

            with self.subTest(case='measured-zero-boundary-allowed'):
                d = root / 'measured-zero'
                d.mkdir()
                zero_doc = copy.deepcopy(AUDIT_COMPLETE_FIXTURE)
                zero_doc['sections']['context_trimmed']['value'] = 0
                zero_doc['sections']['context_trimmed']['applied'] = [
                    {'agent': 'codex', 'applied_at': '2026-12-10T09:30:00Z', 'before': 5000, 'after': 5000},
                ]
                make_fake_audit_openwiz(d, '', audit_code=0, audit_stdout=json.dumps(zero_doc), agent_help=catalogue)
                proc = self.run_audit_route(path_prefix=d)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertIn('Context trimmed: 0 tokens (estimate)', proc.stdout)
                self.assertIn('utf8-bytes-div-4-ceil', proc.stdout)
                self.assertIn('context-apply-records', proc.stdout)

    @catches('catches: /wiz audit rejecting schema-valid spaced window labels or long lane IDs, or accepting invalid lane/window syntax')
    def test_audit_validates_usage_lane_and_window_label_rules(self):
        catalogue = json.dumps({
            'schema': 'openwiz.cli.v1',
            'kind': 'catalogue',
            'commands': [{'name': 'audit', 'argv': ['audit']}],
        })
        long_lane_74 = 'local-driver-one:claude.code.profile.segment.alpha.beta.gamma:demo-lane-01'
        long_lane_120 = (
            'local-driver-one:seg.one.two.three.four.five.six.seven.eight.nine.ten.eleven.twelve.abc:'
            'demo-lane-profile-00000000000001'
        )
        long_lane_121 = (
            'local-driver-one:seg.one.two.three.four.five.six.seven.eight.nine.ten.eleven.twelve.abcx:'
            'demo-lane-profile-00000000000001'
        )
        win_32 = '5 hour rolling usage window 0001'
        win_33 = '5 hour rolling usage window 00001'

        def with_usage(lane_val=None, win_val=None):
            doc = copy.deepcopy(AUDIT_COMPLETE_FIXTURE)
            if lane_val is not None:
                doc['sections']['usage']['lanes'][0]['lane'] = lane_val
            if win_val is not None:
                doc['sections']['usage']['lanes'][0]['windows'][0]['label'] = win_val
            return json.dumps(doc)

        with tempfile.TemporaryDirectory(prefix='wiz-audit-labels-') as tmp:
            root = Path(tmp)
            for name, payload, expected in (
                ('window-with-space', with_usage(win_val='5 hour'), '5 hour: latest 12%, max 71%'),
                ('window-32-chars', with_usage(win_val=win_32), f'{win_32}: latest 12%, max 71%'),
                ('lane-74-chars', with_usage(lane_val=long_lane_74), f'  {long_lane_74}: 6 readings'),
                ('lane-120-chars', with_usage(lane_val=long_lane_120), f'  {long_lane_120}: 6 readings'),
            ):
                with self.subTest(valid=name):
                    d = root / name
                    d.mkdir()
                    make_fake_audit_openwiz(d, '', audit_code=0, audit_stdout=payload, agent_help=catalogue)
                    proc = self.run_audit_route(path_prefix=d)
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                    self.assertEqual(proc.stderr, '')
                    self.assertIn(expected, proc.stdout)

            for name, payload in (
                ('lane-121-chars', with_usage(lane_val=long_lane_121)),
                ('lane-no-colons', with_usage(lane_val='local_claude_demo')),
                ('lane-upper-driver', with_usage(lane_val='Local:claude:demo')),
                ('lane-33-char-suffix', with_usage(lane_val='local:claude:' + 'a' * 33)),
                ('window-33-chars', with_usage(win_val=win_33)),
                ('window-with-colon', with_usage(win_val='5h:extra')),
            ):
                with self.subTest(invalid=name):
                    d = root / name
                    d.mkdir()
                    make_fake_audit_openwiz(d, '', audit_code=0, audit_stdout=payload, agent_help=catalogue)
                    proc = self.run_audit_route(path_prefix=d)
                    self.assertNotEqual(proc.returncode, 0, f'{name} unexpectedly succeeded')
                    self.assertEqual(proc.stdout, '', f'{name} leaked stdout')
                    self.assertTrue(proc.stderr.strip(), f'{name} wrote no stderr diagnostic')

    @catches('catches: /wiz audit printing account-shaped, secret-shaped, or non-string usage lane/window fields')
    def test_audit_rejects_private_and_nonstring_usage_fields(self):
        catalogue = json.dumps({
            'schema': 'openwiz.cli.v1',
            'kind': 'catalogue',
            'commands': [{'name': 'audit', 'argv': ['audit']}],
        })
        account_id = 'acct' + '_demo123'
        secret_tag = 'sk-' + 'a1b2c3d4e5f6g7h8'
        token_40 = 'a' * 40

        def with_usage(lane_val=None, win_val=None):
            doc = copy.deepcopy(AUDIT_COMPLETE_FIXTURE)
            if lane_val is not None:
                doc['sections']['usage']['lanes'][0]['lane'] = lane_val
            if win_val is not None:
                doc['sections']['usage']['lanes'][0]['windows'][0]['label'] = win_val
            return json.dumps(doc)

        bad_cases = (
            ('window-account-shaped', with_usage(win_val=account_id), account_id),
            ('window-secret-shaped', with_usage(win_val=secret_tag), secret_tag),
            ('window-nonstring', with_usage(win_val=5), None),
            ('lane-account-shaped', with_usage(lane_val='local:claude:' + account_id), account_id),
            ('lane-40-char-token', with_usage(lane_val='local:' + token_40 + ':demo'), token_40),
            ('lane-nonstring', with_usage(lane_val=123), None),
        )
        with tempfile.TemporaryDirectory(prefix='wiz-audit-privacy-') as tmp:
            root = Path(tmp)
            for name, payload, forbidden in bad_cases:
                with self.subTest(case=name):
                    d = root / name
                    d.mkdir()
                    make_fake_audit_openwiz(d, '', audit_code=0, audit_stdout=payload, agent_help=catalogue)
                    proc = self.run_audit_route(path_prefix=d)
                    self.assertNotEqual(proc.returncode, 0, f'{name} unexpectedly succeeded')
                    self.assertEqual(proc.stdout, '', f'{name} leaked stdout')
                    self.assertTrue(proc.stderr.strip(), f'{name} wrote no stderr diagnostic')
                    if forbidden is not None:
                        self.assertNotIn(forbidden, proc.stderr, f'{name} echoed rejected value on stderr')

    @catches('catches: /wiz audit corrupting exact decimal spend or usage percentages via binary float parsing')
    def test_audit_preserves_exact_decimal_values_without_float_loss(self):
        catalogue = json.dumps({
            'schema': 'openwiz.cli.v1',
            'kind': 'catalogue',
            'commands': [{'name': 'audit', 'argv': ['audit']}],
        })
        base = json.dumps(AUDIT_COMPLETE_FIXTURE)
        valid_cases = (
            ('spend-1e30', base.replace('1234.5', '1e30', 1),
             'Spend: 1000000000000000000000000000000 credits', '1000000000000000019884624838656'),
            ('spend-beyond-53bit', base.replace('1234.5', '9007199254740993.25', 1),
             'Spend: 9007199254740993.25 credits', '9007199254740992'),
            ('spend-beyond-28digit', base.replace('1234.5', '123456789012345678901234567890.125', 1),
             'Spend: 123456789012345678901234567890.125 credits', '1234567890123456789012345679'),
            ('usage-percent-no-round-up', base.replace('"max_used_percent": 71', '"max_used_percent": 99.99999999999999999', 1),
             '5h: latest 12%, max 99.99999999999999999%', 'max 100%'),
        )
        with tempfile.TemporaryDirectory(prefix='wiz-audit-decimal-') as tmp:
            root = Path(tmp)
            for name, payload, expected, forbidden in valid_cases:
                with self.subTest(case=name):
                    d = root / name
                    d.mkdir()
                    make_fake_audit_openwiz(d, '', audit_code=0, audit_stdout=payload, agent_help=catalogue)
                    proc = self.run_audit_route(path_prefix=d)
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                    self.assertEqual(proc.stderr, '')
                    self.assertIn(expected, proc.stdout)
                    self.assertNotIn(forbidden, proc.stdout)

            with self.subTest(case='underflow-number-rejected'):
                d = root / 'underflow'
                d.mkdir()
                make_fake_audit_openwiz(d, '', audit_code=0, audit_stdout=base.replace('1234.5', '1e-400', 1),
                                        agent_help=catalogue)
                proc = self.run_audit_route(path_prefix=d)
                self.assertNotEqual(proc.returncode, 0)
                self.assertEqual(proc.stdout, '')
                self.assertTrue(proc.stderr.strip())

    @catches('catches: /wiz audit echoing rejected keys, tokens, or malformed JSON content into stderr or stdout on parse failure')
    def test_audit_parse_failures_use_fixed_diagnostics_without_echoing_input(self):
        catalogue = json.dumps({
            'schema': 'openwiz.cli.v1',
            'kind': 'catalogue',
            'commands': [{'name': 'audit', 'argv': ['audit']}],
        })
        email_key = 'person' + chr(64) + 'example.invalid'
        account_key = 'acct' + '_demo123'
        base = json.dumps(AUDIT_COMPLETE_FIXTURE)
        cases = (
            ('duplicate-email-key',
             f'{{"{email_key}": 1, "{email_key}": 2}}',
             'wiz audit: invalid audit report: duplicate JSON key', email_key),
            ('duplicate-account-key',
             f'{{"{account_key}": 1, "{account_key}": 2}}',
             'wiz audit: invalid audit report: duplicate JSON key', account_key),
            ('non-finite-nan',
             base.replace('1234.5', 'NaN', 1),
             'wiz audit: invalid audit report: non-finite JSON number', 'NaN'),
            ('non-finite-infinity',
             base.replace('1234.5', 'Infinity', 1),
             'wiz audit: invalid audit report: non-finite JSON number', 'Infinity'),
            ('overflowed-token',
             base.replace('1234.5', '1e400', 1),
             'wiz audit: invalid audit report: overflowed JSON number', '1e400'),
            ('underflowed-token',
             base.replace('1234.5', '1e-400', 1),
             'wiz audit: invalid audit report: overflowed JSON number', '1e-400'),
            ('malformed-json-private-text',
             f'{{"bad": "{email_key}',
             'wiz audit: invalid audit report: malformed JSON', email_key),
            ('oversized-integer',
             '{"bad": ' + '9' * 4500 + '}',
             'wiz audit: invalid audit report: malformed JSON', '9999'),
        )
        with tempfile.TemporaryDirectory(prefix='wiz-audit-parse-diag-') as tmp:
            root = Path(tmp)
            for name, payload, expected_err, forbidden in cases:
                with self.subTest(case=name):
                    d = root / name
                    d.mkdir()
                    make_fake_audit_openwiz(d, '', audit_code=0, audit_stdout=payload, agent_help=catalogue)
                    proc = self.run_audit_route(path_prefix=d)
                    self.assertEqual(proc.returncode, 1, proc.stderr)
                    self.assertEqual(proc.stdout, '')
                    self.assertEqual(proc.stderr.strip(), expected_err)
                    self.assertNotIn(forbidden, proc.stdout)
                    self.assertNotIn(forbidden, proc.stderr)


if __name__ == '__main__':
    unittest.main()
