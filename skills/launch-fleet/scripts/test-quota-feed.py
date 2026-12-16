#!/usr/bin/env python3
import fcntl
import importlib.util
import json
import os
import runpy
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
SCRIPT = HERE / 'quota_feed.py'
git_origin = runpy.run_path(str(HERE / 'fixtures/git_origin.py'))['env']
REPO = 'synthetic-owner/synthetic-repo'
FLEET_MD = ('# Fleet settings\n\n## GitHub identity\n\n| Setting | Value |\n| --- | --- |\n'
            '| Record authors | `openwiz[bot]`, `synthetic-owner` |\n')
HOME, SPARE = 'codex:gpt-6.2-sol:medium:codex-work', 'codex:vendor/demo:medium:codex-work'
SWITCH = {'role': 'reviewer', 'from': HOME, 'to': SPARE, 'reason': 'quota out',
          'observed_at': '2026-11-28T11:02:00Z', 'resets_at': '2026-11-28T16:00:00Z'}
RETURN = {'role': 'reviewer', 'from': SPARE, 'to': HOME, 'reason': 'window reset',
          'observed_at': '2026-11-28T16:01:00Z', 'resets_at': '2026-11-28T21:00:00Z'}
SWITCH_CARD = ('openwiz:quota-switch v1\nrole: reviewer\nfrom: codex:gpt-6.2-sol:medium:codex-work\n'
               'to: codex:vendor/demo:medium:codex-work\nresets_at: 2026-11-28T16:00:00Z')
RETURN_CARD = ('openwiz:quota-switch v1\nrole: reviewer\nfrom: codex:vendor/demo:medium:codex-work\n'
               'to: codex:gpt-6.2-sol:medium:codex-work\nresets_at: 2026-11-28T21:00:00Z')
FAKE = r'''
import json, os, sys
path = os.environ["QUOTA_WORLD"]
world = json.load(open(path))
args = sys.argv[1:]
world["calls"].append(args)
def end(code, text=""):
    json.dump(world, open(path, "w"))
    if "--include" in args and not code:
        print("HTTP/2 200 OK\nContent-Type: application/json\n")
    print(text, file=sys.stderr if code else sys.stdout)
    sys.exit(code)
route = next((a for a in args if a.startswith("repos/")), "").split("?")[0]
method = args[args.index("--method") + 1] if "--method" in args else "GET"
base = "repos/%s/issues/%d" % (world["repo"], world["number"])
kind = world["faults"].pop("%s %s" % (method, route[len(base):]), None) if route.startswith(base) else None
if kind == "fail":
    end(1, "HTTP 502")
if (method, route) == ("GET", base):
    end(0, json.dumps({"number": world["number"], "state": world["state"]}))
if (method, route) == ("GET", base + "/comments"):
    end(0, '[[{"id": 1' if kind == "partial" else json.dumps([world["comments"]]))
if (method, route) == ("POST", base + "/comments"):
    world["next_id"] += 1
    body = next(a for a in args if a.startswith("body="))[len("body="):]
    if world.get("return_eol") == "crlf":
        body = body.replace("\n", "\r\n")
    elif world.get("return_eol") == "trailing_lf":
        body = body + "\n"
    made = {"id": world["next_id"], "body": body, "user": {"login": world["me"]}}
    world["comments"].append(made)
    end(1, "connection reset") if kind == "lost" else end(0, json.dumps(made))
end(1, "unexpected gh call")
'''


def comment(cid, body, login='openwiz[bot]'):
    return {'id': cid, 'body': body, 'user': {'login': login}}


class World:

    def __init__(self, test, **extra):
        self.dir = Path(tempfile.mkdtemp())
        test.addCleanup(subprocess.run, ['rm', '-rf', str(self.dir)])
        bin_dir = self.dir / 'bin'
        bin_dir.mkdir()
        (self.dir / 'fake.py').write_text(FAKE)
        (bin_dir / 'gh').write_text('#!/bin/sh\nexec "%s" -I "%s" "$@"\n' % (sys.executable, self.dir / 'fake.py'))
        for name in ('openwiz', 'room-cli', 'curl', 'boat'):
            (bin_dir / name).write_text('#!/bin/sh\necho "$0 $*" >> "%s"\nexit 1\n' % (self.dir / 'notified.log'))
        for tool in bin_dir.iterdir():
            tool.chmod(0o755)
        self.path = self.dir / 'world.json'
        value = {'repo': REPO, 'number': 12, 'me': 'openwiz[bot]', 'state': 'open', 'next_id': 9000,
                 'comments': [], 'calls': [], 'faults': {}}
        value.update(extra)
        self.path.write_text(json.dumps(value))
        self.env = dict(os.environ, PATH='%s:%s' % (bin_dir, os.environ['PATH']), QUOTA_WORLD=str(self.path),
                        HOME=str(self.dir), XDG_STATE_HOME=str(self.dir / 'state'))
        self.env.update(git_origin(self.dir, {REPO: FLEET_MD}))

    def load(self):
        return json.loads(self.path.read_text())

    def fault(self, call, kind):
        value = self.load()
        value['faults'] = {call: kind}
        self.path.write_text(json.dumps(value))

    def run(self, *args):
        r = subprocess.run([sys.executable, '-I', str(SCRIPT), *args], capture_output=True, text=True,
                           env=self.env, cwd=self.dir, timeout=60)
        return r.returncode, r.stdout.strip(), r.stderr.strip()

    def card(self, transition, number=12):
        return self.run(REPO, str(number), json.dumps(transition))[:2]

    def bodies(self):
        return [c['body'] for c in self.load()['comments']]

    def posts(self):
        return [c for c in self.load()['calls'] if 'POST' in c]


