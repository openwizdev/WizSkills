#!/usr/bin/env python3
import calendar
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, HERE / file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


fallback, host_tests = load('fallback_under_test', 'fallback.py'), load('host_tests', 'test-host.py')
REPO = host_tests.REPO
CHOICE = {'amber': 'claude-code:synth-opus:high:amber', 'indigo': 'codex:synth-sol:medium:indigo',
          'jade': 'codex:vendor/synth:low:jade', 'violet': 'gemini:synth-neon:high:violet'}
LANE = {'amber': 'local:claude:amber', 'indigo': 'local:codex:indigo', 'jade': 'local:codex:jade',
        'violet': 'local:gemini:violet'}
T12 = '2030-06-12T12:00:00Z'
CASES = json.loads('''[
 {"id": "full-window", "order": ["amber", "indigo", "jade"], "steps": [
   {"at": "2030-06-12T12:00:00Z", "lanes": {"amber": {"used": 100}, "indigo": {"reserved": true}},
    "launch": "jade", "cards": 1}]},
 {"id": "usage-limit-start-refusal", "order": ["amber", "indigo"], "steps": [
   {"at": "2030-06-12T12:00:00Z", "event": ["start-refusal", "amber"], "launch": "indigo", "cards": 1}]},
 {"id": "run-limit-outcome", "order": ["amber", "indigo"], "steps": [
   {"at": "2030-06-12T12:00:00Z", "event": ["run-limit", "amber"], "launch": "indigo", "cards": 1}]},
 {"id": "all-limited", "order": ["amber", "indigo"], "steps": [
   {"at": "2030-06-12T12:00:00Z", "lanes": {"amber": {"used": 100}, "indigo": {"used": 100}},
    "launch": null, "cards": 0}]},
 {"id": "reset-and-repeat", "order": ["amber", "indigo"], "steps": [
   {"at": "2030-06-12T12:00:00Z", "lanes": {"amber": {"used": 100, "resets": "2030-06-12T13:00:00Z"}},
    "launch": "indigo", "cards": 1},
   {"at": "2030-06-12T12:05:00Z", "lanes": {"amber": {"used": 100, "resets": "2030-06-12T13:00:00Z"}},
    "launch": "indigo", "cards": 0},
   {"at": "2030-06-12T13:05:00Z", "lanes": {"amber": {"used": 0, "resets": "2030-06-12T14:00:00Z"}},
    "launch": "amber", "cards": 1},
   {"at": "2030-06-12T13:10:00Z", "lanes": {"amber": {"used": 0, "resets": "2030-06-12T14:00:00Z"}},
    "launch": "amber", "cards": 0}]},
 {"id": "no-budget-order", "order": ["indigo", "jade", "amber"], "steps": [
   {"at": "2030-06-12T12:00:00Z", "lanes": {"indigo": {"signed_in": false}}, "launch": "jade", "cards": 0}]},
 {"id": "ineligible-lanes", "order": ["amber", "indigo", "jade", "violet"], "steps": [
   {"at": "2030-06-12T12:00:00Z",
    "lanes": {"amber": {"signed_in": false}, "indigo": {"reserved": true}, "jade": {"used": 100}},
    "launch": "violet", "cards": 0}]}
]''')


def at(text):
    return calendar.timegm(time.strptime(text, fallback.UTC))


def plan(order, lanes=None, role='builder'):
    lanes = lanes or {}
    rows = []
    for name in order:
        given = lanes.get(name, {})
        signed_in = given.get('signed_in', True)
        rows.append({'lane': LANE[name], 'label': name, 'driver': 'local', 'source': 'synthetic meter',
                     'status': 'signed-in' if signed_in else 'signed-out', 'checked_at': T12,
                     'windows': [{'label': 'session', 'used_percent': given.get('used', 0),
                                  'resets_at': given.get('resets')}] if signed_in else []})
    return {'roles': {role: [{'choice': CHOICE[name], 'lane': LANE[name],
                              'reserved': lanes.get(name, {}).get('reserved', False)} for name in order]},
            'usage': {'schema': 'openwiz.usage.v1', 'lanes': rows}}


