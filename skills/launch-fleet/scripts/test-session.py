#!/usr/bin/env python3
from datetime import datetime, timezone
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import runpy
import select
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unicodedata
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent
REPO = 'synthetic-owner/synthetic-repo'
SPEC = '7'
HEAD = 'a' * 40
MODELS = ('## Models\n\n| Role | Harness | Model | Effort | `room-cli thread spawn` flags |\n'
          '| --- | --- | --- | --- | --- |\n'
          '| Orchestrator | Claude Code | Opus 5.5 | High | `--provider claude-code --model synthetic-table-builder '
          '--reasoning-level high` |\n'
          '| Builder | Claude Code | Opus 5.5 | High | `--provider claude-code --model synthetic-table-builder '
          '--reasoning-level high` |\n'
          '| Reviewer | %s | Table | High | `--provider %s --model synthetic-table-reviewer --reasoning-level high` |\n'
          '| Small builder | Claude Code | Actual | Medium | `--provider claude-code --model synthetic-actual-builder '
          '--reasoning-level medium` |\n\n')
FLEET_MD = ('# Fleet settings\n\n' + MODELS % ('Codex', 'codex') + '## CI checks\n\n| Check | Runs |\n| --- | --- |\n'
            '| `check` | everything |\n\n'
            '## GitHub identity\n\n| Setting | Value |\n| --- | --- |\n| Record authors | `synthetic-owner` |\n')
_spec = importlib.util.spec_from_file_location('session_test_status', HERE / 'status.py')
status = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(status)

WORLD = r'''
import fcntl, json, os, sys
from contextlib import contextmanager
from datetime import datetime, timezone
PATH = os.environ['FAKE_WORLD']
def now():
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
@contextmanager
def world():
    with open(PATH + '.lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with open(PATH) as f:
            w = json.load(f)
        try:
            yield w
        finally:
            with open(PATH + '.tmp', 'w') as f:
                json.dump(w, f)
            os.replace(PATH + '.tmp', PATH)
def records(w, n, start='launch-fleet: '):
    return [c['body'].split('\n')[0] for c in w['comments'].get(str(n), [])
            if c['user']['login'] == 'synthetic-owner' and c['body'].startswith(start)]
'''

FAKE_GH = WORLD + r'''
args = sys.argv[1:]
def flag(name):
    return next((a.split('=', 1)[1] for i, a in enumerate(args) if i and args[i - 1] in ('-f', '--raw-field')
                 and a.startswith(name + '=')), None)
def out(value):
    print(json.dumps(value)); sys.exit(0)
with world() as w:
    base = 'repos/%s/' % w['repo']
    if args[:2] == ['pr', 'view']:
        pr = w['prs'][args[2]]
        out({'state': pr['state'], 'statusCheckRollup': pr['checks']})
    if args[:2] == ['api', '-i']:
        w['probes'] = w.get('probes', 0) + 1
        pool = 'graphql' if args[2] == 'graphql' else 'core'
        wait = w['backoff'].get(pool)
        if w['budget'] is None:
            sys.stdout.write('HTTP/2.0 502 Bad Gateway\r\n\r\n'); sys.exit(1)
        reset = int(datetime.now(timezone.utc).timestamp()) + w['reset_in']
        heads = '' if w['bare'] else ('X-Ratelimit-Limit: 5000\r\nX-Ratelimit-Remaining: %d\r\nX-Ratelimit-Reset: %d\r\n'
                                      'X-Ratelimit-Resource: %s\r\n' % (w['budget'], reset, pool))
        if wait:
            sys.stdout.write('HTTP/2.0 403 Forbidden\r\n%sRetry-After: %d\r\n\r\n{"message": "secondary rate limit"}'
                             % (heads, wait))
            sys.exit(1)
        if pool in w['failing']:
            sys.stdout.write('HTTP/2.0 200 OK\r\n%s\r\n{"errors": [{"type": "RATE_LIMITED"}]}' % heads)
            sys.exit(1)
        body = {'data': {'rateLimit': {'remaining': w['budget']}}} if pool == 'graphql' else {'workflow_runs': []}
        sys.stdout.write('HTTP/2.0 200 OK\r\n%s\r\n%s' % (heads, json.dumps(body))); sys.exit(0)
    path = next(a for a in args if a.startswith('repos/'))
    rest, method = path[len(base):].split('?')[0].split('/'), 'GET'
    if '--method' in args:
        method = args[args.index('--method') + 1]
    if rest == ['contents', 'docs', 'agents', 'fleet.md']:
        sys.stdout.write(w['fleet_md']); sys.exit(0)
    if rest == ['actions', 'runs']:
        wanted = path.split('status=')[1].split('&')[0]
        runs = [{'id': 900 + i} for i, job in enumerate(w['jobs']) if job['run_status'] == wanted]
        out([{'total_count': len(runs), 'workflow_runs': runs}])
    if rest[:2] == ['actions', 'runs'] and rest[3:] == ['jobs']:
        job = w['jobs'][int(rest[2]) - 900]
        out([{'total_count': 1, 'jobs': [{k: v for k, v in job.items() if k != 'run_status'}]}])
    if rest[0] == 'issues' and rest[2:] == ['sub_issues']:
        page = [{'number': int(n), 'state': t['state'].lower()} for n, t in sorted(w['tickets'].items())]
        out([page] if '--slurp' in args else page)
    if rest[0] == 'issues' and rest[2:] == ['comments'] and method == 'POST':
        w['next_id'] += 1
        c = {'id': w['next_id'], 'body': flag('body'), 'user': {'login': w['me']},
             'created_at': now(), 'updated_at': now()}
        w['comments'].setdefault(rest[1], []).append(c)
        out(c)
    if rest[0] == 'issues' and rest[2:] == ['comments']:
        for n, items in w.get('on_read', {}).pop(rest[1], {}).items():
            w['comments'].setdefault(n, []).extend(items)
        page = w['comments'].get(rest[1], []) if 'page=2' not in path else []
        if rest[1] in w.get('incomplete_threads', []):
            out([page, None])
        out([page] if '--slurp' in args else page)
    if rest[:2] == ['issues', 'comments']:
        n, c = next((n, c) for n, items in w['comments'].items() for c in items if c['id'] == int(rest[2]))
        if method == 'PATCH':
            if n in w.get('failed_edits', []):
                print('synthetic edit failure', file=sys.stderr); sys.exit(1)
            c.update(body=flag('body'), updated_at=now())
        out(c)
print('unexpected gh call: %s' % ' '.join(args), file=sys.stderr)
sys.exit(1)
'''

FAKE_FLEET = WORLD + r'''
args = sys.argv[1:]
if args[0] == 'claim':
    with world() as w:
        replies = w.get('claim_replies', {}).get(args[1])
        if replies:
            reply = replies.pop(0) if len(replies) > 1 else replies[0]
            if reply.get('out'):
                print(reply['out'])
            if reply.get('err'):
                print(reply['err'], file=sys.stderr)
            if reply.get('hide_review_once'):
                w['hide_review_once'] = True
            sys.exit(reply.get('rc', 0))
    print('go #%s' % args[1]); sys.exit(0)
if args[0] == 'spec':
    with open(os.path.join(os.environ['HOME'], 'fleet.log'), 'a') as log:
        log.write('spec\n')
with world() as w:
    if args[0] == 'overload':
        os.execvp('sh', ['sh', os.environ['FAKE_REAL_FLEET'], *args])
    if args[0] == 'every' and w.get('every_backoff'):
        print('fleet.sh: backing off: ' + w['every_backoff'], file=sys.stderr)
        sys.exit(0)
    if not w['spec_open']:
        print('fleet done #%s: it is not an open spec; delete this fleet thread\'s loop and archive the thread'
              % w['spec'])
        sys.exit(0)
    hide_review = bool(w.pop('hide_review_once', False)) if args[0] == 'spec' else False
    for n, t in sorted(w['tickets'].items(), key=lambda x: int(x[0])):
        if t['state'] != 'OPEN':
            continue
        starts = records(w, n, ('launch-fleet: start', 'launch-fleet: started'))
        if int(n) in w['questions']:
            print('needs-info #%s: a question for the orchestrator' % n)
        elif not starts:
            if w['tickets'].get(w['blocked'].get(n, ''), {}).get('state', 'CLOSED') == 'CLOSED':
                print('start #%s: %s (spec #%s)' % (n, t['title'], w['spec']))
        elif starts[-1] == 'launch-fleet: started' and n in w['branches']:
            print('check start #%s: thread run:%s, branch %s' % (n, n, w['branches'][n]))
        for p, pr in sorted(w['prs'].items()):
            if pr['ticket'] != int(n) or pr['state'] != 'OPEN' or pr['checks'][-1].get('conclusion') != 'SUCCESS':
                continue
            at = '#%s for #%s at %s' % (p, n, pr['head'])
            if records(w, p, 'VERDICT: APPROVE at ' + pr['head']):
                if not (args[0] == 'every' and p in w['every_hide']):
                    print('merge %s: APPROVE and CI green' % at)
            elif not hide_review and not records(w, p, 'launch-fleet: review start'):
                print('review %s: first review' % at)
    if w['tickets'] and all(t['state'] == 'CLOSED' for t in w['tickets'].values()):
        print('spec done #%s: every planned ticket is done; no follow-ups' % w['spec'])
    if args[0] == 'spec' and w.get('green_after_read'):
        w['green_after_read'] = False
        for pr in w['prs'].values():
            pr['checks'][0].update(status='COMPLETED', conclusion='SUCCESS')
'''

FAKE_MERGE = WORLD + r'''
args = sys.argv[1:]
with open(os.path.join(os.environ['HOME'], 'merge.log'), 'a') as log:
    log.write(json.dumps(args) + '\n')
with world() as w:
    pr = w['prs'][args[2]]
    if args[0] == 'admit':
        if pr.get('admit_wait'):
            print('wait: ' + pr['admit_wait'])
        else:
            print('admit: the merge queue re-tests it' if w['queue'] else 'base rule: no merge queue; mergeable: MERGEABLE')
    elif args[0] == 'read' and args[3] != pr['head']:
        print('stop: #%s is at %s, not %s' % (args[2], pr['head'], args[3]))
    elif args[0] == 'read' and w.get('read_pending'):
        w['read_pending'] -= 1
        print('pending: its queue facts disagree; nothing was written, so read it again next wake')
    elif args[0] == 'read':
        print('merged ' + 'f' * 40 if pr['state'] == 'MERGED' else 'queued' if pr.get('queued') else
              'open, the merge queue is on; it left the queue at 2026-01-01T00:00:00Z: synthetic')
    elif w.get('held') or pr.get('held'):
        print('held: ask-due: post the evidence ask on #7 with merge.py ask'); sys.exit(1)
    elif pr.get('outcomes'):
        said = pr['outcomes'].pop(0)
        pr['queued'] = pr.get('queued') or said.startswith('re-queued')
        print(said)
    elif w.get('outcomes'):
        said = w['outcomes'].pop(0)
        pr['queued'] = pr.get('queued') or said.startswith('re-queued')
        print(said)
    elif w.get('pending'):
        w['pending'] -= 1
        print('pending: its queue facts disagree; nothing was written, so read it again next wake')
    elif w['queue']:
        pr['queued'] = True
        print('queued; recorded 1')
    else:
        pr['state'] = 'MERGED'
        w['tickets'][str(pr['ticket'])]['state'] = 'CLOSED'
        print('merged %s; cost posted 1' % ('f' * 40))
'''

HOLDER = r'''
import fcntl, os, sys, time
from pathlib import Path
folder = Path(sys.argv[1])
folder.mkdir(mode=0o700, parents=True)
fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
Path(sys.argv[2]).touch()
while not Path(sys.argv[3]).exists():
    time.sleep(0.01)
folder.rmdir()
os.close(fd)
'''

ROSTER = ('\n## Roster\n\n| Name | Kind | Driver | Roles | Writes as |\n| --- | --- | --- | --- | --- |\n'
          "| Claude Code | harness | local | orchestrator, builder, reviewer | synthetic-owner's App |\n"
          "| Codex | harness | local | reviewer | synthetic-owner's App |\n")
HOST_LOG = r"""
import json, os, runpy, sys
path = %r
if __name__ == '__main__':
    with open(os.path.join(os.environ['HOME'], 'host.log'), 'a') as log:
        log.write(json.dumps(sys.argv[1:]) + '\n')
    os.execv(sys.executable, [sys.executable, '-I', path, *sys.argv[1:]])
else:
    globals().update(runpy.run_path(path))
"""


def stamp():
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def first_session_line(out):
    lines = out.splitlines()
    assert lines[0].startswith('OpenWiz ') and ' · fleet #' in lines[0], out
    return lines[1]