class QuotaFeed(unittest.TestCase):
    def test_a_switch_and_a_return_each_write_one_card_in_the_contracts_form(self):
        w = World(self)
        self.assertEqual(w.card(SWITCH), (0, 'posted 9001'))
        self.assertEqual(w.card(RETURN), (0, 'posted 9002'))
        self.assertEqual(w.bodies(), [SWITCH_CARD, RETURN_CARD])

    def test_readback_accepts_crlf_and_trailing_lf_from_github(self):
        for eol in ('crlf', 'trailing_lf'):
            with self.subTest(eol=eol):
                w = World(self, return_eol=eol)
                self.assertEqual(w.card(SWITCH), (0, 'posted 9001'))
                self.assertEqual(w.card(SWITCH), (0, 'kept 9001'))
                self.assertEqual(len(w.posts()), 1)

    def test_repeated_observations_of_one_transition_keep_one_card(self):
        w = World(self)
        self.assertEqual(w.card(SWITCH), (0, 'posted 9001'))
        for seen in ('2026-11-28T11:12:00Z', '2026-11-28T11:22:00Z'):
            self.assertEqual(w.card(dict(SWITCH, observed_at=seen)), (0, 'kept 9001'))
        self.assertEqual((w.bodies(), len(w.posts())), ([SWITCH_CARD], 1))

    def test_a_card_is_one_comment_and_nothing_else_leaves_the_machine(self):
        w = World(self)
        w.card(SWITCH), w.card(RETURN), w.card(SWITCH)
        routes = {(c[c.index('--method') + 1] if '--method' in c else 'GET',
                   next(a for a in c if a.startswith('repos/')).split('?')[0]) for c in w.load()['calls']}
        issue = 'repos/%s/issues/12' % REPO
        self.assertEqual(routes, {('GET', issue), ('GET', issue + '/comments'), ('POST', issue + '/comments')})
        self.assertFalse((w.dir / 'notified.log').exists())
        self.assertEqual([p.name for p in w.dir.rglob('pinged.json')], [])
        self.assertEqual([b for b in w.bodies() if '@' in b], [])

    def test_an_unknown_reset_writes_no_card_and_asks_github_nothing(self):
        w = World(self)
        unknown = {k: v for k, v in SWITCH.items() if k != 'resets_at'}
        for transition in (unknown, dict(unknown, resets_at=None)):
            code, out = w.card(transition)
            self.assertEqual(code, 0)
            self.assertTrue(out.startswith('skipped: unknown reset'), out)
        self.assertEqual((w.bodies(), w.load()['calls']), ([], []))

    def test_a_failed_or_incomplete_read_writes_nothing_and_a_retry_keeps_the_thread(self):
        earlier = [comment(7001, 'launch-fleet: starting'), comment(7002, RETURN_CARD)]
        for fault in ('fail', 'partial'):
            with self.subTest(fault=fault):
                w = World(self, comments=list(earlier))
                w.fault('GET /comments', fault)
                code, out = w.card(SWITCH)
                self.assertEqual(code, 1)
                self.assertTrue(out.startswith('unknown: #12 could not be read') and 'nothing was written' in out, out)
                self.assertEqual((w.load()['comments'], w.posts()), (earlier, []))
                self.assertEqual(w.card(SWITCH), (0, 'posted 9001'))
                self.assertEqual(w.load()['comments'][:2], earlier)
                self.assertEqual(w.bodies()[2:], [SWITCH_CARD])

    def test_a_write_that_fails_or_is_lost_ends_as_one_card_after_a_retry(self):
        for fault, retry in (('fail', 'posted 9001'), ('lost', 'kept 9001')):
            with self.subTest(fault=fault):
                w = World(self)
                w.fault('POST /comments', fault)
                code, out = w.card(SWITCH)
                self.assertEqual(code, 1)
                self.assertTrue(out.startswith('unknown: '), out)
                self.assertEqual(w.card(SWITCH), (0, retry))
                self.assertEqual(w.bodies(), [SWITCH_CARD])

    def test_duplicate_cards_select_the_first_record_authors_and_write_nothing(self):
        w = World(self, comments=[comment(7001, SWITCH_CARD, 'synthetic-visitor'),
                                  comment(7002, SWITCH_CARD.replace('\n', '\r\n') + '\r\n', 'Synthetic-Owner'),
                                  comment(7003, SWITCH_CARD)])
        self.assertEqual(w.card(SWITCH), (0, 'kept 7002'))
        self.assertEqual(w.card(dict(SWITCH, observed_at='2026-11-28T11:30:00Z')), (0, 'kept 7002'))
        self.assertEqual(w.posts(), [])

    def test_a_visitors_copy_is_no_card_so_the_card_is_still_written(self):
        w = World(self, comments=[comment(7001, SWITCH_CARD, 'synthetic-visitor')])
        self.assertEqual(w.card(SWITCH), (0, 'posted 9001'))

    def test_a_transition_the_contract_refuses_is_refused_before_any_read(self):
        w = World(self)
        bad = {'account id': dict(SWITCH, to='codex:vendor/demo:medium:acct_syn_example01'),
               'reset form': dict(SWITCH, resets_at='2026-11-28 16:00'),
               'reset date': dict(SWITCH, resets_at='2026-02-30T16:00:00Z'),
               'same choice': dict(SWITCH, to=HOME),
               'role': dict(SWITCH, role='owner'),
               'misspelt key': dict({k: v for k, v in SWITCH.items() if k != 'resets_at'},
                                    reset_at='2026-11-28T16:00:00Z'),
               'missing lane': {k: v for k, v in SWITCH.items() if k != 'from'},
               'second line': dict(SWITCH, to=SPARE + '\nresets_at: 2026-11-28T16:00:00Z'),
               'mention': dict(SWITCH, to='codex:vendor/demo:medium:@synthetic'),
               'not an object': [SWITCH]}
        for name, transition in bad.items():
            with self.subTest(name=name):
                code, out = w.card(transition)
                self.assertEqual(code, 1)
                self.assertTrue(out.startswith('refused: '), out)
        self.assertEqual(w.load()['calls'], [])

    def test_a_closed_issue_or_an_unread_state_gets_no_card(self):
        w = World(self, state='closed')
        code, out = w.card(SWITCH)
        self.assertEqual((code, out.startswith('refused: #12 is not open')), (1, True), out)
        w = World(self)
        w.fault('GET ', 'fail')
        code, out = w.card(SWITCH)
        self.assertEqual((code, out.startswith('unknown: #12 could not be read')), (1, True), out)
        self.assertEqual(w.posts(), [])

    def test_a_second_writer_on_this_machine_is_refused_while_the_first_holds_the_lock(self):
        w = World(self)
        lock = w.dir / 'state' / 'launch-fleet' / 'quota-feed.lock'
        lock.parent.mkdir(parents=True)
        with open(lock, 'a') as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            code, out = w.card(SWITCH)
        self.assertEqual((code, out.startswith('refused: another quota card write')), (1, True), out)
        self.assertEqual(w.load()['calls'], [])
        self.assertEqual(w.card(SWITCH), (0, 'posted 9001'))

    def test_bad_arguments_exit_2_with_usage_and_ask_github_nothing(self):
        w = World(self)
        good = json.dumps(SWITCH)
        for args in ((), (REPO, '12'), (REPO, '12', good, 'extra'), ('not a repo', '12', good), (REPO, '0', good),
                     (REPO, '--12', good), (good, REPO, '12'), (REPO, '12', '{"role": '), (REPO, '12', "$(touch x)"),
                     (REPO, '12', good[:-1] + ', "resets_at": null}')):
            with self.subTest(args=args):
                code, out, err = w.run(*args)
                self.assertEqual((code, out), (2, ''))
                self.assertIn('quota_feed.py OWNER/NAME NUMBER TRANSITION', err)
        self.assertEqual((w.load()['calls'], (w.dir / 'x').exists()), ([], False))

    def test_the_exported_helper_takes_a_transition_and_returns_the_outcome(self):
        w = World(self)
        spec = importlib.util.spec_from_file_location('quota_feed_under_test', SCRIPT)
        quota_feed = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(quota_feed)
        with mock.patch.dict(os.environ, w.env, clear=True):
            self.assertEqual(quota_feed.card_body(SWITCH), SWITCH_CARD)
            self.assertIsNone(quota_feed.card_body(dict(SWITCH, resets_at=None)))
            self.assertEqual(quota_feed.write_card(REPO, 12, SWITCH), 'posted 9001')
            self.assertEqual(quota_feed.write_card(REPO, 12, dict(SWITCH)), 'kept 9001')
            with self.assertRaises(quota_feed.Stop):
                quota_feed.write_card(REPO, 12, dict(SWITCH, role='owner'))
        self.assertEqual(w.bodies(), [SWITCH_CARD])


if __name__ == '__main__':
    unittest.main()