class Folder(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ['rm', '-rf', str(self.dir)])
        self.plan = self.dir / 'plan.json'
        self.sent = []

    def write(self, repo, number, transition):
        self.sent.append(dict(transition))
        return 'posted %d' % (9000 + len(self.sent))

    def put(self, order, lanes=None, role='builder'):
        self.plan.write_text(json.dumps(plan(order, lanes, role)))

    def state(self):
        return json.loads(fallback.state_path(self.plan).read_text())


class Scenarios(Folder):
    def test_each_usage_routing_case_launches_its_lane_and_sends_its_cards(self):
        self.assertEqual([c['id'] for c in CASES], ['full-window', 'usage-limit-start-refusal', 'run-limit-outcome',
                                                    'all-limited', 'reset-and-repeat', 'no-budget-order',
                                                    'ineligible-lanes'])
        for case in CASES:
            self.setUp()
            for index, step in enumerate(case['steps']):
                with self.subTest(case=case['id'], step=index):
                    self.put(case['order'], step.get('lanes'))
                    if 'event' in step:
                        fallback.record_limit(self.plan, LANE[step['event'][1]], step['event'][0], None, at(step['at']))
                    before = len(self.sent)
                    found = fallback.consult(self.plan, REPO, 7, 'builder', at(step['at']), self.write)
                    want = step['launch'] and CHOICE[step['launch']]
                    self.assertEqual(found['entry'] and found['entry']['choice'], want)
                    self.assertEqual(len(self.sent) - before, step['cards'])
                    self.assertEqual(found['notes'], [])

    def test_a_switch_and_a_return_send_the_exact_transition(self):
        self.put(['amber', 'indigo'], {'amber': {'used': 100, 'resets': '2030-06-12T13:00:00Z'}})
        fallback.consult(self.plan, REPO, 7, 'builder', at(T12), self.write)
        self.put(['amber', 'indigo'], {'amber': {'used': 3, 'resets': '2030-06-12T18:00:00Z'}})
        fallback.consult(self.plan, REPO, 8, 'builder', at('2030-06-12T13:00:00Z'), self.write)
        self.assertEqual(self.sent, [
            {'role': 'builder', 'from': CHOICE['amber'], 'to': CHOICE['indigo'], 'reason': 'window full',
             'observed_at': T12, 'resets_at': '2030-06-12T13:00:00Z'},
            {'role': 'builder', 'from': CHOICE['indigo'], 'to': CHOICE['amber'], 'reason': 'window reset',
             'observed_at': '2030-06-12T13:00:00Z', 'resets_at': '2030-06-12T18:00:00Z'}])
        self.assertEqual(self.state()['roles']['builder'], {'card': 'posted 9002', 'current': CHOICE['amber'],
                                                            'pending': []})

    def test_a_recorded_limit_holds_until_its_reset_then_the_launch_returns(self):
        self.put(['amber', 'indigo'])
        until = fallback.record_limit(self.plan, LANE['amber'], 'start-refusal', '2030-06-12T14:00:00Z', at(T12))
        self.assertEqual(until, at('2030-06-12T14:00:00Z'))
        launches = [fallback.consult(self.plan, REPO, 7, 'builder', at(when), self.write)['entry']['choice']
                    for when in ('2030-06-12T12:01:00Z', '2030-06-12T13:59:59Z', '2030-06-12T14:00:00Z')]
        self.assertEqual(launches, [CHOICE['indigo'], CHOICE['indigo'], CHOICE['amber']])
        self.assertEqual([(t['reason'], t['resets_at']) for t in self.sent],
                         [('start refused', '2030-06-12T14:00:00Z'), ('window reset', None)])
        self.assertEqual(self.state()['limits'], {})
        self.assertEqual(fallback.record_limit(self.plan, LANE['indigo'], 'run-limit', None, at(T12)), at(T12) + 600)
        self.assertEqual(fallback.record_limit(self.plan, LANE['indigo'], 'run-limit', '2030-06-12T12:05:00Z',
                                               at(T12)), at(T12) + 600)

    def test_an_unknown_card_write_keeps_the_switch_and_is_sent_once_more(self):
        outcomes = ['unknown: #7 could not be read before writing; nothing was written', 'posted 9001']

        def flaky(repo, number, transition):
            self.sent.append((number, transition['to']))
            if outcomes[0].startswith('unknown'):
                raise fallback.Stop(outcomes.pop(0))
            return outcomes[0]
        self.put(['amber', 'indigo'], {'amber': {'used': 100, 'resets': '2030-06-12T13:00:00Z'}})
        first = fallback.consult(self.plan, REPO, 7, 'builder', at(T12), flaky)
        self.assertEqual(first['entry']['choice'], CHOICE['indigo'])
        self.assertEqual(len(first['notes']), 1)
        held = self.state()['roles']['builder']
        self.assertEqual((held['current'], len(held['pending']), held['card']), (CHOICE['indigo'], 1, None))
        second = fallback.consult(self.plan, REPO, 8, 'builder', at('2030-06-12T12:05:00Z'), flaky)
        self.assertEqual((second['entry']['choice'], second['transition'], second['notes']),
                         (CHOICE['indigo'], None, []))
        self.assertEqual(self.sent, [(7, CHOICE['indigo']), (7, CHOICE['indigo'])])
        self.assertEqual(self.state()['roles']['builder'], {'card': 'posted 9001', 'current': CHOICE['indigo'],
                                                            'pending': []})
        third = fallback.consult(self.plan, REPO, 9, 'builder', at('2030-06-12T12:10:00Z'), flaky)
        self.assertEqual((third['transition'], len(self.sent)), (None, 2))

    def queue_behind(self, later):
        outcomes = {7: ['unknown: #7 could not be read before writing; nothing was written', later]}

        def feed(repo, number, transition):
            self.sent.append((number, transition['to']))
            told = outcomes.get(number, ['posted %d' % (9000 + number)])
            outcome = told.pop(0) if len(told) > 1 else told[0]
            if not outcome.startswith(fallback.SETTLED):
                raise fallback.Stop(outcome)
            return outcome
        week = '2030-06-19T12:00:00Z'
        order = ['amber', 'indigo', 'jade']
        self.put(order, {'amber': {'used': 100, 'resets': week}})
        fallback.consult(self.plan, REPO, 7, 'builder', at(T12), feed)
        self.put(order, {'amber': {'used': 100, 'resets': week},
                         'indigo': {'used': 100, 'resets': '2030-06-12T13:00:00Z'}})
        switched = fallback.consult(self.plan, REPO, 8, 'builder', at('2030-06-12T12:05:00Z'), feed)
        self.put(order, {'amber': {'used': 100, 'resets': week}, 'indigo': {'used': 0}})
        returned = fallback.consult(self.plan, REPO, 9, 'builder', at('2030-06-12T13:05:00Z'), feed)
        return switched, returned

    def test_a_card_refused_for_good_leaves_the_queue_and_later_cards_land(self):
        for refusal in ('refused: #7 is not open, so the feed would show no card; nothing was written',
                        "refused: the transition's role is not a feed v1 role",
                        "refused: the transition's to equals its from, so nothing switched",
                        'refused: a card goes on OWNER/NAME and a positive issue or pull request number'):
            self.setUp()
            with self.subTest(refusal=refusal):
                switched, returned = self.queue_behind(refusal)
                self.assertEqual(self.sent, [(7, CHOICE['indigo']), (7, CHOICE['indigo']), (8, CHOICE['jade']),
                                             (9, CHOICE['indigo'])])
                self.assertEqual(self.state()['roles']['builder'], {'card': 'posted 9009', 'current': CHOICE['indigo'],
                                                                    'pending': []})
                self.assertEqual(switched['notes'], ['the quota card on #7 is dropped (%s)' % refusal])
                self.assertEqual(returned['notes'], [])

    def test_a_card_held_by_a_busy_lock_stays_first_in_the_queue(self):
        busy = 'refused: another quota card write is running on this machine; nothing was written'
        switched, returned = self.queue_behind(busy)
        self.assertEqual(self.sent, [(7, CHOICE['indigo']), (7, CHOICE['indigo']), (7, CHOICE['indigo'])])
        self.assertEqual([p['number'] for p in self.state()['roles']['builder']['pending']], [7, 9])
        self.assertEqual(switched['notes'], ['the quota card on #7 is not written yet (%s); the next start sends it '
                                             'again' % busy])

    def test_a_plan_or_state_that_is_not_exactly_itself_decides_nothing(self):
        good = plan(['amber', 'indigo'], {'amber': {'used': 100}})
        twice = json.loads(json.dumps(good))
        twice['usage']['lanes'].append(dict(twice['usage']['lanes'][0], windows=[]))
        same = json.loads(json.dumps(good))
        same['roles']['builder'][1]['choice'] = CHOICE['amber']
        odd = json.loads(json.dumps(good))
        odd['usage']['lanes'][0]['windows'][0]['used_percent'] = '100'
        bad = {'lane twice': json.dumps(twice), 'choice twice': json.dumps(same), 'percent as text': json.dumps(odd),
               'repeated key': json.dumps(good)[:-1] + ', "usage": {}}', 'cut short': json.dumps(good)[:40],
               'extra key': json.dumps(dict(good, now=T12)), 'unknown role': json.dumps(dict(good, roles={'boss': []}))}
        for name, text in bad.items():
            with self.subTest(plan=name):
                self.plan.write_text(text)
                with self.assertRaises(fallback.Unreadable):
                    fallback.consult(self.plan, REPO, 7, 'builder', at(T12), self.write)
                self.assertFalse(fallback.state_path(self.plan).exists())
        self.plan.write_text(json.dumps(good))
        for name, text in {'cut short': '{"limits": {}, "ro', 'another shape': '{"limits": {}, "roles": {}, "x": 1}',
                           'odd role': '{"limits": {}, "roles": {"builder": {"current": 7}}}'}.items():
            with self.subTest(state=name):
                fallback.state_path(self.plan).write_text(text)
                with self.assertRaises(fallback.Unreadable):
                    fallback.consult(self.plan, REPO, 7, 'builder', at(T12), self.write)
                with self.assertRaises(fallback.Unreadable):
                    fallback.record_limit(self.plan, LANE['amber'], 'run-limit', None, at(T12))
                self.assertEqual(fallback.state_path(self.plan).read_text(), text)
        self.assertEqual(self.sent, [])


