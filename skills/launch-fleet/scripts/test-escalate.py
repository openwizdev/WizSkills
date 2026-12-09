#!/usr/bin/env python3
"""escalate.py against openwiz.escalation.v1's fixtures (OpenWiz#3790, CP5 of spec #3719).

Run: python3 -I skills/launch-fleet/scripts/test-escalate.py
Every case in contracts/fixtures/escalation/cases.json must give exactly its `expected`; the extra
tests pin the Models v1 cross-family rule, the CLI's exits and the host.py call.
"""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
FIXTURES = HERE.parents[2] / 'contracts' / 'fixtures' / 'escalation'


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, HERE / file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


escalate = load('escalate_under_test', 'escalate.py')
CASES = json.loads((FIXTURES / 'cases.json').read_text())
TWO = [{'note': 8101, 'start': 8001, 'branch': 'room/synthetic-first', 'pr': 91, 'end': 'stopped',
        'checks': 'not_green'},
       {'note': 8102, 'start': 8002, 'branch': 'room/synthetic-first', 'pr': 91, 'end': 'replaced',
        'checks': 'not_green'}]


def fleet(name):
    return (FIXTURES / name).read_text()


class Fixtures(unittest.TestCase):
    def test_every_escalation_fixture(self):
        # catches: any drift from the contract's pinned choice, record, failures or review pick
        self.assertEqual(len(CASES), 18)
        for case in CASES:
            with self.subTest(case=case['name']):
                self.assertEqual(escalate.decide(fleet(case['fleet']), case), case['expected'])

    def test_no_row_never_reads_history(self):
        # catches: a fleet with no Escalation section that still needs (or is changed by) escalation history
        case = {'ticket': 701, 'history': 'unreadable'}
        got = escalate.decide(fleet('absent.md'), case)
        self.assertEqual(got['choice'], 'models')
        self.assertEqual(got['requested'], {'provider': 'claude-code', 'model': 'claude-sonnet-5-5',
                                            'effort': 'medium'})

    def test_after_an_escalated_start_every_later_start_uses_models(self):
        # catches: a second escalation after the escalated build itself fails, or a row edit re-arming it
        prior = {'body': 'launch-fleet: escalated #701 after 2 failed attempts: codex old-model xhigh\n'
                         'Attempts: 8101, 8102', 'start': 8003, 'state': 'started'}
        more = TWO + [{'note': 8103, 'start': 8003, 'branch': 'b', 'pr': None, 'end': 'failed', 'checks': 'no_pr'},
                      {'note': 8104, 'start': 8004, 'branch': 'b', 'pr': None, 'end': 'failed', 'checks': 'no_pr'}]
        for history in (TWO, more):
            got = escalate.decide(fleet('present.md'), {'ticket': 701, 'history': history,
                                                         'prior_escalation': prior})
            self.assertEqual((got['choice'], got['record']), ('models', None))
            self.assertEqual(got['effective']['provider'], 'claude-code')

    def test_a_changed_row_updates_an_unstarted_reservation_in_place(self):
        # catches: retrying an unstarted reservation with the old row's choice
        prior = {'body': 'launch-fleet: escalated #701 after 2 failed attempts: codex gpt-old xhigh\n'
                         'Attempts: 8101, 8102', 'start': None, 'state': 'not_started'}
        got = escalate.decide(fleet('present.md'), {'ticket': 701, 'history': TWO, 'prior_escalation': prior})
        self.assertEqual(got['choice'], 'escalation')
        self.assertEqual(got['record'], 'launch-fleet: escalated #701 after 2 failed attempts: codex gpt-6.2-sol '
                                        'xhigh\nAttempts: 8101, 8102')

    def test_one_run_counts_once_and_ties_break_by_note(self):
        # catches: an edited note (same id) counted twice reaching the threshold with one real run
        again = [TWO[0], dict(TWO[0])]
        got = escalate.decide(fleet('present.md'), {'ticket': 701, 'history': again})
        self.assertEqual((got['choice'], got['failed']), ('models', [8101]))

    def test_unknown_history_shapes_refuse(self):
        # catches: a half-read history silently treated as "no failures"
        for bad in ([{'note': 'x'}], [{'note': 1, 'end': 'exploded', 'checks': 'not_green'}], None, {}):
            with self.subTest(bad=bad):
                with self.assertRaises(escalate.Unreadable):
                    escalate.decide(fleet('present.md'), {'ticket': 701, 'history': bad})


