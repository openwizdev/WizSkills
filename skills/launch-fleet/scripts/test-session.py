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
SPEC_GOAL = 'Synthetic fleets keep every review on the approved goal.'
SPEC_BODY = '## Goal\n\n' + SPEC_GOAL + '\n\n## Tickets\n\n- [ ] #5 synthetic 5\n'
SPEC_SHA = '736e85d3b0b8b92e3abf1062b3f2bc121429d101b3a4b4421d2bbab434bf4d1a'
STALE_SHA = 'f' * 64
GOAL_OPENING = 'Spec goal (verbatim from the approved spec, sha256 %s):\n%s\n\n' % (SPEC_SHA, SPEC_GOAL)
REVISION_TEXT = ('plan-graph revision v2\nspec #%s body sha256 %s\nticket #5 blocked-by none body sha256 %s title '
                 'synthetic 5\n' % (SPEC, SPEC_SHA, 'd' * 64))
REVISION_FINGERPRINT = hashlib.sha256(REVISION_TEXT.encode()).hexdigest()


def catches(reason):
    def mark(fn):
        fn.catches = reason
        return fn
    return mark


def plan_approval(*digests, spec=SPEC):
    return ('**Machine plan approval, 2026-01-01, revision 1:** links, relies, sizes, width and owned paths passed.\n'
            'Grill confirmed: https://github.com/%s/issues/1#issuecomment-1\n\n'
            'Checks: 1 tickets; links 0; relies 0; sizes S 1, M 0, L 0; width: chain 1, widest 1; owned paths 1.\n\n'
            '| Ticket | Title | Blocked by | Label |\n| --- | --- | --- | --- |\n'
            '| #5 | synthetic 5 | none | ready-for-agent |\n\nFingerprint: `%s`\n\n'
            '<details><summary>Revision text</summary>\n\n```text\nplan-graph revision v2\n%s'
            'ticket #5 blocked-by none body sha256 %s title synthetic 5\n```\n\n</details>'
            % (REPO, 'e' * 64, ''.join('spec #%s body sha256 %s\n' % (spec, d) for d in digests), 'd' * 64))


def human_approval(fingerprint=REVISION_FINGERPRINT):
    return ('**Plan graph approved by synthetic-owner, 2026-01-02, revision 2:** approved as proposed.\n'
            'Private record: https://github.com/synthetic-owner/synthetic-records/issues/1#issuecomment-1\n\n'
            '| Ticket | Title | Blocked by | Label |\n| --- | --- | --- | --- |\n'
            '| #5 | synthetic 5 | none | ready-for-agent |\n\nFingerprint: `%s`\n' % fingerprint)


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

