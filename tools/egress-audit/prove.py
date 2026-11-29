from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE))
import audit


def offline_audit(args):
    with (patch('socket.socket', side_effect=AssertionError('unexpected network call')),
          patch('subprocess.Popen', side_effect=AssertionError('unexpected subprocess'))):
        return audit.main(args)


class AuditTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.root / 'skills/example').mkdir(parents=True)
        self.source = self.root / 'skills/example/action.py'
        self.source.write_text('from urllib.request import urlopen\nurlopen("https://example.invalid/catalog")\n')
        self.allowed = self.root / 'tools/egress-audit/allowed.json'
        self.allowed.parent.mkdir(parents=True)
        self.allowed.write_text('[]\n')

    def run_entry(self, root=None):
        args = [] if root is None else ['--root', str(root)]
        with (redirect_stdout(StringIO()) as stdout,
              redirect_stderr(StringIO()) as stderr):
            status = offline_audit(args)
        return status, stdout.getvalue(), stderr.getvalue()

    def row(self, reason='owner-started: fetch the selected catalog'):
        return {'path': 'skills/example/action.py', 'call': 'urllib.request.urlopen',
                'site': '308981d4ee5f461c-1', 'reason': reason}

    def seed(self, reason='owner-started: fetch the selected catalog'):
        self.allowed.write_text(json.dumps([self.row(reason)]) + '\n')

    def test_planted_unlisted_call_fails(self):
        status, _, error = self.run_entry(self.root)
        self.assertEqual(status, 1)
        self.assertEqual(error.splitlines(), [
            'unlisted: skills/example/action.py:2 urllib.request.urlopen 308981d4ee5f461c-1'])

    def test_saved_ledger_is_read_without_confirmation_or_changes(self):
        self.seed()
        saved = self.allowed.read_bytes()
        self.assertEqual(self.run_entry(self.root), (0, 'egress audit: 1 call sites checked\n', ''))
        before = self.source.read_bytes()
        self.source.write_bytes(b'\xff')
        self.assertEqual(self.run_entry(self.root), (1, '',
            'egress audit: skills/example/action.py: cannot read source\n'))
        self.assertEqual(self.allowed.read_bytes(), saved)
        self.assertEqual(self.source.read_bytes(), b'\xff')
        self.source.write_bytes(before)
        self.assertEqual(self.run_entry(self.root), (0, 'egress audit: 1 call sites checked\n', ''))
        self.assertEqual(self.allowed.read_bytes(), saved)

    def test_removed_sites_and_unlisted_setting_rows_fail(self):
        for reason in ('opt-in: channels.t3', 'opt-in: telemetry-other'):
            with self.subTest(reason=reason):
                self.seed(reason)
                self.assertEqual(self.run_entry(self.root), (1, '',
                    'invalid reason: skills/example/action.py urllib.request.urlopen\n'))
        for reason in ('opt-in: channels.sample-channel', 'opt-in: telemetry', 'opt-in: keys.example.on'):
            with self.subTest(reason=reason):
                self.seed(reason)
                self.assertEqual(self.run_entry(self.root)[0], 0)
        self.seed()
        self.source.unlink()
        self.assertEqual(self.run_entry(self.root), (1, '',
            'stale: skills/example/action.py urllib.request.urlopen 308981d4ee5f461c-1\n'))

    def test_breach_reference_remains_visible(self):
        self.seed('breach: #100')
        self.assertEqual(self.run_entry(self.root), (0,
            'breach: #100 skills/example/action.py urllib.request.urlopen\negress audit: 1 call sites checked\n', ''))

    def test_shell_and_javascript_calls_are_scanned(self):
        self.source.unlink()
        (self.source.parent / 'catalog.sh').write_text('#!/bin/sh\ncurl https://example.invalid/catalog\n')
        (self.source.parent / 'catalog.mjs').write_text(
            "import { execFileSync } from 'node:child_process';\n"
            "const pattern = /[\\\"'`]/;\n"
            "// fetch('https://example.invalid/not-a-call');\n"
            "const label = 'fetch(\"display only\")';\n"
            "execFileSync('gh', ['api', 'repos/example/catalog']);\n"
            "await fetch('https://example.invalid/new');\n")
        status, _, error = self.run_entry(self.root)
        self.assertEqual(status, 1)
        self.assertEqual([line.rsplit(' ', 1)[0] for line in error.splitlines()], [
            'unlisted: skills/example/catalog.mjs:5 gh api',
            'unlisted: skills/example/catalog.mjs:6 fetch',
            'unlisted: skills/example/catalog.sh:2 curl',
        ])

    def test_generated_python_templates_can_be_scanned(self):
        self.source.write_text("RELAY = '''#!/usr/bin/env python3\n"
                               "from urllib.request import urlopen\n"
                               "URL = %r\nurlopen(URL)\n'''\n")
        status, _, error = self.run_entry(self.root)
        self.assertEqual(status, 1)
        self.assertIn('unlisted: skills/example/action.py:4 urllib.request.urlopen', error)

    def unlisted_calls(self):
        status, stdout, stderr = self.run_entry(self.root)
        self.assertEqual((status, stdout), (1, ''))
        return [line.rsplit(' ', 1)[0] for line in stderr.splitlines()]

    def test_python_runner_resolves_named_vectors_in_their_scope(self):
        self.source.write_text(
            "import subprocess\n"
            "CATALOG = ['room-cli', 'thread', 'list', '--json']\n"
            "LOOKUP = CATALOG\n"
            "subprocess.run(LOOKUP)\n"
            "def plan():\n"
            "    local: list = ['gh', 'api', 'repos/example/catalog']\n"
            "    subprocess.run(local)\n"
            "def inspect():\n"
            "    CATALOG = ['git', 'status']\n"
            "    subprocess.run(CATALOG)\n"
        )
        self.assertEqual(self.unlisted_calls(), [
            'unlisted: skills/example/action.py:4 room-cli',
            'unlisted: skills/example/action.py:7 gh api',
        ])

    def test_python_reports_returned_command_vectors(self):
        self.source.write_text(
            "import subprocess\n"
            "def build():\n"
            "    return ['room-cli', 'mac', 'run', 'synthetic']\n"
            "def route():\n"
            "    return None, ['room-cli', 'thread', 'list', '--json']\n"
            "subprocess.run(build())\n"
        )
        self.assertEqual(self.unlisted_calls(), [
            'unlisted: skills/example/action.py:3 room-cli',
            'unlisted: skills/example/action.py:5 room-cli',
        ])

    def test_python_expands_starred_prefix_and_leaves_local_git_alone(self):
        self.source.write_text(
            "import subprocess\n"
            "GIT = ['git', '-C', '.']\n"
            "subprocess.run([*GIT, 'fetch', 'https://example.invalid/r.git'])\n"
            "subprocess.run([*GIT, 'status'])\n"
            "def transfer(git):\n"
            "    subprocess.run([*git, 'fetch', 'origin'])\n"
        )
        self.assertEqual(self.unlisted_calls(), [
            'unlisted: skills/example/action.py:3 git fetch',
            'unlisted: skills/example/action.py:6 git fetch',
        ])

    def test_python_starred_wrapper_keeps_static_subcommands(self):
        self.source.write_text(
            "import subprocess\n"
            "def inspect(git):\n"
            "    def reach(*parts):\n"
            "        return subprocess.run([*git, *parts])\n"
            "    reach('ls-remote', '--get-url', 'origin')\n"
            "    reach('ls-remote', '--heads', 'origin')\n"
            "    reach('fetch', 'origin')\n"
        )
        self.assertEqual(self.unlisted_calls(), [
            'unlisted: skills/example/action.py:6 git ls-remote',
            'unlisted: skills/example/action.py:7 git fetch',
        ])

    def test_shell_delegated_gh_keeps_local_subcommands_excluded(self):
        self.source.unlink()
        (self.source.parent / 'catalog.sh').write_text(
            '#!/bin/sh\n'
            'set -- api repos/example/repo\n'
            'if gh "$@" "$endpoint" > result; then :; fi\n'
            'gh --hostname "$host" "$subcommand"\n'
            'gh auth "$action"\n'
            'gh --version\n'
            'gh --help\n'
            'gh auth setup-git --hostname "$host"\n'
            'gh auth token --hostname "$host"\n'
        )
        self.assertEqual(self.unlisted_calls(), [
            'unlisted: skills/example/catalog.sh:3 gh (delegated arguments)',
            'unlisted: skills/example/catalog.sh:4 gh (delegated arguments)',
            'unlisted: skills/example/catalog.sh:5 gh (delegated arguments)',
        ])

    def test_shell_test_entry_point_is_outside_shipped_scan(self):
        self.source.unlink()
        (self.source.parent / 'test.sh').write_text('#!/bin/sh\ncurl https://example.invalid/fixture\n')
        self.assertEqual(self.run_entry(self.root), (0, 'egress audit: 0 call sites checked\n', ''))


if __name__ == '__main__':
    passed = unittest.main(exit=False).result.wasSuccessful()
    sys.exit(0 if offline_audit([]) == 0 and passed else 1)