class CrossFamily(unittest.TestCase):
    """Models v1's cross-family rule (models.v1.md, "The cross-family rule") for an escalated build."""

    def table(self, reviewer, builder='claude-code', row='codex'):
        text = fleet('present.md')
        text = text.replace('--provider codex --model gpt-6.2-sol --reasoning-level medium',
                            '--provider %s --model gpt-6.2-sol --reasoning-level medium' % reviewer)
        text = text.replace('Builder | Claude Code | Sonnet 5.5 | Medium | `--provider claude-code',
                            'Builder | Claude Code | Sonnet 5.5 | Medium | `--provider %s' % builder)
        return text.replace('--provider codex --model gpt-6.2-sol --reasoning-level xhigh',
                            '--provider %s --model gpt-6.2-sol --reasoning-level xhigh' % row)

    def review(self, text):
        return escalate.decide(text, {'ticket': 701, 'history': TWO})['review']

    def test_reviewer_of_other_family_is_kept(self):
        # catches: the reviewer picked against the Models Builder instead of the escalated builder
        self.assertEqual(self.review(self.table('claude-code', row='codex')),
                         {'role': 'reviewer', 'provider': 'claude-code'})

    def test_same_family_reviewer_falls_to_builder_role(self):
        self.assertEqual(self.review(self.table('codex', row='codex')), {'role': 'builder', 'provider': 'claude-code'})

    def test_no_other_family_waits(self):
        # catches: a same-family review swapped in instead of waiting (models v1 step 3)
        self.assertEqual(self.review(self.table('codex', builder='codex', row='codex')), {'role': 'waits'})

    def test_unknown_reviewer_family_is_skipped(self):
        self.assertEqual(self.review(self.table('synthetic', row='codex')),
                         {'role': 'builder', 'provider': 'claude-code'})


class Cli(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, '-I', str(HERE / 'escalate.py'), *args], capture_output=True,
                              text=True, timeout=60)

    def write(self, folder, value):
        path = Path(folder) / 'evidence.json'
        path.write_text(json.dumps(value))
        return str(path)

    def test_choose_prints_one_json_choice(self):
        with tempfile.TemporaryDirectory() as t:
            r = self.run_cli('choose', str(FIXTURES / 'present.md'), '701', self.write(t, {'history': TWO}))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)['choice'], 'escalation')
        self.assertEqual(r.stderr, '')

    def test_refusal_and_wait_exit_1_with_one_line(self):
        with tempfile.TemporaryDirectory() as t:
            r = self.run_cli('choose', str(FIXTURES / 'two-rows.md'), '701', self.write(t, {'history': []}))
            self.assertEqual((r.returncode, r.stdout), (1, 'refused: invalid_escalation\n'))
            prior = {'body': 'x', 'start': None, 'state': 'unconfirmed'}
            r = self.run_cli('choose', str(FIXTURES / 'present.md'), '701',
                             self.write(t, {'history': TWO, 'prior_escalation': prior}))
            self.assertEqual((r.returncode, r.stdout), (1, 'waits: unconfirmed_escalation\n'))

    def test_unreadable_inputs_exit_2_and_print_nothing(self):
        with tempfile.TemporaryDirectory() as t:
            bad = Path(t) / 'bad.json'
            bad.write_text('{"history": [')
            for args in (('choose',), ('choose', str(FIXTURES / 'present.md'), '0', str(bad)),
                         ('choose', str(FIXTURES / 'present.md'), '701', str(bad)),
                         ('choose', str(Path(t) / 'missing.md'), '701', self.write(t, {'history': []})),
                         ('choose', '--', str(FIXTURES / 'present.md'), '701')):
                with self.subTest(args=args):
                    r = self.run_cli(*args)
                    self.assertEqual((r.returncode, r.stdout), (2, ''))
                    self.assertTrue(r.stderr.startswith('escalate.py: '), r.stderr)


if __name__ == '__main__':
    unittest.main()
