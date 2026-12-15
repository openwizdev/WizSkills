#!/usr/bin/env python3
import importlib.util
import json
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


if __name__ == '__main__':
    unittest.main()