class Session(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='session proof ')
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        git_env = dict(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1', GIT_AUTHOR_NAME='synthetic',
                       GIT_AUTHOR_EMAIL='synthetic@example.invalid', GIT_COMMITTER_NAME='synthetic',
                       GIT_COMMITTER_EMAIL='synthetic@example.invalid')
        writer = self.home / 'writer'
        (writer / 'docs/agents').mkdir(parents=True)
        (writer / 'docs/agents/host.md').write_text('# Host\n\nHost: local\n')
        for args in (['init', '-q', '--bare', '-b', 'trunk', str(self.home / 'origin.git')],
                     ['-C', str(writer), 'init', '-q', '-b', 'trunk'], ['-C', str(writer), 'add', '-A'],
                     ['-C', str(writer), 'commit', '-q', '-m', 'host'],
                     ['-C', str(writer), 'push', '-q', str(self.home / 'origin.git'), 'trunk'],
                     ['clone', '-q', str(self.home / 'origin.git'), str(self.home / 'checkout')]):
            subprocess.run(['git', *args], check=True, capture_output=True, env=dict(os.environ, **git_env))
        driver = self.home / 'adapters/local/driver'
        driver.parent.mkdir(parents=True)
        driver.write_text('#!/bin/sh\nFAKE_DRIVER_HOST=local exec "%s" -I "%s" "$@"\n'
                          % (sys.executable, HERE / 'fixtures/driver.py'))
        self.scripts = self.home / 'skill/scripts'
        self.scripts.mkdir(parents=True)
        shutil.copyfile(HERE / 'session.py', self.scripts / 'session.py')
        for name in ('host.py', 'post.py', 'status.py', 'brief.py', 'heartbeat.py', 'ops-starts.py', 'effects.py',
                     'records.py', 'grants.py', 'checks.py', 'card.py'):
            (self.scripts / name).symlink_to(HERE / name)
        self.program(self.scripts / 'fleet.sh', FAKE_FLEET)
        (self.scripts / 'merge.py').write_text(FAKE_MERGE)
        self.program(self.home / 'bin/gh', FAKE_GH)
        for name in ('claude', 'codex'):
            self.program(self.home / 'bin' / name, 'import sys\nsys.exit(0)\n')
        driver.chmod(0o755)
        self.world = self.home / 'world.json'
        self.world.write_text(json.dumps({'repo': REPO, 'me': 'synthetic-owner', 'fleet_md': FLEET_MD,
                                          'next_id': 100, 'comments': {}, 'tickets': {}, 'prs': {},
                                          'branches': {}, 'questions': [], 'spec': SPEC, 'spec_open': True,
                                          'queue': False, 'every_hide': [], 'blocked': {}, 'budget': 5000,
                                          'jobs': [], 'backoff': {}, 'bare': False, 'failing': [],
                                          'reset_in': 3600}))
        self.log = self.home / 'driver.log'
        path = [d for d in os.environ['PATH'].split(os.pathsep)
                if not any(os.path.exists(os.path.join(d, name)) for name in ('claude', 'codex'))]
        self.env = dict(git_env, HOME=str(self.home), PATH=os.pathsep.join([str(self.home / 'bin'), *path]),
                        FAKE_REAL_FLEET=str(HERE / 'fleet.sh'),
                        OPENWIZ_ADAPTERS=str(self.home / 'adapters'), FAKE_DRIVER_LOG=str(self.log),
                        FAKE_WORLD=str(self.world), LC_ALL='C',
                        LAUNCH_FLEET_OVERLOAD_STATE=str(self.home / 'shared-pause.json'))
        self.git_origin = runpy.run_path(str(HERE / 'fixtures/git_origin.py'))['env']
        self.env.update(self.git_origin(self.home, {REPO: FLEET_MD}))
        key = hashlib.sha256(('%s#%s' % (REPO.lower(), SPEC)).encode()).hexdigest()[:20]
        self.lock_dir = self.home / '.local/state/openwiz-heartbeat' / ('openwiz-heartbeat-' + key)

    def program(self, path, source):
        path.parent.mkdir(parents=True, exist_ok=True)
        (path.parent / (path.name + '.src')).write_text(source)
        path.write_text('#!/bin/sh\nexec "%s" -I "%s.src" "$@"\n' % (sys.executable, path))
        path.chmod(0o755)

    def change(self, edit):
        with open(str(self.world) + '.lock', 'a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            w = json.loads(self.world.read_text())
            edit(w)
            self.world.write_text(json.dumps(w))
        self.env.update(self.git_origin(self.home, {REPO: w['fleet_md']}))

    def tickets(self, *numbers):
        self.change(lambda w: w['tickets'].update({str(n): {'title': 'synthetic %d' % n, 'state': 'OPEN'}
                                                   for n in numbers}))

    def note(self, n, agent, pr=None, harness='Claude Code', model='Opus 5.5', state='done', edit=None, at=None):
        fields = {'agent': agent, 'state': state, 'harness': harness, 'model': model,
                  'skills': 'build-ticket@0.2.1', 'step': 'handed back', 'time': stamp()}
        if pr:
            fields['pr'] = 'https://github.com/%s/pull/%d' % (REPO, pr)
        if edit:
            return self.edit(n, edit, status.body(fields), at=at)
        return self.comment(n, status.body(fields), at=at)

    def comment(self, n, body, *, at=None):
        at = at or stamp()

        def add(w):
            w['next_id'] += 1
            w['comments'].setdefault(str(n), []).append(
                {'id': w['next_id'], 'body': body, 'user': {'login': 'synthetic-owner'}, 'created_at': at,
                 'updated_at': at})
            made.append(w['next_id'])
        made = []
        self.change(add)
        return made[0]

    def edit(self, n, comment, body, *, at=None):
        def patch(w):
            next(c for c in w['comments'][str(n)] if c['id'] == comment).update(body=body, updated_at=at or stamp())
        self.change(patch)

    def green(self, p, n):
        self.change(lambda w: w['prs'].update({str(p): {'ticket': n, 'head': HEAD, 'state': 'OPEN', 'checks': [
            {'__typename': 'CheckRun', 'name': 'check', 'status': 'COMPLETED', 'conclusion': 'SUCCESS'}]}}))

    def approved(self, verdict_first=False, assigned=HEAD, reviewer='Codex', reviewed=12, state='done'):
        self.tickets(5)
        self.comment(5, 'launch-fleet: start checked, branch room/5-synthetic')
        self.note(5, 'builder', pr=12)
        self.green(12, 5)
        records = ['launch-fleet: review started %s\nDriver review: other-family' % assigned,
                   'VERDICT: APPROVE at ' + HEAD]
        for body in reversed(records) if verdict_first else records:
            self.comment(12, body)
        return self.note(5, 'reviewer', pr=reviewed, harness=reviewer, state=state)

    def guard(self):
        now = int(time.time())
        pool = {'remaining': 1000, 'limit': 1000, 'reset_at': now + 3600, 'retry_after': 0}
        seen = self.home / 'observation.json'
        seen.write_text(json.dumps({'repository': REPO, 'observed_at': now, 'complete': True,
                                    'queue': {'complete': True, 'jobs': []},
                                    'budgets': {'rest': pool, 'graphql': pool}}))
        return {'LAUNCH_FLEET_OVERLOAD_INPUT': str(seen), 'LAUNCH_FLEET_OVERLOAD_STATE': str(self.home / 'pause.json')}

    def merges(self):
        path = self.home / 'merge.log'
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def records(self, n):
        w = json.loads(self.world.read_text())
        return [c['body'] for c in w['comments'].get(str(n), []) if c['body'].startswith('launch-fleet: ')]

    def starts(self):
        lines = self.log.read_text().splitlines() if self.log.exists() else []
        return [json.loads(line)['input'] for line in lines if json.loads(line)['command'] == 'start']

    def command(self, *extra):
        return [sys.executable, '-I', str(self.scripts / 'session.py'), 'run', REPO, '--spec', SPEC,
                '--harness', 'claude', '--model', 'synthetic-builder', '--poll', '0.05', '--ci-poll', '0.05', *extra]

    def carry_on(self):
        return 'carry on: ' + shlex.join(['python3', '-I', str((self.scripts / 'session.py').resolve()),
                                          *self.command()[3:]])

    def session(self, *extra, **env):
        process = subprocess.Popen(self.command(*extra), cwd=self.home / 'checkout', env=dict(self.env, **env),
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: process.poll() is None and process.kill())
        return process

    def until(self, condition, what, process):
        end = time.monotonic() + 30
        while not condition():
            if process.poll() is not None:
                self.fail('the session ended before %s: %s' % (what, process.stdout.read() + process.stderr.read()))
            self.assertLess(time.monotonic(), end, 'timed out waiting for ' + what)
            time.sleep(0.02)

    def ended(self, process, code, timeout=30):
        out, err = process.communicate(timeout=timeout)
        self.assertEqual(process.returncode, code, out + err)
        return out

    def test_three_start_in_one_tick_a_fourth_waits_for_the_cap_then_starts_when_a_run_ends(self):
        self.tickets(1, 2, 3, 4)
        process = self.session()
        self.until(lambda: all(self.records(n) == ['launch-fleet: started'] for n in (1, 2, 3)), 'three starts',
                   process)
        self.assertEqual(sorted(s['ticket'] for s in self.starts()), [1, 2, 3])
        self.assertEqual({(s['skill'], s['harness'], s['model']) for s in self.starts()},
                         {('build-ticket', 'claude', 'synthetic-builder')})
        self.assertEqual(self.records(4), [])
        self.assertIsNone(process.poll())
        self.note(2, 'builder')
        self.until(lambda: self.records(4) == ['launch-fleet: started'], 'the fourth start', process)
        self.assertEqual([s['ticket'] for s in self.starts()][3:], [4])
        process.send_signal(signal.SIGINT)
        out = self.ended(process, 130)
        self.assertIn('session: tick 1: started #1, #2, #3; #4 waits for the cap (3)\n', out)
        self.assertIn('session: stopped on interrupt', out)
        self.assertIn(self.carry_on() + '\n', out)
        self.assertFalse(self.lock_dir.exists())

    def test_a_finished_build_gets_its_reviewer_and_an_approved_green_pull_request_merges(self):
        self.tickets(5)
        self.change(lambda w: w['branches'].update({'5': 'room/5-synthetic'}))
        process = self.session('--idle', '10')
        self.until(lambda: self.records(5) == ['launch-fleet: start checked, branch room/5-synthetic'], 'check',
                   process)
        self.green(12, 5)
        self.note(5, 'builder', pr=12)
        self.until(lambda: self.records(12)[:1] and self.records(12)[0].startswith(
            'launch-fleet: review started ' + HEAD), 'the reviewer', process)
        self.assertEqual(self.starts()[1], {'repository': REPO, 'ticket': 12, 'skill': 'review-ticket',
                                            'harness': 'codex', 'model': 'synthetic-table-reviewer'})
        self.assertEqual(self.records(12)[0].split('\n')[1], 'Driver review: other-family')
        self.assertEqual(self.merges(), [])
        time.sleep(1)
        self.comment(12, 'VERDICT: APPROVE at ' + HEAD)
        time.sleep(1)
        self.assertEqual(self.merges(), [])
        self.note(5, 'reviewer', pr=12, harness='Codex')
        out = self.ended(process, 0)
        merges = self.merges()
        self.assertEqual([m[0] for m in merges], ['admit', 'merge'])
        self.assertEqual(merges[1][:5] + merges[1][6:], ['merge', REPO, '12', HEAD, 'check', '--ticket', '5',
                                                         '--base-rule-checked'])
        self.assertIn('#12 merged', out)
        self.assertIn('session: done: spec done #7: every planned ticket is done; no follow-ups\n', out)

    def test_an_inherited_gh_repo_never_names_another_repository_in_the_review_claim(self):
        self.tickets(5)
        self.change(lambda w: w['branches'].update({'5': 'room/5-synthetic'}))
        process = self.session('--idle', '10', GH_REPO='synthetic-owner/synthetic-private')
        self.until(lambda: self.records(5) == ['launch-fleet: start checked, branch room/5-synthetic'], 'check',
                   process)
        self.green(12, 5)
        self.note(5, 'builder', pr=12)
        self.until(lambda: self.records(12)[:1] and self.records(12)[0].startswith(
            'launch-fleet: review started ' + HEAD), 'the reviewer', process)
        claim = self.records(12)[0]
        self.assertIn('pull request %s#12 at %s' % (REPO, HEAD), claim)
        self.assertNotIn('synthetic-private', claim)
        process.send_signal(signal.SIGINT)
        self.ended(process, 130)

    def test_a_spec_whose_planned_tickets_are_done_ends_the_session_as_done(self):
        self.tickets(5)
        self.change(lambda w: w['tickets']['5'].update(state='CLOSED'))
        out = self.ended(self.session(), 0)
        self.assertIn('session: done: spec done #7: every planned ticket is done; no follow-ups\n', out)

    def test_a_spec_gone_from_the_open_list_with_open_tickets_is_not_done(self):
        self.tickets(5)
        self.change(lambda w: w.update(spec_open=False))
        out = self.ended(self.session(), 3)
        self.assertIn('needs you: spec #7 is not an open spec, but its tickets are not all closed', out)
        self.change(lambda w: w['tickets']['5'].update(state='CLOSED'))
        out = self.ended(self.session(), 0)
        self.assertIn('session: done: every ticket of spec #7 is closed\n', out)

    def test_an_approval_from_before_the_current_review_assignment_merges_nothing(self):
        self.approved(verdict_first=True)
        out = self.ended(self.session(**self.guard()), 3)
        self.assertIn("needs you: #12 was not merged: its newest VERDICT is older than its current review "
                      "assignment", out)
        self.assertNotIn('merge', [m[0] for m in self.merges()])

    def test_a_merge_waits_when_the_overload_guard_pauses_or_cannot_see(self):
        self.approved()
        out = self.ended(self.session(LAUNCH_FLEET_OVERLOAD_SUPPLY=self.supplier(waiting=1000)), 3)
        self.assertIn('needs you: fleet.sh overload merge-batch did not admit a merge batch: paused: escalate '
                      '(required_job_wait)', out)
        out = self.ended(self.session(LAUNCH_FLEET_OVERLOAD_SUPPLY=self.supplier()), 3)
        self.assertIn('did not admit a merge batch: paused: escalate (required_job_wait)', out)
        self.assertEqual(self.merges(), [])

    def test_an_approval_for_another_head_or_from_another_reviewer_merges_nothing(self):
        self.approved(assigned='b' * 40)
        out = self.ended(self.session(**self.guard()), 3)
        self.assertIn('needs you: #12 was not merged: its current review assignment is not for ' + HEAD, out)
        self.assertNotIn('merge', [m[0] for m in self.merges()])

    def test_an_approval_without_the_selected_reviewers_note_merges_nothing(self):
        self.approved(reviewer='Claude Code')
        out = self.ended(self.session(**self.guard()), 3)
        self.assertIn("needs you: #12 was not merged: no done note from its selected codex reviewer", out)
        self.assertNotIn('merge', [m[0] for m in self.merges()])

    def test_a_landing_during_a_working_build_unblocks_the_next_ticket(self):
        self.approved()
        self.tickets(6, 7)
        self.comment(6, 'launch-fleet: started')
        self.change(lambda w: w.update(queue=True, blocked={'7': '5'}))
        process = self.session('--idle', '8', **self.guard())
        self.until(lambda: json.loads(self.world.read_text())['prs']['12'].get('queued'), 'the queue', process)
        time.sleep(1)

        def land(w):
            w['prs']['12']['state'] = 'MERGED'
            w['tickets']['5']['state'] = 'CLOSED'
        self.change(land)
        self.until(lambda: self.records(7) == ['launch-fleet: started'], 'the unblocked start', process)
        time.sleep(0.5)
        process.send_signal(signal.SIGINT)
        out = self.ended(process, 130)
        self.assertIn('#12 merged', out)

    def test_an_old_queue_receipt_does_not_hold_a_corrected_head(self):
        self.tickets(5)
        self.comment(5, 'launch-fleet: start checked, branch room/5-synthetic')
        self.note(5, 'builder', pr=12)
        self.green(12, 5)
        self.comment(12, 'launch-fleet: merge queued %s: synthetic' % ('b' * 40))
        process = self.session()
        self.until(lambda: self.records(12)[-1:] and self.records(12)[-1].startswith(
            'launch-fleet: review started ' + HEAD), 'the reviewer of the corrected head', process)
        process.send_signal(signal.SIGINT)
        self.ended(process, 130)

    def test_the_models_rule_can_make_a_review_wait(self):
        self.tickets(5)
        self.comment(5, 'launch-fleet: start checked, branch room/5-synthetic')
        self.note(5, 'builder', pr=12)
        self.green(12, 5)
        self.change(lambda w: w.update(fleet_md=w['fleet_md'].replace(MODELS % ('Codex', 'codex'),
                                                                      MODELS % ('Claude Code', 'claude-code'))))
        out = self.ended(self.session('--idle', '5'), 3)
        self.assertIn('needs you: the review of #12 waits: ops-starts: review_of_claude_built waits', out)
        self.assertEqual(self.starts(), [])

    def test_with_one_harness_the_reviewer_uses_the_checked_builders_model(self):
        (self.home / 'bin/codex').unlink()
        self.tickets(5)
        self.comment(5, 'launch-fleet: start checked, branch room/5-synthetic')
        self.note(5, 'builder', pr=12)
        self.green(12, 5)
        process = self.session()
        self.until(lambda: self.starts(), 'the reviewer', process)
        self.assertEqual(self.starts(), [{'repository': REPO, 'ticket': 12, 'skill': 'review-ticket',
                                          'harness': 'claude', 'model': 'synthetic-table-builder'}])
        self.until(lambda: self.records(12)[:1] and self.records(12)[0].startswith('launch-fleet: review started'),
                   'the record', process)
        self.assertEqual(self.records(12)[0].split('\n')[1], 'Driver review: same-family')
        process.send_signal(signal.SIGINT)
        self.ended(process, 130)

    def test_without_a_queue_a_merge_line_missing_from_every_merges_nothing(self):
        self.approved()
        self.change(lambda w: w['every_hide'].append('12'))
        out = self.ended(self.session(**self.guard()), 3)
        self.assertIn('needs you: #12 was not merged: fleet.sh every no longer prints its merge line', out)
        self.assertEqual([m[0] for m in self.merges()], ['admit'])

    def test_a_queued_merge_is_reported_merged_only_once_it_lands(self):
        self.approved()
        self.change(lambda w: w.update(queue=True))
        process = self.session(**self.guard())
        self.until(lambda: json.loads(self.world.read_text())['prs']['12'].get('queued'), 'the queue', process)
        time.sleep(0.5)
        self.assertIsNone(process.poll())

        def land(w):
            w['prs']['12']['state'] = 'MERGED'
            w['tickets']['5']['state'] = 'CLOSED'
        self.change(land)
        out = self.ended(process, 0)
        self.assertIn('#12 queued', out)
        self.assertLess(out.index('#12 queued'), out.index('#12 merged'))
        self.assertEqual(out.count('#12 merged'), 1)
        self.assertIn('session: done: spec done #7', out)

    def test_the_reviewer_is_the_other_family_of_the_checked_builder(self):
        self.tickets(5)
        self.comment(5, 'launch-fleet: start checked, branch room/5-synthetic')
        self.note(5, 'builder', pr=12, harness='Codex')
        self.green(12, 5)
        process = self.session()
        self.until(lambda: self.records(12)[:1] and self.records(12)[0].startswith(
            'launch-fleet: review started ' + HEAD), 'the reviewer', process)
        self.assertEqual(self.starts(), [{'repository': REPO, 'ticket': 12, 'skill': 'review-ticket',
                                          'harness': 'claude', 'model': 'synthetic-table-builder'}])
        self.assertEqual(self.records(12)[0].split('\n')[1], 'Driver review: other-family')
        process.send_signal(signal.SIGINT)
        self.ended(process, 130)

    def test_a_resumed_session_counts_the_builders_still_running(self):
        self.tickets(1, 2, 3, 4)
        for n in (1, 2, 3):
            self.comment(n, 'launch-fleet: started')
        process = self.session()
        time.sleep(1)
        self.assertIsNone(process.poll(), process.poll() is not None and process.communicate())
        self.assertEqual((self.records(4), self.starts()), ([], []))
        self.note(1, 'builder')
        self.until(lambda: self.records(4) == ['launch-fleet: started'], 'the fourth start', process)
        process.send_signal(signal.SIGINT)
        self.ended(process, 130)

    def test_an_interrupt_during_a_start_stops_at_once_and_the_start_finishes(self):
        self.tickets(3)
        hold = self.home / 'hold'
        hold.touch()
        process = self.session(FAKE_DRIVER_HOLD=str(hold))
        self.until(lambda: len(self.starts()) == 1, 'the start', process)
        time.sleep(0.3)
        process.send_signal(signal.SIGINT)
        out = self.ended(process, 130, timeout=10)
        self.assertIn('session: stopped on interrupt at tick 1', out)
        self.assertIn("#3's start had not answered", out)
        self.assertIn(self.carry_on() + '\n', out)
        self.assertFalse(self.lock_dir.exists())
        hold.unlink()
        runs = self.home / '.local/state/openwiz-heartbeat' / (
            'runs-%s.json' % hashlib.sha256(REPO.lower().encode()).hexdigest()[:20])
        end = time.monotonic() + 20
        while not (runs.exists() and 'local-run-3' in runs.read_text()):
            self.assertLess(time.monotonic(), end, 'the interrupted start never finished')
            time.sleep(0.05)
        while str(self.scripts / 'host.py') in subprocess.run(['ps', '-eo', 'args'], capture_output=True,
                                                              text=True).stdout:
            self.assertLess(time.monotonic(), end, 'the interrupted start never exited')
            time.sleep(0.05)
        self.assertEqual(self.records(3), ['launch-fleet: starting'])

    def test_a_run_that_ends_before_its_start_answers_still_counts_as_ended(self):
        self.tickets(3)
        hold = self.home / 'hold'
        hold.touch()
        process = self.session('--idle', '20', FAKE_DRIVER_HOLD=str(hold))
        self.until(lambda: len(self.starts()) == 1, 'the start', process)
        self.note(3, 'builder')
        time.sleep(1.1)
        hold.unlink()
        out = self.ended(process, 3)
        self.assertIn('needs you: nothing is due on spec #7 and no run or check is going\n', out)

    def test_checks_that_never_finish_stop_the_session_after_idle(self):
        self.tickets(4)
        process = self.session('--idle', '1')
        self.until(lambda: self.records(4) == ['launch-fleet: started'], 'the start', process)
        self.change(lambda w: w['prs'].update({'13': {'ticket': 4, 'head': HEAD, 'state': 'OPEN', 'checks': [
            {'__typename': 'CheckRun', 'name': 'check', 'status': 'IN_PROGRESS', 'conclusion': None}]}}))
        self.note(4, 'builder', pr=13)
        out = self.ended(process, 3)
        self.assertIn('needs you: nothing moved on spec #7 for 1 seconds\n', out)

    def test_a_question_stops_the_session_before_anything_starts(self):
        self.tickets(8, 9)
        self.change(lambda w: w['questions'].append(8))
        out = self.ended(self.session(), 3)
        self.assertIn('session: stopped at tick 1: needs you: needs-info #8: a question for the orchestrator\n',
                      out)
        self.assertIn(self.carry_on() + '\n', out)
        self.assertEqual(self.starts(), [])

    def test_a_refused_start_stops_the_session_and_records_the_refusal(self):
        self.tickets(9)
        out = self.ended(self.session(FAKE_DRIVER_MODE='refuse'), 3)
        self.assertIn("session: stopped at tick 1: needs you: stopped (driver start failed): the local driver "
                      "refused #9's start 3 times", out)
        self.assertEqual(self.records(9)[:1], ['launch-fleet: start refused: driver start failed'])

    def test_a_second_session_and_a_heartbeat_tick_refuse_through_the_shared_lock(self):
        self.tickets(6)
        process = self.session()
        self.until(lambda: self.records(6) == ['launch-fleet: started'], 'the start', process)
        second = subprocess.run(self.command(), cwd=self.home / 'checkout', env=self.env, capture_output=True,
                                text=True, timeout=30)
        self.assertEqual(second.returncode, 1, second.stdout + second.stderr)
        self.assertEqual(second.stdout, 'session: refused: a session or heartbeat tick already runs spec #7\n')
        (self.lock_dir / 'config.json').write_text('{}\n')
        tick = subprocess.run([sys.executable, '-I', str(self.scripts / 'heartbeat.py'), 'run', REPO, SPEC],
                              cwd=self.home / 'checkout', env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual((tick.returncode, tick.stdout), (1, 'heartbeat: a heartbeat operation is already running\n'))
        process.send_signal(signal.SIGINT)
        self.ended(process, 130)
        fd = os.open(self.lock_dir, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            third = subprocess.run(self.command(), cwd=self.home / 'checkout', env=self.env, capture_output=True,
                                   text=True, timeout=30)
        finally:
            os.close(fd)
        self.assertEqual((third.returncode, third.stdout),
                         (1, 'session: refused: a session or heartbeat tick already runs spec #7\n'))
        self.assertEqual(len(self.starts()), 1)

    def test_an_approval_whose_reviewer_note_names_another_pull_request_merges_nothing(self):
        self.approved(reviewed=19)
        out = self.ended(self.session(**self.guard()), 3)
        self.assertIn('needs you: #12 was not merged: no done note from its selected codex reviewer for #12', out)
        self.assertNotIn('merge', [m[0] for m in self.merges()])

    def test_with_one_harness_the_builders_recorded_model_picks_the_review_model(self):
        (self.home / 'bin/codex').unlink()
        self.tickets(5)
        self.comment(5, 'launch-fleet: start checked, branch room/5-synthetic')
        self.note(5, 'builder', pr=12, model='Actual')
        self.green(12, 5)
        process = self.session()
        self.until(lambda: self.records(12)[:1] and self.records(12)[0].startswith('launch-fleet: review started'),
                   'the reviewer', process)
        self.assertEqual([s['model'] for s in self.starts()], ['synthetic-actual-builder'])
        process.send_signal(signal.SIGINT)
        self.ended(process, 130)

    def test_with_one_harness_an_unknown_builder_model_makes_the_review_wait(self):
        (self.home / 'bin/codex').unlink()
        self.tickets(5)
        self.comment(5, 'launch-fleet: start checked, branch room/5-synthetic')
        self.note(5, 'builder', pr=12, model='the-actual-builder')
        self.green(12, 5)
        out = self.ended(self.session('--idle', '5'), 3)
        self.assertIn("needs you: the review of #12 waits: the builder's recorded model the-actual-builder is not "
                      "a claude model in the models rule", out)
        self.assertEqual(self.starts(), [])

    def test_two_specs_of_one_repository_each_get_their_own_observation(self):
        spec = importlib.util.spec_from_file_location('session_batches', HERE / 'session.py')
        session = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(session)
        seen = self.home / 'seen'
        env = dict(self.env, GH_REPO=REPO, LAUNCH_FLEET_OVERLOAD_STATE=str(self.home / 'pause.json'),
                   LAUNCH_FLEET_OVERLOAD_SUPPLY=self.supplier(log=seen))

        def runner(number):
            args = SimpleNamespace(repo=REPO, spec=number, harness='claude', model='synthetic-builder', max=3,
                                   poll=0.05, ci_poll=0.05, idle=5)
            return session.Session(args, 'carry on')
        with mock.patch.dict(os.environ, env, clear=True):
            batches = [threading.Thread(target=runner(n).batch) for n in ('7', '8')]
            for batch in batches:
                batch.start()
            for batch in batches:
                batch.join()
        paths = seen.read_text().split()
        self.assertEqual(len(set(paths)), 2, paths)
        self.assertEqual([Path(path).exists() for path in paths], [False, False])

    def replaced(self):
        self.tickets(5)
        self.comment(5, 'launch-fleet: start checked, branch room/5-synthetic')
        self.note(5, 'builder', pr=12)
        self.green(12, 5)
        self.comment(12, 'launch-fleet: review given up %s: quiet for an hour' % HEAD)
        retired = self.note(5, 'reviewer', pr=12, harness='Codex', state='working')
        self.comment(12, 'launch-fleet: review started %s\nDriver review: other-family' % HEAD)
        return retired

    def test_a_retired_reviewers_late_verdict_and_done_note_merge_nothing(self):
        retired = self.replaced()
        self.comment(12, 'VERDICT: APPROVE at ' + HEAD)
        self.note(5, 'reviewer', pr=12, harness='Codex', edit=retired)
        out = self.ended(self.session(**self.guard()), 3)
        self.assertIn('needs you: #12 was not merged: no done note from its selected codex reviewer for #12, posted '
                      'since that reviewer started', out)
        self.assertEqual(self.merges(), [])
        self.comment(12, 'VERDICT: APPROVE at ' + HEAD)
        self.note(5, 'reviewer', pr=12, harness='Codex')
        out = self.ended(self.session(**self.guard()), 0)
        self.assertEqual([m[0] for m in self.merges()], ['admit', 'merge'])
        self.assertIn('session: tick 1: #12 merged\n', out)

    def test_two_reviewer_notes_since_the_current_reviewer_started_merge_nothing(self):
        self.replaced()
        self.comment(12, 'VERDICT: APPROVE at ' + HEAD)
        self.note(5, 'reviewer', pr=12, harness='Codex')
        self.note(5, 'reviewer', pr=12, harness='Codex')
        out = self.ended(self.session(**self.guard()), 3)
        self.assertIn("needs you: #12 was not merged: 2 reviewer notes were posted on #5 since its reviewer started, "
                      "so its selected reviewer can't be told apart", out)
        self.assertEqual(self.merges(), [])

    def test_an_approval_after_changes_at_the_same_head_needs_the_log_and_merge_decision(self):
        self.replaced()
        self.comment(12, 'VERDICT: CHANGES at ' + HEAD)
        self.comment(12, 'VERDICT: APPROVE at ' + HEAD)
        self.note(5, 'reviewer', pr=12, harness='Codex')
        out = self.ended(self.session(**self.guard()), 3)
        self.assertIn('needs you: #12 was not merged: a VERDICT since its review assignment is not an APPROVE at %s, '
                      'and no log and merge decision for that head follows it' % HEAD, out)
        self.assertEqual(self.merges(), [])

    def test_the_same_reviewers_approval_after_a_log_and_merge_decision_merges(self):
        self.tickets(5)
        self.comment(5, 'launch-fleet: start checked, branch room/5-synthetic')
        self.note(5, 'builder', pr=12)
        self.green(12, 5)
        self.comment(12, 'launch-fleet: review started %s\nDriver review: other-family' % HEAD)
        mine = self.note(5, 'reviewer', pr=12, harness='Codex', state='working')
        self.comment(12, 'VERDICT: CHANGES at ' + HEAD)
        self.comment(12, '**Orchestrator decision:** log and merge: R2 at %s. Polish issues: #9. Why: polish.' % HEAD)
        self.comment(12, 'VERDICT: APPROVE at ' + HEAD)
        self.note(5, 'reviewer', pr=12, harness='Codex', edit=mine)
        out = self.ended(self.session(**self.guard()), 0)
        self.assertEqual([m[0] for m in self.merges()], ['admit', 'merge'])
        self.assertIn('#12 merged', out)

    def test_a_done_note_edited_before_the_verdict_merges_nothing(self):
        self.tickets(5)
        self.comment(5, 'launch-fleet: start checked, branch room/5-synthetic')
        self.note(5, 'builder', pr=12)
        self.green(12, 5)
        self.comment(12, 'launch-fleet: review started %s\nDriver review: other-family' % HEAD)
        self.note(5, 'reviewer', pr=12, harness='Codex')
        time.sleep(1.1)
        self.comment(12, 'VERDICT: APPROVE at ' + HEAD)
        out = self.ended(self.session(**self.guard()), 3)
        self.assertIn('needs you: #12 was not merged: no done note from its selected codex reviewer for #12', out)
        self.assertEqual(self.merges(), [])

    def test_an_approved_green_pull_request_is_merged_once_and_the_session_carries_on(self):
        self.approved()
        self.tickets(6, 7)
        self.change(lambda w: w.update(blocked={'7': '5'}))
        process = self.session()
        self.until(lambda: self.records(7) == ['launch-fleet: started'], 'the ticket the merge unblocked', process)
        self.assertIsNone(process.poll())
        self.assertEqual([m[0] for m in self.merges()], ['admit', 'merge'])
        process.send_signal(signal.SIGINT)
        out = self.ended(process, 130)
        self.assertIn('session: tick 1: started #6; #12 merged\n', out)
        self.assertNotIn('needs you', out)
        self.assertNotIn("launch-fleet's Merging steps", out)
        last = out.rindex('\nsession: ')
        self.assertIn('\nmerged: #12 for #5 at %s\n' % HEAD, out[last:])
        self.assertLess(out.index('\nmerged: #12'), out.index('\ncarry on: '))

    def test_no_merge_stops_at_merge_ready_pull_request_prints_head_and_keeps_flag_in_carry_on(self):
        self.approved()
        self.tickets(6)
        out = self.ended(self.session('--no-merge'), 3)
        self.assertEqual(self.records(6), ['launch-fleet: started'])
        self.assertEqual(self.merges(), [])
        self.assertIn('needs you: build-and-review-only (--no-merge): merge-ready pull request #12 for #5 at ' + HEAD, out)
        carry = [line for line in out.splitlines() if line.startswith('carry on: ')]
        self.assertEqual(len(carry), 1)
        self.assertIn('--no-merge', carry[0])

    def test_no_merge_waits_for_ci_to_turn_green_before_stopping_without_merging(self):
        self.approved()
        self.tickets(6)
        self.comment(6, 'launch-fleet: started')
        self.change(lambda w: w['prs']['12']['checks'][0].update(status='IN_PROGRESS', conclusion=None))
        process = self.session('--no-merge', '--idle', '4', '--poll', '0.1')
        time.sleep(0.5)
        self.assertIsNone(process.poll())
        self.assertEqual(self.merges(), [])
        self.change(lambda w: w['prs']['12']['checks'][0].update(status='COMPLETED', conclusion='SUCCESS'))
        out = self.ended(process, 3)
        self.assertEqual(self.merges(), [])
        self.assertIn('merge-ready pull request #12 for #5 at ' + HEAD, out)

    def test_a_pull_request_that_turns_green_while_a_builder_runs_merges_on_the_next_ci_poll(self):
        self.approved()
        self.tickets(6)
        self.comment(6, 'launch-fleet: started')
        self.change(lambda w: w['prs']['12']['checks'][0].update(status='IN_PROGRESS', conclusion=None))
        process = self.session('--idle', '4', '--poll', '0.2')
        time.sleep(1.5)
        self.assertEqual(self.merges(), [])
        self.change(lambda w: w['prs']['12']['checks'][0].update(status='COMPLETED', conclusion='SUCCESS'))
        turned = time.monotonic()
        self.until(lambda: 'merge' in [m[0] for m in self.merges()], 'the merge', process)
        self.assertLess(time.monotonic() - turned, 2)
        self.assertIsNone(process.poll())
        out = self.ended(process, 3)
        self.assertIn('#12 merged\n', out)
        self.assertIn('needs you: nothing moved on spec #7 for 4 seconds\n', out)
        self.assertLess(out.index('#12 merged'), out.index('nothing moved'))
        self.assertEqual([m[0] for m in self.merges()], ['admit', 'merge'])

    def test_an_idle_builder_with_steady_checks_costs_no_extra_fleet_reads(self):
        self.tickets(6)
        self.comment(6, 'launch-fleet: started')
        self.tickets(5)
        self.comment(5, 'launch-fleet: start checked, branch room/5-synthetic')
        self.note(5, 'builder', pr=12)
        self.green(12, 5)
        self.comment(12, 'launch-fleet: review started %s\nDriver review: other-family' % HEAD)
        self.note(5, 'reviewer', pr=12, harness='Codex')
        out = self.ended(self.session('--idle', '2', '--poll', '0.1'), 3)
        self.assertIn('needs you: nothing moved on spec #7 for 2 seconds\n', out)
        self.assertLessEqual(len((self.home / 'fleet.log').read_text().splitlines()), 2)

    def test_a_merge_that_reads_pending_is_read_again_and_then_merges(self):
        self.approved()
        self.change(lambda w: w.update(pending=1))
        out = self.ended(self.session('--idle', '10'), 0)
        self.assertEqual([m[0] for m in self.merges()], ['admit', 'merge', 'admit', 'merge'])
        self.assertEqual(out.count('#12 merged'), 1)

    def test_a_merge_that_stays_pending_still_stops_at_the_idle_limit(self):
        self.approved()
        self.change(lambda w: w.update(pending=10 ** 6))
        out = self.ended(self.session('--idle', '2', '--ci-poll', '0.2'), 3, timeout=20)
        self.assertIn('needs you: nothing moved on spec #7 for 2 seconds\n', out)
        self.assertNotIn('merged', ''.join(x for x in out.splitlines() if not x.startswith('OpenWiz ')))
        self.assertTrue(out.endswith(' 0 merged. See openwiz.dev/app\n'), out)

    def test_a_late_look_hold_stops_the_session_with_merge_pys_own_line(self):
        self.approved()
        self.change(lambda w: w.update(held=True))
        out = self.ended(self.session(), 3)
        self.assertIn('needs you: #12 did not merge: held: ask-due: post the evidence ask', out)
        self.assertEqual([m[0] for m in self.merges()], ['admit', 'merge'])

    def blocks(self):
        return [r for r in self.records(12) if r.startswith('launch-fleet: merge blocked ')]

    def test_a_reviewer_replaced_before_its_first_note_shows_merges_nothing(self):
        self.tickets(5)
        self.comment(5, 'launch-fleet: start checked, branch room/5-synthetic')
        self.note(5, 'builder', pr=12)
        self.green(12, 5)
        retired = self.comment(12, 'launch-fleet: review started %s\nDriver review: other-family' % HEAD)
        self.comment(12, 'launch-fleet: review given up %s: quiet for an hour' % HEAD)
        self.comment(12, 'launch-fleet: review started %s\nDriver review: other-family' % HEAD)
        self.comment(12, 'VERDICT: APPROVE at ' + HEAD)
        self.note(5, 'reviewer', pr=12, harness='Codex')
        out = self.ended(self.session(**self.guard()), 3)
        why = ("a reviewer of #12 started in comment %d and posted no status note before the next reviewer "
               "started, so a late note from it can't be told from the current reviewer's" % retired)
        self.assertIn('needs you: #12 was not merged: %s; recorded merge blocked %s\n' % (why, HEAD), out)
        self.assertEqual(self.merges(), [])
        self.assertEqual(self.blocks(), ['launch-fleet: merge blocked %s: %s' % (HEAD, why)])

    def test_a_replaced_reviewer_counts_only_with_a_note_for_this_pull_request_before_its_replacement(self):
        self.tickets(5)
        self.comment(5, 'launch-fleet: start checked, branch room/5-synthetic')
        self.note(5, 'builder', pr=12)
        self.green(12, 5)
        retired = self.comment(12, 'launch-fleet: review started %s\nDriver review: other-family' % HEAD)
        self.note(5, 'reviewer', pr=11, harness='Codex', state='working')
        self.comment(12, 'launch-fleet: review started %s\nDriver review: other-family' % HEAD)
        self.comment(12, 'VERDICT: APPROVE at ' + HEAD)
        self.note(5, 'reviewer', pr=12, harness='Codex')
        out = self.ended(self.session(**self.guard()), 3)
        self.assertIn('needs you: #12 was not merged: a reviewer of #12 started in comment %d and posted no status '
                      'note before the next reviewer started' % retired, out)
        self.assertEqual(self.merges(), [])

    def test_a_replaced_reviewer_with_its_own_note_before_the_replacement_lets_the_current_one_merge(self):
        self.tickets(5)
        self.comment(5, 'launch-fleet: start checked, branch room/5-synthetic')
        self.note(5, 'builder', pr=12)
        self.green(12, 5)
        self.comment(12, 'launch-fleet: review started %s\nDriver review: other-family' % HEAD)
        self.note(5, 'reviewer', pr=12, harness='Codex', state='working')
        self.comment(12, 'launch-fleet: review started %s\nDriver review: other-family' % HEAD)
        self.comment(12, 'VERDICT: APPROVE at ' + HEAD)
        self.note(5, 'reviewer', pr=12, harness='Codex')
        out = self.ended(self.session(**self.guard()), 0)
        self.assertEqual([m[0] for m in self.merges()], ['admit', 'merge'])
        self.assertIn('#12 merged', out)
        self.assertEqual(self.blocks(), [])

    def finish_waiting_review(self, note):
        process = self.session('--idle', '10', **self.guard())
        ready, _, _ = select.select([process.stdout], [], [], 30)
        self.assertEqual(ready, [process.stdout], 'the session did not report its review status')
        self.assertTrue(process.stdout.readline().startswith('OpenWiz '))
        self.assertIn('#12 waits for its reviewer to finish', process.stdout.readline())
        self.assertIsNone(process.poll())
        self.assertEqual(self.merges(), [])
        self.note(5, 'reviewer', pr=12, harness='Codex', edit=note)
        out = self.ended(process, 0)
        self.assertEqual([m[0] for m in self.merges()], ['admit', 'merge'])
        self.assertIn('#12 merged', out)
        self.assertEqual(self.blocks(), [])

    def test_an_approval_whose_reviewer_is_still_finishing_waits_for_its_done_note(self):
        self.finish_waiting_review(self.approved(state='working'))

    def test_an_asking_reviewer_stops_the_session_without_a_block_record(self):
        self.approved(state='asking')
        out = self.ended(self.session(**self.guard()), 3)
        self.assertIn('needs you: #12 was not merged: its selected codex reviewer is asking, so it has not '
                      'finished\n', out)
        self.assertEqual(self.merges(), [])
        self.assertEqual(self.blocks(), [])

    def test_a_working_reviewer_without_a_pr_field_still_waits_for_its_done_note(self):
        self.finish_waiting_review(self.approved(reviewed=None, state='working'))

    def test_an_asking_reviewer_without_a_pr_field_stops_without_a_block_record(self):
        self.approved(reviewed=None, state='asking')
        out = self.ended(self.session(**self.guard()), 3)
        self.assertIn('needs you: #12 was not merged: its selected codex reviewer is asking, so it has not '
                      'finished\n', out)
        self.assertEqual(self.merges(), [])
        self.assertEqual(self.blocks(), [])

    def test_a_cloudroom_review_assignment_without_driver_line_recognizes_the_other_family_reviewer(self):
        self.tickets(5)
        self.comment(5, 'launch-fleet: start checked, branch room/5-synthetic')
        self.note(5, 'builder', pr=12)
        self.green(12, 5)
        self.comment(12, 'launch-fleet: review started ' + HEAD)
        self.comment(12, 'VERDICT: APPROVE at ' + HEAD)
        self.note(5, 'reviewer', pr=12, harness='Codex')
        out = self.ended(self.session(**self.guard()), 0)
        self.assertEqual([m[0] for m in self.merges()], ['admit', 'merge'])
        self.assertIn('#12 merged', out)
        self.assertEqual(self.blocks(), [])

    def test_a_pull_request_that_turns_green_right_after_the_fleet_read_merges_on_the_first_ci_poll(self):
        self.approved()
        self.tickets(6)
        self.comment(6, 'launch-fleet: started')
        self.change(lambda w: (w['prs']['12']['checks'][0].update(status='IN_PROGRESS', conclusion=None),
                               w.update(green_after_read=True)))
        process = self.session('--idle', '3', '--poll', '0.1', '--ci-poll', '0.2')
        self.until(lambda: 'merge' in [m[0] for m in self.merges()], 'the merge', process)
        out = self.ended(process, 3)
        self.assertIn('#12 merged\n', out)
        self.assertIn('needs you: nothing moved on spec #7 for 3 seconds\n', out)

    def test_a_queue_entry_that_reads_pending_stays_tracked_until_it_lands(self):
        self.approved()
        self.change(lambda w: w.update(queue=True, read_pending=2))
        process = self.session('--idle', '10', **self.guard())
        self.until(lambda: json.loads(self.world.read_text())['prs']['12'].get('queued'), 'the queue', process)

        def land(w):
            w['prs']['12']['state'] = 'MERGED'
            w['tickets']['5']['state'] = 'CLOSED'
        self.change(land)
        out = self.ended(process, 0)
        self.assertEqual(out.count('#12 merged'), 1)
        self.assertEqual([m[0] for m in self.merges()].count('merge'), 1)

    def test_a_confirmed_requeue_is_tracked_until_it_lands(self):
        self.approved()
        self.change(lambda w: w.update(queue=True, outcomes=['re-queued; recorded 31']))
        process = self.session('--idle', '10', **self.guard())
        self.until(lambda: json.loads(self.world.read_text())['prs']['12'].get('queued'), 'the re-queue', process)
        time.sleep(0.5)
        self.assertIsNone(process.poll())

        def land(w):
            w['prs']['12']['state'] = 'MERGED'
            w['tickets']['5']['state'] = 'CLOSED'
        self.change(land)
        out = self.ended(process, 0)
        self.assertIn('#12 re-queued', out)
        self.assertEqual(out.count('#12 merged'), 1)
        self.assertEqual([m[0] for m in self.merges() if m[0] != 'read'], ['admit', 'merge'])

    def test_a_waiting_or_dropped_merge_is_sent_again_on_the_next_poll(self):
        self.approved()
        self.change(lambda w: w.update(outcomes=['waiting: its required checks run again after the removal',
                                                 'dropped; recorded 32']))
        out = self.ended(self.session('--idle', '10', **self.guard()), 0)
        self.assertEqual([m[0] for m in self.merges()], ['admit', 'merge'] * 3)
        self.assertEqual(out.count('#12 merged'), 1)

    def test_a_head_that_leaves_the_queue_is_reconciled_on_the_ci_poll(self):
        self.approved()
        self.tickets(6)
        self.comment(6, 'launch-fleet: started')
        self.change(lambda w: w.update(queue=True))
        process = self.session('--idle', '6', '--poll', '0.1', '--ci-poll', '0.2', **self.guard())
        self.until(lambda: json.loads(self.world.read_text())['prs']['12'].get('queued'), 'the queue', process)
        time.sleep(0.5)
        self.change(lambda w: w['prs']['12'].update(queued=False))
        self.until(lambda: json.loads(self.world.read_text())['prs']['12'].get('queued'), 'the re-queue', process)

        def land(w):
            w['prs']['12']['state'] = 'MERGED'
            for number in ('5', '6'):
                w['tickets'][number]['state'] = 'CLOSED'

        self.change(land)
        self.ended(process, 0)
        self.assertEqual([m[0] for m in self.merges() if m[0] != 'read'], ['admit', 'merge'] * 2)

    def supplier(self, fails=False, waiting=0, log=None):
        path = self.home / 'supply.py'
        path.write_text(
            'import json, sys, time\n'
            'args = sys.argv[1:]\n'
            'output = args[args.index(\'--output\') + 1]\n'
            'if %r:\n'
            '    with open(%r, \'a\') as log:\n'
            '        log.write(output + \'\\n\')\n'
            '    time.sleep(0.5)\n'
            'if %r:\n'
            '    sys.exit(1)\n'
            'now = int(time.time())\n'
            "pool = {'remaining': 1000, 'limit': 1000, 'reset_at': now + 3600, 'retry_after': 0}\n"
            "jobs = [{'id': '77', 'required': True, 'status': 'queued', 'queued_at': now - %d, 'started_at': None}]\n"
            "seen = {'repository': args[args.index('--repository') + 1], 'observed_at': now, 'complete': True,\n"
            "        'queue': {'complete': True, 'jobs': jobs if %d else []}, 'budgets': {'rest': pool, 'graphql': pool}}\n"
            "with open(output, 'w') as out:\n"
            '    json.dump(seen, out)\n' % (bool(log), str(log), fails, waiting, waiting))
        return str(path)

    def probes(self):
        return json.loads(self.world.read_text()).get('probes', 0)

    def test_with_a_supplier_the_supplier_alone_observes_and_its_failure_denies_the_batch(self):
        self.approved()
        self.change(lambda w: w.update(budget=None))
        out = self.ended(self.session(LAUNCH_FLEET_OVERLOAD_SUPPLY=self.supplier(fails=True)), 3)
        self.assertIn('did not admit a merge batch: paused: unknown (observation_unknown)', out)
        self.assertEqual(self.merges(), [])
        self.assertEqual(self.probes(), 0)
        self.assertFalse((self.home / 'shared-pause.json').exists(),
                         'a supplier that leaves no observation must not latch a pause')
        out = self.ended(self.session(LAUNCH_FLEET_OVERLOAD_SUPPLY=self.supplier()), 0)
        self.assertIn('#12 merged', out)
        self.assertEqual(self.probes(), 0)

    def test_with_a_healthy_supplier_the_session_makes_no_probe_of_its_own(self):
        self.approved()
        out = self.ended(self.session(LAUNCH_FLEET_OVERLOAD_SUPPLY=self.supplier()), 0)
        self.assertIn('#12 merged', out)
        self.assertEqual(self.probes(), 0)

    def test_a_fresh_project_without_a_supplier_merges_an_approved_green_pull_request(self):
        self.approved()
        for name in ('LAUNCH_FLEET_OVERLOAD_STATE', 'LAUNCH_FLEET_OVERLOAD_INPUT', 'LAUNCH_FLEET_OVERLOAD_SUPPLY'):
            self.env.pop(name, None)
        out = self.ended(self.session(), 0)
        self.assertIn('#12 merged', out)
        self.assertEqual([m[0] for m in self.merges()], ['admit', 'merge'])
        self.assertEqual(self.probes(), 0)
        self.assertEqual(sorted(p.name for p in self.lock_dir.parent.glob('overload-*')), [])

    def test_with_a_supplier_but_no_overload_state_nothing_is_merged(self):
        self.approved()
        del self.env['LAUNCH_FLEET_OVERLOAD_STATE']
        out = self.ended(self.session(LAUNCH_FLEET_OVERLOAD_SUPPLY=self.supplier()), 3)
        self.assertIn('needs you: no merge batch: LAUNCH_FLEET_OVERLOAD_SUPPLY is set but LAUNCH_FLEET_OVERLOAD_STATE '
                      "is not, so this session would not share the repository's one overload pause; set it to the "
                      'state path the fleet uses\n', out)
        self.assertEqual(self.merges(), [])

    def test_with_overload_input_but_no_overload_state_nothing_is_merged(self):
        self.approved()
        del self.env['LAUNCH_FLEET_OVERLOAD_STATE']
        out = self.ended(self.session(LAUNCH_FLEET_OVERLOAD_INPUT=str(self.home / 'observation.json')), 3)
        self.assertIn('needs you: no merge batch: LAUNCH_FLEET_OVERLOAD_INPUT is set but LAUNCH_FLEET_OVERLOAD_STATE '
                      "is not, so this session would not share the repository's one overload pause; set it to the "
                      'state path the fleet uses\n', out)
        self.assertEqual(self.merges(), [])

    def test_an_existing_overload_pause_on_configured_state_is_honored_without_a_supplier(self):
        self.approved()
        out = self.ended(self.session(LAUNCH_FLEET_OVERLOAD_SUPPLY=self.supplier(waiting=1000)), 3)
        self.assertIn('did not admit a merge batch: paused: escalate (required_job_wait)', out)
        out = self.ended(self.session(), 3)
        self.assertIn('did not admit a merge batch: paused: escalate (required_job_wait)', out)
        self.assertEqual(self.merges(), [])

    def test_without_a_supplier_a_failed_probe_denies_and_pauses_the_configured_state(self):
        for label, fault in (
            ('rest_error', lambda w: w.update(budget=None)),
            ('graphql_error', lambda w: w.update(failing=['graphql'])),
            ('secondary_backoff', lambda w: w.update(backoff={'core': 60})),
            ('bare_headers', lambda w: w.update(bare=True)),
            ('passed_reset', lambda w: w.update(reset_in=-10)),
        ):
            with self.subTest(label):
                state = self.home / ('pause-%s.json' % label)
                self.change(lambda w: w.update(budget=5000, failing=[], backoff={}, bare=False, reset_in=3600))
                self.approved()
                self.change(fault)
                out = self.ended(self.session(LAUNCH_FLEET_OVERLOAD_STATE=str(state)), 3)
                self.assertIn('did not admit a merge batch: paused: unknown (observation_unknown)', out)
                self.assertEqual(self.merges(), [])
                self.assertGreater(self.probes(), 0)
                self.change(lambda w: w.update(budget=5000, failing=[], backoff={}, bare=False, reset_in=3600))
                out = self.ended(self.session(LAUNCH_FLEET_OVERLOAD_STATE=str(state)), 3)
                self.assertIn('did not admit a merge batch: paused: unknown (observation_unknown)', out)
                self.assertEqual(self.merges(), [])

    def test_without_a_supplier_two_specs_of_one_repository_each_get_their_own_observation(self):
        spec = importlib.util.spec_from_file_location('session_batches_probe', HERE / 'session.py')
        session = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(session)
        seen = []
        original_guarded = session.Session.guarded

        def record(inst, env):
            seen.append(env['LAUNCH_FLEET_OVERLOAD_INPUT'])
            self.assertTrue(Path(env['LAUNCH_FLEET_OVERLOAD_INPUT']).is_file())
            time.sleep(0.2)
            return original_guarded(inst, env)

        env = dict(self.env, GH_REPO=REPO, LAUNCH_FLEET_OVERLOAD_STATE=str(self.home / 'probe-pause.json'))
        env.pop('LAUNCH_FLEET_OVERLOAD_SUPPLY', None)

        def runner(number):
            args = SimpleNamespace(repo=REPO, spec=number, harness='claude', model='synthetic-builder', max=3,
                                   poll=0.05, ci_poll=0.05, idle=5)
            return session.Session(args, 'carry on')

        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(session.Session, 'guarded', record):
            batches = [threading.Thread(target=runner(n).batch) for n in ('7', '8')]
            for batch in batches:
                batch.start()
            for batch in batches:
                batch.join()
        self.assertEqual(len(set(seen)), 2, seen)
        self.assertEqual([Path(path).exists() for path in seen], [False, False])

    def test_a_definitive_refusal_records_merge_blocked_once(self):
        self.approved(reviewer='Claude Code')
        for _ in range(2):
            out = self.ended(self.session(**self.guard()), 3)
            self.assertIn('needs you: #12 was not merged: no done note from its selected codex reviewer', out)
            self.assertIn('; recorded merge blocked %s\n' % HEAD, out)
        self.assertEqual(len(self.blocks()), 1)
        self.assertTrue(self.blocks()[0].startswith('launch-fleet: merge blocked %s: no done note from its '
                                                    'selected codex reviewer for #12' % HEAD))
        self.assertEqual(self.merges(), [])

    def test_a_lock_folder_removed_under_a_contender_is_not_a_second_lock(self):
        holder, ready, release = self.home / 'holder.py', self.home / 'ready', self.home / 'release'
        holder.write_text(HOLDER)
        owner = subprocess.Popen([sys.executable, '-I', str(holder), str(self.lock_dir), str(ready), str(release)])
        self.addCleanup(lambda: owner.poll() is None and owner.kill())
        end = time.monotonic() + 10
        while not ready.exists():
            self.assertLess(time.monotonic(), end)
            time.sleep(0.01)
        spec = importlib.util.spec_from_file_location('session_under_test', HERE / 'session.py')
        session = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(session)
        session.STATE = self.lock_dir.parent
        real, calls = os.open, []

        def handoff(path, *rest, **kw):
            fd = real(path, *rest, **kw)
            if Path(path) == self.lock_dir and not calls:
                calls.append(path)
                release.touch()
                owner.wait(timeout=10)
            return fd
        with mock.patch.object(os, 'open', handoff):
            with session.lock(REPO, SPEC):
                pass_through = os.open
                with mock.patch.object(os, 'open', real):
                    third = subprocess.run(self.command(), cwd=self.home / 'checkout', env=self.env,
                                           capture_output=True, text=True, timeout=30)
                self.assertIs(os.open, pass_through)
        self.assertEqual(calls, [self.lock_dir])
        self.assertEqual((third.returncode, third.stdout),
                         (1, 'session: refused: a session or heartbeat tick already runs spec #7\n'))

    def logged_host(self):
        (self.scripts / 'host.py').unlink()
        (self.scripts / 'host.py').write_text(HOST_LOG % str(HERE / 'host.py'))

    def host_starts(self):
        path = self.home / 'host.log'
        calls = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
        return [c[2:] for c in calls if c[0] == 'start']

    def roster(self, models=MODELS % ('Codex', 'codex'), entries=ROSTER):
        text = FLEET_MD.replace(MODELS % ('Codex', 'codex'), models) + entries
        self.change(lambda w: w.update(fleet_md=text))
        writer = self.home / 'writer'
        (writer / 'docs/agents/fleet.md').write_text(text)
        for args in (['add', '-A'], ['commit', '-q', '-m', 'roster'],
                     ['push', '-q', str(self.home / 'origin.git'), 'trunk']):
            subprocess.run(['git', '-C', str(writer), *args], check=True, capture_output=True, env=self.env)
        (self.home / 'adapters/local/driver').write_text(
            '#!/bin/sh\nFAKE_DRIVER_HOST=local FAKE_EFFORT_MODE=takes exec "%s" -I "%s" "$@"\n'
            % (sys.executable, HERE / 'fixtures/roster/effort/driver.py'))
        self.logged_host()

    def built(self, harness='Claude Code', model='Opus 5.5'):
        self.tickets(5)
        self.comment(5, 'launch-fleet: start checked, branch room/5-synthetic')
        self.note(5, 'builder', pr=12, harness=harness, model=model)
        self.green(12, 5)

    def reviewed(self, *extra):
        process = self.session(*extra)
        self.until(lambda: self.records(12)[:1] and self.records(12)[0].startswith(
            'launch-fleet: review started ' + HEAD), 'the reviewer', process)
        process.send_signal(signal.SIGINT)
        self.ended(process, 130)
        return self.host_starts(), self.starts()

    def test_with_a_roster_a_builder_starts_on_the_builder_row_at_its_effort(self):
        self.roster()
        self.tickets(5)
        process = self.session('--model', 'synthetic-table-builder')
        self.until(lambda: self.records(5) == ['launch-fleet: started'], 'the start', process)
        process.send_signal(signal.SIGINT)
        self.ended(process, 130)
        self.assertEqual(self.host_starts(), [['5', 'claude', 'synthetic-table-builder', '--row', 'Builder']])
        self.assertEqual(self.starts(), [{'repository': REPO, 'ticket': 5, 'skill': 'build-ticket', 'harness': 'claude',
                                          'model': 'synthetic-table-builder', 'effort': 'high'}])

    def test_with_a_roster_the_reviewer_starts_on_the_reviewer_row_at_its_effort(self):
        self.roster((MODELS % ('Codex', 'codex')).replace('| Table | High |', '| Table | Low |'))
        self.built()
        asked, sent = self.reviewed()
        self.assertEqual(asked, [['12', 'codex', 'synthetic-table-reviewer', 'review-ticket', '--row', 'Reviewer']])
        self.assertEqual(sent, [{'repository': REPO, 'ticket': 12, 'skill': 'review-ticket', 'harness': 'codex',
                                 'model': 'synthetic-table-reviewer', 'effort': 'low'}])

    def test_with_a_roster_a_cross_family_fallback_review_starts_on_the_builder_row(self):
        self.roster((MODELS % ('Codex', 'codex')).replace('| Table | High |', '| Table | Low |'))
        self.built(harness='Codex')
        asked, sent = self.reviewed()
        self.assertEqual(asked, [['12', 'claude', 'synthetic-table-builder', 'review-ticket', '--row', 'Builder']])
        self.assertEqual(sent, [{'repository': REPO, 'ticket': 12, 'skill': 'review-ticket', 'harness': 'claude',
                                 'model': 'synthetic-table-builder', 'effort': 'high'}])

    def test_with_a_roster_and_one_harness_the_review_starts_on_the_builders_matched_row(self):
        (self.home / 'bin/codex').unlink()
        self.roster()
        self.built(model='Actual Medium')
        asked, sent = self.reviewed()
        self.assertEqual(asked, [['12', 'claude', 'synthetic-actual-builder', 'review-ticket', '--row',
                                  'Small builder']])
        self.assertEqual(sent, [{'repository': REPO, 'ticket': 12, 'skill': 'review-ticket', 'harness': 'claude',
                                 'model': 'synthetic-actual-builder', 'effort': 'medium'}])

    def test_with_a_roster_and_one_harness_a_builder_model_on_no_worker_row_makes_the_review_wait(self):
        (self.home / 'bin/codex').unlink()
        lead = ('| Orchestrator | Claude Code | Lead | High | `--provider claude-code --model synthetic-lead '
                '--reasoning-level high` |\n')
        rows = (MODELS % ('Codex', 'codex')).split('\n')
        self.roster('\n'.join(rows[:4]) + '\n' + lead + '\n'.join(rows[5:]))
        self.built(model='Lead')
        out = self.ended(self.session('--idle', '5'), 3)
        self.assertIn("needs you: the review of #12 waits: the builder's recorded model Lead is on no builder, "
                      "fixer or reviewer row of the Models table\n", out)
        self.assertEqual((self.host_starts(), self.starts(), self.records(12)), ([], [], []))

    def test_a_later_boat_entry_does_not_exempt_the_selected_local_reviewer(self):
        self.install_boat_driver()
        (self.home / 'bin/codex').unlink()
        entries = ROSTER + "| Boat | host | boat | reviewer | synthetic-owner's App |\n"
        self.roster(entries=entries)
        self.built()
        _, sent = self.reviewed()
        self.assertEqual([(start['harness'], start['model']) for start in sent],
                         [('claude', 'synthetic-table-builder')])
        self.assertEqual(self.records(12)[0].split('\n')[1], 'Driver review: same-family')

    def gemini_roster(self, builder_entry="| antigravity | harness | boat | builder | synthetic-owner's App |\n",
                      reviewer_entry="| Codex | harness | boat | reviewer | synthetic-owner's App |\n"):
        models = (MODELS % ('Codex', 'codex')).replace(
            '| Builder | Claude Code | Opus 5.5 | High | `--provider claude-code --model synthetic-table-builder',
            '| Builder | Antigravity | Neon | High | `--provider antigravity --model gemini-4-neon')
        self.install_boat_driver()
        self.roster(models, entries=ROSTER.split("| Claude Code |")[0] + builder_entry + reviewer_entry)

    def test_the_selected_gemini_builder_label_routes_to_codex(self):
        self.gemini_roster()
        self.built(harness='antigravity via synthetic-owner', model='Neon high effort')
        _, sent = self.reviewed()
        self.assertEqual([(start['harness'], start['model']) for start in sent],
                         [('codex', 'synthetic-table-reviewer')])
        self.assertEqual(self.records(12)[0].split('\n')[1], 'Driver review: other-family')

    def approved_gemini(self, label, model='Table high effort'):
        self.built(harness='Google Antigravity', model='Neon high effort')
        self.comment(12, 'launch-fleet: review started %s\nDriver review: other-family' % HEAD)
        self.comment(12, 'VERDICT: APPROVE at ' + HEAD)
        self.note(5, 'reviewer', pr=12, harness=label, model=model)

    def test_the_selected_codex_reviewer_label_lets_a_gemini_pr_merge(self):
        self.gemini_roster()
        self.approved_gemini('Codex via synthetic-owner')
        self.ended(self.session(**self.guard()), 0)
        self.assertEqual([m[0] for m in self.merges()], ['admit', 'merge'])

    def test_the_selected_generic_reviewer_label_lets_a_gemini_pr_merge(self):
        self.gemini_roster(reviewer_entry="| Boat | host | boat | reviewer | synthetic-owner's App |\n")
        self.approved_gemini('Boat via synthetic-owner')
        self.ended(self.session(**self.guard()), 0)
        self.assertEqual([m[0] for m in self.merges()], ['admit', 'merge'])

    def test_an_unselected_reviewer_label_cannot_merge(self):
        self.gemini_roster(reviewer_entry="| Boat | host | boat | reviewer | synthetic-owner's App |\n"
                           "| Codex | harness | boat | reviewer | synthetic-owner's App |\n")
        self.approved_gemini('Codex via synthetic-owner')
        out = self.ended(self.session(**self.guard()), 3)
        self.assertIn('no done note from its selected codex reviewer', out)
        self.assertEqual(self.merges(), [])

    def test_a_builder_label_and_model_shared_by_two_families_cannot_start_a_review(self):
        self.roster((MODELS % ('Codex', 'codex')).replace('| Table | High |', '| Opus 5.5 | High |'),
                    entries=ROSTER.split("| Claude Code |")[0] +
                    "| Shared | bot | local | builder, reviewer | synthetic-owner's App |\n")
        self.built(harness='Shared via synthetic-owner', model='Opus 5.5 high effort')
        out = self.ended(self.session('--idle', '5'), 3)
        self.assertIn("builder family is unknown or conflicting (Shared via synthetic-owner)", out)
        self.assertEqual(self.starts(), [])

    def test_a_roster_builder_label_works_in_the_local_same_family_fallback(self):
        self.roster()
        (self.home / 'bin/codex').unlink()
        self.built(harness='Claude Code via synthetic-owner', model='Actual medium effort')
        _, sent = self.reviewed()
        self.assertEqual([(start['harness'], start['model']) for start in sent],
                         [('claude', 'synthetic-actual-builder')])
        self.assertEqual(self.records(12)[0].split('\n')[1], 'Driver review: same-family')

    def test_the_selected_same_family_reviewer_label_lets_a_pr_merge(self):
        self.roster()
        self.built(model='Actual Medium')
        self.comment(12, 'launch-fleet: review started %s\nDriver review: same-family' % HEAD)
        self.comment(12, 'VERDICT: APPROVE at ' + HEAD)
        self.note(5, 'reviewer', pr=12, harness='Claude Code via synthetic-owner', model='Actual medium effort')
        self.ended(self.session(**self.guard()), 0)
        self.assertEqual([m[0] for m in self.merges()], ['admit', 'merge'])

    def test_without_a_roster_host_starts_take_the_arguments_they_took_before_rows(self):
        self.logged_host()
        self.tickets(5)
        self.change(lambda w: w['branches'].update({'5': 'room/5-synthetic'}))
        process = self.session()
        self.until(lambda: self.records(5) == ['launch-fleet: start checked, branch room/5-synthetic'], 'check',
                   process)
        self.green(12, 5)
        self.note(5, 'builder', pr=12)
        self.until(lambda: self.records(12)[:1] and self.records(12)[0].startswith(
            'launch-fleet: review started ' + HEAD), 'the reviewer', process)
        process.send_signal(signal.SIGINT)
        self.ended(process, 130)
        self.assertEqual(self.host_starts(), [['5', 'claude', 'synthetic-builder'],
                                              ['12', 'codex', 'synthetic-table-reviewer', 'review-ticket']])
        self.assertEqual(self.starts(), [
            {'repository': REPO, 'ticket': 5, 'skill': 'build-ticket', 'harness': 'claude', 'model': 'synthetic-builder'},
            {'repository': REPO, 'ticket': 12, 'skill': 'review-ticket', 'harness': 'codex',
             'model': 'synthetic-table-reviewer'}])

    def test_lowercase_provider_harnesses_start_other_family_review_and_merge(self):
        self.tickets(5)
        self.comment(5, 'launch-fleet: start checked, branch room/5-synthetic')
        self.note(5, 'builder', pr=12, harness='claude-code')
        self.green(12, 5)
        process = self.session(**self.guard())
        self.until(lambda: self.records(12)[:1] and self.records(12)[0].startswith(
            'launch-fleet: review started ' + HEAD), 'the reviewer', process)
        self.assertEqual(self.starts(), [{'repository': REPO, 'ticket': 12, 'skill': 'review-ticket',
                                          'harness': 'codex', 'model': 'synthetic-table-reviewer'}])
        self.comment(12, 'VERDICT: APPROVE at ' + HEAD)
        self.note(5, 'reviewer', pr=12, harness='codex')
        self.ended(process, 0)
        self.assertEqual([m[0] for m in self.merges()], ['admit', 'merge'])

    def test_one_blocked_review_does_not_abort_remaining_waiting_reviews_in_the_pass(self):
        self.tickets(5, 6)
        self.comment(5, 'launch-fleet: start checked, branch room/5-synthetic')
        self.comment(6, 'launch-fleet: start checked, branch room/6-synthetic')
        self.note(5, 'builder', pr=12, harness='Claude Code')
        self.note(5, 'builder', pr=12, harness='Codex')
        self.note(6, 'builder', pr=13, harness='Claude Code')
        self.green(12, 5)
        self.green(13, 6)
        out = self.ended(self.session('--idle', '5'), 3)
        self.assertIn("needs you: #5's builder family is unknown or conflicting", out)
        self.assertIn('review of #13 started', out)
        self.assertEqual(self.starts(), [{'repository': REPO, 'ticket': 13, 'skill': 'review-ticket',
                                          'harness': 'codex', 'model': 'synthetic-table-reviewer'}])

    def test_a_withdrawn_pre_pr_builder_note_does_not_block_review_admission(self):
        self.tickets(5)
        self.note(5, 'builder', harness='Google Antigravity', model='neon-medium', state='asking')
        self.comment(5, 'launch-fleet: start withdrawn')
        self.comment(5, 'launch-fleet: start checked, branch room/5-synthetic')
        self.note(5, 'builder', pr=12, harness='codex', model='gpt-6.2-sol', state='done')
        self.green(12, 5)
        process = self.session()
        self.until(lambda: self.records(12)[:1] and self.records(12)[0].startswith(
            'launch-fleet: review started ' + HEAD), 'the reviewer', process)
        process.send_signal(signal.SIGINT)
        self.ended(process, 130)
        self.assertEqual(self.starts(), [{'repository': REPO, 'ticket': 12, 'skill': 'review-ticket',
                                          'harness': 'claude', 'model': 'synthetic-table-builder'}])

    def test_an_edited_failed_start_does_not_block_replacement_review(self):
        self.tickets(5)
        claim = self.comment(5, 'launch-fleet: starting', at='2030-01-01T00:00:00Z')
        self.note(5, 'builder', harness='Google Antigravity', state='asking', at='2030-01-01T00:00:01Z')
        self.edit(5, claim, 'launch-fleet: start failed: no branch', at='2030-01-01T00:00:02Z')
        self.comment(5, 'launch-fleet: start checked, branch room/5-replacement', at='2030-01-01T00:00:03Z')
        self.note(5, 'builder', pr=12, harness='codex')
        self.green(12, 5)
        process = self.session()
        self.until(lambda: any(r.startswith('launch-fleet: review started ' + HEAD) for r in self.records(12)),
                   'the replacement reviewer', process)
        self.change(lambda w: w['tickets']['5'].update(state='CLOSED'))
        self.ended(process, 0)
        self.assertEqual(self.starts(), [{'repository': REPO, 'ticket': 12, 'skill': 'review-ticket',
                                          'harness': 'claude', 'model': 'synthetic-table-builder'}])

    def test_an_ambiguous_reset_keeps_the_builder_model_through_review_start(self):
        (self.home / 'bin/codex').unlink()
        self.tickets(5)
        self.note(5, 'builder', pr=12, model='Opus 5.5')
        note = self.note(5, 'builder', model='Actual', state='working', at='2030-01-01T00:00:00Z')
        claim = self.comment(5, 'launch-fleet: starting', at='2030-01-01T00:00:01Z')
        self.edit(5, claim, 'launch-fleet: start failed: no branch', at='2030-01-01T00:00:02Z')
        self.note(5, 'builder', model='Actual', state='working', edit=note, at='2030-01-01T00:00:02Z')
        self.green(12, 5)
        process = self.session()
        self.until(lambda: any(r.startswith('launch-fleet: review started ' + HEAD) for r in self.records(12)),
                   'the review start record', process)
        self.change(lambda w: w['tickets']['5'].update(state='CLOSED'))
        self.ended(process, 0)
        self.assertEqual(self.starts(), [{'repository': REPO, 'ticket': 12, 'skill': 'review-ticket',
                                          'harness': 'claude', 'model': 'synthetic-actual-builder'}])
        self.assertEqual(len(self.records(12)), 1)
        self.assertIn('Driver review: same-family', self.records(12)[0])

    def test_an_edited_reset_preserves_evidence_of_a_branch_created_before_the_edit(self):
        self.tickets(5)
        self.note(5, 'builder', harness='Google Antigravity', state='asking', at='2030-01-01T00:00:00Z')
        claim = self.comment(5, 'launch-fleet: starting', at='2030-01-01T00:00:01Z')
        self.comment(5, 'launch-fleet: start checked, branch room/5-old', at='2030-01-01T00:00:02Z')
        self.edit(5, claim, 'launch-fleet: start failed: no branch', at='2030-01-01T00:00:03Z')
        self.note(5, 'builder', pr=12, harness='codex')
        self.green(12, 5)
        out = self.ended(self.session('--idle', '5'), 3)
        self.assertIn("needs you: #5's builder family is unknown or conflicting", out)
        self.assertEqual(self.starts(), [])
        self.assertEqual(self.records(12), [])

    def test_a_reset_without_a_readable_update_time_cannot_remove_builder_evidence(self):
        self.tickets(5)
        self.note(5, 'builder', harness='Google Antigravity', state='asking')
        self.comment(5, 'launch-fleet: start failed: no branch')
        self.change(lambda w: w['comments']['5'][-1].pop('updated_at'))
        self.note(5, 'builder', pr=12, harness='codex')
        self.green(12, 5)
        out = self.ended(self.session('--idle', '5'), 3)
        self.assertIn("needs you: #5's builder family is unknown or conflicting", out)
        self.assertEqual(self.starts(), [])
        self.assertEqual(self.records(12), [])

    def test_an_incomplete_builder_history_cannot_write_a_review_claim(self):
        self.tickets(5)
        self.note(5, 'builder', pr=12)
        self.green(12, 5)
        self.change(lambda w: w.update(incomplete_threads=['5']))
        self.ended(self.session(), 2)
        self.assertEqual(self.starts(), [])
        self.assertEqual(self.records(12), [])

    def test_a_withdrawn_builder_with_pr_or_checked_branch_still_blocks_as_conflicting(self):
        self.tickets(5, 6)
        self.note(5, 'builder', pr=12, harness='Google Antigravity', model='neon-medium', state='asking')
        self.comment(5, 'launch-fleet: start withdrawn')
        self.note(5, 'builder', pr=12, harness='codex', model='gpt-6.2-sol', state='done')
        self.green(12, 5)
        self.comment(6, 'launch-fleet: start checked, branch room/6-old')
        self.note(6, 'builder', harness='Google Antigravity', model='neon-medium', state='asking')
        self.comment(6, 'launch-fleet: start withdrawn')
        self.note(6, 'builder', pr=13, harness='codex', model='gpt-6.2-sol', state='done')
        self.green(13, 6)
        out = self.ended(self.session('--idle', '5'), 3)
        self.assertIn("needs you: #5's builder family is unknown or conflicting", out)
        self.assertIn("#6's builder family is unknown or conflicting", out)
        self.assertEqual(self.starts(), [])

    def test_a_withdrawn_pre_pr_builder_without_replacement_fails_closed(self):
        self.tickets(5)
        self.note(5, 'builder', harness='Google Antigravity', model='neon-medium', state='asking')
        self.comment(5, 'launch-fleet: start withdrawn')
        self.green(12, 5)
        out = self.ended(self.session('--idle', '5'), 3)
        self.assertIn("needs you: #5's builder family is unknown or conflicting (no builder status note)", out)
        self.assertEqual(self.starts(), [])

    def test_a_contender_start_withdrawn_after_done_builder_keeps_active_builder(self):
        self.tickets(5)
        self.comment(5, 'launch-fleet: started')
        self.note(5, 'builder', pr=12, harness='Claude Code', model='Opus 5.5', state='done')
        self.comment(5, 'launch-fleet: start withdrawn')
        self.green(12, 5)
        process = self.session()
        self.until(lambda: self.records(12)[:1] and self.records(12)[0].startswith(
            'launch-fleet: review started ' + HEAD), 'the reviewer', process)
        process.send_signal(signal.SIGINT)
        self.ended(process, 130)
        self.assertEqual(self.starts(), [{'repository': REPO, 'ticket': 12, 'skill': 'review-ticket',
                                          'harness': 'codex', 'model': 'synthetic-table-reviewer'}])

    def test_refusal_records_definite_non_starts_and_leaves_unknown_for_reconciliation(self):
        spec = importlib.util.spec_from_file_location('session_unit', HERE / 'session.py')
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        edits = []

        class Stub(mod.Session):
            def __init__(self):
                pass

            def edit(self, claim, body):
                edits.append((claim, body))

        stub = Stub()
        kind = 'launch-fleet: review refused %s: %%s' % HEAD
        msg1 = stub.refusal('101', kind, '12', SimpleNamespace(
            returncode=1, stdout="stopped (driver can't run): local driver can't run codex at high effort\n", stderr=''))
        msg2 = stub.refusal('102', kind, '12', SimpleNamespace(
            returncode=1, stdout='Roster refused: row 1 has 4 cells, not 5\n', stderr=''))
        msg3 = stub.refusal('103', kind, '12', SimpleNamespace(
            returncode=1, stdout='unknown: the local driver answered no run; reconcile before any retry\n', stderr=''))
        self.assertTrue(msg1.startswith("stopped (driver can't run)"))
        self.assertIn('Roster refused:', msg2)
        self.assertIn('unknown:', msg3)
        self.assertEqual(edits, [
            ('101', "launch-fleet: review refused %s: driver can't run" % HEAD),
            ('102', 'launch-fleet: review refused %s: the host refused it' % HEAD),
        ])


    def install_boat_driver(self):
        boat = self.home / 'adapters/boat/driver'
        boat.parent.mkdir(parents=True, exist_ok=True)
        boat.write_text(
            '#!/bin/sh\n'
            'if [ "${1:-}" = version ]; then\n'
            '  printf \'{"driver":"boat","records":["openwiz:records v1"],"can":["start","wake","stop","many-at-once","own-sandbox","effort"]}\\n\'\n'
            '  exit 0\n'
            'fi\n'
            'FAKE_DRIVER_HOST=boat exec "%s" -I "%s" "$@"\n'
            % (sys.executable, HERE / 'fixtures/driver.py')
        )
        boat.chmod(0o755)

    def use_boat_host(self):
        writer = self.home / 'writer'
        (writer / 'docs/agents/host.md').write_text('# Host\n\nHost: boat\n')
        for args in (['-C', str(writer), 'add', '-A'],
                     ['-C', str(writer), 'commit', '-q', '-m', 'boat host'],
                     ['-C', str(writer), 'push', '-q', str(self.home / 'origin.git'), 'trunk']):
            subprocess.run(['git', *args], check=True, capture_output=True, env=self.env)
        self.install_boat_driver()

    def test_remote_own_sandbox_driver_starts_other_family_review_without_local_harnesses(self):
        self.use_boat_host()
        (self.home / 'bin/claude').unlink()
        (self.home / 'bin/codex').unlink()
        self.tickets(5)
        self.comment(5, 'launch-fleet: start checked, branch room/5-synthetic')
        self.note(5, 'builder', pr=12, harness='Claude Code')
        self.green(12, 5)
        process = self.session()
        self.until(lambda: self.records(12)[:1] and self.records(12)[0].startswith(
            'launch-fleet: review started ' + HEAD), 'the remote boat reviewer', process)
        self.assertEqual(self.starts(), [{'repository': REPO, 'ticket': 12, 'skill': 'review-ticket',
                                          'harness': 'codex', 'model': 'synthetic-table-reviewer'}])
        self.assertEqual(self.records(12)[0].split('\n')[1], 'Driver review: other-family')
        process.send_signal(signal.SIGINT)
        self.ended(process, 130)

    def test_remote_own_sandbox_driver_does_not_downgrade_to_same_family_with_one_local_harness(self):
        self.use_boat_host()
        (self.home / 'bin/codex').unlink()
        self.tickets(5)
        self.comment(5, 'launch-fleet: start checked, branch room/5-synthetic')
        self.note(5, 'builder', pr=12, harness='Claude Code')
        self.green(12, 5)
        process = self.session()
        self.until(lambda: self.records(12)[:1] and self.records(12)[0].startswith(
            'launch-fleet: review started ' + HEAD), 'the remote other-family reviewer', process)
        self.assertEqual(self.starts(), [{'repository': REPO, 'ticket': 12, 'skill': 'review-ticket',
                                          'harness': 'codex', 'model': 'synthetic-table-reviewer'}])
        self.assertEqual(self.records(12)[0].split('\n')[1], 'Driver review: other-family')
        process.send_signal(signal.SIGINT)
        self.ended(process, 130)

    def test_gemini_builder_gets_configured_other_family_review_and_approval_merges(self):
        self.use_boat_host()
        (self.home / 'bin/claude').unlink()
        (self.home / 'bin/codex').unlink()
        self.tickets(5)
        self.comment(5, 'launch-fleet: start checked, branch room/5-synthetic')
        self.note(5, 'builder', pr=12, harness='Google Antigravity', model='Gemini 4 Neon')
        self.green(12, 5)
        process = self.session(**self.guard())
        self.until(lambda: self.records(12)[:1] and self.records(12)[0].startswith(
            'launch-fleet: review started ' + HEAD), 'the reviewer for gemini builder', process)
        self.assertEqual(self.starts(), [{'repository': REPO, 'ticket': 12, 'skill': 'review-ticket',
                                          'harness': 'codex', 'model': 'synthetic-table-reviewer'}])
        self.assertEqual(self.records(12)[0].split('\n')[1], 'Driver review: other-family')
        self.comment(12, 'VERDICT: APPROVE at ' + HEAD)
        self.note(5, 'reviewer', pr=12, harness='Codex')
        self.ended(process, 0)
        self.assertEqual([m[0] for m in self.merges()], ['admit', 'merge'])


    def test_roster_remote_own_sandbox_driver_starts_other_family_review_without_local_harnesses(self):
        self.install_boat_driver()
        (self.home / 'bin/claude').unlink()
        (self.home / 'bin/codex').unlink()
        text = FLEET_MD + ROSTER.replace('| Codex | harness | local |', '| Codex | harness | boat |')
        self.change(lambda w: w.update(fleet_md=text))
        writer = self.home / 'writer'
        (writer / 'docs/agents/fleet.md').write_text(text)
        for args in (['add', '-A'], ['commit', '-q', '-m', 'roster boat reviewer'],
                     ['push', '-q', str(self.home / 'origin.git'), 'trunk']):
            subprocess.run(['git', '-C', str(writer), *args], check=True, capture_output=True, env=self.env)
        self.tickets(5)
        self.comment(5, 'launch-fleet: start checked, branch room/5-synthetic')
        self.note(5, 'builder', pr=12, harness='Claude Code')
        self.green(12, 5)
        process = self.session()
        self.until(lambda: self.records(12)[:1] and self.records(12)[0].startswith(
            'launch-fleet: review started ' + HEAD), 'the rostered boat reviewer', process)
        self.assertEqual(self.starts(), [{'repository': REPO, 'ticket': 12, 'skill': 'review-ticket',
                                          'harness': 'codex', 'model': 'synthetic-table-reviewer',
                                          'effort': 'high'}])
        self.assertEqual(self.records(12)[0].split('\n')[1], 'Driver review: other-family')
        process.send_signal(signal.SIGINT)
        self.ended(process, 130)

    def test_gemini_builder_waits_when_models_rule_has_no_other_family_reviewer(self):
        self.use_boat_host()
        (self.home / 'bin/claude').unlink()
        (self.home / 'bin/codex').unlink()
        gemini_only = (
            '## Models\n\n'
            '| Role | Harness | Model | Effort | `room-cli thread spawn` flags |\n'
            '| --- | --- | --- | --- | --- |\n'
            '| Orchestrator | Antigravity | Neon | High | `--provider antigravity --model gemini-4-neon --reasoning-level high` |\n'
            '| Builder | Antigravity | Neon | High | `--provider antigravity --model gemini-4-neon --reasoning-level high` |\n'
            '| Reviewer | Antigravity | Neon | High | `--provider antigravity --model gemini-4-neon --reasoning-level high` |\n'
            '| Small builder | Antigravity | Neon | Medium | `--provider antigravity --model gemini-4-neon --reasoning-level medium` |\n\n'
        )
        self.change(lambda w: w.update(fleet_md=w['fleet_md'].replace(MODELS % ('Codex', 'codex'), gemini_only)))
        self.tickets(5)
        self.comment(5, 'launch-fleet: start checked, branch room/5-synthetic')
        self.note(5, 'builder', pr=12, harness='Google Antigravity', model='Gemini 4 Neon')
        self.green(12, 5)
        out = self.ended(self.session('--idle', '5'), 3)
        self.assertIn('needs you: the review of #12 waits: ops-starts: review_of_gemini_built waits', out)
        self.assertEqual(self.starts(), [])

    def test_a_merged_ticket_without_builder_done_note_frees_its_cap_slot(self):
        self.tickets(1, 2)
        process = self.session('--max', '1', '--idle', '2')
        self.until(lambda: self.records(1) == ['launch-fleet: started'], 'first start', process)
        self.note(1, 'builder', pr=11, state='working')
        self.green(11, 1)
        self.until(lambda: any(r.startswith('launch-fleet: review started') for r in self.records(11)),
                   'review start', process)
        self.comment(11, 'VERDICT: APPROVE at ' + HEAD)
        self.note(1, 'reviewer', pr=11, harness='Codex', state='done')
        self.until(lambda: json.loads(self.world.read_text())['prs']['11']['state'] == 'MERGED', 'merge 11', process)
        self.until(lambda: self.records(2) == ['launch-fleet: started'], 'second start after merge', process)
        process.send_signal(signal.SIGINT)
        self.ended(process, 130)

    def test_two_builders_finishing_together_both_free_slots_for_next_tick(self):
        self.tickets(1, 2, 3, 4)
        process = self.session('--max', '2', '--idle', '1.5')
        fleet_log = self.home / 'fleet.log'
        self.until(lambda: all(self.records(n) == ['launch-fleet: started'] for n in (1, 2))
                   and fleet_log.exists() and len(fleet_log.read_text().splitlines()) >= 2, 'first two and wait',
                   process)
        self.assertEqual((self.records(3), self.records(4)), ([], []))
        def finish_both(w):
            for n in (1, 2):
                w['next_id'] += 1
                body = status.body({'agent': 'builder', 'state': 'done', 'harness': 'Claude Code',
                                    'model': 'Opus 5.5', 'skills': 'build-ticket@0.2.1', 'step': 'handed back',
                                    'time': stamp()})
                w.setdefault('on_read', {}).setdefault('1', {}).setdefault(str(n), []).append(
                    {'id': w['next_id'], 'body': body, 'user': {'login': 'synthetic-owner'},
                     'created_at': stamp(), 'updated_at': stamp()})
        self.change(finish_both)
        self.until(lambda: all(self.records(n) == ['launch-fleet: started'] for n in (3, 4)), 'next two', process)
        out = self.ended(process, 3)
        self.assertIn('started #3, #4\n', out, out)
        self.assertNotIn('#4 waits for the cap (2)', out, out)

    def test_restored_session_with_later_start_checked_does_not_leak_finished_builder(self):
        self.tickets(1, 2, 3, 4)
        self.comment(1, 'launch-fleet: started')
        self.note(1, 'builder')
        self.comment(3, 'launch-fleet: started')
        self.note(3, 'builder')
        self.comment(3, 'launch-fleet: old builder archived, start 1')
        time.sleep(1.1)
        self.comment(1, 'launch-fleet: start checked, branch room/1-synthetic')
        self.comment(3, 'launch-fleet: start checked, branch room/3-synthetic')
        process = self.session('--max', '2', '--idle', '2')
        self.until(lambda: self.records(2) == ['launch-fleet: started'], 'ticket 2 starts under cap', process)
        time.sleep(0.5)
        self.assertEqual(self.records(4), [], 'restarted ticket 3 must still count against the cap')
        process.send_signal(signal.SIGINT)
        self.ended(process, 130)

    def test_green_uses_latest_run_per_check_name_and_fails_closed_on_ambiguous_reruns(self):
        self.tickets(5)
        self.comment(5, 'launch-fleet: start checked, branch room/5-synthetic')
        self.note(5, 'builder', pr=12, harness='Claude Code')
        cancelled_then_green = [
            {'__typename': 'CheckRun', 'name': 'check', 'status': 'COMPLETED', 'conclusion': 'CANCELLED',
             'startedAt': '2026-11-29T01:18:49Z', 'completedAt': '2026-11-29T01:18:59Z',
             'detailsUrl': 'https://github.com/example/repo/actions/runs/1/job/101'},
            {'__typename': 'CheckRun', 'name': 'check', 'status': 'COMPLETED', 'conclusion': 'SUCCESS',
             'startedAt': '2026-11-29T01:19:01Z', 'completedAt': '2026-11-29T01:19:13Z',
             'detailsUrl': 'https://github.com/example/repo/actions/runs/2/job/102'},
        ]
        self.change(lambda w: w['prs'].update({'12': {'ticket': 5, 'head': HEAD, 'state': 'OPEN',
                                                      'checks': cancelled_then_green}}))
        self.comment(12, 'launch-fleet: review started %s\nDriver review: other-family' % HEAD)
        self.comment(12, 'VERDICT: APPROVE at ' + HEAD)
        self.note(5, 'reviewer', pr=12, harness='Codex')
        process = self.session(**self.guard())
        self.ended(process, 0)
        self.assertEqual([m[0] for m in self.merges()], ['admit', 'merge'])

        spec = importlib.util.spec_from_file_location('session_latest', HERE / 'session.py')
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        class Stub(mod.Session):
            def __init__(self, rollup):
                self.rollup = rollup
                self.prs = {'12': '5'}

            def state(self, p):
                return 'OPEN'

        self.assertTrue(Stub(cancelled_then_green).green('12', ['check']))
        self.assertFalse(Stub([
            {'__typename': 'CheckRun', 'name': 'check', 'status': 'COMPLETED', 'conclusion': 'SUCCESS',
             'startedAt': '2026-11-29T01:18:49Z'},
            {'__typename': 'CheckRun', 'name': 'check', 'status': 'COMPLETED', 'conclusion': 'FAILURE',
             'startedAt': '2026-11-29T01:19:01Z'},
        ]).green('12', ['check']))
        in_progress = [
            {'__typename': 'CheckRun', 'name': 'check', 'status': 'COMPLETED', 'conclusion': 'SUCCESS',
             'startedAt': '2026-11-29T01:18:49Z'},
            {'__typename': 'CheckRun', 'name': 'check', 'status': 'IN_PROGRESS', 'conclusion': None,
             'startedAt': '2026-11-29T01:19:01Z'},
        ]
        self.assertFalse(Stub(in_progress).green('12', ['check']))
        self.assertTrue(Stub(in_progress).checks_running())
        self.assertTrue(Stub([
            {'__typename': 'StatusContext', 'context': 'privacy', 'state': 'FAILURE',
             'startedAt': '2026-11-29T01:18:00Z'},
            {'__typename': 'StatusContext', 'context': 'privacy', 'state': 'SUCCESS',
             'startedAt': '2026-11-29T01:19:00Z'},
        ]).green('12', ['privacy']))
        self.assertFalse(Stub([
            {'__typename': 'CheckRun', 'name': 'check', 'status': 'COMPLETED', 'conclusion': 'CANCELLED'},
            {'__typename': 'CheckRun', 'name': 'check', 'status': 'COMPLETED', 'conclusion': 'SUCCESS'},
        ]).green('12', ['check']))
        self.assertFalse(Stub([
            {'__typename': 'CheckRun', 'name': 'check', 'status': 'COMPLETED', 'conclusion': 'SUCCESS',
             'startedAt': '2026-11-29T01:19:01Z'},
            {'__typename': 'StatusContext', 'context': 'check', 'state': 'FAILURE',
             'createdAt': '2026-11-29T01:18:00Z'},
        ]).green('12', ['check']))


class QueuedReruns(unittest.TestCase):
    def test_zero_start_time_keeps_queued_rerun_pending(self):
        spec = importlib.util.spec_from_file_location('session_queued', HERE / 'session.py')
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        success = {'__typename': 'CheckRun', 'name': 'check', 'status': 'COMPLETED',
                   'conclusion': 'SUCCESS', 'startedAt': '2026-01-01T00:00:00Z',
                   'detailsUrl': 'https://github.com/example/repo/actions/runs/1/job/101'}
        queued = {'__typename': 'CheckRun', 'name': 'check', 'status': 'QUEUED',
                  'conclusion': None, 'startedAt': '0001-01-01T00:00:00Z'}
        merge_line = mod.MERGE.fullmatch(f'merge #12 for #5 at {HEAD}: APPROVE and CI green')
        for url in ('https://github.com/example/repo/actions/runs/2/job/102', ''):
            checks = [dict(queued, detailsUrl=url), success]
            response = json.dumps({'state': 'OPEN', 'statusCheckRollup': checks})
            session = mod.Session(SimpleNamespace(repo=REPO, spec=SPEC, idle=10, ci_poll=1), None)
            session.prs = {'12': '5'}
            session.moved = 0
            with mock.patch.object(mod.post, 'gh', return_value=response):
                with self.subTest(job_url=url, decision='green'):
                    self.assertFalse(session.green('12', ['check']))
                with self.subTest(job_url=url, decision='running'):
                    self.assertTrue(session.checks_running())
                with self.subTest(job_url=url, decision='ready'):
                    self.assertFalse(session.ci_moved())
                with self.subTest(job_url=url, decision='wait'):
                    with mock.patch.object(session, 'closed', return_value=False), \
                         mock.patch.object(mod.time, 'monotonic', return_value=0), mock.patch.object(mod.time, 'sleep'):
                        try:
                            session.wait()
                        except mod.NeedsYou as error:
                            self.fail(str(error))
                with self.subTest(job_url=url, decision='merge'):
                    with mock.patch.object(session, 'checks', return_value=['check']), \
                         mock.patch.object(session, 'approval', return_value=None), \
                         mock.patch.object(session, 'batch'), mock.patch.object(mod, 'script') as script:
                        script.side_effect = [SimpleNamespace(stdout='admit: synthetic', returncode=0),
                                              SimpleNamespace(stdout='merged synthetic', returncode=0)]
                        session.merge([merge_line], [])
                        self.assertEqual([call.args[1] for call in script.call_args_list], [])
                        self.assertEqual(session.held, {'12'})


class OverloadAlarm(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='overload alarm ')
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.state = self.home / 'pause.json'
        self.now = 1_700_000_000

    def observation(self, remaining=1000, jobs=None):
        pool = {'remaining': remaining, 'limit': 1000, 'reset_at': self.now + 3600, 'retry_after': 0}
        return {'repository': 'example/repo', 'observed_at': self.now, 'complete': True,
                'queue': {'complete': True, 'jobs': jobs or []},
                'budgets': {'rest': pool, 'graphql': pool}}

    def guard(self, action, observation=None):
        env = dict(os.environ, GH_REPO='example/repo', LAUNCH_FLEET_OVERLOAD_STATE=str(self.state),
                   LAUNCH_FLEET_NOW=str(self.now))
        env.pop('LAUNCH_FLEET_OVERLOAD_SUPPLY', None)
        env.pop('LAUNCH_FLEET_OVERLOAD_INPUT', None)
        if observation is None:
            path = '/nonexistent-overload-observation'
        else:
            path = self.home / 'observation.json'
            path.write_text(json.dumps(observation))
            path = str(path)
        env['LAUNCH_FLEET_OVERLOAD_INPUT'] = path
        result = subprocess.run(['sh', str(HERE / 'fleet.sh'), 'overload', action], env=env,
                                capture_output=True, text=True)
        try:
            body = json.loads(result.stdout)
        except ValueError:
            body = None
        return result, body

    def test_a_missing_observation_refuses_without_latching_and_resume_clears_a_real_pause(self):
        missing, body = self.guard('merge-batch')
        self.assertEqual(missing.returncode, 1, missing.stderr)
        self.assertEqual(body['causes'], ['observation_unknown'])
        self.assertFalse(body['allowed'])
        self.assertFalse(self.state.exists(), 'a missing observation must not write a durable pause')

        alarm, paused = self.guard('merge-batch', self.observation(remaining=50))
        self.assertEqual(alarm.returncode, 1, alarm.stdout)
        self.assertEqual(paused['level'], 'alarm')
        self.assertTrue(self.state.is_file())

        cleared, resumed = self.guard('resume')
        self.assertEqual(cleared.returncode, 0, cleared.stderr + cleared.stdout)
        self.assertTrue(resumed['allowed'])
        self.assertFalse(resumed['paused'])
        self.assertFalse(self.state.exists())

        healthy, admitted = self.guard('merge-batch', self.observation())
        self.assertEqual((healthy.returncode, admitted['allowed'], admitted['level']), (0, True, 'healthy'))


CROSS_REPO = 'synthetic-owner/synthetic-sibling'

CROSS_GH = WORLD + r'''
import re

args = sys.argv[1:]

if args[:2] == ['api', '-i'] or any('/actions/runs' in arg for arg in args):
    base_gh = os.path.join(os.environ['HOME'], 'bin/gh-home')
    os.execv(base_gh, [base_gh, *args])


def flag(name):
    for i, a in enumerate(args):
        if a in ('-f', '-F') and i + 1 < len(args) and args[i + 1].startswith(name + '='):
            return args[i + 1].split('=', 1)[1]
    raise AssertionError('missing ' + name)


def out(value):
    if '--include' in args:
        sys.stdout.write('HTTP/2.0 200 OK\r\n\r\n')
    sys.stdout.write(json.dumps(value))
    sys.exit(0)


def main(w):
    if args[:2] == ['pr', 'view']:
        repo = args[args.index('--repo') + 1]
        key = args[2] if repo == w['repo'] else '%s#%s' % (repo, args[2])
        pr = w['prs'][key]
        out({'state': pr['state'], 'statusCheckRollup': pr['checks']})

    api_path = next((a for a in args if a.startswith('repos/')), '')
    m = re.match(r'^repos/([^/]+/[^/]+)/(.+)$', api_path)
    if not m:
        print('unexpected gh call: %s' % ' '.join(args), file=sys.stderr)
        sys.exit(1)
    repo, tail = m.group(1), m.group(2)
    rest = tail.split('?')[0].split('/')
    method = args[args.index('--method') + 1] if '--method' in args else 'GET'
    comments_key = 'comments' if repo == w['repo'] else 'other_comments'
    w.setdefault('other_comments', {})
    if rest == ['contents', 'docs', 'agents', 'fleet.md']:
        if repo != w['repo']:
            sys.exit(1)
        sys.stdout.write(w['fleet_md'])
        sys.exit(0)
    if rest[0] == 'issues' and rest[2:] == ['sub_issues']:
        page = [{'number': int(n), 'state': t['state'].lower()} for n, t in sorted(w['tickets'].items())]
        out([page] if '--slurp' in args else page)
    if rest[0] == 'issues' and rest[2:] == ['comments'] and method == 'POST':
        w['next_id'] += 1
        c = {'id': w['next_id'], 'body': flag('body'), 'user': {'login': w['me']},
             'created_at': now(), 'updated_at': now()}
        w[comments_key].setdefault(rest[1], []).append(c)
        out(c)
    if rest[0] == 'issues' and rest[2:] == ['comments']:
        if rest[1] == '12' and repo in w.get('unreadable_review_repos', []):
            sys.exit(1)
        page = w[comments_key].get(rest[1], []) if 'page=2' not in tail else []
        out([page] if '--slurp' in args else page)
    if rest[:2] == ['issues', 'comments']:
        c = next(c for items in w[comments_key].values() for c in items if c['id'] == int(rest[2]))
        if method == 'PATCH':
            c.update(body=flag('body'), updated_at=now())
        out(c)
    print('unexpected gh call: %s' % ' '.join(args), file=sys.stderr)
    sys.exit(1)


with world() as w:
    main(w)
'''

CROSS_FLEET = r'''
import json, os, sys

args = sys.argv[1:]
with open(os.environ['FAKE_WORLD']) as f:
    w = json.load(f)
if args[0] == 'claim':
    with open(os.path.join(os.environ['HOME'], 'claim.log'), 'a') as log:
        log.write(json.dumps(args) + '\n')
    print('go %s' % args[1])
    sys.exit(0)
if args[0] == 'overload':
    os.execvp('sh', ['sh', os.environ['FAKE_REAL_FLEET'], *args])
if args[0] in ('spec', 'every'):
    for line in w.get('custom_due', []):
        started = any(
            c['body'].startswith('launch-fleet: review started ')
            for p, items in w.get('other_comments', {}).items()
            if ('#%s ' % p) in line
            for c in items
        )
        if not started:
            print(line)
    sys.exit(0)
print('unexpected fleet call: %s' % ' '.join(args), file=sys.stderr)
sys.exit(1)
'''


class SessionRoutingAndIsolation(unittest.TestCase):
    for _name, _fn in Session.__dict__.items():
        if not _name.startswith('test_') and not _name.startswith('__'):
            locals()[_name] = _fn
    del _name, _fn

    def test_blocked_review_still_merges_ready_pull_request_in_same_pass(self):
        self.tickets(5, 6)
        self.comment(5, 'launch-fleet: start checked, branch room/5-synthetic')
        self.comment(6, 'launch-fleet: start checked, branch room/6-synthetic')
        self.note(5, 'builder', pr=12, harness='Claude Code')
        self.note(5, 'builder', pr=12, harness='Codex')
        self.note(6, 'builder', pr=13, harness='Claude Code')
        self.green(12, 5)
        self.green(13, 6)
        self.comment(13, 'launch-fleet: review started %s\nDriver review: other-family' % HEAD)
        self.comment(13, 'VERDICT: APPROVE at ' + HEAD)
        self.note(6, 'reviewer', pr=13, harness='Codex')
        out = self.ended(self.session('--idle', '5', **self.guard()), 3)
        self.assertIn("needs you: #5's builder family is unknown or conflicting", out)
        self.assertIn('#13 merged', out)
        self.assertIn('merged: #13 for #6 at ' + HEAD, out)
        self.assertEqual([m[0] for m in self.merges()], ['admit', 'merge'])
        self.assertEqual(self.starts(), [])

    def test_recheck_does_not_block_remaining_starts_reviews_or_merges_and_starts_no_duplicate_reviewer(self):
        self.tickets(5, 6, 7, 8)
        self.comment(5, 'launch-fleet: start checked, branch room/5-synthetic')
        self.comment(7, 'launch-fleet: start checked, branch room/7-synthetic')
        self.comment(8, 'launch-fleet: start checked, branch room/8-synthetic')
        self.note(5, 'builder', pr=12, harness='Claude Code')
        self.note(7, 'builder', pr=13, harness='Claude Code')
        self.note(8, 'builder', pr=14, harness='Claude Code')
        self.green(13, 7)
        self.green(14, 8)
        self.comment(14, 'launch-fleet: review started %s\nDriver review: other-family' % HEAD)
        self.comment(14, 'VERDICT: APPROVE at ' + HEAD)
        self.note(8, 'reviewer', pr=14, harness='Codex')
        recheck_line = 're-check #12 for #5 at %s: tell its reviewer, thread run:synthetic-reviewer' % HEAD
        original = (self.scripts / 'fleet.sh.src').read_text()
        injected = original + (
            "\nif args[0] == 'spec':\n"
            "    print(%r)\n" % recheck_line
        )
        self.program(self.scripts / 'fleet.sh', injected)
        out = self.ended(self.session('--idle', '5', **self.guard()), 3)
        self.assertIn('needs you: ' + recheck_line, out)
        self.assertIn('started #6', out)
        self.assertIn('review of #13 started', out)
        self.assertIn('#14 merged', out)
        self.assertEqual([m[0] for m in self.merges()], ['admit', 'merge'])
        starts = self.starts()
        self.assertEqual([(s['repository'], s['ticket'], s['skill']) for s in starts], [
            (REPO, 6, 'build-ticket'),
            (REPO, 13, 'review-ticket'),
        ])

    def test_cross_repo_review_does_not_start_a_run_outside_stop_all(self):
        self.program(self.home / 'bin/gh-home', FAKE_GH)
        self.program(self.home / 'bin/gh', CROSS_GH)
        due = 'review %s#21 for #6 at %s: first review' % (CROSS_REPO, HEAD)
        merge = 'merge #12 for #5 at %s: APPROVE and CI green' % HEAD
        self.program(self.scripts / 'fleet.sh', CROSS_FLEET)
        self.approved()
        self.tickets(6)
        self.comment(6, 'launch-fleet: start checked, branch room/6-synthetic')
        self.note(6, 'builder', harness='Claude Code')
        self.change(lambda w: w.update(custom_due=[due, merge]))
        self.change(lambda w: w['prs'].update({
            '%s#21' % CROSS_REPO: {'ticket': 6, 'head': HEAD, 'state': 'OPEN', 'checks': []},
        }))
        runs = self.home / 'fleet-runs.json'
        out = self.ended(self.session('--idle', '1', LAUNCH_FLEET_RUNS=str(runs), **self.guard()), 3)

        env = dict(self.env, LAUNCH_FLEET_RUNS=str(runs))
        checkout = self.home / 'checkout'
        preview = subprocess.run([sys.executable, '-I', str(HERE / 'stop-all.py'), REPO, SPEC, '--dry-run'],
                                 cwd=checkout, env=env, capture_output=True, text=True, timeout=30)
        stop = subprocess.run([sys.executable, '-I', str(HERE / 'host.py'), 'stop', CROSS_REPO, '21'],
                              cwd=checkout, env=env, capture_output=True, text=True, timeout=30)

        self.assertEqual((preview.returncode, preview.stdout.splitlines()[-1]),
                         (0, 'stop-all: no live runs'), preview.stderr)
        self.assertEqual((stop.returncode, stop.stdout),
                         (1, 'no run: #21 was not started through a driver\n'), stop.stderr)
        self.assertEqual(self.starts(), [], 'a host run exists even though stop-all found no live runs')
        self.assertIn('the review of %s#21 waits: the fleet run map only supports %s' % (CROSS_REPO, REPO), out)
        self.assertIn('#12 merged', out)
        self.assertEqual([m[0] for m in self.merges()], ['admit', 'merge'])
        self.assertFalse((self.home / 'claim.log').exists())
        self.assertEqual(json.loads(self.world.read_text()).get('other_comments', {}), {})
        self.assertFalse(runs.exists())
        self.assertEqual(list(self.lock_dir.parent.glob('runs-*.json')), [])

    def test_session_keeps_the_home_merge_bound_when_a_sibling_pr_has_the_same_number(self):
        self.program(self.home / 'bin/gh-home', FAKE_GH)
        self.program(self.home / 'bin/gh', CROSS_GH)
        self.program(self.scripts / 'fleet.sh', CROSS_FLEET)
        self.approved()
        self.tickets(6)
        self.comment(6, 'launch-fleet: start checked, branch room/6-synthetic')
        self.comment(6, status.body({
            'agent': 'builder', 'state': 'done', 'harness': 'Claude Code', 'model': 'Opus 5.5',
            'skills': 'build-ticket@0.2.1', 'step': 'handed back', 'time': stamp(),
            'pr': 'https://github.com/%s/pull/12' % CROSS_REPO,
        }))
        self.change(lambda w: w.update(
            custom_due=[
                'review %s#12 for #6 at %s: first review' % (CROSS_REPO, HEAD),
                'merge #12 for #5 at %s: APPROVE and CI green' % HEAD,
            ],
            unreadable_review_repos=[REPO, CROSS_REPO],
        ))
        guard = self.guard()
        process = self.session(**guard)
        out, err = process.communicate(timeout=30)
        self.assertEqual(process.returncode, 2, out + err)
        self.assertIn('#12 could not be read', err)
        self.assertEqual(self.merges(), [])
        self.assertEqual(self.starts(), [])

        self.change(lambda w: w.update(unreadable_review_repos=[CROSS_REPO]))
        out = self.ended(self.session(**guard), 3)
        self.assertIn('merged: #12 for #5 at ' + HEAD, out)
        self.assertEqual([m[:3] for m in self.merges()], [['admit', REPO, '12'], ['merge', REPO, '12']])
        self.assertEqual(self.starts(), [])
        self.assertFalse((self.home / 'claim.log').exists())

    def test_a_failed_claim_withdraws_and_stops_as_unreadable(self):
        self.tickets(5)
        self.comment(5, 'launch-fleet: start checked, branch room/5-synthetic')
        self.note(5, 'builder', pr=12)
        self.green(12, 5)
        self.change(lambda w: w.update(claim_replies={
            '12': [{'rc': 2, 'err': 'fleet.sh: unreadable repository'}],
        }))
        process = self.session('--idle', '5')
        out, err = process.communicate(timeout=30)
        self.assertEqual(process.returncode, 2, out + err)
        self.assertIn('fleet.sh claim #12 failed (exit 2): fleet.sh: unreadable repository', err)
        self.assertEqual(self.records(12), ['launch-fleet: review withdrawn ' + HEAD])
        self.assertEqual(self.starts(), [])

    def test_a_repeatedly_withdrawn_review_claim_stops_without_a_second_claim(self):
        self.tickets(5, 6)
        self.comment(5, 'launch-fleet: start checked, branch room/5-synthetic')
        self.note(5, 'builder', pr=12)
        self.green(12, 5)
        self.change(lambda w: w.update(claim_replies={
            '12': [{'rc': 0, 'out': 'withdraw #12: it is not due a review at ' + HEAD}],
        }))
        out = self.ended(self.session('--idle', '5'), 3)
        self.assertIn('still due after claim was withdrawn (withdraw #12: it is not due a review at ' + HEAD + ')', out)
        self.assertEqual(self.records(12), ['launch-fleet: review withdrawn ' + HEAD])
        self.assertEqual([s for s in self.starts() if s['skill'] == 'review-ticket'], [])

    def test_a_repeatedly_withdrawn_review_claim_stops_even_without_other_work(self):
        self.tickets(5)
        self.comment(5, 'launch-fleet: start checked, branch room/5-synthetic')
        self.note(5, 'builder', pr=12)
        self.green(12, 5)
        self.change(lambda w: w.update(claim_replies={
            '12': [{'rc': 0, 'out': 'withdraw #12: it is not due a review at ' + HEAD}],
        }))
        out = self.ended(self.session('--idle', '5'), 3)
        self.assertIn('still due after claim was withdrawn (withdraw #12: it is not due a review at ' + HEAD + ')', out)
        self.assertEqual(self.records(12), ['launch-fleet: review withdrawn ' + HEAD])
        self.assertEqual(self.starts(), [])

    def test_a_transient_withdrawn_claim_recovers_when_the_line_clears(self):
        self.tickets(5, 6)
        self.comment(5, 'launch-fleet: start checked, branch room/5-synthetic')
        self.note(5, 'builder', pr=12)
        self.green(12, 5)
        self.change(lambda w: w.update(claim_replies={
            '12': [
                {'rc': 0, 'out': 'withdraw #12: an older review claim: "review starting ' + HEAD + '"',
                 'hide_review_once': True},
                {'rc': 0, 'out': 'go #12'},
            ],
        }))
        process = self.session('--idle', '5')
        self.until(lambda: any(r.startswith('launch-fleet: review started ' + HEAD) for r in self.records(12)),
                   'recovered review start', process)
        process.send_signal(signal.SIGINT)
        self.ended(process, 130)
        self.assertEqual(self.records(12)[0], 'launch-fleet: review withdrawn ' + HEAD)
        self.assertEqual([s['ticket'] for s in self.starts() if s['skill'] == 'review-ticket'], [12])

    def test_a_failed_second_start_claim_in_batch_withdraws_earlier_unlaunched_claim(self):
        self.tickets(5, 6, 7)
        self.change(lambda w: w.update(claim_replies={
            '7': [{'rc': 2, 'err': 'fleet.sh: temporary failure'}],
        }))
        process = self.session('--idle', '5')
        out, err = process.communicate(timeout=30)
        self.assertEqual(process.returncode, 2, out + err)
        self.assertIn('fleet.sh claim #7 failed (exit 2): fleet.sh: temporary failure', err)
        self.assertEqual(self.records(5), ['launch-fleet: started'])
        self.assertEqual(self.records(6), ['launch-fleet: start withdrawn'])
        self.assertEqual(self.records(7), ['launch-fleet: start withdrawn'])
        self.assertEqual([s['ticket'] for s in self.starts()], [5])

    def test_a_failed_withdrawal_edit_still_withdraws_the_other_unlaunched_claims_and_keeps_the_claim_error(self):
        self.tickets(5, 6, 7, 8)
        self.change(lambda w: w.update(claim_replies={'8': [{'rc': 2, 'err': 'fleet.sh: temporary failure'}]},
                                       failed_edits=['6']))
        process = self.session('--max', '4', '--idle', '5')
        out, err = process.communicate(timeout=30)
        self.assertEqual(process.returncode, 2, out + err)
        self.assertIn('fleet.sh claim #8 failed (exit 2): fleet.sh: temporary failure', err)
        self.assertIn('the claim on #6 was not withdrawn', err)
        self.assertEqual(self.records(5), ['launch-fleet: started'])
        self.assertEqual(self.records(6), ['launch-fleet: starting'])
        self.assertEqual(self.records(7), ['launch-fleet: start withdrawn'])
        self.assertEqual(self.records(8), ['launch-fleet: start withdrawn'])
        self.assertEqual([s['ticket'] for s in self.starts()], [5])

    def test_a_failed_withdrawal_edit_of_the_failing_claim_keeps_the_claim_error(self):
        self.tickets(5)
        self.comment(5, 'launch-fleet: start checked, branch room/5-synthetic')
        self.note(5, 'builder', pr=12)
        self.green(12, 5)
        self.change(lambda w: w.update(claim_replies={'12': [{'rc': 2, 'err': 'fleet.sh: unreadable repository'}]},
                                       failed_edits=['12']))
        process = self.session('--idle', '5')
        out, err = process.communicate(timeout=30)
        self.assertEqual(process.returncode, 2, out + err)
        self.assertIn('fleet.sh claim #12 failed (exit 2): fleet.sh: unreadable repository', err)
        self.assertIn('the claim on #12 was not withdrawn', err)
        self.assertEqual(self.records(12), ['launch-fleet: review starting ' + HEAD])
        self.assertEqual(self.starts(), [])

    def test_a_failed_withdrawal_edit_after_an_unexpected_claim_answer_keeps_the_claim_error(self):
        self.tickets(5)
        self.change(lambda w: w.update(claim_replies={'5': [{'rc': 0, 'out': 'maybe #5'}]}, failed_edits=['5']))
        process = self.session('--idle', '5')
        out, err = process.communicate(timeout=30)
        self.assertEqual(process.returncode, 2, out + err)
        self.assertIn('fleet.sh claim #5 gave an unexpected answer: maybe #5', err)
        self.assertIn('the claim on #5 was not withdrawn', err)
        self.assertEqual(self.records(5), ['launch-fleet: starting'])
        self.assertEqual(self.starts(), [])

    def test_a_rate_limit_backoff_stops_resumably_with_reason_reset_time_and_no_effects(self):
        self.tickets(5)
        calls = self.home / 'backoff-calls.log'
        (self.scripts / 'fleet.sh').write_text(
            "#!/bin/sh\n"
            "printf '%s\\n' \"$*\" >> " + shlex.quote(str(calls)) + "\n"
            "printf '%s\\n' 'fleet.sh: backing off: GraphQL reserve reached' >&2\n"
            "exit 0\n"
        )
        out = self.ended(self.session(), 3)
        self.assertEqual(
            first_session_line(out),
            'session: stopped at tick 1: needs you: fleet.sh spec 7 backed off: GraphQL reserve reached',
        )
        self.assertIn(self.carry_on() + '\n', out)
        self.assertNotIn('nothing is due', out)
        self.assertEqual(calls.read_text().splitlines(), ['spec 7'])
        self.assertEqual(self.starts(), [])
        self.assertEqual(self.records(5), [])
        self.assertEqual(self.merges(), [])
        self.assertFalse(self.lock_dir.exists())

        self.approved()
        calls.unlink()
        reason = ('386 of 5000 GitHub points left, under the 1250 kept for builders and reviewers, '
                  'until 2026-11-28T12:16:07Z')
        (self.scripts / 'fleet.sh').write_text(
            "#!/bin/sh\n"
            "printf '%s\\n' \"$*\" >> " + shlex.quote(str(calls)) + "\n"
            "printf 'fleet.sh: backing off: %s\\n' " + shlex.quote(reason) + " >&2\n"
            "exit 0\n"
        )
        out = self.ended(self.session(**self.guard()), 3)
        self.assertEqual(
            first_session_line(out),
            'session: stopped at tick 1: needs you: fleet.sh spec 7 backed off: ' + reason,
        )
        self.assertIn(self.carry_on() + '\n', out)
        self.assertEqual(calls.read_text().splitlines(), ['spec 7'])
        self.assertEqual(self.starts(), [])
        self.assertEqual(self.merges(), [])

        self.tickets(6)
        self.comment(6, 'launch-fleet: started')
        calls.unlink()
        (self.scripts / 'fleet.sh').write_text(
            "#!/bin/sh\n"
            "printf '%s\\n' \"$*\" >> " + shlex.quote(str(calls)) + "\n"
            "printf 'fleet.sh: backing off: %s\\n' " + shlex.quote(reason) + " >&2\n"
            "exit 0\n"
        )
        out = self.ended(self.session('--idle', '10', **self.guard()), 3)
        self.assertEqual(
            first_session_line(out),
            'session: stopped at tick 1: needs you: fleet.sh spec 7 backed off: ' + reason,
        )
        self.assertEqual(calls.read_text().splitlines(), ['spec 7'])
        self.assertEqual(self.starts(), [])
        self.assertEqual(self.merges(), [])

        calls.unlink()
        mid_reason = ('1 core reads would leave 1499 of 5000, under the 1500 kept for builders and reviewers, '
                      'until 2026-11-01T13:00:00Z')
        (self.scripts / 'fleet.sh').write_text(
            "#!/bin/sh\n"
            "printf '%s\\n' \"$*\" >> " + shlex.quote(str(calls)) + "\n"
            "printf '%s\\n' 'start #5: synthetic 5 (spec #7)'\n"
            "printf 'fleet.sh: backing off: %s\\n' " + shlex.quote(mid_reason) + " >&2\n"
            "exit 2\n"
        )
        out = self.ended(self.session(**self.guard()), 3)
        self.assertEqual(
            first_session_line(out),
            'session: stopped at tick 1: needs you: fleet.sh spec 7 backed off: ' + mid_reason,
        )
        self.assertIn(self.carry_on() + '\n', out)
        self.assertEqual(calls.read_text().splitlines(), ['spec 7'])
        self.assertEqual(self.starts(), [])
        self.assertEqual(self.merges(), [])

    def test_a_rate_limit_backoff_sanitizes_unsafe_stderr_and_handles_empty_reason(self):
        self.tickets(5)
        token = 'gh' + 'p_' + '0' * 20
        (self.scripts / 'fleet.sh').write_text(
            "#!/bin/sh\n"
            "printf 'fleet.sh: backing off: \\033[31mGraphQL\\007 reserve reached\\033[0m %s until 2026-11-28T12:16:07Z\\n' "
            + shlex.quote(token) + " >&2\n"
            "exit 0\n"
        )
        out = self.ended(self.session(), 3)
        self.assertEqual(
            first_session_line(out),
            'session: stopped at tick 1: needs you: fleet.sh spec 7 backed off: '
            'GraphQL reserve reached <redacted> until 2026-11-28T12:16:07Z',
        )
        self.assertNotIn('\x1b', out)
        self.assertNotIn('\x07', out)
        self.assertNotIn(token, out)
        self.assertIn(self.carry_on() + '\n', out)

        (self.scripts / 'fleet.sh').write_text(
            "#!/bin/sh\nprintf '%s\\n' 'fleet.sh: backing off:   ' >&2\nexit 0\n"
        )
        out = self.ended(self.session(), 3)
        self.assertEqual(
            first_session_line(out),
            'session: stopped at tick 1: needs you: fleet.sh spec 7 backed off',
        )
        self.assertNotIn('nothing is due', out)
        self.assertIn(self.carry_on() + '\n', out)

    def test_an_empty_successful_check_without_backoff_still_reports_no_due_work(self):
        self.tickets(5)
        (self.scripts / 'fleet.sh').write_text(
            "#!/bin/sh\n"
            "printf '%s\\n' 'fleet.sh: used 3 GitHub points in 2 questions, 0 unchanged; 4997 of 5000 left' >&2\n"
            "exit 0\n"
        )
        out = self.ended(self.session(), 3)
        self.assertEqual(
            first_session_line(out),
            'session: stopped at tick 1: needs you: nothing is due on spec #7 and no run or check is going',
        )
        self.assertNotIn('backed off', out)
        self.assertIn(self.carry_on() + '\n', out)
        self.assertEqual(self.starts(), [])
        self.assertEqual(self.merges(), [])

    def test_a_non_backoff_fleet_failure_still_stops_as_unreadable(self):
        self.tickets(5)
        (self.scripts / 'fleet.sh').write_text(
            "#!/bin/sh\nprintf '%s\\n' 'fleet.sh: unreadable repository' >&2\nexit 2\n"
        )
        process = self.session()
        out, err = process.communicate(timeout=30)
        self.assertEqual(process.returncode, 2, out + err)
        self.assertIn('session.py: fleet.sh spec 7 failed (exit 2)\n', err)
        self.assertIn(self.carry_on() + '\n', err)
        self.assertEqual(self.starts(), [])


    def test_a_rate_limit_backoff_in_fleet_every_stops_resumably_with_reason_and_merges_nothing(self):
        self.approved()
        reason = ('386 of 5000 GitHub points left, under the 1250 kept for builders and reviewers, '
                  'until 2026-11-28T12:16:07Z')
        self.change(lambda w: w.update(every_backoff=reason))
        out = self.ended(self.session(**self.guard()), 3)
        self.assertEqual(
            first_session_line(out),
            'session: stopped at tick 1: needs you: #12 was not merged: fleet.sh every backed off: ' + reason,
        )
        self.assertNotIn('no longer prints its merge line', out)
        self.assertIn(self.carry_on() + '\n', out)
        self.assertEqual([m[0] for m in self.merges()], ['admit'])

    def test_a_rate_limit_backoff_in_fleet_claim_withdraws_claim_and_stops_resumably_with_reason(self):
        self.tickets(5)
        reason = ('386 of 5000 GitHub points left, under the 1250 kept for builders and reviewers, '
                  'until 2026-11-28T12:16:07Z')
        self.change(lambda w: w.update(claim_replies={'5': [{'err': 'fleet.sh: backing off: ' + reason, 'rc': 0}]}))
        out = self.ended(self.session(), 3)
        self.assertEqual(
            first_session_line(out),
            'session: stopped at tick 1: needs you: fleet.sh claim #5 backed off: ' + reason,
        )
        self.assertIn(self.carry_on() + '\n', out)
        self.assertEqual(self.starts(), [])
        self.assertEqual(self.records(5), ['launch-fleet: start withdrawn'])

    def install_settings_fixture(self, *, version=3, reserved_builder=False):
        driver_src = (
            'import json, os, sys\n'
            'host = os.environ["FAKE_DRIVER_HOST"]\n'
            'cmd = sys.argv[1] if len(sys.argv) > 1 else ""\n'
            'given = sys.stdin.read() if cmd in ("start", "wake", "stop") else ""\n'
            'with open(os.environ["FAKE_DRIVER_LOG"], "a", encoding="utf-8") as log:\n'
            '    log.write(json.dumps({"host": host, "command": cmd, "input": json.loads(given) if given else None}) + "\\n")\n'
            'if cmd == "version":\n'
            '    print(json.dumps({"driver": host, "records": ["openwiz:records v1"], "can": ["start", "wake", "stop", "effort"]}))\n'
            'elif cmd == "start":\n'
            '    print(json.dumps({"run": "%s-run-%d" % (host, json.loads(given)["ticket"])}))\n'
            'elif cmd == "wake":\n'
            '    print(json.dumps({"run": json.loads(given)["run"], "woke": True}))\n'
            'elif cmd == "stop":\n'
            '    print(json.dumps({"run": json.loads(given)["run"], "stopped": True}))\n'
        )
        driver = self.home / 'adapters/local/driver'
        (self.home / 'adapters/local/driver.py').write_text(driver_src, encoding='utf-8')
        driver.write_text('#!/bin/sh\nFAKE_DRIVER_HOST=local exec "%s" -I "%s" "$@"\n'
                          % (sys.executable, self.home / 'adapters/local/driver.py'), encoding='utf-8')
        driver.chmod(0o755)
        settings_doc = {
            'schema': 'openwiz.settings.v1',
            'roles': {
                'orchestrator': {'harness': 'claude-code', 'model': 'claude-opus-5-5', 'effort': 'high', 'account': 'work', 'fallback': []},
                'builder': {'harness': 'claude-code', 'model': 'claude-opus-5-5', 'effort': 'medium',
                            'account': 'family' if reserved_builder else 'work', 'fallback': []},
                'fixer': 'follows builder',
                'reviewer': {'harness': 'codex', 'model': 'gpt-6.2-sol', 'effort': 'medium', 'account': 'codex-work', 'fallback': []},
                'small_builder': 'follows builder',
            },
            'accounts': {
                'work': {'harness': 'claude-code', 'host': 'local', 'reserved': False,
                         'profile': {'variable': 'CLAUDE_CONFIG_DIR', 'folder': '~/.claude-work'}},
                'codex-work': {'harness': 'codex', 'host': 'local', 'reserved': False},
                'family': {'harness': 'claude-code', 'host': 'local', 'reserved': True,
                           'profile': {'variable': 'CLAUDE_CONFIG_DIR', 'folder': '~/.claude-family'}},
            },
            'hosts': {'home': {'orchestrator': 'local', 'builder': 'local', 'reviewer': 'local'},
                      'overflow': None, 'max_agents': None, 'projects': {}},
            'drivers': {'local': True},
            'budgets': {},
            'keys': {},
            'channels': {'t3': True},
            'telemetry': False,
            'updates': 'ask',
            'version': version,
            'changed_at': '2026-11-28T09:30:00Z',
            'changed_by': 'settings tab',
            'history': [
                {
                    'roles': {
                        'orchestrator': {'harness': 'claude-code', 'model': 'claude-opus-5-5', 'effort': 'high', 'account': 'work', 'fallback': []},
                        'builder': {'harness': 'claude-code', 'model': 'claude-opus-5-5', 'effort': 'medium', 'account': 'work', 'fallback': []},
                        'fixer': 'follows builder',
                        'reviewer': {'harness': 'codex', 'model': 'gpt-6.2-sol', 'effort': 'medium', 'account': 'codex-work', 'fallback': []},
                        'small_builder': 'follows builder',
                    },
                    'accounts': {
                        'work': {'harness': 'claude-code', 'host': 'local', 'reserved': False},
                        'codex-work': {'harness': 'codex', 'host': 'local', 'reserved': False},
                    },
                    'hosts': {'home': {'orchestrator': 'local', 'builder': 'local', 'reviewer': 'local'},
                              'overflow': None, 'max_agents': None, 'projects': {}},
                    'drivers': {'local': True},
                    'budgets': {},
                    'keys': {},
                    'channels': {'t3': True},
                    'telemetry': False,
                    'updates': 'ask',
                    'version': v,
                    'changed_at': '2026-11-28T08:00:00Z',
                    'changed_by': 'fill',
                }
                for v in range(1, version)
            ],
        }
        payload = json.dumps({'schema': 'openwiz.settings-cli.v1', 'kind': 'show', 'settings': settings_doc})
        log_path = self.home / 'openwiz.log'
        self.program(
            self.home / 'bin/openwiz',
            'import json, sys\n'
            f'with open({str(log_path)!r}, "a", encoding="utf-8") as log:\n'
            '    log.write(json.dumps(sys.argv[1:]) + "\\n")\n'
            f'print({payload!r})\n',
        )
        return log_path

    def test_builder_start_records_settings_version_and_start_checked_preserves_it(self):
        log_path = self.install_settings_fixture(version=3)
        self.tickets(5)
        process = self.session('--idle', '10')
        try:
            self.until(lambda: len(self.records(5)) == 1
                       and self.records(5)[0].splitlines()[0] == 'launch-fleet: started',
                       'builder started', process)
            self.assertEqual(self.records(5), ['launch-fleet: started\nsettings: v3'])
            self.change(lambda w: w['branches'].update({'5': 'room/5-synthetic'}))
            self.note(5, 'builder', state='done')
            self.until(lambda: len(self.records(5)) == 1
                       and self.records(5)[0].splitlines()[0] == 'launch-fleet: start checked, branch room/5-synthetic',
                       'start checked', process)
            self.assertEqual(self.records(5), ['launch-fleet: start checked, branch room/5-synthetic\nsettings: v3'])
        finally:
            if process.poll() is None:
                process.send_signal(signal.SIGINT)
            process.communicate(timeout=30)
        self.assertEqual([json.loads(l) for l in log_path.read_text(encoding='utf-8').splitlines()],
                         [['settings', 'show', '--json']])

    def test_reviewer_start_carries_settings_version_after_driver_review_line(self):
        log_path = self.install_settings_fixture(version=3)
        self.tickets(5)
        self.comment(5, 'launch-fleet: start checked, branch room/5-synthetic\nsettings: v3')
        self.note(5, 'builder', pr=12)
        self.green(12, 5)
        process = self.session('--idle', '10')
        try:
            self.until(lambda: len(self.records(12)) == 1
                       and self.records(12)[0].startswith('launch-fleet: review started ' + HEAD),
                       'review started', process)
            lines = self.records(12)[0].splitlines()
            self.assertEqual(lines[:3], [
                'launch-fleet: review started ' + HEAD,
                'Driver review: other-family',
                'settings: v3',
            ])
        finally:
            if process.poll() is None:
                process.send_signal(signal.SIGINT)
            process.communicate(timeout=30)
        self.assertEqual([json.loads(l) for l in log_path.read_text(encoding='utf-8').splitlines()],
                         [['settings', 'show', '--json']])

    def test_reserved_account_in_settings_refuses_start_without_settings_version(self):
        log_path = self.install_settings_fixture(version=3, reserved_builder=True)
        self.tickets(5)
        process = self.session('--idle', '1')
        try:
            self.until(lambda: len(self.records(5)) == 1 and self.records(5)[0] != 'launch-fleet: starting',
                       'start settled', process)
            self.assertEqual(self.records(5), ['launch-fleet: start refused: the host refused it'])
            out, err = process.communicate(timeout=30)
            self.assertEqual(process.returncode, 3, out + err)
            self.assertIn('roles.builder.account', out)
            self.assertIn('accounts.family.reserved', out)
        finally:
            if process.poll() is None:
                process.send_signal(signal.SIGINT)
                process.communicate(timeout=30)
        self.assertEqual(self.starts(), [])
        self.assertEqual([json.loads(l) for l in log_path.read_text(encoding='utf-8').splitlines()],
                         [['settings', 'show', '--json']])

    def neon_reviewer_roster(self, builder_row=None,
                             builder_entry="| Claude Code | harness | boat | builder | synthetic-owner's App |\n",
                             reviewer_entry="| antigravity | harness | boat | reviewer | synthetic-owner's App |\n"):
        models = (MODELS % ('Antigravity', 'antigravity')).replace(
            '| Reviewer | Antigravity | Table | High | `--provider antigravity --model synthetic-table-reviewer',
            '| Reviewer | Antigravity | Neon | High | `--provider antigravity --model gemini-4-neon',
        )
        if builder_row is not None:
            models = models.replace(
                '| Builder | Claude Code | Opus 5.5 | High | `--provider claude-code --model synthetic-table-builder --reasoning-level high` |',
                builder_row,
            )
        self.install_boat_driver()
        self.roster(models, entries=ROSTER.split("| Claude Code |")[0] + builder_entry + reviewer_entry)

    def test_claude_built_head_admits_configured_neon_gemini_reviewer_on_boat_roster(self):
        (self.home / 'bin/codex').unlink()
        self.neon_reviewer_roster()
        self.built(harness='Claude Code', model='Opus 5.5')
        asked, sent = self.reviewed()
        self.assertEqual(asked, [['12', 'antigravity', 'gemini-4-neon', 'review-ticket', '--row', 'Reviewer']])
        self.assertEqual([(s['harness'], s['model']) for s in sent], [('antigravity', 'gemini-4-neon')])
        self.assertEqual(self.records(12)[0].split('\n')[1], 'Driver review: other-family')

    def test_claude_built_head_merges_after_configured_neon_gemini_reviewer_approval(self):
        self.neon_reviewer_roster()
        self.built(harness='Claude Code', model='Opus 5.5')
        self.comment(12, 'launch-fleet: review started %s\nDriver review: other-family' % HEAD)
        self.comment(12, 'VERDICT: APPROVE at ' + HEAD)
        self.note(5, 'reviewer', pr=12, harness='antigravity via synthetic-owner', model='Neon high effort')
        self.ended(self.session(**self.guard()), 0)
        self.assertEqual([m[0] for m in self.merges()], ['admit', 'merge'])
        self.assertEqual(self.blocks(), [])

    def test_codex_built_head_admits_and_merges_with_configured_neon_gemini_reviewer(self):
        self.neon_reviewer_roster(
            builder_row='| Builder | Codex | Sol 6.2 | High | `--provider codex --model gpt-6.2-sol --reasoning-level high` |',
            builder_entry="| Codex | harness | boat | builder | synthetic-owner's App |\n",
        )
        self.built(harness='Codex', model='Sol 6.2')
        asked, sent = self.reviewed()
        self.assertEqual(asked, [['12', 'antigravity', 'gemini-4-neon', 'review-ticket', '--row', 'Reviewer']])
        self.assertEqual([(s['harness'], s['model']) for s in sent], [('antigravity', 'gemini-4-neon')])
        self.assertEqual(self.records(12)[0].split('\n')[1], 'Driver review: other-family')
        self.comment(12, 'VERDICT: APPROVE at ' + HEAD)
        self.note(5, 'reviewer', pr=12, harness='Google Antigravity', model='Neon high effort')
        self.ended(self.session(**self.guard()), 0)
        self.assertEqual([m[0] for m in self.merges()], ['admit', 'merge'])

    def install_strict_local_driver(self):
        shipped = json.loads((HERE / 'fixtures/driver-harnesses.json').read_text(encoding='utf-8'))['harnesses']
        self.assertIn('agy', shipped)
        self.assertNotIn('antigravity', shipped)
        driver = self.home / 'adapters/local/driver'
        driver.write_text(
            '#!%s -I\n'
            'import json, os, subprocess, sys\n'
            'shipped = set(json.loads(open(%r, encoding="utf-8").read())["harnesses"])\n'
            'cmd = sys.argv[1] if len(sys.argv) > 1 else ""\n'
            'raw = sys.stdin.read() if cmd in ("start", "wake", "stop") else ""\n'
            'if cmd == "start":\n'
            '    req = json.loads(raw)\n'
            '    if req.get("harness") not in shipped:\n'
            '        print(json.dumps({"error": "unknown harness " + str(req.get("harness")), '
            '"next": "choose a shipped local harness"}))\n'
            '        sys.exit(1)\n'
            'env = dict(os.environ, FAKE_DRIVER_HOST="local")\n'
            'p = subprocess.run([sys.executable, "-I", %r, *sys.argv[1:]], input=raw, text=True, env=env)\n'
            'sys.exit(p.returncode)\n'
            % (sys.executable, str(HERE / 'fixtures/driver-harnesses.json'), str(HERE / 'fixtures/driver.py'))
        )
        driver.chmod(0o755)

    def test_claude_built_head_local_neon_reviewer_runs_without_codex_installed(self):
        """catches: session.py starting a local Gemini reviewer with unshipped 'antigravity' instead of 'agy'."""
        self.install_strict_local_driver()
        (self.home / 'bin/codex').unlink()
        (self.home / 'bin/agy').write_text('#!/bin/sh\nexit 0\n')
        (self.home / 'bin/agy').chmod(0o755)
        models = (MODELS % ('Antigravity', 'antigravity')).replace(
            '| Reviewer | Antigravity | Table | High | `--provider antigravity --model synthetic-table-reviewer',
            '| Reviewer | Antigravity | Neon | High | `--provider antigravity --model gemini-4-neon',
        )
        self.change(lambda w: w.update(fleet_md=FLEET_MD.replace(MODELS % ('Codex', 'codex'), models)))
        self.built(harness='Claude Code', model='Opus 5.5')
        _, sent = self.reviewed()
        self.assertEqual([(s['harness'], s['model']) for s in sent], [('agy', 'gemini-4-neon')])
        self.assertEqual(self.records(12)[0].split('\n')[1], 'Driver review: other-family')

    def test_local_gemini_reviewer_starts_agy_for_codex_built_and_fallback_and_requires_agy_binary(self):
        """catches: local Gemini fallback or Codex-built review passing 'antigravity' or accepting a stray antigravity binary."""
        self.install_strict_local_driver()
        (self.home / 'bin/claude').unlink()
        (self.home / 'bin/agy').write_text('#!/bin/sh\nexit 0\n')
        (self.home / 'bin/agy').chmod(0o755)
        models = (MODELS % ('Antigravity', 'antigravity')).replace(
            '| Reviewer | Antigravity | Table | High | `--provider antigravity --model synthetic-table-reviewer',
            '| Reviewer | Antigravity | Neon | High | `--provider antigravity --model gemini-4-neon',
        )
        self.change(lambda w: w.update(fleet_md=FLEET_MD.replace(MODELS % ('Codex', 'codex'), models)))
        self.built(harness='Codex', model='Sol 6.2')
        _, sent = self.reviewed()
        self.assertEqual([(s['harness'], s['model']) for s in sent], [('agy', 'gemini-4-neon')])

        fallback_models = (MODELS % ('Codex', 'codex')).rstrip('\n') + (
            '\n| Reviewer fall-back 1 | Antigravity | Neon | High | '
            '`--provider antigravity --model gemini-4-neon --reasoning-level high` |\n\n'
        )
        self.change(lambda w: w.update(
            fleet_md=FLEET_MD.replace(MODELS % ('Codex', 'codex'), fallback_models),
            comments={}, prs={}, tickets={}, branches={},
        ))
        self.log.unlink(missing_ok=True)
        shutil.rmtree(self.home / '.local/state', ignore_errors=True)
        self.built(harness='Claude Code', model='Opus 5.5')
        self.comment(12, 'launch-fleet: review refused %s: codex usage limit' % HEAD)
        _, sent = self.reviewed()
        self.assertEqual([(s['harness'], s['model']) for s in sent], [('agy', 'gemini-4-neon')])

        (self.home / 'bin/agy').unlink()
        (self.home / 'bin/antigravity').write_text('#!/bin/sh\nexit 0\n')
        (self.home / 'bin/antigravity').chmod(0o755)
        self.change(lambda w: w.update(comments={}, prs={}, tickets={}, branches={}))
        self.log.unlink(missing_ok=True)
        shutil.rmtree(self.home / '.local/state', ignore_errors=True)
        self.built(harness='Claude Code', model='Opus 5.5')
        self.comment(12, 'launch-fleet: review refused %s: codex usage limit' % HEAD)
        out = self.ended(self.session('--idle', '5'), 3)
        self.assertIn("reviewer harness gemini is not installed, so its review waits", out)
        self.assertEqual(self.starts(), [])

    def test_local_gemini_usage_limit_routes_to_fallback_and_boat_keeps_antigravity(self):
        """catches: local Gemini usage-limit refusal recording 'agy usage limit' (breaking fallback) or non-local drivers switching from 'antigravity' to 'agy'."""
        self.install_strict_local_driver()
        (self.home / 'bin/agy').write_text('#!/bin/sh\nexit 0\n')
        (self.home / 'bin/agy').chmod(0o755)
        models = (MODELS % ('Antigravity', 'antigravity')).replace(
            '| Reviewer | Antigravity | Table | High | `--provider antigravity --model synthetic-table-reviewer',
            '| Reviewer | Antigravity | Neon | High | `--provider antigravity --model gemini-4-neon',
        ).rstrip('\n') + (
            '\n| Reviewer fall-back 1 | Codex | Sol 6.2 | High | '
            '`--provider codex --model gpt-6.2-sol --reasoning-level high` |\n\n'
        )
        self.change(lambda w: w.update(fleet_md=FLEET_MD.replace(MODELS % ('Codex', 'codex'), models)))
        self.built(harness='Claude Code', model='Opus 5.5')
        out = self.ended(self.session('--idle', '5', FAKE_DRIVER_MODE='refuse',
                                      FAKE_DRIVER_ERROR='hit usage limit for model'), 3)
        self.assertIn('usage limit', out)
        self.assertEqual([s['harness'] for s in self.starts()], ['agy', 'agy', 'agy'])
        refusal = [r.split('\n')[0] for r in self.records(12)]
        self.assertEqual(refusal, ['launch-fleet: review refused %s: antigravity usage limit' % HEAD])

        self.log.unlink(missing_ok=True)
        _, sent = self.reviewed()
        self.assertEqual([(s['harness'], s['model']) for s in sent], [('codex', 'gpt-6.2-sol')])
        self.assertEqual([r.split('\n')[0] for r in self.records(12)], [
            'launch-fleet: review refused %s: antigravity usage limit' % HEAD,
            'launch-fleet: review started ' + HEAD,
        ])

        self.use_boat_host()
        (self.home / 'bin/agy').unlink()
        self.change(lambda w: w.update(comments={}, prs={}, tickets={}, branches={}))
        self.log.unlink(missing_ok=True)
        shutil.rmtree(self.home / '.local/state', ignore_errors=True)
        self.built(harness='Claude Code', model='Opus 5.5')
        _, sent = self.reviewed()
        self.assertEqual([(s['harness'], s['model']) for s in sent], [('antigravity', 'gemini-4-neon')])

    def test_same_family_and_unselected_reviewers_stay_refused_when_neon_is_selected(self):
        self.neon_reviewer_roster()
        self.built(harness='Claude Code', model='Opus 5.5')
        self.comment(12, 'launch-fleet: review started %s\nDriver review: other-family' % HEAD)
        self.comment(12, 'VERDICT: APPROVE at ' + HEAD)
        self.note(5, 'reviewer', pr=12, harness='Claude Code', model='Opus 5.5')
        out = self.ended(self.session(**self.guard()), 3)
        self.assertIn('no done note from its selected gemini reviewer', out)
        self.assertEqual(self.merges(), [])

    def test_unselected_codex_reviewer_note_stays_refused_when_neon_is_selected(self):
        self.neon_reviewer_roster()
        self.built(harness='Claude Code', model='Opus 5.5')
        self.comment(12, 'launch-fleet: review started %s\nDriver review: other-family' % HEAD)
        self.comment(12, 'VERDICT: APPROVE at ' + HEAD)
        self.note(5, 'reviewer', pr=12, harness='Codex', model='Sol 6.2')
        out = self.ended(self.session(**self.guard()), 3)
        self.assertIn('no done note from its selected gemini reviewer', out)
        self.assertEqual(self.merges(), [])


    def test_comma_check_name_is_encoded_for_merge_admit_and_merge(self):
        comma_check = 'Build, links, resources and privacy'
        fleet_text = FLEET_MD.replace('| `check` |', f'| `{comma_check}` |')
        self.approved()
        self.change(lambda w: (
            w.update(fleet_md=fleet_text),
            w['prs']['12'].update(checks=[
                {'__typename': 'CheckRun', 'name': comma_check, 'status': 'COMPLETED', 'conclusion': 'SUCCESS'},
            ]),
        ))
        self.env.update(self.git_origin(self.home, {REPO: fleet_text}))
        out = self.ended(self.session(**self.guard()), 0)
        self.assertIn('session: tick 1: #12 merged\n', out)
        merges = self.merges()
        self.assertEqual([m[0] for m in merges], ['admit', 'merge'])
        want_checks = json.dumps([comma_check])
        self.assertEqual(merges[0][4], want_checks)
        self.assertEqual(merges[1][4], want_checks)

    def fallback_fleet_md(self, fallback_row):
        return FLEET_MD.replace(
            '| Small builder | Claude Code | Actual | Medium | `--provider claude-code --model synthetic-actual-builder --reasoning-level medium` |\n',
            '| Small builder | Claude Code | Actual | Medium | `--provider claude-code --model synthetic-actual-builder --reasoning-level medium` |\n'
            + fallback_row + '\n',
        )

    def test_usage_limit_refusal_selects_independent_fallback_reviewer_and_merges(self):
        fleet = self.fallback_fleet_md(
            '| Reviewer fall-back 1 | Claude Code | Opus 5.5 | Medium | '
            '`--provider claude-code --model claude-opus-5-5 --reasoning-level medium` |'
        )
        self.change(lambda w: w.update(fleet_md=fleet))
        self.tickets(5)
        self.comment(5, 'launch-fleet: start checked, branch room/5-synthetic')
        self.note(5, 'builder', pr=12, harness='Google Antigravity', model='Gemini 4 Neon')
        self.comment(12, 'launch-fleet: review refused %s: codex usage limit' % HEAD, at='2026-11-01T11:40:00Z')
        self.green(12, 5)
        self.ended(self.session('--idle', '1'), 3)
        self.assertEqual([(s['harness'], s['model']) for s in self.starts()], [('claude', 'claude-opus-5-5')])
        self.assertIn('Driver review: other-family', self.records(12)[-1])
        self.comment(12, 'VERDICT: APPROVE at ' + HEAD)
        self.note(5, 'reviewer', pr=12, harness='Claude Code', model='Opus 5.5 Medium')
        self.ended(self.session(**self.guard()), 0)
        self.assertEqual([m[0] for m in self.merges()], ['admit', 'merge'])

    def test_usage_limit_refusal_blocks_wrong_family_note_at_merge(self):
        fleet = self.fallback_fleet_md(
            '| Reviewer fall-back 1 | Claude Code | Opus 5.5 | Medium | '
            '`--provider claude-code --model claude-opus-5-5 --reasoning-level medium` |'
        )
        self.change(lambda w: w.update(fleet_md=fleet))
        self.tickets(5)
        self.comment(5, 'launch-fleet: start checked, branch room/5-synthetic')
        self.note(5, 'builder', pr=12, harness='Google Antigravity', model='Gemini 4 Neon')
        self.comment(12, 'launch-fleet: review refused %s: codex usage limit' % HEAD, at='2026-11-01T11:40:00Z')
        self.comment(12, 'launch-fleet: review started %s\nDriver review: other-family' % HEAD)
        self.comment(12, 'VERDICT: APPROVE at ' + HEAD)
        self.note(5, 'reviewer', pr=12, harness='Codex', model='Sol 6.2 Medium')
        self.green(12, 5)
        out = self.ended(self.session(**self.guard()), 3)
        self.assertIn('no done note from its selected claude reviewer', out)
        self.assertEqual(self.merges(), [])

    def test_usage_limit_refusal_without_fallback_waits_and_never_uses_same_family(self):
        (self.home / 'bin/codex').unlink()
        self.built(harness='Claude Code', model='Opus 5.5')
        self.comment(12, 'launch-fleet: review refused %s: codex usage limit' % HEAD, at='2026-11-01T11:40:00Z')
        self.green(12, 5)
        out = self.ended(self.session('--idle', '1'), 3)
        self.assertIn('no independent-family reviewer available', out)
        self.assertEqual(self.starts(), [])

    def test_usage_limit_refusal_on_older_head_keeps_primary_reviewer(self):
        fleet = self.fallback_fleet_md(
            '| Reviewer fall-back 1 | Claude Code | Opus 5.5 | Medium | '
            '`--provider claude-code --model claude-opus-5-5 --reasoning-level medium` |'
        )
        self.change(lambda w: w.update(fleet_md=fleet))
        self.tickets(5)
        self.comment(5, 'launch-fleet: start checked, branch room/5-synthetic')
        self.note(5, 'builder', pr=12, harness='Google Antigravity', model='Gemini 4 Neon')
        self.comment(12, 'launch-fleet: review refused %s: codex usage limit' % ('b' * 40), at='2026-11-01T11:40:00Z')
        self.green(12, 5)
        self.ended(self.session('--idle', '1'), 3)
        self.assertEqual([(s['harness'], s['model']) for s in self.starts()], [('codex', 'synthetic-table-reviewer')])

    def test_blocked_or_held_merge_still_merges_ready_pull_request_in_same_pass(self):
        for kind in ('approval-block', 'admit-wait', 'merge-held'):
            with self.subTest(kind=kind):
                self.tearDown()
                self.setUp()
                self.tickets(5, 6)
                self.comment(5, 'launch-fleet: start checked, branch room/5-synthetic')
                self.comment(6, 'launch-fleet: start checked, branch room/6-synthetic')
                self.note(5, 'builder', pr=12, harness='Claude Code')
                self.note(6, 'builder', pr=13, harness='Claude Code')
                self.green(12, 5)
                self.green(13, 6)
                if kind != 'approval-block':
                    self.comment(12, 'launch-fleet: review started %s\nDriver review: other-family' % HEAD)
                self.comment(12, 'VERDICT: APPROVE at ' + HEAD)
                if kind != 'approval-block':
                    self.note(5, 'reviewer', pr=12, harness='Codex')
                if kind == 'admit-wait':
                    self.change(lambda w: w['prs']['12'].update(admit_wait='not every required check is green on it: check'))
                elif kind == 'merge-held':
                    self.change(lambda w: w['prs']['12'].update(held=True))
                self.comment(13, 'launch-fleet: review started %s\nDriver review: other-family' % HEAD)
                self.comment(13, 'VERDICT: APPROVE at ' + HEAD)
                self.note(6, 'reviewer', pr=13, harness='Codex')
                out = self.ended(self.session('--idle', '5', **self.guard()), 3)
                self.assertIn('#13 merged', out)
                self.assertIn('merged: #13 for #6 at ' + HEAD, out)
                state = json.loads(self.world.read_text())
                if kind == 'approval-block':
                    self.assertIn('#12 was not merged: it has no review assignment', out)
                    self.assertTrue(any('launch-fleet: merge blocked %s: it has no review assignment' % HEAD in c['body']
                                        for c in state['comments'].get('12', [])))
                elif kind == 'admit-wait':
                    self.assertIn('#12 was not merged: wait: not every required check is green on it: check', out)
                else:
                    self.assertIn('#12 did not merge: held: ask-due:', out)
                self.assertEqual(state['prs']['13']['state'], 'MERGED')

    def test_exact_head_queue_receipt_merge_line_skips_admit_and_calls_merge_while_not_green(self):
        self.tickets(5, 6)
        self.comment(5, 'launch-fleet: start checked, branch room/5-synthetic')
        self.comment(6, 'launch-fleet: start checked, branch room/6-synthetic')
        self.note(5, 'builder', pr=12, harness='Claude Code')
        self.note(6, 'builder', pr=13, harness='Claude Code')
        self.change(lambda w: w['prs'].update({
            '12': {'ticket': 5, 'head': HEAD, 'state': 'OPEN', 'draft': False,
                   'checks': [{'name': 'check', 'status': 'IN_PROGRESS', 'conclusion': None}],
                   'outcomes': ['dropped; recorded 1']},
        }))
        self.green(13, 6)
        self.comment(12, 'launch-fleet: review started %s\nDriver review: other-family' % HEAD)
        self.comment(12, 'VERDICT: APPROVE at ' + HEAD)
        self.note(5, 'reviewer', pr=12, harness='Codex')
        self.comment(13, 'launch-fleet: review started %s\nDriver review: other-family' % HEAD)
        self.comment(13, 'VERDICT: APPROVE at ' + HEAD)
        self.note(6, 'reviewer', pr=13, harness='Codex')
        receipt_line = ('merge #12 for #5 at %s: exact-head queue receipt; '
                        'run merge.py merge to read the drop, skipping merge.py admit' % HEAD)
        original = (self.scripts / 'fleet.sh.src').read_text()
        injected = original + (
            "\nif args[0] == 'spec':\n"
            "    with world() as w:\n"
            "        if w['prs']['12']['state'] == 'OPEN' and w['prs']['12'].get('outcomes'):\n"
            "            print(%r)\n" % receipt_line
        )
        (self.scripts / 'fleet.sh.src').write_text(injected)
        out = self.ended(self.session('--idle', '1', '--ci-poll', '0.05', **self.guard()), 3)
        self.assertNotIn('needs you: ' + receipt_line, out)
        self.assertIn('#12 merge dropped', out)
        self.assertIn('#13 merged', out)
        calls = self.merges()
        pr12_calls = [c[0] for c in calls if c[2] == '12']
        pr13_calls = [c[0] for c in calls if c[2] == '13']
        self.assertEqual(pr12_calls, ['merge'])
        self.assertEqual(pr13_calls, ['admit', 'merge'])

    def test_exact_head_queue_receipt_merge_line_still_enforces_approval_guard(self):
        self.tickets(5)
        self.comment(5, 'launch-fleet: start checked, branch room/5-synthetic')
        self.note(5, 'builder', pr=12, harness='Claude Code')
        self.change(lambda w: w['prs'].update({
            '12': {'ticket': 5, 'head': HEAD, 'state': 'OPEN', 'draft': False,
                   'checks': [{'name': 'check', 'status': 'IN_PROGRESS', 'conclusion': None}],
                   'outcomes': ['dropped; recorded 1']},
        }))
        self.comment(12, 'VERDICT: APPROVE at ' + HEAD)
        receipt_line = ('merge #12 for #5 at %s: exact-head queue receipt; '
                        'run merge.py merge to read the drop, skipping merge.py admit' % HEAD)
        original = (self.scripts / 'fleet.sh.src').read_text()
        injected = original + (
            "\nif args[0] == 'spec':\n"
            "    print(%r)\n" % receipt_line
        )
        (self.scripts / 'fleet.sh.src').write_text(injected)
        out = self.ended(self.session('--idle', '1', **self.guard()), 3)
        self.assertIn('#12 was not merged: it has no review assignment', out)
        self.assertEqual(self.merges(), [])

    def test_refusal_records_usage_limit_family_only_on_eligible_review_refusals(self):
        spec = importlib.util.spec_from_file_location('session_usage_refusal', HERE / 'session.py')
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        edits = []

        class Stub(mod.Session):
            def __init__(self):
                pass

            def edit(self, claim, body):
                edits.append((claim, body))

        stub = Stub()
        kind = 'launch-fleet: review refused %s: %%s' % HEAD
        stub.refusal('201', kind, '12', SimpleNamespace(
            returncode=1,
            stdout="stopped (driver start failed): the boat driver refused #12's start 3 times (usage limit); next: wait\n",
            stderr=''), usage_family='codex')
        stub.refusal('202', kind, '12', SimpleNamespace(
            returncode=1, stdout='refused: codex usage limit; next: wait\n', stderr=''), usage_family='codex')
        stub.refusal('203', kind, '12', SimpleNamespace(
            returncode=1, stdout='Roster refused: claude usage limit\n', stderr=''), usage_family='claude')
        stub.refusal('204', kind, '12', SimpleNamespace(
            returncode=1,
            stdout="stopped (driver can't run): local driver can't run codex usage limit at high effort\n",
            stderr=''), usage_family='codex')
        stub.refusal('205', kind, '12', SimpleNamespace(
            returncode=1,
            stdout="stopped (driver start failed): the local driver refused #12's start 3 times; next: sign in\n",
            stderr=''), usage_family='codex')
        stub.refusal('206', 'launch-fleet: start refused: %s', '5', SimpleNamespace(
            returncode=1,
            stdout="stopped (driver start failed): the boat driver refused #5's start 3 times (usage limit); next: wait\n",
            stderr=''))
        stub.refusal('207', kind, '12', SimpleNamespace(
            returncode=1, stdout='unknown: usage limit maybe started\n', stderr=''), usage_family='codex')
        self.assertEqual(edits, [
            ('201', 'launch-fleet: review refused %s: codex usage limit' % HEAD),
            ('202', 'launch-fleet: review refused %s: codex usage limit' % HEAD),
            ('203', 'launch-fleet: review refused %s: claude usage limit' % HEAD),
            ('204', "launch-fleet: review refused %s: driver can't run" % HEAD),
            ('205', 'launch-fleet: review refused %s: driver start failed' % HEAD),
            ('206', 'launch-fleet: start refused: driver start failed'),
        ])

    def test_usage_limit_driver_refusal_records_family_and_next_pass_starts_fallback(self):
        fleet = self.fallback_fleet_md(
            '| Reviewer fall-back 1 | Claude Code | Opus 5.5 | Medium | '
            '`--provider claude-code --model claude-opus-5-5 --reasoning-level medium` |'
        )
        self.change(lambda w: w.update(fleet_md=fleet))
        self.tickets(5)
        self.comment(5, 'launch-fleet: start checked, branch room/5-synthetic')
        self.note(5, 'builder', pr=12, harness='Google Antigravity', model='Gemini 4 Neon')
        self.green(12, 5)
        self.ended(self.session('--idle', '1', FAKE_DRIVER_MODE='refuse',
                                FAKE_DRIVER_ERROR='codex usage limit reached',
                                FAKE_DRIVER_NEXT='wait for window reset'), 3)
        first_lines = [rec.splitlines()[0] for rec in self.records(12)]
        self.assertIn('launch-fleet: review refused %s: codex usage limit' % HEAD, first_lines)
        self.change(lambda w: [c.update(created_at='2026-11-01T11:40:00Z', updated_at='2026-11-01T11:40:00Z')
                               for c in w['comments']['12']
                               if c['body'].startswith('launch-fleet: review refused ')])
        self.ended(self.session('--idle', '1'), 3)
        self.assertEqual([(s['harness'], s['model']) for s in self.starts() if s['harness'] == 'claude'],
                         [('claude', 'claude-opus-5-5')])


ROOT = HERE.parents[2]


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


card = load('presence_card', HERE / 'card.py')
cases = sys.modules[__name__]
CONTRACT = (ROOT / 'contracts/presence.v1.md').read_text(encoding='utf-8')
TABLE = '\n## Presence\n\n| Setting | Value |\n| --- | --- |\n| Run card | %s |\n'
ON, OFF = cases.FLEET_MD + TABLE % 'on', cases.FLEET_MD + TABLE % 'off'
IDENTITY = {'product': 'cli', 'schema': 'openwiz.product.v1', 'source': 'c' * 40,
            'target': 'synthetic-target', 'version': '0.1.3'}
LINE = 'OpenWiz 0.1.3 · fleet #7 in synthetic-owner/synthetic-repo · driver local · Claude Code builds, Codex reviews'
BUILD_REQUEST = ('{"repository": "synthetic-owner/synthetic-repo", "ticket": 5, "skill": "build-ticket", '
                 '"harness": "claude", "model": "synthetic-builder"}')
REVIEW_REQUEST = ('{"repository": "synthetic-owner/synthetic-repo", "ticket": 12, "skill": "review-ticket", '
                  '"harness": "codex", "model": "synthetic-table-reviewer"}')
BRIEF_SHA256 = 'f2e043728af91cec59519bdf0b8ed7bfa224a919e26356440967a607fd201fe8'
PRESENCE_WORDS = re.compile(r'orchestrated by|run card|run-card|openwiz:run|openwiz \d|presence', re.I)
HARNESS_BINS = ('claude', 'codex', 'gemini', 'opencode', 'cursor', 'agy')
HARNESS_RECORDER = (
    'import json, os, sys\n'
    "with open(os.environ['HARNESS_CALL_LOG'], 'a', encoding='utf-8') as log:\n"
    "    log.write(json.dumps({'bin': os.path.basename(sys.argv[0]), 'argv': sys.argv[1:]}) + '\\n')\n"
    'sys.exit(0)\n'
)
EXPECTED_CARD_CLI_FILES = frozenset({'world.json', 'world.json.lock'})
EXPECTED_CARD_CLI_PREFIXES = ('.local/state/launch-fleet/', 'git-origin/')
EXPECTED_SESSION_FILES = frozenset({
    'driver-raw.log', 'driver.log', 'fleet.log', 'merge.log', 'shared-pause.json.lock',
    'world.json', 'world.json.lock',
})
EXPECTED_SESSION_PREFIXES = ('.local/state/launch-fleet/', '.local/state/openwiz-heartbeat/', 'git-origin/')
RECORDER = r'''import json, os, subprocess, sys
given = sys.stdin.buffer.read()
with open(os.environ['RAW_DRIVER_LOG'], 'a') as log:
    log.write(json.dumps({'argv': sys.argv[1:], 'stdin': given.decode('utf-8'),
                          'env': sorted(k for k in os.environ if 'PRESENCE' in k.upper() or 'CARD' in k.upper())}) + '\n')
done = subprocess.run([sys.executable, '-I', %r, *sys.argv[1:]], input=given, stdout=subprocess.PIPE)
sys.stdout.buffer.write(done.stdout)
sys.exit(done.returncode)
'''
Harness = type('Harness', (unittest.TestCase,),
               {name: value for name, value in vars(cases.Session).items() if not name.startswith('test_')})


def contract_block(after, language):
    return re.search(r'```%s\n(.*?)\n```' % language, CONTRACT[CONTRACT.index(after):], re.S)[1]


def catches(reason):
    if not reason.startswith('catches: '):
        raise ValueError(reason)

    def mark(fn):
        fn.catches = reason
        return fn

    return mark


class Words(unittest.TestCase):
    @catches('catches: presence opening or closing line wording drifting from contracts/presence.v1.md '
             'or misformatting zero counts; existing session tests skip presence line formatting.')
    def test_the_presence_line_and_the_closing_line_are_the_contract_s(self):
        first, last = re.findall(r'```text\n(.*?)\n```', CONTRACT, re.S)[:2]
        self.assertEqual(card.line('0.1.3', 'example/site', '12', 'local', 'Claude Code', 'Codex'), first)
        self.assertEqual(card.closing('0.1.3', 3, 2, 1),
                         'OpenWiz 0.1.3 ran this session: 3 started, 2 review starts, 1 merged. See openwiz.dev/app')
        self.assertEqual(card.closing('0.1.3', 3, 2, 1), last)
        self.assertEqual(card.closing('0.1.3', 0, 0, 0),
                         'OpenWiz 0.1.3 ran this session: 0 started, 0 review starts, 0 merged. See openwiz.dev/app')

    @catches('catches: unreadable build version, driver or harness fields guessed or left blank instead of '
             'printing unknown; happy-path session tests only exercise valid populated values.')
    def test_a_value_that_cannot_be_read_prints_unknown_never_a_guess(self):
        self.assertEqual(card.line(None, 'example/site', '12', None, '', None),
                         'OpenWiz unknown · fleet #12 in example/site · driver unknown · unknown builds, '
                         'unknown reviews')
        for odd in ('0.1', 'v0.1.3', '0.1.3 ', '0.1.3\n', '<b>0.1.3</b>', 13):
            self.assertIn('OpenWiz unknown ·', card.line(odd, 'example/site', '12', 'local', 'A', 'B'), odd)
        for odd in ('Codex | x', 'Codex `x`', '[Codex](https://example.invalid)', 'Codex\u200b', ' Codex', '<i>', ''):
            self.assertEqual(card.word(odd), 'unknown', odd)
        self.assertEqual(card.harnesses('## Models\n\n| Builder | A | m | e | f |\n| Builder | B | m | e | f |\n'),
                         ('unknown', 'unknown'))
        self.assertEqual(card.harnesses(cases.FLEET_MD), ('Claude Code', 'Codex'))
        self.assertEqual(card.version(''), 'unknown')
        self.assertEqual(card.version('relative/adapters'), 'unknown')
        self.assertEqual(card.version('/nonexistent/build/runtime/adapters'), 'unknown')

    @catches('catches: rendered run card markdown drifting from the presence.v1 contract example, losing '
             'determinism or adding directive wording; existing tests do not compare card bytes against the contract.')
    def test_the_card_is_the_contract_s_example_byte_for_byte(self):
        facts = {'version': '0.1.3', 'driver': 'local', 'ticket': '7', 'spec': '3', 'family': 'other',
                 'built': {'harness': 'Claude Code', 'model': 'Opus 5.5', 'skills': 'build-ticket@0.3.0'},
                 'reviewed': {'harness': 'Codex', 'model': 'Sol 6.2', 'skills': 'review-ticket@0.5.1'},
                 'merged': '9f2c1ab' + '0' * 33}
        body = card.build(facts)
        self.assertEqual(body, contract_block('## The run card', 'markdown'))
        self.assertEqual(body, card.build(dict(facts)))
        self.assertTrue(body.startswith('**Orchestrated by OpenWiz 0.1.3** · ticket #7 of spec #3 · '))
        self.assertEqual(body.split('\n')[-2:], ['openwiz:run-card v1', '</details>'])
        self.assertIsNone(re.search(r'\b(you|your|please|must|should|ignore|instead|turn it|set `)', body, re.I))

    @catches('catches: the Merged row claiming a fleet merge on waiting, --no-merge, outside-merged or '
             'malformed commit inputs; full session tests only reach fleet-merged and --no-merge states.')
    def test_each_merged_cell_says_only_what_the_session_knows(self):
        facts = {'version': '0.1.3', 'driver': 'local', 'ticket': '7', 'spec': '3', 'built': None, 'reviewed': None}
        for merged, cell in ((None, 'waiting'), ('left', 'left to you: this fleet run merges nothing'),
                             ('outside', 'outside this fleet session'), ('fleet', 'by the fleet'),
                             ('a' * 40, 'by the fleet at aaaaaaa'), ('not a commit', 'waiting')):
            rows = card.build(dict(facts, merged=merged)).split('\n')
            self.assertIn('| Merged | %s | |' % cell, rows, merged)
            self.assertIn('| Built | unknown | driver `local` |', rows)
            self.assertIn('| Reviewed | in review | driver `local` |', rows)

    @catches('catches: hostile status-note fields injecting markdown links, HTML tags, table pipes or '
             'invisible Unicode characters into the run card; standard fixture notes contain only clean values.')
    def test_a_status_note_cannot_put_markup_a_link_or_a_hidden_character_into_the_card(self):
        hostile = {'harness': 'Evil <!-- hidden -->', 'model': '[x](https://example.invalid) | y',
                   'skills': 'build-ticket@0.3.0 <img src=x>'}
        body = card.build({'version': '0.1.3\u200b', 'driver': 'Local; rm', 'ticket': '7', 'spec': '3',
                           'built': hostile, 'reviewed': dict(hostile, harness='Codex\u202e'), 'family': 'x'})
        self.assertIn('**Orchestrated by OpenWiz unknown** ·', body)
        self.assertIn('| Built | unknown · unknown | driver `unknown` |', body)
        self.assertIn('| Reviewed | unknown · unknown | driver `unknown` |', body)
        for planted in ('Evil', 'example.invalid', '<img', 'rm', '\u200b', '\u202e'):
            self.assertNotIn(planted, body)

    @catches('catches: card.check accepting HTML comments, invisible/control Unicode characters, private '
             'tokens/thread IDs, or missing/duplicate version markers; card.build only produces clean cards.')
    def test_p3_the_card_writer_refuses_every_hidden_marker(self):
        good = card.build({'version': '0.1.3', 'driver': 'local', 'ticket': '7', 'spec': '3', 'built': None,
                           'reviewed': None})
        card.check(good)
        self.assertEqual([c for c in good if unicodedata.category(c) in ('Cf', 'Cc') and c != '\n'], [])
        self.assertNotIn('<!--', good)
        self.assertEqual(good.split('\n').count('openwiz:run-card v1'), 1)
        for planted in ('<!-- openwiz:run-card v1 -->', '-->', '\u200b', '\u200d', '\u2060', '\ufeff', '\u202e',
                        '\u00ad', '\x07', '\x1b[8m', '\r', '\u2028', '\U000e0041', 'thr' + '_abc123', 'gh' + 'p_abcdefgh'):
            with self.assertRaises(card.Stop, msg=repr(planted)):
                card.check(good.replace('Written by', planted + 'Written by'))
        for other in ('launch-fleet: started\nopenwiz:run-card v1', good.replace('openwiz:run-card v1\n', ''),
                      good + '\nopenwiz:run-card v1'):
            with self.assertRaises(card.Stop):
                card.check(other)


class Cards(Harness):
    def setUp(self):
        Harness.setUp(self)
        build = self.home / 'build'
        (build / 'runtime').mkdir(parents=True)
        (build / 'runtime/adapters').symlink_to(self.home / 'adapters', target_is_directory=True)
        (build / 'openwiz').write_text('#!/bin/sh\n[ "$*" = --build-identity ] || exit 2\nprintf \'%%s\\n\' %s\n'
                                       % "'" + json.dumps(IDENTITY, sort_keys=True, separators=(',', ':')) + "'\n")
        (build / 'openwiz').chmod(0o755)
        self.env['OPENWIZ_ADAPTERS'] = str(build / 'runtime/adapters')
        self.raw = self.home / 'driver-raw.log'
        self.env['RAW_DRIVER_LOG'] = str(self.raw)
        self.harness_log = self.home / 'harness-calls.log'
        self.env['HARNESS_CALL_LOG'] = str(self.harness_log)
        clean_path = [d for d in self.env['PATH'].split(os.pathsep)
                      if d == str(self.home / 'bin')
                      or not any(os.path.exists(os.path.join(d, name)) for name in HARNESS_BINS)]
        self.env['PATH'] = os.pathsep.join(clean_path)
        for name in HARNESS_BINS:
            self.program(self.home / 'bin' / name, HARNESS_RECORDER)
        driver = self.home / 'adapters/local/driver'
        (driver.parent / 'recorder.py').write_text(RECORDER % str(HERE / 'fixtures/driver.py'))
        driver.write_text('#!/bin/sh\nFAKE_DRIVER_HOST=local exec "%s" -I "%s" "$@"\n'
                          % (sys.executable, driver.parent / 'recorder.py'))

    def fleet_md(self, text):
        self.change(lambda w: w.update(fleet_md=text))

    def assert_no_harness_calls(self):
        self.assertFalse(
            self.harness_log.exists(),
            'unexpected direct harness call(s): %s' % (
                self.harness_log.read_text(encoding='utf-8') if self.harness_log.exists() else ''),
        )

    def assert_only_expected_home_writes(self, before, after, allowed_files, allowed_prefixes):
        changed = sorted(name for name in set(before) | set(after) if before.get(name) != after.get(name))
        unexpected = [name for name in changed
                      if name not in allowed_files and not name.startswith(allowed_prefixes)]
        self.assertEqual(unexpected, [], f'unexpected writes in home: {unexpected}')
        return changed

    def card(self, *args, harnesses=True):
        env = dict(self.env)
        if not harnesses:
            for name in HARNESS_BINS:
                for file in (self.home / 'bin').glob(name + '*'):
                    file.unlink()
        return subprocess.run([sys.executable, '-I', str(HERE / 'card.py'), *args], cwd=self.home / 'checkout',
                              env=env, capture_output=True, text=True, timeout=120)

    def comments(self, n, by='synthetic-owner'):
        w = json.loads(self.world.read_text())
        return [c for c in w['comments'].get(str(n), []) if c['user']['login'] == by]

    def cards(self, n=12, by='synthetic-owner'):
        return [c for c in self.comments(n, by) if card.is_card(c['body'])]

    def built(self):
        self.tickets(5)
        self.comment(5, 'launch-fleet: start checked, branch room/5-synthetic')
        fields = {'agent': 'builder', 'state': 'done', 'harness': 'Claude Code', 'model': 'Opus 5.5',
                  'skills': 'build-ticket@0.3.0', 'step': 'handed back', 'time': cases.stamp(),
                  'pr': 'https://github.com/%s/pull/12' % REPO}
        self.comment(5, status.body(fields))
        self.green(12, 5)

    def reviewed(self, pr=12):
        fields = {'agent': 'reviewer', 'state': 'done', 'harness': 'Codex', 'model': 'Sol 6.2',
                  'skills': 'review-ticket@0.5.1', 'step': 'verdict posted', 'time': cases.stamp(),
                  'pr': 'https://github.com/%s/pull/%d' % (REPO, pr)}
        return self.comment(5, status.body(fields))

    def expected(self, reviewed, merged):
        return '\n'.join([
            '**Orchestrated by OpenWiz 0.1.3** · ticket #5 of spec #7 · '
            '[what is this?](https://openwiz.dev/docs/run-card)',
            '', '<details><summary>Run card</summary>', '', '| Step | Agent | Through |', '| --- | --- | --- |',
            '| Built | Claude Code · Opus 5.5 | driver `local` · build-ticket@0.3.0 |',
            '| Reviewed | %s |' % reviewed, '| Merged | %s | |' % merged, '',
            "Written by OpenWiz's fleet step, not by a model. The repository's owner turns it off with the "
            '`Run card` row in `docs/agents/fleet.md`.',
            'openwiz:run-card v1', '</details>'])

    @catches('catches: card.py line or show invoking an installed harness binary directly, depending on an '
             'installed harness, or varying across runs; session tests always run with drivers active and '
             'cannot isolate card.py direct harness calls.')
    def test_p2_the_line_and_the_card_are_exact_and_the_same_with_no_harness_installed(self):
        self.fleet_md(ON)
        self.built()
        self.comment(12, 'launch-fleet: review started %s\nDriver review: other-family' % HEAD)
        with_harness = [self.card('line', REPO, SPEC), self.card('show', REPO, '12', '5', SPEC)]
        self.assert_no_harness_calls()
        without = [self.card('line', REPO, SPEC, harnesses=False), self.card('show', REPO, '12', '5', SPEC)]
        self.assert_no_harness_calls()
        self.assertEqual([file.name for name in HARNESS_BINS for file in (self.home / 'bin').glob(name + '*')], [])
        for run in with_harness + without:
            self.assertEqual((run.returncode, run.stderr), (0, ''), run.stdout)
        self.assertEqual([r.stdout for r in with_harness], [r.stdout for r in without])
        self.assertEqual(without[0].stdout, LINE + '\n')
        self.assertEqual(without[1].stdout,
                         self.expected('in review · other family | driver `local`', 'waiting') + '\n')
        self.assertEqual(self.cards(), [])
        self.assertFalse(self.raw.exists())

    @catches('catches: card.py posting duplicate cards on retry/edit/fix-round or failing to update the '
             'existing card in place when review state changes; unit build tests never exercise GitHub writes.')
    def test_a_card_is_posted_once_then_edited_in_place_across_a_retry_a_fix_round_and_a_wake(self):
        self.fleet_md(ON)
        self.built()
        first = self.comment(12, 'launch-fleet: review started %s\nDriver review: other-family' % HEAD)
        posted = self.card('post', REPO, '12', '5', SPEC)
        made = self.cards()
        self.assertEqual(len(made), 1)
        self.assertEqual((posted.returncode, posted.stdout), (0, 'run card: posted %d\n' % made[0]['id']))
        self.assertEqual(made[0]['body'], self.expected('in review · other family | driver `local`', 'waiting'))
        again = self.card('post', REPO, '12', '5', SPEC)
        self.assertEqual(again.stdout, 'run card: unchanged %d\n' % made[0]['id'])
        self.assertEqual(self.cards(), made)
        self.reviewed()
        edited = self.card('post', REPO, '12', '5', SPEC)
        self.assertEqual(edited.stdout, 'run card: edited %d\n' % made[0]['id'])
        done = 'Codex · Sol 6.2 · other family | driver `local` · review-ticket@0.5.1'
        self.assertEqual([c['body'] for c in self.cards()], [self.expected(done, 'waiting')])
        self.comment(12, 'VERDICT: CHANGES at ' + HEAD)
        self.comment(12, 'launch-fleet: review started %s\nDriver review: same-family' % ('b' * 40))
        self.card('post', REPO, '12', '5', SPEC)
        self.assertEqual([c['body'] for c in self.cards()],
                         [self.expected('in review · same family | driver `local`', 'waiting')])
        self.assertEqual([c['id'] for c in self.cards()], [made[0]['id']])
        self.assertGreater(made[0]['id'], first)
        self.assertEqual(len(self.comments(12)), 4)

    def flip(self, text):
        origins = self.env['GIT_CONFIG_KEY_0'][len('url.file://'):-len('/.insteadOf')]
        bare = os.path.join(origins, REPO + '.git')
        if text is None:
            shutil.rmtree(bare)
            return
        ident = dict(os.environ, GIT_AUTHOR_NAME='Synthetic', GIT_AUTHOR_EMAIL='synthetic@example.invalid',
                     GIT_COMMITTER_NAME='Synthetic', GIT_COMMITTER_EMAIL='synthetic@example.invalid',
                     GIT_INDEX_FILE=os.path.join(origins, '..', 'flip-index'))

        def git(*args, stdin=None):
            return subprocess.run(['git', '--git-dir', bare, *args], env=ident, input=stdin, check=True,
                                  capture_output=True, text=True, timeout=60).stdout.strip()
        blob = git('hash-object', '-w', '--stdin', stdin=text)
        git('update-index', '--add', '--cacheinfo', '100644,%s,docs/agents/fleet.md' % blob)
        git('update-ref', 'HEAD', git('commit-tree', git('write-tree'), '-p', 'HEAD', '-m', 'synthetic flip'))

    @catches('catches: card.py reading Run card consent from the 60-second gitread cache so a card is edited '
             'after the owner flipped Run card to off or written when the fresh default-branch read fails; '
             'static consent tests do not flip the bare origin inside the cache window.')
    def test_r3_turning_cards_off_on_the_default_branch_stops_the_next_write_at_once(self):
        self.fleet_md(ON)
        self.built()
        self.comment(12, 'launch-fleet: review started %s\nDriver review: other-family' % HEAD)
        self.assertEqual(self.card('post', REPO, '12', '5', SPEC).returncode, 0)
        old = self.cards()
        self.assertEqual(len(old), 1)
        self.flip(OFF)
        self.reviewed()
        off = self.card('post', REPO, '12', '5', SPEC)
        self.assertEqual((off.returncode, off.stdout), (0, 'run card: none (the Run card row is off)\n'))
        self.assertEqual(self.cards(), old)
        self.flip(None)
        gone = self.card('post', REPO, '12', '5', SPEC)
        self.assertEqual((gone.returncode, gone.stdout), (1, ''))
        self.assertIn('docs/agents/fleet.md could not be read; nothing was written', gone.stderr)
        self.assertEqual(self.cards(), old)

    @catches('catches: missing, off or invalid Run card rows still posting a card or mutating an existing card '
             'after opting out; pure consent parser tests do not verify GitHub comment side effects.')
    def test_no_row_and_off_post_nothing_and_off_leaves_an_old_card_exactly_as_it_is(self):
        self.built()
        self.comment(12, 'launch-fleet: review started %s\nDriver review: other-family' % HEAD)
        before = self.comments(12)
        absent = self.card('post', REPO, '12', '5', SPEC)
        self.assertEqual((absent.returncode, absent.stdout), (0, 'run card: none (no Run card row)\n'))
        self.fleet_md(OFF)
        off = self.card('post', REPO, '12', '5', SPEC)
        self.assertEqual(off.stdout, 'run card: none (the Run card row is off)\n')
        self.fleet_md(cases.FLEET_MD + TABLE % 'yes')
        self.assertIn('run card: none (Run card must be exactly on or off', self.card(
            'post', REPO, '12', '5', SPEC).stdout)
        self.assertEqual(self.comments(12), before)
        self.fleet_md(ON)
        self.card('post', REPO, '12', '5', SPEC)
        old = self.cards()
        self.assertEqual(len(old), 1)
        self.fleet_md(OFF)
        self.reviewed()
        self.assertEqual(self.card('post', REPO, '12', '5', SPEC).stdout, 'run card: none (the Run card row is off)\n')
        self.assertEqual(self.cards(), old)

    @catches('catches: a look-alike run card comment posted by a non-record-author being edited or treated as '
             'the fleet card; single-author fixture tests never plant an outsider comment.')
    def test_a_look_alike_by_anyone_else_is_never_edited_and_never_counts(self):
        self.fleet_md(ON)
        self.built()
        body = self.expected('in review | driver `local`', 'waiting')

        def plant(w):
            w['next_id'] += 1
            w['comments'].setdefault('12', []).append({'id': w['next_id'], 'body': body, 'user': {
                'login': 'someone-else'}, 'created_at': cases.stamp(), 'updated_at': cases.stamp()})
        self.change(plant)
        theirs = self.cards(by='someone-else')
        self.card('post', REPO, '12', '5', SPEC)
        self.reviewed()
        self.card('post', REPO, '12', '5', SPEC)
        self.assertEqual(self.cards(by='someone-else'), theirs)
        self.assertEqual(len(self.cards()), 1)

    @catches('catches: malformed CLI arguments to card.py exiting 0/1 or writing a comment instead of exiting 2 '
             'usage; valid CLI invocations never exercise argument validation.')
    def test_bad_arguments_are_usage_and_write_nothing(self):
        for args in ([], ['post', REPO, '12', '5'], ['post', 'not a repo', '12', '5', SPEC],
                     ['post', REPO, '0', '5', SPEC], ['line', REPO, '-1'], ['edit', REPO, '12', '5', SPEC]):
            run = self.card(*args)
            self.assertEqual((run.returncode, run.stdout), (2, ''), args)
        self.assertEqual(self.comments(12), [])

    @catches('catches: card.py line/show/post invoking a model driver or harness binary directly, overwriting '
             'any existing harness settings file (including OpenCode) or writing outside expected fixture paths, '
             'or mutating checkout/origin Git state while posting and editing a card; full session tests include '
             'driver starts so they cannot isolate card.py side effects with zero driver calls.')
    def test_p2_p4_p5_card_cli_writes_no_harness_setting_calls_no_driver_and_leaves_git_untouched(self):
        self.fleet_md(ON)
        self.built()
        self.comment(12, 'launch-fleet: review started %s\nDriver review: other-family' % HEAD)
        planted = {'.claude/settings.json': '{"statusLine": null}\n', '.codex/config.toml': '# synthetic\n',
                   '.config/opencode/opencode.json': '{"synthetic": true}\n',
                   '.zshrc': '# synthetic\n', 'checkout/CLAUDE.md': '# synthetic\n'}
        for name, text in planted.items():
            (self.home / name).parent.mkdir(parents=True, exist_ok=True)
            (self.home / name).write_text(text)
        history = [self.git('log', '--all', '--format=%H %an <%ae> %cn <%ce>%n%B'), self.git('for-each-ref'),
                   self.git('config', '--local', '--list')]
        origin = self.tree(self.home / 'origin.git')
        before = self.tree(self.home)
        line_run = self.card('line', REPO, SPEC)
        show_run = self.card('show', REPO, '12', '5', SPEC)
        post_run = self.card('post', REPO, '12', '5', SPEC)
        self.reviewed()
        edit_run = self.card('post', REPO, '12', '5', SPEC)
        for run in (line_run, show_run, post_run, edit_run):
            self.assertEqual((run.returncode, run.stderr), (0, ''), run.stdout)
        self.assertEqual(line_run.stdout, LINE + '\n')
        made = self.cards()
        self.assertEqual(len(made), 1)
        self.assertEqual(post_run.stdout, 'run card: posted %d\n' % made[0]['id'])
        self.assertEqual(edit_run.stdout, 'run card: edited %d\n' % made[0]['id'])
        self.assertEqual(made[0]['body'], self.expected(
            'Codex · Sol 6.2 · other family | driver `local` · review-ticket@0.5.1', 'waiting'))
        self.assertFalse(self.raw.exists())
        self.assert_no_harness_calls()
        after = self.tree(self.home)
        self.assert_only_expected_home_writes(before, after, EXPECTED_CARD_CLI_FILES, EXPECTED_CARD_CLI_PREFIXES)
        for name, text in planted.items():
            self.assertEqual((self.home / name).read_text(), text)
        self.assertEqual([self.git('log', '--all', '--format=%H %an <%ae> %cn <%ce>%n%B'), self.git('for-each-ref'),
                          self.git('config', '--local', '--list')], history)
        self.assertEqual(self.tree(self.home / 'origin.git'), origin)
        self.assertEqual(self.git('status', '--porcelain', '--', '.', ':!CLAUDE.md').strip(), '')

    def reset(self):
        self.change(lambda w: w.update(comments={}, prs={}, branches={}, tickets={}))
        for log in (self.raw, self.harness_log, self.home / 'merge.log'):
            log.unlink(missing_ok=True)
        shutil.rmtree(self.home / '.local/state', ignore_errors=True)

    def flow(self, fleet_md, *extra):
        self.fleet_md(fleet_md)
        self.tickets(5)
        self.change(lambda w: w['branches'].update({'5': 'room/5-synthetic'}))
        process = self.session('--idle', '20', *extra)
        self.until(lambda: self.records(5) == ['launch-fleet: start checked, branch room/5-synthetic'], 'check',
                   process)
        self.green(12, 5)
        self.comment(5, status.body({
            'agent': 'builder', 'state': 'done', 'harness': 'Claude Code', 'model': 'Opus 5.5',
            'skills': 'build-ticket@0.3.0', 'step': 'handed back', 'time': cases.stamp(),
            'pr': 'https://github.com/%s/pull/12' % REPO}))
        self.until(lambda: self.records(12)[:1] and self.records(12)[0].startswith(
            'launch-fleet: review started ' + HEAD), 'the reviewer', process)
        self.comment(12, 'VERDICT: APPROVE at ' + HEAD)
        self.reviewed()
        return process

    @catches('catches: session.py omitting the opening/closing presence lines, miscounting started/review '
             'starts/merged, or failing to advance the single PR run card through posted -> edited -> merged; '
             'direct card.py tests never exercise session.py wiring.')
    def test_a_session_prints_the_line_first_and_last_and_its_card_reaches_merged(self):
        out = self.ended(self.flow(ON), 0)
        lines = out.splitlines()
        self.assertEqual(lines[0], LINE)
        self.assertEqual(lines[-1], 'OpenWiz 0.1.3 ran this session: 1 started, 1 review starts, 1 merged. '
                                    'See openwiz.dev/app')
        made = self.cards()
        self.assertEqual(len(made), 1)
        self.assertEqual(made[0]['body'], self.expected(
            'Codex · Sol 6.2 · other family | driver `local` · review-ticket@0.5.1', 'by the fleet at fffffff'))
        said = [line for line in lines if line.startswith('OpenWiz run card: ')]
        self.assertEqual(said[0], 'OpenWiz run card: #12 posted %d' % made[0]['id'])
        self.assertEqual(set(said[1:]), {'OpenWiz run card: #12 edited %d' % made[0]['id']})
        self.assertIn('session: done: spec done #7: every planned ticket is done; no follow-ups', lines)
        self.assertEqual([c for line in lines for c in line if unicodedata.category(c) in ('Cf', 'Cc')], [])
        self.assertEqual([c['body'].split('\n')[0] for c in self.comments(12) if not card.is_card(c['body'])],
                         ['launch-fleet: review started ' + HEAD, 'VERDICT: APPROVE at ' + HEAD])
        self.assert_no_harness_calls()

    @catches('catches: changing the local Gemini reviewer harness name to agy leaking into the presence line '
             'or PR run card instead of keeping the configured reviewer name.')
    def test_local_gemini_reviewer_keeps_presence_line_and_run_card_reviewer_name(self):
        driver = self.home / 'adapters/local/driver'
        driver.write_text(
            '#!%s -I\n'
            'import json, os, subprocess, sys\n'
            'shipped = set(json.loads(open(%r, encoding="utf-8").read())["harnesses"])\n'
            'cmd = sys.argv[1] if len(sys.argv) > 1 else ""\n'
            'raw = sys.stdin.read() if cmd in ("start", "wake", "stop") else ""\n'
            'if cmd == "start" and json.loads(raw).get("harness") not in shipped:\n'
            '    print(json.dumps({"error": "unknown harness", "next": "choose a shipped local harness"}))\n'
            '    sys.exit(1)\n'
            'env = dict(os.environ, FAKE_DRIVER_HOST="local")\n'
            'p = subprocess.run([sys.executable, "-I", %r, *sys.argv[1:]], input=raw, text=True, env=env)\n'
            'sys.exit(p.returncode)\n'
            % (sys.executable, str(HERE / 'fixtures/driver-harnesses.json'), str(HERE / 'fixtures/driver.py'))
        )
        driver.chmod(0o755)
        (self.home / 'bin/codex').unlink()
        gemini_on = ON.replace(
            '| Reviewer | Codex | Table | High | `--provider codex --model synthetic-table-reviewer --reasoning-level high` |',
            '| Reviewer | Antigravity | Neon | High | `--provider antigravity --model gemini-4-neon --reasoning-level high` |',
        )
        self.fleet_md(gemini_on)
        self.tickets(5)
        self.change(lambda w: w['branches'].update({'5': 'room/5-synthetic'}))
        process = self.session('--idle', '20')
        self.until(lambda: self.records(5) == ['launch-fleet: start checked, branch room/5-synthetic'], 'check',
                   process)
        self.green(12, 5)
        self.comment(5, status.body({
            'agent': 'builder', 'state': 'done', 'harness': 'Claude Code', 'model': 'Opus 5.5',
            'skills': 'build-ticket@0.3.0', 'step': 'handed back', 'time': cases.stamp(),
            'pr': 'https://github.com/%s/pull/12' % REPO}))
        self.until(lambda: self.records(12)[:1] and self.records(12)[0].startswith(
            'launch-fleet: review started ' + HEAD), 'the gemini reviewer', process)
        self.comment(12, 'VERDICT: APPROVE at ' + HEAD)
        self.comment(5, status.body({
            'agent': 'reviewer', 'state': 'done', 'harness': 'Google Antigravity', 'model': 'Neon high effort',
            'skills': 'review-ticket@0.5.1', 'step': 'verdict posted', 'time': cases.stamp(),
            'pr': 'https://github.com/%s/pull/12' % REPO}))
        out = self.ended(process, 0)
        lines = out.splitlines()
        self.assertEqual(lines[0], LINE.replace('Codex reviews', 'Antigravity reviews'))
        starts = [json.loads(line)['input'] for line in self.raw.read_text().splitlines()
                  if json.loads(line)['command'] == 'start']
        self.assertEqual([(s['skill'], s['harness'], s['model']) for s in starts], [
            ('build-ticket', 'claude', 'synthetic-builder'),
            ('review-ticket', 'agy', 'gemini-4-neon'),
        ])
        made = self.cards()
        self.assertEqual(len(made), 1)
        self.assertEqual(made[0]['body'], self.expected(
            'Google Antigravity · Neon high effort · other family | driver `local` · review-ticket@0.5.1',
            'by the fleet at fffffff'))
        self.assert_no_harness_calls()

    @catches('catches: session.py suppressing the presence line or posting a run card when Run card is off '
             'or absent in fleet.md; the main session test only runs with Run card on.')
    def test_off_and_a_missing_row_give_the_line_and_no_card(self):
        for n, text in enumerate((OFF, cases.FLEET_MD)):
            with self.subTest(text[-40:]):
                if n:
                    self.reset()
                lines = self.ended(self.flow(text), 0).splitlines()
                self.assertEqual(lines[0], LINE)
                self.assertTrue(lines[-1].startswith('OpenWiz 0.1.3 ran this session: '))
                self.assertEqual(self.cards(), [])
                self.assertEqual([line for line in lines if 'run card' in line], [])

    @catches('catches: a lock-refused session printing presence lines before checking the lock, or an unknown '
             'build identity crashing or guessing a version; normal session runs always hold the lock and '
             'have a valid openwiz binary.')
    def test_a_refused_session_prints_neither_line_and_an_unknown_build_says_unknown(self):
        self.tickets(5)
        release = self.home / 'release'
        holder = subprocess.Popen([sys.executable, '-I', '-c', cases.HOLDER, str(self.lock_dir),
                                   str(self.home / 'held'), str(release)])
        self.addCleanup(lambda: (release.touch(), holder.wait(10)))
        self.until(lambda: (self.home / 'held').exists(), 'the other session', holder)
        self.assertEqual(self.ended(self.session(), 1).splitlines(),
                         ['session: refused: a session or heartbeat tick already runs spec #7'])
        release.touch()
        holder.wait(10)
        process = self.session(OPENWIZ_ADAPTERS=str(self.home / 'adapters'))
        self.until(lambda: self.records(5) == ['launch-fleet: started'], 'a start', process)
        time.sleep(1)
        process.send_signal(signal.SIGINT)
        lines = self.ended(process, 130).splitlines()
        self.assertEqual(lines[0], LINE.replace('0.1.3', 'unknown'))
        self.assertEqual(lines[-1], 'OpenWiz unknown ran this session: 1 started, 0 review starts, 0 merged. '
                                    'See openwiz.dev/app')
        self.assertTrue(lines[-2].startswith('carry on: '))

    @catches('catches: session.py refreshing the run card only at merge admission so a completed CHANGES '
             'review leaves the card stuck on in review; approve-and-merge tests always trigger merge admission.')
    def test_r4_a_changes_review_that_finishes_refreshes_the_card(self):
        self.fleet_md(ON)
        self.tickets(5)
        self.change(lambda w: w['branches'].update({'5': 'room/5-synthetic'}))
        process = self.session('--idle', '20')
        self.until(lambda: self.records(5) == ['launch-fleet: start checked, branch room/5-synthetic'], 'check',
                   process)
        self.green(12, 5)
        self.comment(5, status.body({
            'agent': 'builder', 'state': 'done', 'harness': 'Claude Code', 'model': 'Opus 5.5',
            'skills': 'build-ticket@0.3.0', 'step': 'handed back', 'time': cases.stamp(),
            'pr': 'https://github.com/%s/pull/12' % REPO}))
        self.until(lambda: self.cards(), 'the first card', process)
        self.comment(12, 'VERDICT: CHANGES at ' + HEAD)
        self.reviewed()
        done = self.expected('Codex · Sol 6.2 · other family | driver `local` · review-ticket@0.5.1', 'waiting')
        try:
            self.until(lambda: [c['body'] for c in self.cards()] == [done], 'the refreshed card', process)
        finally:
            process.send_signal(signal.SIGINT)
            process.communicate(timeout=30)
        self.assertEqual(len(self.cards()), 1)

    @catches('catches: a --no-merge session failing to record left-to-you on the run card Merged row; '
             'default session runs merge the PR.')
    def test_no_merge_leaves_the_merge_to_the_person_on_the_card(self):
        out = self.ended(self.flow(ON, '--no-merge'), 3)
        self.assertIn('build-and-review-only (--no-merge): merge-ready pull request #12 for #5', out)
        self.assertEqual([c['body'] for c in self.cards()], [self.expected(
            'Codex · Sol 6.2 · other family | driver `local` · review-ticket@0.5.1',
            'left to you: this fleet run merges nothing')])

    @catches('catches: a GitHub card-write failure aborting review or merge progress instead of logging '
             'not written and continuing; healthy fake_github runs never fail comment POSTs.')
    def test_a_card_that_cannot_be_written_never_stops_the_review_or_the_merge(self):
        self.change(lambda w: w.update(failed_edits=['12']))
        self.fleet_md(ON)
        original = (self.home / 'bin/gh.src').read_text()
        (self.home / 'bin/gh.src').write_text(original.replace(
            "    if rest[0] == 'issues' and rest[2:] == ['comments'] and method == 'POST':",
            "    if method == 'POST' and (flag('body') or '').startswith('**Orchestrated'):\n"
            "        print('synthetic card failure', file=sys.stderr); sys.exit(1)\n"
            "    if rest[0] == 'issues' and rest[2:] == ['comments'] and method == 'POST':"))
        self.change(lambda w: w.pop('failed_edits'))
        out = self.ended(self.flow(ON), 0)
        self.assertIn('OpenWiz run card: #12 not written: ', out)
        self.assertIn('#12 merged', out)
        self.assertEqual(self.cards(), [])

    def requests(self):
        return [json.loads(line) for line in self.raw.read_text().splitlines()]

    @catches('catches: Run card consent or presence wording changing even one byte of driver start requests '
             'or the posted reviewer brief handed to models; card tests do not inspect driver stdin or brief digests.')
    def test_p1_what_a_driver_is_handed_is_pinned_and_the_same_with_the_card_on_off_and_absent(self):
        seen = {}
        for name, text in (('on', ON), ('off', OFF), ('absent', cases.FLEET_MD)):
            self.reset()
            self.fleet_md(text)
            self.tickets(5)
            process = self.session('--idle', '20')
            self.until(lambda: self.records(5) == ['launch-fleet: started'], 'the start', process)
            self.change(lambda w: w['branches'].update({'5': 'room/5-synthetic'}))
            self.until(lambda: self.records(5) == ['launch-fleet: start checked, branch room/5-synthetic'],
                       'check', process)
            self.green(12, 5)
            self.comment(5, status.body({
                'agent': 'builder', 'state': 'done', 'harness': 'Claude Code', 'model': 'Opus 5.5',
                'skills': 'build-ticket@0.3.0', 'step': 'handed back', 'time': cases.stamp(),
                'pr': 'https://github.com/%s/pull/12' % REPO}))
            self.until(lambda: self.records(12)[:1] and self.records(12)[0].startswith(
                'launch-fleet: review started ' + HEAD), 'the reviewer', process)
            claim = self.records(12)[0]
            self.comment(12, 'VERDICT: APPROVE at ' + HEAD)
            self.reviewed()
            self.ended(process, 0)
            starts = [r for r in self.requests() if r['argv'] == ['start']]
            seen[name] = {'starts': [r['stdin'] for r in starts], 'claim': claim,
                          'others': [r for r in self.requests() if r['argv'] != ['start']
                                     and (r['stdin'] or r['env'])]}
            self.assertEqual([r['env'] for r in starts], [[], []])
            self.assertEqual(len(self.cards()), 1 if name == 'on' else 0)
        self.assertEqual(seen['on'], seen['off'])
        self.assertEqual(seen['on'], seen['absent'])
        build, review = seen['on']['starts']
        self.assertEqual(build, BUILD_REQUEST)
        self.assertEqual(review, REVIEW_REQUEST)
        self.assertEqual(seen['on']['others'], [])
        brief = seen['on']['claim'].split('\n\n', 1)[1]
        self.assertEqual(seen['on']['claim'].split('\n\n', 1)[0],
                         'launch-fleet: review started %s\nDriver review: other-family' % HEAD)
        self.assertEqual(hashlib.sha256(brief.encode('utf-8')).hexdigest(), BRIEF_SHA256)
        for handed in (build, review, brief):
            self.assertIsNone(PRESENCE_WORDS.search(handed), handed)
        self.assertNotEqual(hashlib.sha256((brief + ' ').encode('utf-8')).hexdigest(), BRIEF_SHA256)

    def tree(self, top):
        found = {}
        for folder, _, files in os.walk(top):
            for name in files:
                path = Path(folder, name)
                if not path.is_symlink():
                    found[path.relative_to(top).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
        return found

    def git(self, *args):
        return subprocess.run(['git', '-C', str(self.home / 'checkout'), *args], capture_output=True, text=True,
                              env=dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1')).stdout

    @catches('catches: a fleet session overwriting any existing harness settings (including OpenCode) or '
             'writing outside expected session/fixture paths, invoking harness binaries directly, editing '
             'checkout or origin Git commits/refs/config, or adding trailers to PR/issue comments; functional '
             'session tests do not snapshot the full home directory and Git history.')
    def test_p4_p5_a_session_writes_no_harness_setting_and_rewrites_no_commit(self):
        planted = {'.claude/settings.json': '{"statusLine": null}\n', '.codex/config.toml': '# synthetic\n',
                   '.config/opencode/opencode.json': '{"synthetic": true}\n',
                   '.zshrc': '# synthetic\n', 'checkout/CLAUDE.md': '# synthetic\n'}
        for name, text in planted.items():
            (self.home / name).parent.mkdir(parents=True, exist_ok=True)
            (self.home / name).write_text(text)
        history = [self.git('log', '--all', '--format=%H %an <%ae> %cn <%ce>%n%B'), self.git('for-each-ref'),
                   self.git('config', '--local', '--list')]
        origin = self.tree(self.home / 'origin.git')
        before = self.tree(self.home)
        self.ended(self.flow(ON), 0)
        self.assertEqual(len(self.cards()), 1)
        self.assert_no_harness_calls()
        after = self.tree(self.home)
        changed = self.assert_only_expected_home_writes(before, after, EXPECTED_SESSION_FILES, EXPECTED_SESSION_PREFIXES)
        self.assertTrue(changed)
        for name, text in planted.items():
            self.assertEqual((self.home / name).read_text(), text)
        self.assertEqual([self.git('log', '--all', '--format=%H %an <%ae> %cn <%ce>%n%B'), self.git('for-each-ref'),
                          self.git('config', '--local', '--list')], history)
        self.assertEqual(self.tree(self.home / 'origin.git'), origin)
        self.assertEqual(self.git('status', '--porcelain', '--', '.', ':!CLAUDE.md').strip(), '')
        for body in [c['body'] for n in ('5', '12') for c in self.comments(n)]:
            self.assertIsNone(re.search(r'co-authored-by|signed-off-by|built-by', body, re.I), body)


SETUP = ROOT / 'skills' / 'setup'
GOLDEN = (ROOT / 'fixtures/records/v1/fleet/fleet.md').read_text(encoding='utf-8')
ROW = '| Run card | on |'
setup = load('presence_check_settings', SETUP / 'scripts' / 'settings.py')


class Presence(unittest.TestCase):
    @catches('catches: emitted opening lines, closing lines or run-card states containing HTML comments, '
             'invisible Unicode characters or missing/duplicate visible markers; card.check rejection tests '
             'only test planted invalid inputs, not every emitted lifecycle output.')
    def test_p3_emitted_presence_lines_and_cards_hold_no_hidden_marker_or_html_comment(self):
        built = {'harness': 'Claude Code', 'model': 'Opus 5.5', 'skills': 'build-ticket@0.3.0'}
        reviewed = {'harness': 'Codex', 'model': 'Sol 6.2', 'skills': 'review-ticket@0.5.1'}
        emitted_lines = (
            card.line('0.1.3', REPO, SPEC, 'local', 'Claude Code', 'Codex'),
            card.line(None, REPO, SPEC, None, None, None),
            card.closing('0.1.3', 0, 0, 0),
            card.closing('0.1.3', 2, 1, 1),
            card.closing(None, 1, 0, 0),
        )
        for text in emitted_lines:
            self.assertNotIn('<!--', text)
            self.assertNotIn('-->', text)
            self.assertEqual([c for c in text if unicodedata.category(c) in ('Cf', 'Cc', 'Co', 'Cs', 'Zl', 'Zp')],
                             [], text)
        for merged in (None, 'left', 'outside', 'fleet', 'a' * 40):
            for rev, family in ((None, None), (None, 'other'), (None, 'same'), (reviewed, 'other'), (reviewed, 'same')):
                body = card.build({'version': '0.1.3', 'driver': 'local', 'ticket': '5', 'spec': SPEC,
                                   'built': built, 'reviewed': rev, 'family': family, 'merged': merged})
                self.assertNotIn('<!--', body)
                self.assertNotIn('-->', body)
                self.assertEqual([c for c in body if unicodedata.category(c) in ('Cf', 'Cc', 'Co', 'Cs', 'Zl', 'Zp')
                                  and c != '\n'], [], (merged, family))
                self.assertEqual(body.split('\n').count('openwiz:run-card v1'), 1)

    @catches('catches: card.consent and setup.run_card disagreeing or accepting a Run card row under a later '
             'heading, after a whitespace break/loose text, or inside a comment/code fence; runtime card tests '
             'only exercise simple valid on/off/absent tables.')
    def test_consent_is_one_visible_on_row_and_setup_s_check_reads_it_the_same(self):
        base = '# Fleet settings\n\n## CI checks\n\ntext\n'
        table = '\n## Presence\n\n| Setting | Value |\n| --- | --- |\n'
        read = {
            base: 'none',
            base + table + '| Run card | on |\n': 'on',
            base + table + '| Run card | on |\n\nWords after it.\n\n## Other\n': 'on',
            base + table + '| Run card | off |\n': 'off',
            base + '| Run card | off |\n': 'refused',
            base + table + '| Other | x |\n## Later\n| Run card | on |\n': 'refused',
            base + table + '| Other | x |\n   \n| Run card | on |\n': 'refused',
            base + table + '\t\n| Run card | on |\n': 'refused',
            base + table + 'Words\n| Run card | on |\n': 'refused',
            base + table + '| Other | x |\n## Later\n| Run card | off |\n': 'refused',
            base + table + '   \n| Run card | off |\n': 'refused',
            base + table + '| Other | x |\n| Run card | off |\n': 'off',
            base + table + '| Other | x |\n| Run card | on |\n': 'on',
            base + '| Run card | on |\n': 'refused',
            base + table + '| Run card | `on` |\n': 'refused',
            base + table + '| Run card | yes |\n': 'refused',
            base + table + '| Run card | On |\n': 'refused',
            base + table + '| Run card | on | extra |\n': 'refused',
            base + table + '| Run card | on |\n| Run card | on |\n': 'refused',
            base + table + '| Run card | off |\n| run card | on |\n': 'refused',
            base + table + '| **Run card** | on |\n': 'refused',
            base + table + '\n| Run card | on |\n': 'refused',
            base + table.replace('## Presence', '##  Presence') + '| Run card | on |\n': 'refused',
            base + table.replace('| Setting | Value |', '| Setting | Value | x |') + '| Run card | on |\n': 'refused',
            base + table + '| Run card | on |\n' + table + '| Other | x |\n': 'refused',
            base + '<!--\n' + table + '| Run card | on |\n-->\n': 'refused',
            base + '```\n' + table + '| Run card | on |\n```\n': 'refused',
            base + '~~~~\n' + table + '| Run card | on |\n': 'refused',
            (base + table + '| Run card | on |\n').replace('\n', '\r\n'): 'on',
            None: 'none',
        }
        for text, state in read.items():
            self.assertEqual(card.consent(text)[0], state, text)
            self.assertEqual(setup.run_card(text), card.consent(text), text)
        template = (SETUP / 'templates/fleet.md').read_text(encoding='utf-8')
        self.assertEqual(card.consent(template)[0], 'on')
        self.assertEqual(setup.run_card(template), card.consent(template))
        shown = re.search(r'```markdown\n(.*?)\n```', CONTRACT[CONTRACT.index('## Consent'):], re.S)[1]
        self.assertEqual(card.consent(shown)[0], 'on')
        self.assertEqual(setup.run_card(shown), card.consent(shown))

    @catches('catches: setup.fleet failing to flag an invalid Run card value or falsely flagging valid on/off '
             'rows in the golden fleet settings fixture; card.consent unit tests do not run setup.fleet.')
    def test_setup_s_check_names_a_run_card_row_that_is_not_on_or_off(self):
        self.assertEqual(GOLDEN.count(ROW), 1)
        problems = []
        setup.fleet(GOLDEN.replace(ROW, '| Run card | maybe |'), problems)
        self.assertIn('fleet.md: Presence: Run card must be exactly on or off: | Run card | maybe |', problems)
        for row in (ROW, '| Run card | off |'):
            problems = []
            setup.fleet(GOLDEN.replace(ROW, row), problems)
            self.assertEqual([p for p in problems if 'Presence' in p], [], row)


first_fleet = load('presence_first_fleet_cases', ROOT / 'skills/install/tests/test_first_fleet.py')
FirstFleetRoad = type('FirstFleetRoad', (unittest.TestCase,),
                      {name: value for name, value in vars(first_fleet.LocalSession).items()
                       if not name.startswith('test_')})


class FirstFleetPresence(FirstFleetRoad):
    @catches('catches: first_fleet.py launch dropping, duplicating or reordering session presence lines or '
             'corrupting saved session said/carry_on fields; session.py tests do not run through first_fleet.py.')
    def test_launch_shows_the_session_s_presence_lines_first_and_last_exactly_as_printed(self):
        needs_you = first_fleet.NEEDS_YOU
        first = ('OpenWiz 0.1.3 · fleet #900 in synthetic-owner/synthetic-notes · driver local · '
                 'Claude Code builds, Codex reviews\n')
        last = 'OpenWiz 0.1.3 ran this session: 2 started, 0 review starts, 0 merged. See openwiz.dev/app\n'
        road = self.road(session=(3, first + needs_you + last))
        _, yes = self.launched(road)
        self.assertEqual(yes.returncode, 0, yes.stdout + yes.stderr)
        shown = yes.stdout[yes.stdout.index(first):]
        self.assertTrue(shown.startswith(first + needs_you + last), yes.stdout)
        self.assertEqual(yes.stdout.count(first), 1)
        saved = road.saved()['launch']['session']
        self.assertEqual(saved['said'], (needs_you + last).splitlines()[1:])
        self.assertEqual(saved['carry_on'], needs_you.splitlines()[2][len('carry on: '):])
        self.assertIn('\n'.join(saved['said']), yes.stdout[len(first + needs_you + last):])

if __name__ == '__main__':
    unittest.main()