class ThroughHost(unittest.TestCase):

    def setUp(self):
        self.p = host_tests.Project(self)
        self.plan = self.p.dir / 'private/plan.json'
        shim = self.p.dir / 'shim'
        shim.mkdir()
        (shim / 'gh.py').write_text(
            'import json, os, re, sys\nargs = sys.argv[1:]\n'
            'route = next((a for a in args if a.startswith("repos/")), "")\n'
            'if "--method" not in args and re.fullmatch(r"repos/[^/]+/[^/]+/issues/[0-9]+", route):\n'
            '    print(json.dumps({"number": int(route.rsplit("/", 1)[1]), "state": "open"}))\n    sys.exit(0)\n'
            'os.execv(sys.executable, [sys.executable, "-I", os.environ["FAKE_GITHUB"], *args])\n')
        (shim / 'gh').write_text('#!/bin/sh\nexec "%s" -I "%s" "$@"\n' % (sys.executable, shim / 'gh.py'))
        (shim / 'gh').chmod(0o755)
        self.readable = {'PATH': '%s:%s' % (shim, self.p.env['PATH']),
                         'FAKE_GITHUB': str(HERE / 'fixtures/fake_github.py')}
        self.env = dict(self.readable, LAUNCH_FLEET_FALLBACK=str(self.plan))

    def put(self, order, lanes=None, role='builder'):
        self.plan.write_text(json.dumps(plan(order, lanes, role)))

    def starts(self):
        return [(c['input']['ticket'], c['input']['harness'], c['input']['model'])
                for c in self.p.calls() if c['command'] == 'start']

    def cards(self, n=7):
        return [first + '\n' + rest for first, rest in self.p.ticket(n) if first == 'openwiz:quota-switch v1']

    def test_a_full_window_starts_the_fallback_entry_and_touches_no_running_job(self):
        self.assertEqual(self.p.host('start', REPO, 5, 'claude', 'synth-opus')[0], 0)
        running = self.p.saved()['runs']['5']
        self.put(['amber', 'indigo', 'jade'], {'amber': {'used': 100, 'resets': '2099-01-01T00:00:00Z'},
                                               'indigo': {'reserved': True}})
        code, out, err = self.p.host('start', REPO, 7, 'claude', 'synth-opus', **self.env)
        self.assertEqual((code, out), (0, 'started #7 on local'))
        self.assertEqual(err, "host.py: quota fallback: #7's builder starts on %s" % CHOICE['jade'])
        self.assertEqual(self.p.host('start', REPO, 8, 'claude', 'synth-opus', **self.env)[:2],
                         (0, 'started #8 on local'))
        self.assertEqual(self.starts(), [(5, 'claude', 'synth-opus'), (7, 'codex', 'vendor/synth'),
                                         (8, 'codex', 'vendor/synth')])
        self.assertEqual([c['command'] for c in self.p.calls()], ['start'] * 3)
        self.assertEqual(self.p.saved()['runs']['5'], running)
        self.assertEqual(self.cards(7), ['openwiz:quota-switch v1\nrole: builder\nfrom: %s\nto: %s\n'
                                         'resets_at: 2099-01-01T00:00:00Z' % (CHOICE['amber'], CHOICE['jade'])])
        self.assertEqual(self.p.ticket(8), [])

    def test_every_entry_at_a_limit_waits_with_no_note_no_retry_and_no_card(self):
        self.put(['amber', 'indigo'], {'amber': {'used': 100}, 'indigo': {'used': 100}})
        code, out, err = self.p.host('start', REPO, 7, 'claude', 'synth-opus', **self.env)
        self.assertEqual((code, err), (1, ''))
        self.assertEqual(out, "waits (usage limit): no entry of the builder's fallback list has room, so #7 was "
                              'not started; the next wake tries again')
        self.assertEqual((self.p.calls(), self.p.ticket(7), self.p.saved()), ([], [], None))
        self.assertEqual(json.loads(fallback.state_path(self.plan).read_text())['roles']['builder']['pending'], [])

    def test_a_recorded_start_refusal_moves_the_next_start_and_the_reset_brings_it_back(self):
        self.put(['amber', 'indigo'])
        cli = [sys.executable, '-I', str(HERE / 'fallback.py'), 'limit']
        env = dict(self.p.env, **self.env)
        r = subprocess.run(cli + [LANE['amber'], 'start-refusal', '2099-01-01T00:00:00Z'], env=env,
                           capture_output=True, text=True, timeout=60)
        self.assertEqual((r.returncode, r.stdout, r.stderr),
                         (0, 'recorded: local:claude:amber takes no new launch until 2099-01-01T00:00:00Z\n', ''))
        self.assertEqual(self.p.host('start', REPO, 7, 'claude', 'synth-opus', **self.env)[0], 0)
        self.assertEqual(self.starts(), [(7, 'codex', 'synth-sol')])
        state = json.loads(fallback.state_path(self.plan).read_text())
        state['limits'][LANE['amber']].update(until=1, resets_at='1970-01-01T00:00:01Z')
        fallback.state_path(self.plan).write_text(json.dumps(state))
        self.put(['amber', 'indigo'], {'amber': {'used': 2, 'resets': '2099-01-02T00:00:00Z'}})
        code, out, err = self.p.host('start', REPO, 8, 'claude', 'synth-opus', **self.env)
        self.assertEqual((code, out, err), (0, 'started #8 on local', ''))
        self.assertEqual(self.starts(), [(7, 'codex', 'synth-sol'), (8, 'claude', 'synth-opus')])
        self.assertEqual(self.cards(7), ['openwiz:quota-switch v1\nrole: builder\nfrom: %s\nto: %s\n'
                                         'resets_at: 2099-01-01T00:00:00Z' % (CHOICE['amber'], CHOICE['indigo'])])
        self.assertEqual(self.cards(8), ['openwiz:quota-switch v1\nrole: builder\nfrom: %s\nto: %s\n'
                                         'resets_at: 2099-01-02T00:00:00Z' % (CHOICE['indigo'], CHOICE['amber'])])
        before = fallback.state_path(self.plan).read_text()
        for args in (['--help'], [LANE['amber']], ['-x:y:z', 'run-limit'], [LANE['amber'], 'run limit'],
                     [LANE['amber'], 'run-limit', '2099-01-01 00:00'], [LANE['amber'] + "'; true", 'run-limit'],
                     [LANE['amber'], 'run-limit', '2099-01-01T00:00:00Z', 'extra']):
            r = subprocess.run(cli + args, env=env, capture_output=True, text=True, timeout=60)
            self.assertEqual((r.returncode, r.stdout), (2, ''), args)
        r = subprocess.run(cli + [LANE['amber'], 'run-limit', '2020-01-01T00:00:00Z'], env=env, capture_output=True,
                           text=True, timeout=60)
        self.assertEqual((r.returncode, r.stdout), (1, 'refused: that reset time has passed, so the lane has room; '
                                                       'nothing was recorded\n'))
        self.assertEqual(fallback.state_path(self.plan).read_text(), before)

    def test_a_card_that_cannot_be_read_back_is_sent_again_and_lands_once(self):
        self.put(['amber', 'indigo'], {'amber': {'used': 100, 'resets': '2099-01-01T00:00:00Z'}})
        unread = dict(self.env, PATH=self.p.env['PATH'])
        code, out, err = self.p.host('start', REPO, 7, 'claude', 'synth-opus', **unread)
        self.assertEqual((code, out), (0, 'started #7 on local'))
        self.assertIn('host.py: the quota card on #7 is not written yet (unknown: #7 could not be read before '
                      'writing; nothing was written); the next start sends it again', err.split('\n'))
        self.assertEqual(self.cards(7), [])
        self.assertEqual(self.p.host('start', REPO, 8, 'claude', 'synth-opus', **self.env)[:2],
                         (0, 'started #8 on local'))
        self.assertEqual(self.p.host('start', REPO, 9, 'claude', 'synth-opus', **self.env)[:2],
                         (0, 'started #9 on local'))
        self.assertEqual(len(self.cards(7)), 1)
        self.assertEqual((self.p.ticket(8), self.p.ticket(9)), ([], []))
        self.assertEqual(self.starts(), [(n, 'codex', 'synth-sol') for n in (7, 8, 9)])

    def test_an_unreadable_plan_or_state_starts_nothing_and_no_plan_changes_nothing(self):
        self.assertEqual(self.p.host('start', REPO, 5, 'claude', 'synth-opus', **self.readable)[:2],
                         (0, 'started #5 on local'))
        self.put(['amber', 'indigo'], {'amber': {'used': 100}}, role='reviewer')
        self.assertEqual(self.p.host('start', REPO, 6, 'claude', 'synth-opus', **self.env)[:2],
                         (0, 'started #6 on local'))
        self.assertEqual(self.starts(), [(5, 'claude', 'synth-opus'), (6, 'claude', 'synth-opus')])
        self.assertFalse(fallback.state_path(self.plan).exists())
        self.plan.write_text('{"roles": {}, "usage": {"schema": "openwiz.usage.v1", "lanes": [')
        code, out, err = self.p.host('start', REPO, 7, 'claude', 'synth-opus', **self.env)
        self.assertEqual((code, out), (2, ''))
        self.assertTrue(err.startswith('host.py: the fallback plan '), err)
        code, out, err = self.p.host('start', REPO, 7, 'claude', 'synth-opus', LAUNCH_FLEET_FALLBACK='plan.json')
        self.assertEqual((code, out, err), (2, '', 'host.py: set LAUNCH_FLEET_FALLBACK to an absolute private JSON '
                                                   'file, outside the checkout'))
        self.assertEqual(len(self.starts()), 2)
        self.assertEqual(self.p.ticket(7), [])


if __name__ == '__main__':
    unittest.main()
