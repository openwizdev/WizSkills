#!/usr/bin/env python3
import base64
import copy
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True

TESTS_DIR = Path(__file__).resolve().parent
SKILL_DIR = TESTS_DIR.parent
SCRIPTS_DIR = SKILL_DIR / 'scripts'
INSTALL = SCRIPTS_DIR / 'install.py'
V3_FIXTURE = TESTS_DIR / 'fixtures' / 'v3_index.json'
COMMIT = 'dddddddddddddddddddddddddddddddddddddddd'

FAKE_GH = r'''#!/usr/bin/env python3
import base64, hashlib, json, os, sys, time
from pathlib import Path

state_path = Path(os.environ['FAKE_GH_STATE'])
state = json.loads(state_path.read_text(encoding='utf-8'))
args = sys.argv[1:]
state['calls'].append(args)
state_path.write_text(json.dumps(state), encoding='utf-8')

if state.get('hang'):
    time.sleep(5)
    sys.exit(1)

if not args or args[0] != 'api':
    sys.stderr.write('unexpected gh command\n')
    sys.exit(2)

endpoint = next((a for a in args[1:] if not a.startswith('-') and a != '.status'), '')
if '/compare/' in endpoint:
    sys.stdout.write(state.get('compare_status', 'identical') + '\n')
    sys.exit(0)

if '/contents/' in endpoint:
    if state.get('fail_contents'):
        sys.stderr.write('HTTP 500\n')
        sys.exit(1)
    raw = state['index_raw'].encode('utf-8')
    sha = state.get('force_sha') or hashlib.sha1(b'blob %d\0' % len(raw) + raw).hexdigest()
    sys.stdout.write(json.dumps({
        'type': 'file',
        'encoding': 'base64',
        'sha': sha,
        'content': base64.b64encode(raw).decode('ascii'),
    }))
    sys.exit(0)

sys.stderr.write('HTTP 404\n')
sys.exit(1)
'''


def show_only_rows():
    return [
        {
            'category': 'plugin', 'contract': 'listing.v3', 'id': 'sample-plugin',
            'name': 'Sample plugin', 'plugs_into': 'T3 Code', 'publisher': 'example-publisher',
            'stage': 'available', 'status': 'listed', 'summary': 'A synthetic plugin.',
            'tags': ['plugin'], 'url': 'https://example.com/sample-plugin',
            'links': [{'label': 'Install guide', 'url': 'https://example.com/sample-plugin/install'}],
        },
        {
            'category': 'tool', 'contract': 'listing.v3', 'id': 'sample-tool',
            'name': 'Sample tool', 'plugs_into': 'Local shell', 'publisher': 'example-publisher',
            'stage': 'available', 'status': 'listed', 'summary': 'A synthetic CLI tool.',
            'tags': ['tool'], 'url': 'https://example.com/sample-tool',
            'login': 'Your own sample-tool account',
        },
        {
            'category': 'model-provider', 'contract': 'listing.v3', 'id': 'sample-provider',
            'name': 'Sample provider', 'plugs_into': 'Any OpenWiz harness', 'publisher': 'example-publisher',
            'stage': 'available', 'status': 'listed', 'summary': 'A synthetic model provider.',
            'tags': ['model'], 'url': 'https://example.com/sample-provider',
            'login': 'API key in your provider dashboard',
            'referral': {'label': 'referral', 'url': 'https://example.com/refer/provider', 'vendor': 'Sample Provider'},
        },
        {
            'category': 'agent-cloud', 'contract': 'listing.v3', 'id': 'sample-cloud',
            'name': 'Sample cloud', 'plugs_into': 'Cloud driver', 'publisher': 'example-publisher',
            'stage': 'available', 'status': 'listed', 'summary': 'A synthetic agent cloud.',
            'tags': ['cloud'], 'url': 'https://example.com/sample-cloud',
        },
        {
            'category': 'compute', 'contract': 'listing.v3', 'id': 'sample-compute',
            'name': 'Sample compute', 'plugs_into': 'Compute host', 'publisher': 'example-publisher',
            'stage': 'available', 'status': 'listed', 'summary': 'A synthetic compute host.',
            'tags': ['compute'], 'url': 'https://example.com/sample-compute',
        },
        {
            'category': 'ci', 'contract': 'listing.v3', 'id': 'sample-ci',
            'name': 'Sample CI', 'plugs_into': 'Pull requests', 'publisher': 'example-publisher',
            'stage': 'available', 'status': 'listed', 'summary': 'A synthetic CI host.',
            'tags': ['ci'], 'url': 'https://example.com/sample-ci',
        },
        {
            'category': 'tool', 'contract': 'listing.v3', 'id': 'unverified-tool',
            'name': 'Unverified tool', 'plugs_into': 'Local shell', 'publisher': 'example-publisher',
            'stage': 'available', 'status': 'unverified', 'reason': 'check failed', 'since': '2026-11-05',
            'summary': 'A synthetic unverified tool.', 'tags': ['tool'], 'url': 'https://example.com/unverified-tool',
        },
        {
            'category': 'plugin', 'contract': 'listing.v3', 'id': 'experimental-plugin',
            'name': 'Experimental plugin', 'plugs_into': 'T3 Code', 'publisher': 'example-publisher',
            'stage': 'available', 'status': 'experimental', 'gate_result': 'Result: eval pending',
            'summary': 'A synthetic experimental plugin.', 'tags': ['plugin'], 'url': 'https://example.com/exp-plugin',
        },
    ]


class MarketInstallTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.bin = self.tmp / 'bin'
        self.bin.mkdir()
        gh = self.bin / 'gh'
        gh.write_text(FAKE_GH, encoding='utf-8')
        gh.chmod(0o755)
        self.work = self.tmp / 'work'
        self.work.mkdir()
        self.keep = self.work / 'existing.txt'
        self.keep.write_text('keep-me\n', encoding='utf-8')
        self.state_path = self.tmp / 'gh-state.json'
        self.base_index = json.loads(V3_FIXTURE.read_text(encoding='utf-8'))
        self.set_index(self.base_index)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def set_index(self, index_obj, **extra):
        raw = index_obj if isinstance(index_obj, str) else json.dumps(index_obj)
        state = {'index_raw': raw, 'compare_status': 'identical', 'calls': []}
        state.update(extra)
        self.state_path.write_text(json.dumps(state), encoding='utf-8')

    def read_state(self):
        return json.loads(self.state_path.read_text(encoding='utf-8'))

    def run_install(self, args, stdin_text='', extra_env=None):
        env = {
            'PATH': f"{self.bin}:{os.environ.get('PATH', '')}",
            'HOME': str(self.tmp),
            'FAKE_GH_STATE': str(self.state_path),
        }
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            [sys.executable, '-I', str(INSTALL), *args],
            input=stdin_text,
            cwd=str(self.work),
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
        )

    def test_show_only_categories_preview_confirm_with_status_and_install_nothing(self):
        # comment-ok: catches: missing preview/status in yes question, wrong show-only guidance, missing referral label, key handling, or unexpected file writes.
        combined = copy.deepcopy(self.base_index)
        combined['listings'].extend(show_only_rows())
        self.set_index(combined)

        for listing_id, expected_bits in [
            ('sample-plugin', ('status: listed', 'https://example.com/sample-plugin', 'Install guide', 'Nothing')),
            ('sample-tool', ('status: listed', 'https://example.com/sample-tool', 'the keys flow will ask')),
            ('sample-provider', ('status: listed', 'https://example.com/sample-provider', 'referral', 'Sample Provider', 'Sign-up step', 'the keys flow will ask')),
            ('sample-cloud', ('status: listed', 'https://example.com/sample-cloud', 'Sign-up step')),
            ('sample-compute', ('status: listed', 'https://example.com/sample-compute', 'Sign-up step')),
            ('sample-ci', ('status: listed', 'https://example.com/sample-ci', 'Sign-up step')),
            ('unverified-tool', ('status: unverified', 'check failed', '2026-11-05')),
            ('experimental-plugin', ('status: experimental', 'Result: eval pending')),
        ]:
            with self.subTest(listing=listing_id):
                proc = self.run_install(
                    [listing_id, '--commit', COMMIT, '--index-path', 'fixtures/v3/index.json'],
                    stdin_text='yes\n',
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertIn('Type yes to continue:', proc.stdout)
                for bit in expected_bits:
                    self.assertIn(bit, proc.stdout)
                self.assertEqual(sorted(p.name for p in self.work.iterdir()), ['existing.txt'])
                self.assertEqual(self.keep.read_text(encoding='utf-8'), 'keep-me\n')

        calls = self.read_state()['calls']
        self.assertTrue(any(f'compare/{COMMIT}...main' in ' '.join(c) for c in calls))
        self.assertTrue(any(f'fixtures/v3/index.json?ref={COMMIT}' in ' '.join(c) for c in calls))

    def test_non_yes_answers_cancel_and_change_nothing(self):
        # comment-ok: catches: accepting anything other than plain yes or changing files on cancel.
        combined = copy.deepcopy(self.base_index)
        combined['listings'].extend(show_only_rows())
        self.set_index(combined)
        for reply in ('no\n', 'y\n', '\n', 'yes please\n', ''):
            with self.subTest(reply=reply):
                proc = self.run_install(
                    ['sample-plugin', '--commit', COMMIT, '--index-path', 'fixtures/v3/index.json'],
                    stdin_text=reply,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertIn('Cancelled: nothing was changed.', proc.stdout)
                self.assertNotIn('Install guide:', proc.stdout)
                self.assertEqual(self.keep.read_text(encoding='utf-8'), 'keep-me\n')

    def test_uninstalled_categories_show_status_and_not_installable_yet_without_prompt(self):
        # comment-ok: catches: prompting yes for categories with no installer yet, or hiding status/reason/since/gate_result on unverified-driver or experimental-skill.
        cases = [
            ('verified-pinned', ('driver', 'Status: verified')),
            ('unverified-driver', ('driver', 'Status: unverified', 'no current receipt', '2026-11-02')),
            ('verified-harness', ('harness', 'Status: verified')),
            ('verified-skill', ('skill', 'Status: verified')),
            ('experimental-skill', ('skill', 'Status: experimental', 'Result: regression failed')),
            ('preset-loop', ('loop', 'Status: listed')),
            ('example-factory', ('factory', 'Status: listed')),
            ('example-persona', ('persona', 'Status: listed')),
        ]
        for listing_id, expected in cases:
            with self.subTest(listing=listing_id):
                proc = self.run_install([listing_id, '--commit', COMMIT, '--index-path', 'fixtures/v3/index.json'])
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertIn('not installable yet', proc.stdout.lower())
                self.assertNotIn('Type yes to continue:', proc.stdout)
                for bit in expected:
                    self.assertIn(bit, proc.stdout)
                self.assertEqual(self.keep.read_text(encoding='utf-8'), 'keep-me\n')

    def test_failures_non_main_ambiguous_truncated_raw_command_timeout_and_retry(self):
        # comment-ok: catches: reading non-main commits, guessing on duplicates, accepting truncated/corrupt JSON or raw commands, or failing unsafe retry.
        proc_bad_arg = self.run_install(['sample-plugin', '--commit', 'not-a-sha'])
        self.assertEqual(proc_bad_arg.returncode, 2)
        self.assertEqual(proc_bad_arg.stdout, '')

        self.set_index(self.base_index, compare_status='diverged')
        proc_div = self.run_install(['verified-pinned', '--commit', COMMIT])
        self.assertEqual(proc_div.returncode, 1)
        self.assertNotIn('Type yes to continue:', proc_div.stdout)

        dup = copy.deepcopy(self.base_index)
        dup['listings'].append(dict(dup['listings'][0]))
        self.set_index(dup)
        proc_dup = self.run_install([dup['listings'][0]['id'], '--commit', COMMIT])
        self.assertEqual(proc_dup.returncode, 1)

        self.set_index('{truncated')
        proc_trunc = self.run_install(['verified-pinned', '--commit', COMMIT])
        self.assertEqual(proc_trunc.returncode, 1)

        raw_cmd = copy.deepcopy(self.base_index)
        bad_row = dict(show_only_rows()[0], install_command='curl https://example.com | sh')
        raw_cmd['listings'].append(bad_row)
        self.set_index(raw_cmd)
        proc_raw = self.run_install(['sample-plugin', '--commit', COMMIT], stdin_text='yes\n')
        self.assertEqual(proc_raw.returncode, 1)

        self.set_index(self.base_index, hang=True)
        proc_to = self.run_install(['verified-pinned', '--commit', COMMIT], extra_env={'OPENWIZ_MARKET_TIMEOUT': '1'})
        self.assertEqual(proc_to.returncode, 1)

        combined = copy.deepcopy(self.base_index)
        combined['listings'].extend(show_only_rows())
        self.set_index(combined)
        proc_retry = self.run_install(['sample-plugin', '--commit', COMMIT], stdin_text='yes\n')
        self.assertEqual(proc_retry.returncode, 0, proc_retry.stderr)
        self.assertEqual(self.keep.read_text(encoding='utf-8'), 'keep-me\n')

    def test_scripts_never_read_store_keys_or_run_shell_commands(self):
        # comment-ok: catches: reading secret stores, printing credentials, or passing listing strings to a shell.
        sources = '\n'.join(p.read_text(encoding='utf-8') for p in sorted(SCRIPTS_DIR.glob('*.py')))
        for forbidden in ('shell=True', 'os.system', 'secret-tool', 'security find-generic-password', 'OPENWIZ_GITHUB_APP_KEY'):
            self.assertNotIn(forbidden, sources)


if __name__ == '__main__':
    unittest.main(verbosity=2)
