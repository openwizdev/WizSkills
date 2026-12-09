#!/usr/bin/env python3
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


FLEETS = {path.name: path.read_text() for path in sorted(FIXTURES.glob('*.md'))}


def fleet(name):
    return FLEETS[name]


class Fixtures(unittest.TestCase):
    def test_every_escalation_fixture(self):
        self.assertEqual({c['expected']['choice'] for c in CASES}, {'models', 'escalation', 'wait', 'refused'})
        self.assertEqual({c['fleet'] for c in CASES}, set(FLEETS))
        for case in CASES:
            with self.subTest(case=case['name']):
                self.assertEqual(escalate.decide(fleet(case['fleet']), case), case['expected'])

    def test_no_row_never_reads_history(self):
        case = {'ticket': 701, 'history': 'unreadable'}
        got = escalate.decide(fleet('absent.md'), case)
        self.assertEqual(got['choice'], 'models')
        self.assertEqual(got['requested'], {'provider': 'claude-code', 'model': 'claude-sonnet-5-5',
                                            'effort': 'medium'})

    def test_after_an_escalated_start_every_later_start_uses_models(self):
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
        prior = {'body': 'launch-fleet: escalated #701 after 2 failed attempts: codex gpt-old xhigh\n'
                         'Attempts: 8101, 8102', 'start': None, 'state': 'not_started'}
        got = escalate.decide(fleet('present.md'), {'ticket': 701, 'history': TWO, 'prior_escalation': prior})
        self.assertEqual(got['choice'], 'escalation')
        self.assertEqual(got['record'], 'launch-fleet: escalated #701 after 2 failed attempts: codex gpt-6.2-sol '
                                        'xhigh\nAttempts: 8101, 8102')

    def test_one_run_counts_once_by_its_note_id(self):
        again = [TWO[0], dict(TWO[0])]
        got = escalate.decide(fleet('present.md'), {'ticket': 701, 'history': again})
        self.assertEqual((got['choice'], got['failed']), ('models', [8101]))

    def test_unknown_history_shapes_refuse(self):
        for bad in ([{'note': 'x'}], [{'note': 1, 'end': 'exploded', 'checks': 'not_green'}], None, {}):
            with self.subTest(bad=bad):
                with self.assertRaises(escalate.Unreadable):
                    escalate.decide(fleet('present.md'), {'ticket': 701, 'history': bad})

    def test_a_models_row_without_effort_still_routes(self):
        text = fleet('present.md').replace('--model claude-sonnet-5-5 --reasoning-level medium`',
                                           '--model claude-sonnet-5-5`')
        got = escalate.decide(text, {'ticket': 701, 'history': TWO[:1]})
        self.assertEqual((got['choice'], got['requested']),
                         ('models', {'provider': 'claude-code', 'model': 'claude-sonnet-5-5', 'effort': None}))
        row = fleet('present.md').replace('--model gpt-6.2-sol --reasoning-level xhigh`', '--model gpt-6.2-sol`')
        self.assertEqual(escalate.decide(row, {'ticket': 701, 'history': TWO}),
                         {'choice': 'refused', 'reason': 'invalid_escalation'})


class CrossFamily(unittest.TestCase):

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
        self.assertEqual(self.review(self.table('claude-code', row='codex')),
                         {'role': 'reviewer', 'provider': 'claude-code'})

    def test_same_family_reviewer_falls_to_builder_role(self):
        self.assertEqual(self.review(self.table('codex', row='codex')), {'role': 'builder', 'provider': 'claude-code'})

    def test_no_other_family_waits(self):
        self.assertEqual(self.review(self.table('codex', builder='codex', row='codex')), {'role': 'waits'})

    def test_unknown_reviewer_family_is_skipped(self):
        self.assertEqual(self.review(self.table('synthetic', row='codex')),
                         {'role': 'builder', 'provider': 'claude-code'})


class Cli(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, '-I', str(HERE / 'escalate.py'), *args], capture_output=True,
                              text=True, timeout=60)

    def write(self, folder, value):
        handle, name = tempfile.mkstemp(suffix='.json', dir=folder)
        os.close(handle)
        path = Path(name)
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
                         ('choose', str(FIXTURES / 'present.md'), '701', str(Path(t) / 'missing.json')),
                         ('choose', str(FIXTURES / 'present.md'), '701', self.write(t, {})),
                         ('choose', str(FIXTURES / 'present.md'), '701', self.write(t, [])),
                         ('choose', '--', str(FIXTURES / 'present.md'), '701'),
                         ('choose', '--role', 'builder', str(FIXTURES / 'present.md'), '701',
                          self.write(t, {'history': []})),
                         ('choose', str(FIXTURES / 'present.md'), '701', self.write(t, {'history': []}),
                          '--role', 'fixer')):
                with self.subTest(args=args):
                    r = self.run_cli(*args)
                    self.assertEqual((r.returncode, r.stdout), (2, ''))
                    self.assertTrue(r.stderr.startswith('escalate.py: '), r.stderr)


host_tests = load('host_tests_for_escalate', 'test-host.py')
REPO = host_tests.REPO
RECORD = 'launch-fleet: escalated #7 after 2 failed attempts: codex gpt-6.2-sol xhigh\nAttempts: 8101, 8102'


