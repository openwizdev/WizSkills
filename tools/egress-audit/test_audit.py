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
        args = [str(HERE / 'audit.py')]
        if root is not None:
            args.extend(['--root', str(root)])
        with (patch.object(sys, 'argv', args),
              patch('socket.socket', side_effect=AssertionError('unexpected network call')),
              patch('subprocess.Popen', side_effect=AssertionError('unexpected subprocess')),
              redirect_stdout(StringIO()) as stdout,
              redirect_stderr(StringIO()) as stderr):
            status = audit.main()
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
        self.seed('opt-in: channels.t3')
        self.assertEqual(self.run_entry(self.root), (1, '',
            'invalid reason: skills/example/action.py urllib.request.urlopen\n'))
        self.seed('opt-in: channels.sample-channel')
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
            "// fetch('https://example.invalid/not-a-call');\n"
            "const label = 'fetch(\"display only\")';\n"
            "execFileSync('gh', ['api', 'repos/example/catalog']);\n"
            "await fetch('https://example.invalid/new');\n")
        status, _, error = self.run_entry(self.root)
        self.assertEqual(status, 1)
        self.assertEqual([line.rsplit(' ', 1)[0] for line in error.splitlines()], [
            'unlisted: skills/example/catalog.mjs:4 gh api',
            'unlisted: skills/example/catalog.mjs:5 fetch',
            'unlisted: skills/example/catalog.sh:2 curl',
        ])

    def test_generated_python_templates_can_be_scanned(self):
        self.source.write_text("RELAY = '''#!/usr/bin/env python3\n"
                               "from urllib.request import urlopen\n"
                               "URL = %r\nurlopen(URL)\n'''\n")
        status, _, error = self.run_entry(self.root)
        self.assertEqual(status, 1)
        self.assertIn('unlisted: skills/example/action.py:4 urllib.request.urlopen', error)

    def test_shipped_inventory(self):
        status, out, error = self.run_entry()
        self.assertEqual((status, error), (0, ''))
        self.assertRegex(out, r'egress audit: [1-9][0-9]* call sites checked')


if __name__ == '__main__':
    unittest.main()