FAKE_REVISION = WORLD + r'''
with world() as w:
    w.setdefault('revision_calls', []).append([sys.argv[1:], os.environ.get('GH_REPO')])
    text = w.get('revision')
if text is None:
    print('revision.sh: cannot read the plan', file=sys.stderr); sys.exit(1)
sys.stdout.write(text)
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
        page = (w.get('spec_records', {}).get(rest[1], []) + w['comments'].get(rest[1], [])) if 'page=2' not in path else []
        if rest[1] in w.get('incomplete_threads', []):
            out([page, None])
        out([page] if '--slurp' in args else page)
    if rest[0] == 'issues' and len(rest) == 2 and method == 'GET' and rest[1] in w.get('issues', {}):
        out(w['issues'][rest[1]])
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
        if w.get('requeue_withdrawn'):
            starts = [s for s in starts if s != 'launch-fleet: start withdrawn']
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
        self.program(self.home / 'revision.sh', FAKE_REVISION)
        (self.scripts / 'merge.py').write_text(FAKE_MERGE)
        self.program(self.home / 'bin/gh', FAKE_GH)
        for name in ('claude', 'codex'):
            self.program(self.home / 'bin' / name, 'import sys\nsys.exit(0)\n')
        driver.chmod(0o755)
        self.world = self.home / 'world.json'
        approval = {'id': 50, 'body': plan_approval(SPEC_SHA), 'user': {'login': 'synthetic-owner'},
                    'created_at': '2026-01-01T00:00:00Z', 'updated_at': '2026-01-01T00:00:00Z'}
        self.world.write_text(json.dumps({'repo': REPO, 'me': 'synthetic-owner', 'fleet_md': FLEET_MD,
                                          'issues': {SPEC: {'number': int(SPEC), 'body': SPEC_BODY}},
                                          'spec_records': {SPEC: [approval]},
                                          'next_id': 100, 'comments': {}, 'tickets': {}, 'prs': {},
                                          'branches': {}, 'questions': [], 'spec': SPEC, 'spec_open': True,
                                          'queue': False, 'every_hide': [], 'blocked': {}, 'budget': 5000,
                                          'jobs': [], 'backoff': {}, 'bare': False, 'failing': [],
                                          'reset_in': 3600, 'revision': REVISION_TEXT}))
        self.log = self.home / 'driver.log'
        path = [d for d in os.environ['PATH'].split(os.pathsep)
                if not any(os.path.exists(os.path.join(d, name)) for name in ('claude', 'codex'))]
        self.env = dict(git_env, HOME=str(self.home), PATH=os.pathsep.join([str(self.home / 'bin'), *path]),
                        FAKE_REAL_FLEET=str(HERE / 'fleet.sh'),
                        OPENWIZ_ADAPTERS=str(self.home / 'adapters'), FAKE_DRIVER_LOG=str(self.log),
                        FAKE_WORLD=str(self.world), LC_ALL='C',
                        LAUNCH_FLEET_OVERLOAD_STATE=str(self.home / 'shared-pause.json'),
                        LAUNCH_FLEET_REVISION=str(self.home / 'revision.sh'))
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

    def finished_build(self):
        self.tickets(5)
        self.comment(5, 'launch-fleet: start checked, branch room/5-synthetic')
        self.note(5, 'builder', pr=12)
        self.green(12, 5)

    @catches('catches: session.py asking brief.py for a reviewer brief without the approved spec and its digest, '
             'so the review is refused or starts without the goal; or taking the digest from an older or foreign approval.')
    def test_a_normal_launch_opens_the_reviewer_brief_with_the_verified_goal(self):
        self.comment(SPEC, plan_approval(SPEC_SHA, spec='8'))
        self.comment(SPEC, 'synthetic discussion naming spec #7 body sha256 %s' % STALE_SHA)
        self.change(lambda w: w['spec_records'][SPEC].insert(0, {
            'id': 40, 'body': plan_approval(STALE_SHA), 'user': {'login': 'synthetic-owner'},
            'created_at': '2025-12-31T00:00:00Z', 'updated_at': '2025-12-31T00:00:00Z'}))
        self.change(lambda w: w['comments'][SPEC].append({
            'id': 999, 'body': plan_approval(STALE_SHA), 'user': {'login': 'synthetic-stranger'},
            'created_at': stamp(), 'updated_at': stamp()}))
        self.comment(SPEC, plan_approval(SPEC_SHA))
        self.finished_build()
        process = self.session()
        self.until(lambda: self.records(12)[:1] and self.records(12)[0].startswith('launch-fleet: review started'),
                   'the reviewer', process)
        record = self.records(12)[0]
        self.assertEqual(record.split('\n')[1], 'Driver review: other-family')
        self.assertTrue(record.split('\n\n', 1)[1].startswith(GOAL_OPENING), record)
        self.assertIn('You are the reviewer for pull request %s#12 at %s.' % (REPO, HEAD), record)
        process.send_signal(signal.SIGINT)
        self.ended(process, 130)

    @catches('catches: a review that never starts because the latest approval is a human plan approval carrying '
             'only its table and fingerprint, or one that takes the spec digest from an older inline approval '
             'instead of the plan the newer fingerprint verifies.')
    def test_a_human_approval_with_only_its_fingerprint_gives_the_verified_goal(self):
        self.comment(SPEC, plan_approval(STALE_SHA))
        self.comment(SPEC, human_approval())
        self.finished_build()
        process = self.session(GH_REPO='synthetic-owner/synthetic-private')
        self.until(lambda: self.records(12)[:1] and self.records(12)[0].startswith('launch-fleet: review started'),
                   'the reviewer', process)
        record = self.records(12)[0]
        self.assertTrue(record.split('\n\n', 1)[1].startswith(GOAL_OPENING), record)
        self.assertIn([[SPEC], REPO], json.loads(self.world.read_text())['revision_calls'])
        self.assertNotIn('synthetic-private', json.dumps(json.loads(self.world.read_text())['revision_calls']))
        process.send_signal(signal.SIGINT)
        self.ended(process, 130)

    @catches('catches: a review claimed or started when the spec thread or body read is incomplete, the latest '
             'approval records no spec digest or two, or the spec changed after approval; or a refusal that loses '
             'existing spec records or prevents a safe retry.')
    def test_without_one_verified_approved_spec_no_review_is_claimed(self):
        cases = (
            ('incomplete', lambda w: w.update(incomplete_threads=[SPEC]), 'could not be read', 2),
            ('unreadable body', lambda w: w['issues'][SPEC].update(body=None), "spec #7's body could not be read", 2),
            ('no digest', lambda w: w['spec_records'][SPEC].append({
                'id': 60, 'body': '**Plan graph approved by synthetic-owner, 2026-01-02, revision 2:**\n\n'
                'No fingerprint here.', 'user': {'login': 'synthetic-owner'},
                'created_at': '2026-01-02T00:00:00Z', 'updated_at': '2026-01-02T00:00:00Z'}),
             'records no spec #7 digest', 3),
            ('fingerprint not the plan now', lambda w: w['spec_records'][SPEC].append({
                'id': 60, 'body': human_approval('e' * 64), 'user': {'login': 'synthetic-owner'},
                'created_at': '2026-01-02T00:00:00Z', 'updated_at': '2026-01-02T00:00:00Z'}),
             'is not the plan now', 3),
            ('revision unreadable', lambda w: (w['spec_records'][SPEC].append({
                'id': 60, 'body': human_approval(), 'user': {'login': 'synthetic-owner'},
                'created_at': '2026-01-02T00:00:00Z', 'updated_at': '2026-01-02T00:00:00Z'}),
                w.update(revision=None)), "revision.sh could not print spec #7's plan", 2),
            ('two digests', lambda w: w['spec_records'][SPEC].append({
                'id': 60, 'body': plan_approval(SPEC_SHA, STALE_SHA), 'user': {'login': 'synthetic-owner'},
                'created_at': '2026-01-02T00:00:00Z', 'updated_at': '2026-01-02T00:00:00Z'}),
             'records 2 spec #7 digests', 3),
            ('edited', lambda w: w['issues'][SPEC].update(body=SPEC_BODY + 'Edited after approval.\n'),
             'edited after approval', 3),
        )
        for name, edit, said, expected_code in cases:
            with self.subTest(case=name):
                self.setUp()
                self.finished_build()
                self.change(edit)
                before = json.loads(self.world.read_text())['spec_records'], self.records(SPEC)
                process = self.session('--idle', '5')
                out, err = process.communicate(timeout=30)
                self.assertEqual(process.returncode, expected_code, out + err)
                self.assertIn(said, out + err)
                self.assertEqual(self.starts(), [])
                self.assertEqual(self.records(12), [])
                self.assertEqual((json.loads(self.world.read_text())['spec_records'], self.records(SPEC)), before)
                if name == 'unreadable body':
                    self.change(lambda w: w['issues'][SPEC].update(body=SPEC_BODY))
                    retry = self.session()
                    self.until(lambda: self.records(12)[:1] and self.records(12)[0].startswith(
                        'launch-fleet: review started'), 'retry reviewer', retry)
                    self.assertTrue(self.records(12)[0].split('\n\n', 1)[1].startswith(GOAL_OPENING))
                    retry.send_signal(signal.SIGINT)
                    self.ended(retry, 130)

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

    def test_restored_session_does_not_leak_archived_builder_slot(self):
        self.tickets(1, 2, 3, 4)
        self.comment(1, 'launch-fleet: started')
        self.note(1, 'builder', state='working')
        self.comment(1, 'launch-fleet: old builder archived, start 1')
        self.comment(3, 'launch-fleet: started')
        self.note(3, 'builder', state='working')
        self.comment(3, 'launch-fleet: archived')
        process = self.session('--max', '2', '--idle', '2')
        self.until(lambda: all(self.records(n) == ['launch-fleet: started'] for n in (2, 4)),
                   'both ready tickets start after archived builders release slots', process)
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

    def use_hosts(self, line):
        writer = self.home / 'writer'
        (writer / 'docs/agents/host.md').write_text('# Host\n\nHost: %s\n' % line)
        for args in (['-C', str(writer), 'add', '-A'],
                     ['-C', str(writer), 'commit', '-q', '-m', 'hosts ' + line],
                     ['-C', str(writer), 'push', '-q', str(self.home / 'origin.git'), 'trunk']):
            subprocess.run(['git', *args], check=True, capture_output=True, env=self.env)

    def install_switchable_driver(self, host, full_flag, effort=False, own_sandbox=False):
        target = HERE / ('fixtures/roster/effort/driver.py' if effort else 'fixtures/driver.py')
        wrapper = self.home / ('switch-%s.py' % host)
        full_next = 'this host is full: start on the next host, or wait for a free place'
        caps = ['start', 'wake', 'stop'] + (['many-at-once', 'own-sandbox'] if own_sandbox else []) + (
            ['effort'] if effort else [])
        wrapper.write_text(
            'import json, os, runpy, sys\n'
            'if len(sys.argv) > 1 and sys.argv[1] == "version":\n'
            '    print(json.dumps({"driver": %r, "records": ["openwiz:records v1"], "can": %r}))\n'
            '    sys.exit(0)\n'
            'if len(sys.argv) > 1 and sys.argv[1] == "start" and os.path.exists(%r):\n'
            '    os.environ["FAKE_DRIVER_MODE"] = "refuse"\n'
            '    os.environ["FAKE_DRIVER_NEXT"] = %r\n'
            'else:\n'
            '    os.environ.pop("FAKE_DRIVER_MODE", None)\n'
            '    os.environ.pop("FAKE_DRIVER_NEXT", None)\n'
            'runpy.run_path(%r, run_name="__main__")\n'
            % (host, caps, str(full_flag), full_next, str(target))
        )
        prefix = 'FAKE_DRIVER_HOST=%s' % host + (' FAKE_EFFORT_MODE=takes' if effort else '')
        path = self.home / 'adapters' / host / 'driver'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('#!/bin/sh\n%s exec "%s" -I "%s" "$@"\n' % (prefix, sys.executable, wrapper))
        path.chmod(0o755)

    def test_capacity_wait_withdraws_start_and_review_claims_and_retries_next_wake(self):
        cases = (
            ('host-start', False, 'start'),
            ('roster-start', True, 'start'),
            ('host-review', False, 'review'),
            ('roster-review', True, 'review'),
        )
        for name, use_roster, kind in cases:
            with self.subTest(case=name):
                self.setUp()
                self.change(lambda w: w.update(requeue_withdrawn=True))
                local_full = self.home / 'local-full'
                boat_full = self.home / 'boat-full'
                local_full.touch()
                boat_full.touch()
                self.install_switchable_driver('local', local_full, effort=use_roster)
                self.install_switchable_driver('boat', boat_full, effort=use_roster, own_sandbox=True)
                if use_roster:
                    entries = (
                        '\n## Roster\n\n| Name | Kind | Driver | Roles | Writes as |\n| --- | --- | --- | --- | --- |\n'
                        "| Own computer | host | local | builder, reviewer | syn-owner's App |\n"
                        "| Cloud sandbox | host | boat | builder, reviewer | syn-owner's App |\n"
                    )
                    self.roster(entries=entries)
                    self.install_switchable_driver('local', local_full, effort=True)
                    self.install_switchable_driver('boat', boat_full, effort=True, own_sandbox=True)
                else:
                    self.use_hosts('local, boat')
                if kind == 'start':
                    self.tickets(5)
                    extra = ('--model', 'synthetic-table-builder') if use_roster else ()
                    process = self.session('--idle', '10', *extra)
                    self.until(lambda: self.records(5) == ['launch-fleet: start withdrawn'], 'withdrawn start', process)
                    self.assertIsNone(process.poll())
                    boat_full.unlink()
                    self.until(lambda: self.records(5)[-1:] == ['launch-fleet: started'], 'retried start', process)
                    self.assertFalse(any(r.startswith('launch-fleet: start refused') for r in self.records(5)))
                    process.send_signal(signal.SIGINT)
                    self.ended(process, 130)
                else:
                    self.built()
                    process = self.session('--idle', '10')
                    self.until(lambda: self.records(12) == ['launch-fleet: review withdrawn ' + HEAD],
                               'withdrawn review', process)
                    self.assertIsNone(process.poll())
                    boat_full.unlink()
                    self.until(lambda: self.records(12)[-1:] and self.records(12)[-1].startswith(
                        'launch-fleet: review started ' + HEAD), 'retried review', process)
                    self.assertFalse(any(r.startswith('launch-fleet: review refused') for r in self.records(12)))
                    process.send_signal(signal.SIGINT)
                    self.ended(process, 130)

    def test_ordered_host_list_preserves_other_family_review_and_local_gemini_overflow(self):
        with self.subTest(case='boat-then-local-other-family'):
            self.use_hosts('boat, local')
            self.install_boat_driver()
            (self.home / 'bin/codex').unlink()
            self.built(harness='Claude Code')
            process = self.session()
            self.until(lambda: self.records(12)[:1] and self.records(12)[0].startswith(
                'launch-fleet: review started ' + HEAD), 'ordered boat review', process)
            self.assertEqual(self.starts(), [{'repository': REPO, 'ticket': 12, 'skill': 'review-ticket',
                                              'harness': 'codex', 'model': 'synthetic-table-reviewer'}])
            self.assertEqual(self.records(12)[0].split('\n')[1], 'Driver review: other-family')
            process.send_signal(signal.SIGINT)
            self.ended(process, 130)

        with self.subTest(case='boat-then-local-refused-fallback'):
            self.setUp()
            self.use_hosts('boat, local')
            self.install_boat_driver()
            (self.home / 'bin/codex').unlink()
            fallback_models = (MODELS % ('Codex', 'codex')).rstrip('\n') + (
                '\n| Reviewer fall-back 1 | Antigravity | Neon | High | '
                '`--provider antigravity --model gemini-4-neon --reasoning-level high` |\n\n'
            )
            self.change(lambda w: w.update(fleet_md=w['fleet_md'].replace(MODELS % ('Codex', 'codex'), fallback_models)))
            self.built(harness='Claude Code')
            self.comment(12, 'launch-fleet: review refused %s: codex usage limit' % HEAD)
            process = self.session()
            self.until(lambda: any(r.startswith('launch-fleet: review started ' + HEAD) for r in self.records(12)),
                       'ordered boat fallback review', process)
            self.assertEqual(self.starts(), [{'repository': REPO, 'ticket': 12, 'skill': 'review-ticket',
                                              'harness': 'antigravity', 'model': 'gemini-4-neon'}])
            started = [r for r in self.records(12) if r.startswith('launch-fleet: review started ' + HEAD)][0]
            self.assertEqual(started.split('\n')[1], 'Driver review: other-family')
            process.send_signal(signal.SIGINT)
            self.ended(process, 130)

        with self.subTest(case='local-then-boat-gemini-overflow'):
            self.setUp()
            self.use_hosts('local, boat')
            (self.home / 'bin/codex').unlink()
            local_full = self.home / 'local-full'
            local_full.touch()
            self.install_switchable_driver('local', local_full)
            self.install_switchable_driver('boat', self.home / 'never-full', own_sandbox=True)
            self.program(self.home / 'bin/agy', 'import sys\nsys.exit(0)\n')
            gemini_models = (MODELS % ('Antigravity', 'antigravity')).replace(
                'synthetic-table-reviewer', 'gemini-4-neon')
            self.change(lambda w: w.update(fleet_md=w['fleet_md'].replace(MODELS % ('Codex', 'codex'), gemini_models)))
            self.built(harness='Claude Code')
            process = self.session()
            self.until(lambda: self.records(12)[:1] and self.records(12)[0].startswith(
                'launch-fleet: review started ' + HEAD), 'local-to-boat gemini overflow', process)
            calls = [json.loads(line) for line in self.log.read_text().splitlines() if json.loads(line)['command'] == 'start']
            self.assertEqual([(c['host'], c['input']['harness']) for c in calls], [('local', 'agy'), ('boat', 'antigravity')])
            self.assertEqual(self.records(12)[0].split('\n')[1], 'Driver review: other-family')
            process.send_signal(signal.SIGINT)
            self.ended(process, 130)

    def test_roster_overflow_builder_and_reviewer_notes_validate_for_review_and_merge(self):
        with self.subTest(case='builder-overflow-shipped-full-fixture'):
            full_fleet = (HERE / 'fixtures/roster/full/fleet.md').read_text() + FLEET_MD[FLEET_MD.index('## CI checks'):]
            self.change(lambda w: w.update(fleet_md=full_fleet))
            writer = self.home / 'writer'
            (writer / 'docs/agents/fleet.md').write_text(full_fleet)
            for args in (['add', '-A'], ['commit', '-q', '-m', 'full roster'],
                         ['push', '-q', str(self.home / 'origin.git'), 'trunk']):
                subprocess.run(['git', '-C', str(writer), *args], check=True, capture_output=True, env=self.env)
            local_full = self.home / 'local-full'
            local_full.touch()
            self.install_switchable_driver('local', local_full, effort=True)
            self.install_switchable_driver('boat', self.home / 'never-full', effort=True, own_sandbox=True)
            self.install_switchable_driver('cloudroom', self.home / 'never-full', effort=True, own_sandbox=True)
            self.tickets(5)
            self.change(lambda w: w['branches'].update({'5': 'room/5-synthetic'}))
            process = self.session('--model', 'claude-opus-5-5', '--idle', '10')
            self.until(lambda: self.records(5) == ['launch-fleet: start checked, branch room/5-synthetic'],
                       'overflowed builder start', process)
            self.green(12, 5)
            self.note(5, 'builder', pr=12, harness='Cloud sandbox via syn-owner', model='Opus 5.5 medium effort')
            self.until(lambda: self.records(12)[:1] and self.records(12)[0].startswith(
                'launch-fleet: review started ' + HEAD), 'review after builder overflow', process)
            self.assertEqual(self.records(12)[0].split('\n')[1], 'Driver review: other-family')
            process.send_signal(signal.SIGINT)
            self.ended(process, 130)

        with self.subTest(case='builder-overflow-rejects-unselected-entry-label'):
            self.setUp()
            full_fleet = (HERE / 'fixtures/roster/full/fleet.md').read_text() + FLEET_MD[FLEET_MD.index('## CI checks'):]
            self.change(lambda w: w.update(fleet_md=full_fleet))
            writer = self.home / 'writer'
            (writer / 'docs/agents/fleet.md').write_text(full_fleet)
            for args in (['add', '-A'], ['commit', '-q', '-m', 'full roster negative'],
                         ['push', '-q', str(self.home / 'origin.git'), 'trunk']):
                subprocess.run(['git', '-C', str(writer), *args], check=True, capture_output=True, env=self.env)
            local_full = self.home / 'local-full'
            local_full.touch()
            self.install_switchable_driver('local', local_full, effort=True)
            self.install_switchable_driver('boat', self.home / 'never-full', effort=True, own_sandbox=True)
            self.install_switchable_driver('cloudroom', self.home / 'never-full', effort=True, own_sandbox=True)
            self.tickets(5)
            self.change(lambda w: w['branches'].update({'5': 'room/5-synthetic'}))
            process = self.session('--model', 'claude-opus-5-5', '--idle', '10')
            self.until(lambda: self.records(5) == ['launch-fleet: start checked, branch room/5-synthetic'],
                       'overflowed builder start for negative check', process)
            self.green(12, 5)
            self.note(5, 'builder', pr=12, harness='Own computer via syn-owner', model='Opus 5.5 medium effort')
            out = self.ended(process, 3)
            self.assertIn("builder family is unknown or conflicting (Own computer via syn-owner)", out)
            self.assertEqual(self.records(12), [])

        with self.subTest(case='reviewer-overflow-validates-winning-note-and-merges'):
            self.setUp()
            entries = (
                '\n## Roster\n\n| Name | Kind | Driver | Roles | Writes as |\n| --- | --- | --- | --- | --- |\n'
                "| Claude Code | harness | local | orchestrator, builder | syn-owner's App |\n"
                "| Own reviewer | host | local | reviewer | syn-owner's App |\n"
                "| Cloud reviewer | host | boat | reviewer | syn-owner's App |\n"
            )
            self.roster(entries=entries)
            local_full = self.home / 'local-full'
            local_full.touch()
            self.install_switchable_driver('local', local_full, effort=True)
            self.install_switchable_driver('boat', self.home / 'never-full', effort=True, own_sandbox=True)
            self.built()
            process = self.session('--idle', '10', **self.guard())
            self.until(lambda: self.records(12)[:1] and self.records(12)[0].startswith(
                'launch-fleet: review started ' + HEAD), 'overflowed reviewer start', process)
            self.comment(12, 'VERDICT: APPROVE at ' + HEAD)
            self.note(5, 'reviewer', pr=12, harness='Cloud reviewer via syn-owner', model='Table high effort')
            self.ended(process, 0)
            self.assertEqual([m[0] for m in self.merges()], ['admit', 'merge'])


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


class NotCompletedChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location('session_not_completed', HERE / 'session.py')
        cls.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.mod)

    @catches('session.py misclassifies not-completed CheckRuns with or without suite/completedAt data')
    def test_not_completed_check_runs_follow_shared_suite_and_failure_rule(self):
        real_at = '2026-12-16T01:27:51Z'
        zero_at = '0001-01-01T00:00:00Z'
        suite_ok = {'status': 'COMPLETED', 'conclusion': 'SUCCESS'}
        suite_running = {'status': 'IN_PROGRESS', 'conclusion': None}

        cases = [
            ('753-shape-no-suite-in-session-stays-pending',
             {'__typename': 'CheckRun', 'name': 'context budget', 'status': 'IN_PROGRESS',
              'conclusion': 'SUCCESS', 'completedAt': real_at},
             True, False),
            ('612-shape-suite-still-running-stays-pending',
             {'__typename': 'CheckRun', 'name': 'check', 'status': 'IN_PROGRESS',
              'conclusion': 'SUCCESS', 'completedAt': real_at, 'checkSuite': suite_running},
             True, False),
            ('success-null-completedAt-stays-pending',
             {'__typename': 'CheckRun', 'name': 'check', 'status': 'IN_PROGRESS',
              'conclusion': 'SUCCESS', 'completedAt': None, 'checkSuite': suite_ok},
             True, False),
            ('success-zero-completedAt-stays-pending',
             {'__typename': 'CheckRun', 'name': 'check', 'status': 'IN_PROGRESS',
              'conclusion': 'SUCCESS', 'completedAt': zero_at, 'checkSuite': suite_ok},
             True, False),
            ('plain-in-progress-no-conclusion-stays-pending',
             {'__typename': 'CheckRun', 'name': 'check', 'status': 'IN_PROGRESS',
              'conclusion': None, 'completedAt': None},
             True, False),
            ('neutral-in-progress-stays-pending',
             {'__typename': 'CheckRun', 'name': 'check', 'status': 'IN_PROGRESS',
              'conclusion': 'NEUTRAL', 'completedAt': real_at, 'checkSuite': suite_ok},
             True, False),
            ('skipped-in-progress-stays-pending',
             {'__typename': 'CheckRun', 'name': 'check', 'status': 'IN_PROGRESS',
              'conclusion': 'SKIPPED', 'completedAt': real_at, 'checkSuite': suite_ok},
             True, False),
            ('failure-null-completedAt-stays-pending',
             {'__typename': 'CheckRun', 'name': 'check', 'status': 'IN_PROGRESS',
              'conclusion': 'FAILURE', 'completedAt': None},
             True, False),
            ('failure-zero-completedAt-stays-pending',
             {'__typename': 'CheckRun', 'name': 'check', 'status': 'IN_PROGRESS',
              'conclusion': 'FAILURE', 'completedAt': zero_at},
             True, False),
            ('missing-status-with-finished-suite-stays-pending',
             {'__typename': 'CheckRun', 'name': 'check',
              'conclusion': 'SUCCESS', 'completedAt': real_at, 'checkSuite': suite_ok},
             True, False),
            ('null-status-with-finished-suite-stays-pending',
             {'__typename': 'CheckRun', 'name': 'check', 'status': None,
              'conclusion': 'SUCCESS', 'completedAt': real_at, 'checkSuite': suite_ok},
             True, False),
            ('unknown-status-with-finished-suite-stays-pending',
             {'__typename': 'CheckRun', 'name': 'check', 'status': 'UNKNOWN',
              'conclusion': 'SUCCESS', 'completedAt': real_at, 'checkSuite': suite_ok},
             True, False),
            ('missing-status-with-terminal-failure-stays-pending',
             {'__typename': 'CheckRun', 'name': 'check',
              'conclusion': 'FAILURE', 'completedAt': real_at},
             True, False),
            ('success-zero-ms-completedAt-stays-pending',
             {'__typename': 'CheckRun', 'name': 'check', 'status': 'IN_PROGRESS',
              'conclusion': 'SUCCESS', 'completedAt': '0001-01-01T00:00:00.000Z', 'checkSuite': suite_ok},
             True, False),
            ('success-zero-offset-completedAt-stays-pending',
             {'__typename': 'CheckRun', 'name': 'check', 'status': 'IN_PROGRESS',
              'conclusion': 'SUCCESS', 'completedAt': '0001-01-01T00:00:00+00:00', 'checkSuite': suite_ok},
             True, False),
            ('success-zero-shifted-offset-completedAt-stays-pending',
             {'__typename': 'CheckRun', 'name': 'check', 'status': 'IN_PROGRESS',
              'conclusion': 'SUCCESS', 'completedAt': '0001-01-01T01:00:00+01:00', 'checkSuite': suite_ok},
             True, False),
            ('success-invalid-offset-completedAt-stays-pending',
             {'__typename': 'CheckRun', 'name': 'check', 'status': 'IN_PROGRESS',
              'conclusion': 'SUCCESS', 'completedAt': '2026-12-16T01:27:51+01:99', 'checkSuite': suite_ok},
             True, False),
            ('success-underflow-offset-completedAt-stays-pending',
             {'__typename': 'CheckRun', 'name': 'check', 'status': 'IN_PROGRESS',
              'conclusion': 'SUCCESS', 'completedAt': '0001-01-01T00:00:00+01:00', 'checkSuite': suite_ok},
             True, False),
            ('success-overflow-offset-completedAt-stays-pending',
             {'__typename': 'CheckRun', 'name': 'check', 'status': 'IN_PROGRESS',
              'conclusion': 'SUCCESS', 'completedAt': '9999-12-31T23:59:59-01:00', 'checkSuite': suite_ok},
             True, False),
            ('failure-zero-ms-completedAt-stays-pending',
             {'__typename': 'CheckRun', 'name': 'check', 'status': 'IN_PROGRESS',
              'conclusion': 'FAILURE', 'completedAt': '0001-01-01T00:00:00.000Z'},
             True, False),
            ('failure-invalid-offset-completedAt-stays-pending',
             {'__typename': 'CheckRun', 'name': 'check', 'status': 'IN_PROGRESS',
              'conclusion': 'FAILURE', 'completedAt': '2026-12-16T01:27:51+01:99'},
             True, False),
            ('failure-overflow-offset-completedAt-stays-pending',
             {'__typename': 'CheckRun', 'name': 'check', 'status': 'IN_PROGRESS',
              'conclusion': 'FAILURE', 'completedAt': '9999-12-31T23:59:59-01:00'},
             True, False),
        ]
        for conclusion in ('FAILURE', 'CANCELLED', 'TIMED_OUT', 'ACTION_REQUIRED', 'STARTUP_FAILURE', 'STALE'):
            cases.append((
                f'in-progress-terminal-{conclusion.lower()}-counts-as-failed',
                {'__typename': 'CheckRun', 'name': 'check', 'status': 'IN_PROGRESS',
                 'conclusion': conclusion, 'completedAt': real_at},
                False, False,
            ))

        for label, item, want_running, want_green in cases:
            with self.subTest(case=label, catches=f'{label} misclassified by session check_running/check_green'):
                self.assertEqual(self.mod.check_running(item), want_running, label)
                self.assertEqual(self.mod.check_green(item), want_green, label)


if __name__ == '__main__':
    unittest.main()