class ThroughHost(unittest.TestCase):

    def project(self, fleet_name, evidence=None):
        p = host_tests.Project(self)
        text = host_tests.FLEET_MD + '\n' + fleet(fleet_name).split('\n', 1)[1]
        p.fleet(text)
        world = p.github()
        world['fleet_md'] = text
        p.world.write_text(json.dumps(world))
        env = {}
        if evidence is not None:
            path = p.dir / 'private/evidence.json'
            path.write_text(json.dumps(evidence))
            env['LAUNCH_FLEET_ESCALATION'] = str(path)
        return p, env

    def starts(self, p):
        return [c['input'] for c in p.calls() if c['command'] == 'start']

    def test_no_row_leaves_every_start_unchanged_and_reads_no_evidence(self):
        p, _ = self.project('absent.md')
        code, out, err = p.host('start', REPO, 7, 'claude', 'claude-sonnet-5-5',
                                LAUNCH_FLEET_ESCALATION=str(p.dir / 'missing.json'))
        self.assertEqual((code, out, err), (0, 'started #7 on local', ''))
        self.assertEqual(self.starts(p), [{'repository': REPO, 'ticket': 7, 'skill': 'build-ticket',
                                           'harness': 'claude', 'model': 'claude-sonnet-5-5'}])
        self.assertEqual(p.ticket(7), [])

    def test_two_failures_start_on_the_row_after_posting_the_record(self):
        p, env = self.project('present.md', {'history': TWO})
        self.assertEqual(p.host('start', REPO, 7, 'claude', 'claude-sonnet-5-5', **env)[:2],
                         (0, 'started #7 on local'))
        self.assertEqual([(i['harness'], i['model'], i.get('effort')) for i in self.starts(p)],
                         [('codex', 'gpt-6.2-sol', 'xhigh')])
        self.assertEqual(['\n'.join(c) for c in p.ticket(7)], [RECORD])

    def test_an_unwritten_record_starts_nothing_and_a_retry_writes_it_once(self):
        p, env = self.project('present.md', {'history': TWO})
        p.fault(post='fail')
        code, out, _ = p.host('start', REPO, 7, 'claude', 'claude-sonnet-5-5', **env)
        self.assertEqual(code, 1)
        self.assertTrue(out.startswith('refused: the escalation record was not written on #7'), out)
        self.assertEqual((p.calls(), p.ticket(7), p.saved()), ([], [], None))
        self.assertEqual(p.host('start', REPO, 7, 'claude', 'claude-sonnet-5-5', **env)[0], 0)
        self.assertEqual(['\n'.join(c) for c in p.ticket(7)], [RECORD])

    def test_an_existing_reservation_is_kept_or_updated_in_place(self):
        p, env = self.project('present.md')
        world = p.github()
        old = RECORD.replace('gpt-6.2-sol', 'gpt-old')
        world['comments']['7'] = [{'id': 4242, 'body': old, 'user': {'login': 'openwiz[bot]'},
                                   'created_at': '2026-01-01T00:00:00Z', 'updated_at': '2026-01-01T00:00:00Z'}]
        p.world.write_text(json.dumps(world))
        path = p.dir / 'private/evidence.json'
        env = {'LAUNCH_FLEET_ESCALATION': str(path)}
        path.write_text(json.dumps({'history': TWO, 'prior_escalation': {
            'id': 4242, 'body': old, 'start': None, 'state': 'not_started'}}))
        self.assertEqual(p.host('start', REPO, 7, 'claude', 'claude-sonnet-5-5', **env)[0], 0)
        self.assertEqual([(c['id'], c['body']) for c in p.github()['comments']['7']], [(4242, RECORD)])
        self.assertEqual(self.starts(p)[-1]['model'], 'gpt-6.2-sol')
        p.host('stop', REPO, 7)
        path.write_text(json.dumps({'history': TWO, 'prior_escalation': {
            'id': 4242, 'body': RECORD, 'start': 9001, 'state': 'started'}}))
        self.assertEqual(p.host('start', REPO, 7, 'claude', 'claude-sonnet-5-5', **env)[0], 0)
        self.assertEqual(self.starts(p)[-1]['model'], 'claude-sonnet-5-5')
        self.assertEqual([(c['id'], c['body']) for c in p.github()['comments']['7']], [(4242, RECORD)])

    def test_a_bad_row_an_unconfirmed_reservation_or_bad_evidence_starts_nothing(self):
        for name, evidence, code, said in (
                ('two-rows.md', {'history': []}, 1, 'refused: the Escalation section'),
                ('present.md', {'history': TWO, 'prior_escalation': {'body': RECORD, 'start': None,
                                                                     'state': 'unconfirmed'}}, 1, 'waits (escalation)'),
                ('present.md', {'history': [{'note': 'x'}]}, 2, '')):
            with self.subTest(name=name, evidence=evidence):
                p, env = self.project(name, evidence)
                got = p.host('start', REPO, 7, 'claude', 'claude-sonnet-5-5', **env)
                self.assertEqual(got[0], code, got)
                self.assertTrue(got[1].startswith(said), got)
                self.assertEqual((p.calls(), p.ticket(7), p.saved()), ([], [], None))

    def test_duplicate_keys_or_a_relative_evidence_path_start_and_write_nothing(self):
        p, env = self.project('present.md', {'history': TWO})
        Path(env['LAUNCH_FLEET_ESCALATION']).write_text(
            '{"history": [], "prior_escalation": {"body": "x", "start": null, "state": "started"}, '
            '"prior_escalation": {"body": "x", "start": null, "state": "not_started"}}')
        for path in (env['LAUNCH_FLEET_ESCALATION'], 'private/evidence.json'):
            with self.subTest(path=path):
                code, out, err = p.host('start', REPO, 7, 'claude', 'claude-sonnet-5-5', LAUNCH_FLEET_ESCALATION=path)
                self.assertEqual((code, out), (2, ''))
                self.assertTrue(err.startswith('host.py: '), err)
                self.assertEqual((p.calls(), p.ticket(7), p.saved()), ([], [], None))


if __name__ == '__main__':
    unittest.main()
