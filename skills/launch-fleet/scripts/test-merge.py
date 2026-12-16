#!/usr/bin/env python3
"""merge.py on a synthetic GitHub (WS8, #1181; WS26, #1670): exact-head merges and FM4's cost line.

python3 -I skills/launch-fleet/scripts/test-merge.py
"""
import ast
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import time
import unittest
from unittest import mock

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('test_post', HERE / 'test-post.py')
T = importlib.util.module_from_spec(spec)
spec.loader.exec_module(T)
REPO, comment = T.REPO, T.comment
TICKETS = 'synthetic-owner/synthetic-tickets'

# The shared fake serves one repository. This router gives each repository its
# own world (FAKE_WORLDS) and answers the pull request's closing issues from
# its world's `closes`, so a write to the wrong repository lands where a test sees it.
# A world's `faults: {"read": "fail"}` fails its next comment-list read, `{"read_of": "N"}`
# its next read of issue N's comments; its `issues` answers one issue's read (the landed
# comment's brief and report), and a DELETE removes one comment. Calls take a lock on the
# world, so runs side by side never lose a write; FAKE_RACE=N holds each run's first read of
# issue N's comments until two runs have made it (#1848 R2). A ticket's spec query
# (RC3, #1831) is answered from the world's `tickets`, by number; a world without them has no spec.
ROUTER = r'''import fcntl, json, os, re, subprocess, sys, time
args = sys.argv[1:]
named = dict(a.split('=', 1) for a in args if a.split('=', 1)[0] in ('owner', 'name'))
repo = named['owner'] + '/' + named['name'] if len(named) == 2 else None
for i, a in enumerate(args):
    if a == '--repo':
        repo = args[i + 1]
    elif a.startswith('repos/'):
        repo = '/'.join(a.split('/')[1:3])
path = json.loads(os.environ.get('FAKE_WORLDS') or '{}').get(repo, os.environ['FAKE_WORLD'])
issue = [a.split('?')[0].split('/') for a in args if a.startswith('repos/')]
race = os.environ.get('FAKE_RACE')
if race and '--method' not in args and issue and issue[0][3:] == ['issues', race, 'comments']:
    mine = path + '.raced-' + str(os.getppid())
    if not os.path.exists(mine):
        open(mine, 'w').close()
        with open(path + '.arrived', 'a') as f:
            f.write('x')
        stop = time.time() + 20
        while open(path + '.arrived').read().count('x') < 2 and time.time() < stop:
            time.sleep(0.02)
lock = open(path + '.lock', 'a')
fcntl.flock(lock, fcntl.LOCK_EX)
if '--method' in args and args[args.index('--method') + 1] == 'POST' and issue and issue[0][5:] == ['comments']:
    with open(path) as f:
        world = json.load(f)
    text = next((a.split('=', 1)[1] for a in args if a.startswith('body=')), '')
    first = world.get('faults', {}).get('twin')
    if first and text.startswith(first):
        del world['faults']['twin']
        world['next_id'] += 1
        world.setdefault('comments', {}).setdefault(issue[0][4], []).append(
            {'id': world['next_id'], 'body': text, 'user': {'login': world['me']}, 'created_at': '2026-01-01T00:00:00Z'})
        with open(path, 'w') as f:
            json.dump(world, f)
if '--method' in args and args[args.index('--method') + 1] == 'DELETE':
    with open(path) as f:
        world = json.load(f)
    if world.get('faults', {}).pop('delete', None) == 'fail':
        with open(path, 'w') as f:
            json.dump(world, f)
        sys.exit('HTTP 502')
    gone = int(issue[0][-1])
    for items in world.get('comments', {}).values():
        if any(c['id'] == gone for c in items):
            items[:] = [c for c in items if c['id'] != gone]
            world['writes'].append({'delete': gone})
            with open(path, 'w') as f:
                json.dump(world, f)
            sys.exit(0)
    sys.exit('HTTP 404')
if '--method' not in args and issue and issue[0][3] == 'issues' and issue[0][5:] == ['comments']:
    with open(path) as f:
        world = json.load(f)
    if world.get('faults', {}).get('read_of') == issue[0][4]:
        del world['faults']['read_of']
        with open(path, 'w') as f:
            json.dump(world, f)
        sys.exit('HTTP 502')
if args[0] == 'api' and '--method' not in args and issue and len(issue[0]) == 5 and issue[0][3] == 'issues':
    with open(path) as f:
        found = json.load(f).get('issues', {}).get(issue[0][4])  # one issue, read whole (#1848)
    sys.stdout.write(json.dumps(found)) if found else sys.exit('HTTP 404')
    sys.exit(0)
if args[0] == 'api' and '--method' not in args and any(a.split('?')[0].endswith('/comments') for a in args):
    with open(path) as f:
        world = json.load(f)
    if world.get('faults', {}).pop('read', None) == 'fail':
        with open(path, 'w') as f:
            json.dump(world, f)
        sys.exit('HTTP 502')
if args[:2] == ['api', 'graphql'] and any(a.startswith('query=') and 'parent {' in a for a in args):
    with open(path) as f:
        world = json.load(f)
    number = next(a.split('=', 1)[1] for a in args if a.startswith('number='))
    tickets = world.get('tickets')
    issue = {'number': int(number), 'parent': None} if tickets is None else tickets.get(number)
    print(json.dumps({'data': {'repository': {'issue': issue}}}))
    sys.exit(0)
if args[:2] == ['api', 'graphql'] and any(a.startswith('query=') and 'enqueuePullRequest' in a for a in args):
    with open(path) as f:
        world = json.load(f)
    pr, got = world['pr'], dict(a.split('=', 1) for a in args if '=' in a and not a.startswith('query='))
    kind = world.get('faults', {}).pop('enqueue', None)
    if kind == 'moved':
        pr['headRefOid'] = 'b' * 40
    world['writes'].append({'enqueue': got.get('id'), 'head': got.get('head')})
    if isinstance(kind, dict):
        added, hidden = kind.pop('addedAt', kind['createdAt']), kind.pop('hidden', False)
        pr.setdefault('removals', []).append(kind)
        if not hidden:
            pr.update(added_at=added, enqueued={'id': 'AE' + str(len(world['writes'])), 'createdAt': added,
                                                'enqueuer': {'login': world['me']}})
    def _is_running_for_queue(c):
        if (c.get('name') or c.get('context')) != 'check':
            return False
        if c.get('state') in ('PENDING', 'EXPECTED'):
            return True
        if c.get('status', 'COMPLETED') == 'COMPLETED':
            return False
        suite = c.get('checkSuite')
        return not (c.get('conclusion') == 'SUCCESS' and isinstance(c.get('completedAt'), str)
                    and c['completedAt'] != '0001-01-01T00:00:00Z'
                    and isinstance(suite, dict) and suite.get('status') == 'COMPLETED'
                    and suite.get('conclusion') == 'SUCCESS')
    running = [c for c in pr['checks'] if _is_running_for_queue(c)]
    refused = (kind == 'fail' or got.get('id') != 'PR_synthetic' + str(pr['number'])
               or got.get('head') != pr['headRefOid'] or running or not pr['isMergeQueueEnabled'])
    if kind == 'blind':
        world['faults']['queue'] = 'fail'
    if not refused and kind not in ('pending', 'blind') and not isinstance(kind, dict):
        added = pr.get('enqueue_at', '2026-11-22T10:25:00Z')
        queued_entry = pr.get('enqueue_entry', {'headCommit': {'oid': pr['headRefOid']}})
        pr.update(isInMergeQueue=True, mergeQueueEntry=queued_entry, added_at=added,
                  enqueued={'id': 'AE' + str(len(world['writes'])), 'createdAt': added,
                            'enqueuer': {'login': world['me']}})
        if kind in ('half', 'half lost'):
            pr.update(mergeQueueEntry=None)
    with open(path, 'w') as f:
        json.dump(world, f)
    if refused:
        sys.exit('GraphQL: Pull request is not ready to be enqueued')
    if kind in ('lost', 'half lost', 'blind'):
        sys.exit('connection reset')
    print(json.dumps({'data': {'enqueuePullRequest': {'mergeQueueEntry': {'headCommit': {'oid': got['head']}}}}}))
    sys.exit(0)
if args[:2] == ['api', 'graphql'] and any(a.startswith('query=') and 'removed: timelineItems' in a for a in args):
    with open(path) as f:
        world = json.load(f)
    if world.get('faults', {}).pop('queue', None) == 'fail':
        with open(path, 'w') as f:
            json.dump(world, f)
        sys.exit('HTTP 502')
    pr = world['pr']
    q_text = next((a.split('=', 1)[1] for a in args if a.startswith('query=')), '')
    wants_completed = bool(re.search(r'\bon\s+CheckRun\s*\{[^{}]*\bcompletedAt\b', q_text))
    wants_suite = bool(re.search(
        r'\bon\s+CheckRun\s*\{[^{}]*\bcheckSuite\s*\{\s*(?:status\s+conclusion|conclusion\s+status)\s*\}',
        q_text))
    def ran(c):
        if c['__typename'] == 'CheckRun':
            out_c = {k: c.get(k) for k in ('__typename', 'name', 'status', 'conclusion', 'startedAt')}
            if wants_completed and 'completedAt' in c:
                out_c['completedAt'] = c.get('completedAt')
            if wants_suite and 'checkSuite' in c:
                out_c['checkSuite'] = c.get('checkSuite')
            return out_c
        return {k: c.get(k) for k in ('__typename', 'context', 'state', 'createdAt')}
    node = {k: pr[k] for k in ('state', 'headRefOid', 'isInMergeQueue', 'mergeCommit', 'mergeQueueEntry')}
    wants_entry_parents = bool(re.search(
        r'\bmergeQueueEntry\s*\{\s*headCommit\s*\{[^{}]*\bparents\s*\(\s*first\s*:\s*2\s*\)\s*\{\s*nodes\s*\{\s*oid\s*\}\s*\}',
        q_text))
    if isinstance(node.get('mergeQueueEntry'), dict) and isinstance(node['mergeQueueEntry'].get('headCommit'), dict):
        hc = node['mergeQueueEntry']['headCommit']
        if 'parents' in hc and not wants_entry_parents:
            node['mergeQueueEntry'] = dict(node['mergeQueueEntry'], headCommit={k: v for k, v in hc.items() if k != 'parents'})
    node['added'] = {'nodes': [{'createdAt': pr['added_at']}] if pr.get('added_at') else []}
    node['removed'] = {'pageInfo': {'hasNextPage': False, 'endCursor': None}, 'nodes': [
        {k: r[k] for k in ('createdAt', 'reason', 'actor')} for r in pr.get('removals', [])]}
    node['commits'] = {'nodes': [{'commit': {'oid': pr['headRefOid'], 'statusCheckRollup': {'contexts': {
        'pageInfo': {'hasNextPage': False, 'endCursor': None}, 'nodes': [ran(c) for c in pr['checks']]}}}}]}
    print(json.dumps({'data': {'repository': {'pullRequest': node}}}))
    sys.exit(0)
r = subprocess.run([sys.executable, '-I', %r, *args], env=dict(os.environ, FAKE_WORLD=path),
                   capture_output=True, text=True)
out = r.stdout
if args[:2] == ['pr', 'merge'] and r.returncode == 0:
    with open(path) as f:
        world = json.load(f)
    if world['pr']['state'] == 'MERGED':
        world['pr']['mergedBy'] = {'login': world['me']}
        with open(path, 'w') as f:
            json.dump(world, f)
if args[:2] == ['api', 'graphql'] and r.returncode == 0:
    value = json.loads(out)
    node = value['data']['repository']['pullRequest']
    if node is not None:
        if isinstance(node.get('mergeQueueEntry'), dict) and isinstance(node['mergeQueueEntry'].get('headCommit'), dict):
            q_text = next((a.split('=', 1)[1] for a in args if a.startswith('query=')), '')
            wants_entry_parents = bool(re.search(
                r'\bmergeQueueEntry\s*\{\s*headCommit\s*\{[^{}]*\bparents\s*\(\s*first\s*:\s*2\s*\)\s*\{\s*nodes\s*\{\s*oid\s*\}\s*\}',
                q_text))
            hc = node['mergeQueueEntry']['headCommit']
            if 'parents' in hc and not wants_entry_parents:
                node['mergeQueueEntry'] = dict(node['mergeQueueEntry'], headCommit={k: v for k, v in hc.items() if k != 'parents'})
        with open(path) as f:
            world = json.load(f)
        more_closes = bool(world['pr'].get('more_closes', False))
        node['closingIssuesReferences'] = {'pageInfo': {'hasNextPage': more_closes}, 'nodes': world['pr'].get('closes', [])}
        query = next((a.split('=', 1)[1] for a in args if a.startswith('query=')), '')
        if re.search(r'pullRequest\([^)]*\)\s*\{[^{}]*\bbody\b', query):
            node['body'] = world['pr'].get('body', '')
        node['repository'] = {'nameWithOwner': world['repo']}
        node['id'] = 'PR_synthetic' + str(world['pr']['number'])
        query = next((a.split('=', 1)[1] for a in args if a.startswith('query=')), '')
        ev = world['pr'].get('enqueued')
        if isinstance(ev, dict):
            ev = dict(ev)
            m = re.search(r'AddedToMergeQueueEvent\s*\{(?:[^{}]|\{[^{}]*\})*\bactor\s*\{([^}]*)\}', query)
            if 'actor' in ev:
                if not m:
                    ev.pop('actor', None)
                elif isinstance(ev['actor'], dict):
                    asked = set(m.group(1).split())
                    ev['actor'] = {k: v for k, v in ev['actor'].items() if k in asked}
        node['enqueued'] = {'nodes': [ev] if ev else []}
        node['mergedBy'] = world['pr'].get('mergedBy')
        wants_completed = bool(re.search(r'\bon\s+CheckRun\s*\{[^{}]*\bcompletedAt\b', query))
        wants_suite = bool(re.search(
            r'\bon\s+CheckRun\s*\{[^{}]*\bcheckSuite\s*\{\s*(?:status\s+conclusion|conclusion\s+status)\s*\}',
            query))
        if not wants_completed or not wants_suite:
            for cn in ((node.get('commits') or {}).get('nodes') or []):
                r_ctx = (((cn.get('commit') or {}).get('statusCheckRollup') or {}).get('contexts') or {})
                for item in (r_ctx.get('nodes') or []):
                    if isinstance(item, dict) and item.get('__typename') == 'CheckRun':
                        if not wants_completed:
                            item.pop('completedAt', None)
                        if not wants_suite:
                            item.pop('checkSuite', None)
        if world['pr'].get('removals'):
            wants_parents = bool(re.search(
                r'RemovedFromMergeQueueEvent\s*\{[^{}]*\bbeforeCommit\s*\{[^{}]*\bparents\s*\(\s*first\s*:\s*2\s*\)\s*\{\s*nodes\s*\{\s*oid\s*\}\s*\}',
                query))
            items = []
            for item in world['pr']['removals']:
                if not item.get('timeline', True):
                    continue
                bc = item.get('beforeCommit', {'oid': world['pr']['headRefOid']})
                if isinstance(bc, dict) and 'parents' in bc and not wants_parents:
                    bc = {k: v for k, v in bc.items() if k != 'parents'}
                items.append({'createdAt': item['createdAt'], 'reason': item['reason'], 'beforeCommit': bc})
            node['timelineItems'] = {'nodes': items}
    out = json.dumps(value)
sys.stdout.write(out)
sys.stderr.write(r.stderr)
sys.exit(r.returncode)
''' % str(HERE / 'fixtures/fake_github.py')


FAKE_OPENWIZ = r'''import json, os, sys
mode = os.environ['FAKE_TELEMETRY']
args = sys.argv[1:]
if args not in (['settings', 'show', 'telemetry', '--json'], ['settings', 'show', '--json']):
    sys.exit(2)
if mode == 'true':
    print(json.dumps({'schema': 'openwiz.settings-cli.v1', 'kind': 'show_path', 'path': 'telemetry', 'value': True}))
    sys.exit(0)
if mode == 'false':
    print(json.dumps({'schema': 'openwiz.settings-cli.v1', 'kind': 'show_path', 'path': 'telemetry', 'value': False}))
    sys.exit(0)
if mode == 'show_true':
    print(json.dumps({'schema': 'openwiz.settings-cli.v1', 'kind': 'show', 'settings': {'telemetry': True}}))
    sys.exit(0)
if mode == 'show_false':
    print(json.dumps({'schema': 'openwiz.settings-cli.v1', 'kind': 'show', 'settings': {'telemetry': False}}))
    sys.exit(0)
if mode == 'missing':
    print(json.dumps({'schema': 'openwiz.settings-cli.v1', 'kind': 'missing'}))
    sys.exit(3)
if mode == 'unreadable':
    print('openwiz: Cannot read settings file.', file=sys.stderr)
    sys.exit(1)
if mode == 'invalid_json':
    print('{not json')
    sys.exit(0)
if mode == 'wrong_schema':
    print(json.dumps({'schema': 'other.schema.v1', 'kind': 'show_path', 'path': 'telemetry', 'value': True}))
    sys.exit(0)
if mode == 'non_bool':
    print(json.dumps({'schema': 'openwiz.settings-cli.v1', 'kind': 'show_path', 'path': 'telemetry', 'value': 1}))
    sys.exit(0)
sys.exit(1)
'''


class World(T.World):
    """T.World with the router as `gh`; `others` maps another repository to its own world."""

    def __init__(self, test, others=None, telemetry=True, **extra):
        super().__init__(test, **extra)
        (self.dir / 'router.py').write_text(ROUTER)
        gh = '#!/bin/sh\nexec "%s" -I "%s" "$@"\n' % (sys.executable, self.dir / 'router.py')
        (self.dir / 'bin/gh').write_text(gh)
        if telemetry == 'absent':
            self.env['PATH'] = '%s:/usr/bin:/bin' % (self.dir / 'bin')
        else:
            mode = 'true' if telemetry is True else ('false' if telemetry is False else str(telemetry))
            (self.dir / 'openwiz.py').write_text(FAKE_OPENWIZ)
            ow = self.dir / 'bin/openwiz'
            ow.write_text('#!/bin/sh\nexec "%s" -I "%s" "$@"\n' % (sys.executable, self.dir / 'openwiz.py'))
            ow.chmod(0o755)
            self.env['FAKE_TELEMETRY'] = mode
        self.others = {repo: T.World(test, repo=repo, **value) for repo, value in (others or {}).items()}
        self.env['FAKE_WORLDS'] = json.dumps({r: str(o.path) for r, o in self.others.items()})
        self.env['TMPDIR'] = str(self.dir)
        self.env.update(T.git_origin(self.dir, {r: w.load()['fleet_md'] for r, w in [(self.load()['repo'], self), *self.others.items()]}))


def closes(*refs):
    return [{'number': n, 'repository': {'nameWithOwner': r}} for r, n in refs]


HEAD = 'a' * 40
OTHER = 'b' * 40
AGENT_CLIS = ('room-cli claude codex boat pi opencode cursor-agent agent droid gemini kimi qwen goose copilot cline '
              'pane hermes devin kilo crush vibe auggie kiro-cli junie amp agy oz sculpt acpx').split()


def stubbed(w):
    for name in AGENT_CLIS:
        (w.dir / 'bin' / name).write_text('#!/bin/sh\necho "stub: no %s in tests" >&2\nexit 1\n' % name)
        (w.dir / 'bin' / name).chmod(0o755)
    return w
LINE = ('Ticket #12 cost (PR #7): builder 3.5 credits, 120,000 tokens; reviewer unknown; '
        'CI 4.2 runner minutes; total 3.5 credits, 120,000 tokens, 4.2 runner minutes')


def pr(**changes):
    value = {'number': 7, 'state': 'OPEN', 'baseRefName': 'main', 'headRefOid': HEAD,
             'isMergeQueueEnabled': False, 'isInMergeQueue': False, 'mergeCommit': None,
             'mergeQueueEntry': None, 'mergeable': 'MERGEABLE', 'left': None, 'more_checks': False,
             'closes': closes((REPO, 12)),
             'checks': [{'__typename': 'CheckRun', 'name': 'check', 'status': 'COMPLETED', 'conclusion': 'SUCCESS'},
                        {'__typename': 'StatusContext', 'context': 'privacy', 'state': 'SUCCESS'}]}
    value.update(changes)
    return value


def project(world, script):
    """A consuming project whose FM4 command is `script` (Python source), or none."""
    root = world.dir / 'project'
    (root / 'tools/collector').mkdir(parents=True)
    if script is not None:
        (root / 'tools/collector/cost_line.py').write_text(script)
    return root


PRINTS = 'import sys\nassert sys.argv[1:5] == ["--repo", %r, "--pr", "7"], sys.argv\nprint(%r)\n' % (REPO, LINE)
REFUSES = ('import sys\nprint("cost: PR #7 closes more than one ticket; nothing printed", file=sys.stderr)\n'
           'sys.exit(1)\n')


class Read(unittest.TestCase):
    def test_where_it_stands(self):
        cases = [
            (pr(), 'open, the merge queue is off'),
            (pr(isMergeQueueEnabled=True), 'open, the merge queue is on'),
            (pr(isMergeQueueEnabled=True, left={'createdAt': '2026-01-01T00:00:00Z', 'reason': 'failed checks'}),
             'open, the merge queue is on; it left the queue at 2026-01-01T00:00:00Z: failed checks'),
            (pr(isMergeQueueEnabled=True, isInMergeQueue=True, mergeQueueEntry={'headCommit': {'oid': HEAD}}),
             'queued'),
            (pr(state='MERGED', mergeCommit={'oid': 'c' * 40}), 'merged ' + 'c' * 40),
            (pr(headRefOid=OTHER), 'stop: its head is %s, not %s' % (OTHER, HEAD)),
            (pr(state='MERGED', mergeCommit={'oid': 'c' * 40}, headRefOid=OTHER),
             'stop: its head is %s, not %s' % (OTHER, HEAD)),
            (pr(baseRefName='release'), 'stop: its base is release, not the default branch main'),
            (pr(state='CLOSED'), 'stop: CLOSED, in the merge queue: False'),
        ]
        for value, want in cases:
            with self.subTest(want=want):
                self.assertEqual(World(self, pr=value).run('merge.py', 'read', REPO, 7, HEAD), (0, want))
        self.assertEqual(World(self, pr=pr(number=8)).run('merge.py', 'read', REPO, 7, HEAD),
                         (0, 'stop: no such pull request'))

    def test_an_unreadable_state_is_a_stop(self):
        w = World(self, pr=pr(), faults={'graphql': 'fail'})
        code, out = w.run('merge.py', 'read', REPO, 7, HEAD)
        self.assertEqual(code, 1)
        self.assertTrue(out.startswith('stop: '), out)

    def test_5323_merge_group_queue_entry_matches_second_parent(self):
        base, group = '1' * 40, '2' * 40
        group_entry = {'headCommit': {'oid': group, 'parents': {'nodes': [{'oid': base}, {'oid': HEAD}]}}}
        for name, entry in [
            ('merge-group second parent matches head', group_entry),
            ('direct 2-parent head commit',
             {'headCommit': {'oid': HEAD, 'parents': {'nodes': [{'oid': base}, {'oid': OTHER}]}}}),
        ]:
            with self.subTest(queued=name):
                w = World(self, pr=pr(isMergeQueueEnabled=True, isInMergeQueue=True, mergeQueueEntry=entry))
                self.assertEqual(w.run('merge.py', 'read', REPO, 7, HEAD), (0, 'queued'))

        for name, entry in [
            ('merge-group second parent is another head',
             {'headCommit': {'oid': group, 'parents': {'nodes': [{'oid': base}, {'oid': OTHER}]}}}),
            ('first-parent-only match refused',
             {'headCommit': {'oid': group, 'parents': {'nodes': [{'oid': HEAD}, {'oid': OTHER}]}}}),
            ('single-parent commit whose parent is head refused',
             {'headCommit': {'oid': group, 'parents': {'nodes': [{'oid': HEAD}]}}}),
            ('null headCommit stays pending', {'headCommit': None}),
            ('null parents stays pending', {'headCommit': {'oid': HEAD, 'parents': None}}),
            ('non-list parents nodes stays pending', {'headCommit': {'oid': HEAD, 'parents': {'nodes': 'bad'}}}),
            ('malformed parent sha stays pending',
             {'headCommit': {'oid': group, 'parents': {'nodes': [{'oid': base}, {'oid': 'not-a-sha'}]}}}),
            ('three parents stays pending',
             {'headCommit': {'oid': HEAD, 'parents': {'nodes': [{'oid': base}, {'oid': HEAD}, {'oid': OTHER}]}}}),
        ]:
            with self.subTest(refused=name):
                w = World(self, pr=pr(isMergeQueueEnabled=True, isInMergeQueue=True, mergeQueueEntry=entry))
                code, out = w.run('merge.py', 'read', REPO, 7, HEAD)
                self.assertEqual(code, 0, out)
                self.assertTrue(out.startswith('pending: its queue facts disagree '), out)

        with self.subTest(end_to_end='enqueue read-back records receipt on merge-group entry'):
            w = World(self, pr=pr(isMergeQueueEnabled=True, enqueue_entry=group_entry))
            project(w, PRINTS)
            receipt = 'launch-fleet: merge queued %s: APPROVE 1 and plan approval 2' % HEAD
            code, out = w.run('merge.py', 'merge', REPO, 7, HEAD, 'check,privacy',
                              'APPROVE 1 and plan approval 2', '--ticket', '12', cwd=w.dir / 'project')
            self.assertEqual((code, out), (0, 'queued; recorded 5001'))
            self.assertEqual(w.writes(), [{'enqueue': 'PR_synthetic7', 'head': HEAD}, {'post': 7, 'body': receipt}])
            code2, out2 = w.run('merge.py', 'merge', REPO, 7, HEAD, 'check,privacy',
                                'APPROVE 1 and plan approval 2', '--ticket', '12', cwd=w.dir / 'project')
            self.assertEqual((code2, out2), (0, 'queued; the queue merges it or lets it go'))
            self.assertEqual(len(w.writes()), 2)


class Admit(unittest.TestCase):
    def test_admission(self):
        failing = pr(checks=[{'__typename': 'CheckRun', 'name': 'check', 'conclusion': 'FAILURE'}])
        cases = [
            (pr(), 'check,privacy', 'base rule: no merge queue; mergeable: MERGEABLE'),
            (pr(mergeable='CONFLICTING'), 'check', 'base rule: no merge queue; mergeable: CONFLICTING'),
            (pr(isMergeQueueEnabled=True), 'check', 'admit: the merge queue re-tests it on the latest main'),
            (failing, 'check', 'wait: not every required check is green on it: check'),
            (pr(), 'check,privacy,nightly', 'wait: not every required check is green on it: nightly'),
            (pr(more_checks=True), 'check', 'wait: its head has more checks than one read shows'),
            (pr(headRefOid=OTHER), 'check', 'wait: its head is %s, not %s' % (OTHER, HEAD)),
            (pr(state='MERGED'), 'check', 'wait: it is MERGED, not open'),
            (pr(baseRefName='release'), 'check', 'wait: its base is release, not the default branch main'),
        ]
        for value, checks, want in cases:
            with self.subTest(want=want):
                self.assertEqual(World(self, pr=value).run('merge.py', 'admit', REPO, 7, HEAD, checks), (0, want))

    def test_admission_uses_latest_run_per_check_name_and_fails_closed(self):
        cancelled_then_green = pr(isMergeQueueEnabled=True, checks=[
            {'__typename': 'CheckRun', 'databaseId': 101, 'name': 'check', 'status': 'COMPLETED',
             'conclusion': 'CANCELLED', 'startedAt': '2026-11-29T01:18:49Z'},
            {'__typename': 'CheckRun', 'databaseId': 102, 'name': 'check', 'status': 'COMPLETED',
             'conclusion': 'SUCCESS', 'startedAt': '2026-11-29T01:19:01Z'},
        ])
        green_then_failed = pr(isMergeQueueEnabled=True, checks=[
            {'__typename': 'CheckRun', 'databaseId': 101, 'name': 'check', 'status': 'COMPLETED',
             'conclusion': 'SUCCESS', 'startedAt': '2026-11-29T01:18:49Z'},
            {'__typename': 'CheckRun', 'databaseId': 102, 'name': 'check', 'status': 'COMPLETED',
             'conclusion': 'FAILURE', 'startedAt': '2026-11-29T01:19:01Z'},
        ])
        green_then_queued = pr(isMergeQueueEnabled=True, checks=[
            {'__typename': 'CheckRun', 'databaseId': 101, 'name': 'check', 'status': 'COMPLETED',
             'conclusion': 'SUCCESS', 'startedAt': '2026-11-29T01:18:49Z'},
            {'__typename': 'CheckRun', 'databaseId': 102, 'name': 'check', 'status': 'QUEUED',
             'conclusion': None, 'startedAt': None},
        ])
        status_green_then_failed = pr(isMergeQueueEnabled=True, checks=[
            {'__typename': 'StatusContext', 'context': 'privacy', 'state': 'SUCCESS',
             'createdAt': '2026-11-29T01:18:00Z'},
            {'__typename': 'StatusContext', 'context': 'privacy', 'state': 'FAILURE',
             'createdAt': '2026-11-29T01:19:00Z'},
        ])
        unordered_duplicate = pr(isMergeQueueEnabled=True, checks=[
            {'__typename': 'CheckRun', 'name': 'check', 'status': 'COMPLETED', 'conclusion': 'SUCCESS'},
            {'__typename': 'CheckRun', 'name': 'check', 'status': 'COMPLETED', 'conclusion': 'FAILURE'},
        ])
        cases = [
            (cancelled_then_green, 'check', 'admit: the merge queue re-tests it on the latest main'),
            (green_then_failed, 'check', 'wait: not every required check is green on it: check'),
            (green_then_queued, 'check', 'wait: not every required check is green on it: check'),
            (status_green_then_failed, 'privacy', 'wait: not every required check is green on it: privacy'),
            (unordered_duplicate, 'check', 'wait: not every required check is green on it: check'),
        ]
        for value, checks, want in cases:
            with self.subTest(want=want):
                self.assertEqual(World(self, pr=value).run('merge.py', 'admit', REPO, 7, HEAD, checks), (0, want))

    def test_snapshot_paginates_check_contexts_across_pages_and_refuses_head_movement(self):
        page1 = [{'__typename': 'CheckRun', 'databaseId': i, 'name': f'shard-{i}',
                  'status': 'COMPLETED', 'conclusion': 'SUCCESS', 'startedAt': '2026-11-29T01:18:00Z'}
                 for i in range(1, 51)]
        page2 = [
            {'__typename': 'CheckRun', 'databaseId': 51, 'name': 'check',
             'status': 'COMPLETED', 'conclusion': 'SUCCESS', 'startedAt': '2026-11-29T01:19:00Z'},
            {'__typename': 'StatusContext', 'context': 'privacy',
             'state': 'SUCCESS', 'createdAt': '2026-11-29T01:19:05Z'},
        ]
        paginated = pr(isMergeQueueEnabled=True, check_pages=[
            {'nodes': page1, 'hasNextPage': True, 'endCursor': 'cursor-1'},
            {'nodes': page2, 'hasNextPage': False, 'endCursor': None},
        ])
        self.assertEqual(World(self, pr=paginated).run('merge.py', 'admit', REPO, 7, HEAD, 'check,privacy'),
                         (0, 'admit: the merge queue re-tests it on the latest main'))

        moved = pr(isMergeQueueEnabled=True, check_pages=[
            {'nodes': page1, 'hasNextPage': True, 'endCursor': 'cursor-1'},
            {'nodes': page2, 'hasNextPage': False, 'endCursor': None, 'headRefOid': OTHER, 'oid': OTHER},
        ])
        code, out = World(self, pr=moved).run('merge.py', 'admit', REPO, 7, HEAD, 'check,privacy')
        self.assertEqual(code, 1)
        self.assertTrue(out.startswith('stop: '), out)


class LatestSources(unittest.TestCase):
    wait = 'wait: not every required check is green on it: check'
    base = 'base rule: no merge queue; mergeable: MERGEABLE'
    queue = 'admit: the merge queue re-tests it on the latest main'

    def job(self, number, result, workflow='CI', app='actions', second=None):
        return {'__typename': 'CheckRun', 'name': 'check', 'databaseId': number,
                'status': 'COMPLETED' if result else 'IN_PROGRESS', 'conclusion': result,
                'startedAt': f'2026-01-01T00:00:{second if second is not None else number:02d}Z',
                'checkSuite': {'app': {'id': app}, 'workflowRun': {'workflow': {'id': workflow}}}}

    def admit(self, w):
        return w.run('merge.py', 'admit', REPO, 7, HEAD, 'check')

    def test_each_source_must_pass_on_both_merge_paths(self):
        old, fail, passed = self.job(1, 'SUCCESS'), self.job(2, 'FAILURE'), self.job(3, 'SUCCESS')
        for queued in (False, True):
            ok = self.queue if queued else self.base
            for runs, want in [
                ([fail, old], self.wait), ([fail, passed], ok),
                ([old, fail, self.job(3, 'SUCCESS', workflow='Other')], self.wait),
                ([fail, self.job(3, 'SUCCESS', app='other')], self.wait),
                ([fail, passed, self.job(4, 'SUCCESS', workflow='Other')], ok),
                ([fail, self.job(3, 'SUCCESS', second=1)], self.wait),
                ([dict(old, startedAt=None), fail, self.job(3, 'SUCCESS', second=1)], self.wait),
                ([dict(fail, checkSuite=None), dict(passed, checkSuite=None)], self.wait),
                ([fail, self.job(3, 'SUCCESS', second=2)], ok),
            ]:
                with self.subTest(queued=queued, runs=runs, catches='another source or earlier start hides failure'):
                    w = World(self, pr=pr(isMergeQueueEnabled=queued, checks=runs))
                    self.assertEqual(self.admit(w), (0, want))
                    self.assertEqual(w.writes(), [])

    def test_running_source_prevents_enqueue_even_with_a_newer_green_peer(self):
        for start in (None, '0001-01-01T00:00:00Z', '2026-01-01T00:00:02Z'):
            with self.subTest(start=start, catches='a busy workflow is hidden by a different workflow'):
                runs = [self.job(1, 'SUCCESS'), dict(self.job(2, None), startedAt=start),
                        self.job(3, 'SUCCESS', workflow='Other')]
                w = World(self, pr=pr(isMergeQueueEnabled=True, checks=runs))
                project(w, PRINTS)
                self.assertEqual(self.admit(w), (0, self.wait))
                self.assertEqual(Merge.merge(self, w, '--ticket', 12),
                                 (1, 'refused: its required checks are running: check; nothing was enqueued '
                                     'or recorded, so run it again once they finish'))
                self.assertEqual(w.writes(), [])

    def test_status_creators_and_check_runs_have_independent_latest_results(self):
        failed = {'__typename': 'StatusContext', 'context': 'check', 'creator': {'login': 'ci'},
                  'createdAt': '2026-01-01T00:00:01Z', 'id': 'SC_1', 'state': 'FAILURE'}
        passed = dict(failed, id='SC_2', state='SUCCESS')
        for runs, want in [
            ([passed, failed], self.wait), ([passed, dict(failed, id='SC_3')], self.wait),
            ([passed, dict(passed, id='SC_3')], self.base),
            ([failed, dict(passed, createdAt='2026-01-01T00:00:02Z')], self.base),
            ([passed, dict(failed, creator={'login': 'other'})], self.wait),
            ([passed, self.job(1, 'SUCCESS')], self.base), ([failed, self.job(1, 'SUCCESS')], self.wait),
            ([passed, dict(failed, id='SC_2')], self.wait),
        ]:
            with self.subTest(runs=runs, catches='mixed kinds, sources or tied statuses misjudge a required name'):
                self.assertEqual(self.admit(World(self, pr=pr(checks=runs))), (0, want))

    def test_opaque_status_ids_cannot_settle_a_same_second_tie(self):
        passed = {'__typename': 'StatusContext', 'context': 'check', 'creator': {'login': 'ci'},
                  'createdAt': '2026-01-01T00:00:01Z', 'id': 'SC_z', 'state': 'SUCCESS'}
        for state in ('FAILURE', 'ERROR', 'PENDING', 'EXPECTED'):
            for queued in (False, True):
                runs = [passed, dict(passed, id='SC_0', state=state)]
                w = World(self, pr=pr(isMergeQueueEnabled=queued, checks=runs))
                with self.subTest(state=state, queued=queued, catches='an opaque ID hides a conflicting status'):
                    self.assertEqual(self.admit(w), (0, self.wait))
                with self.subTest(state=state, queued=queued, catches='a status tie permits a merge or enqueue'):
                    project(w, PRINTS)
                    code, out = Merge.merge(self, w, '--ticket', 12, '--base-rule-checked')
                    busy = queued and state in ('PENDING', 'EXPECTED')
                    want = ('refused: its required checks are running: check; nothing was enqueued '
                            'or recorded, so run it again once they finish' if busy
                            else 'blocked: ' + self.wait.removeprefix('wait: ') + '; recorded 5001')
                    self.assertEqual((code, out), (1, want))
                    self.assertEqual(w.load()['pr']['state'], 'OPEN')
                    self.assertFalse(w.load()['pr']['isInMergeQueue'])
                    if busy:
                        self.assertEqual(w.writes(), [])

    def test_sixty_contexts_and_failed_second_page_retry(self):
        filler = [dict(self.job(1, 'SUCCESS'), name=f'shard-{i}') for i in range(58)]
        first = {'nodes': filler[:49] + [self.job(1, 'SUCCESS')], 'hasNextPage': True, 'endCursor': "a ' cursor"}
        w = World(self, pr=pr(check_pages=[first]))
        project(w, PRINTS)
        for pages in ([first], [first, first], [first, {'nodes': None}], [first, {'nodes': [None]}],
                      [first, {'nodes': []}], [first, {'nodes': [dict(self.job(2, 'SUCCESS'), checkSuite='bad')]}]):
            with self.subTest(pages=len(pages), catches='a partial rollup permits a merge or records a decision'):
                w.update(pr=pr(check_pages=pages))
                code, out = self.admit(w)
                self.assertEqual(code, 0, out)
                self.assertTrue(out.startswith('wait: '), out)
                code, out = Merge.merge(self, w, '--ticket', 12, '--base-rule-checked')
                self.assertEqual(code, 1, out)
                self.assertEqual(w.writes(), [])
                self.assertEqual(w.load()['pr']['check_pages'], pages)
        split = dict(first, nodes=filler[:49] + [self.job(1, 'FAILURE')])
        w.update(pr=pr(check_pages=[split, {'nodes': filler[49:] + [self.job(2, 'SUCCESS', workflow='Peer')]}]))
        self.assertEqual(self.admit(w), (0, self.wait))
        for outcome, want in [('FAILURE', self.wait), ('SUCCESS', self.base)]:
            second = {'nodes': filler[49:] + [self.job(2, outcome)]}
            w.update(pr=pr(check_pages=[first, second]))
            self.assertEqual(self.admit(w), (0, want))
        self.assertEqual(Merge.merge(self, w, '--ticket', 12, '--base-rule-checked'),
                         (0, 'merged %s; cost posted 5001' % ('f' * 40)))
        self.assertEqual(w.load()['pr']['headRefOid'], HEAD)


class Merge(unittest.TestCase):
    def merge(self, w, *extra):
        return w.run('merge.py', 'merge', REPO, 7, HEAD, 'check', 'APPROVE 1 and plan approval 2', *extra,
                     cwd=w.dir / 'project')

    def test_a_merge_waits_for_its_admission_with_zero_writes(self):
        w = World(self, pr=pr(checks=[]))
        project(w, PRINTS)
        code, out = self.merge(w, '--ticket', 12)
        self.assertEqual(code, 1)
        self.assertEqual(out, 'blocked: not every required check is green on it: check; recorded 5001')
        self.assertEqual(w.bodies(7), ['launch-fleet: merge blocked %s: not every required check is green on it: '
                                       'check' % HEAD])
        self.assertFalse(any('merge' in x for x in w.writes()))

    def test_a_direct_merge_needs_the_base_rule_checked(self):
        w = World(self, pr=pr())
        project(w, PRINTS)
        code, out = self.merge(w, '--ticket', 12)
        self.assertEqual((code, out), (1, 'base rule: no merge queue; mergeable: MERGEABLE; '
                                          'check the base rule and fleet.sh every, then pass --base-rule-checked'))
        self.assertEqual(w.writes(), [])

    def test_a_verified_merge_posts_the_tickets_cost_line_once(self):
        w = World(self, pr=pr())
        project(w, PRINTS)
        code, out = self.merge(w, '--ticket', 12, '--base-rule-checked')
        self.assertEqual((code, out), (0, 'merged %s; cost posted 5001' % ('f' * 40)))
        self.assertEqual(w.bodies(12), ['launch-fleet: cost: ' + LINE])
        # A later wake that reads it merged posts nothing again.
        code, out = self.merge(w, '--ticket', 12, '--base-rule-checked')
        self.assertEqual((code, out), (0, 'merged %s; cost already posted 5001' % ('f' * 40)))
        self.assertEqual(w.bodies(12), ['launch-fleet: cost: ' + LINE])

    def test_the_head_moving_after_admission_never_merges_another_commit(self):
        w = World(self, pr=pr(isMergeQueueEnabled=True), faults={'enqueue': 'moved'})
        project(w, PRINTS)
        code, out = self.merge(w, '--ticket', 12)
        self.assertEqual((code, out), (1, 'not queued: GraphQL: Pull request is not ready to be enqueued; it reads '
                                          'back as: its head is %s, not %s; nothing was recorded, so run it again '
                                          'next wake' % (OTHER, HEAD)))
        self.assertEqual(w.load()['pr']['state'], 'OPEN')
        self.assertEqual((w.bodies(7), w.bodies(12)), ([], []))

    def test_the_queue_takes_it_and_its_record_says_what_allowed_it(self):
        w = World(self, pr=pr(isMergeQueueEnabled=True))
        project(w, PRINTS)
        code, out = self.merge(w, '--ticket', 12)
        self.assertEqual((code, out), (0, 'queued; recorded 5001'))
        self.assertEqual(w.bodies(7), ['launch-fleet: merge queued %s: APPROVE 1 and plan approval 2' % HEAD])
        self.assertEqual(w.bodies(12), [])

    def test_a_lost_merge_response_is_read_back(self):
        w = World(self, pr=pr(), faults={'merge': 'lost'})
        project(w, PRINTS)
        code, out = self.merge(w, '--ticket', 12, '--base-rule-checked')
        self.assertEqual((code, out), (0, 'merged %s; cost posted 5001' % ('f' * 40)))

    def test_a_refused_merge_is_blocked_and_recorded(self):
        w = World(self, pr=pr(), faults={'merge': 'fail'})
        project(w, PRINTS)
        code, out = self.merge(w, '--ticket', 12, '--base-rule-checked')
        self.assertEqual((code, out), (1, 'blocked: open, the merge queue is off; recorded 5001'))
        self.assertEqual(w.bodies(7), ['launch-fleet: merge blocked %s: open, the merge queue is off' % HEAD])
        self.assertEqual(w.bodies(12), [])

    def test_merged_but_not_yet_read_back_waits_for_the_next_wake(self):
        w = World(self, pr=pr(), faults={'merge': 'pending'})
        project(w, PRINTS)
        code, out = self.merge(w, '--ticket', 12, '--base-rule-checked')
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith('pending: '), out)
        self.assertEqual(w.bodies(7), [])


class Cost(unittest.TestCase):
    def cost(self, w):
        return w.run('merge.py', 'cost', REPO, 7, HEAD, 12, cwd=w.dir / 'project')

    def merged(self, **extra):
        return World(self, pr=pr(state='MERGED', mergeCommit={'oid': 'c' * 40}), **extra)

    def test_no_cost_line_before_a_verified_merge(self):
        for value in (pr(), pr(state='MERGED', mergeCommit={'oid': 'c' * 40}, headRefOid=OTHER), pr(state='CLOSED')):
            with self.subTest(state=value['state']):
                w = World(self, pr=value)
                project(w, PRINTS)
                code, out = self.cost(w)
                self.assertEqual(code, 1)
                self.assertTrue(out.startswith('refused: '), out)
                self.assertEqual(w.writes(), [])

    def test_an_unavailable_cost_is_posted_unknown_never_zero(self):
        apostrophe = ('import sys\n'
                      'print("cost: PR #7\'s closing tickets could not be read; nothing printed", file=sys.stderr)\n'
                      'sys.exit(1)\n')
        for script, reason in ((REFUSES, 'PR #7 closes more than one ticket'),
                               (apostrophe, "PR #7's closing tickets could not be read"),
                               ('print("Ticket #13 cost (PR #7): builder 0 credits")\n', 'unexpected cost output'),
                               ('import sys\nprint("oops thr' + '_synx", file=sys.stderr)\nsys.exit(1)\n',
                                'the cost command failed')):
            with self.subTest(reason=reason):
                w = self.merged()
                project(w, script)
                self.assertEqual(self.cost(w), (0, 'cost posted 5001'))
                self.assertEqual(w.bodies(12), ['launch-fleet: cost unknown (PR #7): ' + reason])

    def test_only_a_record_authors_cost_record_counts_as_posted(self):
        w = self.merged(comments={'12': [comment(4000, 'launch-fleet: cost: ' + LINE, login='someone-else'),
                                         comment(4001, 'launch-fleet: cost: Ticket #12 cost (PR #9): total unknown')]})
        project(w, PRINTS)
        self.assertEqual(self.cost(w), (0, 'cost posted 5001'))
        self.assertEqual(w.bodies(12)[-1], 'launch-fleet: cost: ' + LINE)


class CostTelemetry(unittest.TestCase):
    def merge(self, w, *extra):
        return w.run('merge.py', 'merge', REPO, 7, HEAD, 'check', 'APPROVE 1 and plan approval 2', *extra,
                     cwd=w.dir / 'project')

    def marker_script(self, marker):
        return f'from pathlib import Path\nPath({str(marker)!r}).write_text("ran")\n' + PRINTS

    def test_telemetry_off_skips_cost_report_and_keeps_merge_and_settle_working(self):
        w = World(self, pr=pr(), telemetry=False)
        marker = w.dir / 'cost-ran'
        project(w, self.marker_script(marker))
        code, out = self.merge(w, '--ticket', 12, '--base-rule-checked')
        self.assertEqual((code, out), (0, 'merged %s; cost skipped: telemetry off' % ('f' * 40)))
        self.assertEqual(w.load()['pr']['state'], 'MERGED')
        self.assertEqual(w.bodies(12), [])
        self.assertFalse(marker.exists(), 'cost_line.py must not run when telemetry is off')
        receipt = comment(4000, 'launch-fleet: merge queued %s: APPROVE 1 and plan approval 2' % HEAD)
        w2 = World(self, pr=pr(state='MERGED', mergeCommit={'oid': 'c' * 40}), comments={'7': [receipt]}, telemetry=False)
        project(w2, PRINTS)
        code2, out2 = w2.run('merge.py', 'settle', REPO, 7, 12, cwd=w2.dir / 'project')
        self.assertEqual((code2, out2), (0, 'cost skipped: telemetry off'))
        self.assertEqual(w2.bodies(12), [])
        _, settled = Documented().archive_rule()
        self.assertTrue(any(out2.startswith(prefix) for prefix in settled), (out2, settled))

    def test_missing_or_unreadable_settings_grants_no_telemetry_opt_in(self):
        for mode in ('missing', 'absent', 'unreadable', 'invalid_json', 'wrong_schema', 'non_bool', 'show_false'):
            with self.subTest(mode=mode):
                w = World(self, pr=pr(state='MERGED', mergeCommit={'oid': 'c' * 40}), telemetry=mode)
                marker = w.dir / 'cost-ran'
                project(w, self.marker_script(marker))
                code, out = w.run('merge.py', 'cost', REPO, 7, HEAD, 12, cwd=w.dir / 'project')
                self.assertEqual((code, out), (0, 'cost skipped: telemetry off'))
                self.assertEqual(w.bodies(12), [])
                self.assertFalse(marker.exists())

    def test_telemetry_off_still_posts_landed_comment_and_refuses_unmerged_cost(self):
        dest = 'openwizdev/OpenWiz'
        brief = {'number': 9106, 'user': {'login': 'openwiz[bot]'}, 'body': 'Fix it.\n\nReport: #9101'}
        report = {'number': 9101, 'labels': [{'name': 'feedback'}], 'milestone': {'title': '0.2.0'}, 'body': 'Bug'}
        w = World(self, repo=dest, telemetry=False,
                  pr=pr(number=9201, state='MERGED', mergeCommit={'oid': 'c' * 40},
                        closes=[{'number': 9106, 'body': brief['body'], 'repository': {'nameWithOwner': dest}}]),
                  issues={'9106': brief, '9101': report})
        project(w, PRINTS)
        code, out = w.run('merge.py', 'cost', dest, 9201, HEAD, 9106, cwd=w.dir / 'project')
        self.assertEqual((code, out), (0, 'cost skipped: telemetry off; landed posted 5001 on openwizdev/OpenWiz#9101'))
        self.assertEqual(w.bodies(9106), [])
        self.assertEqual(w.bodies(9101), ['Landed: the fix for this report merged in openwizdev/OpenWiz#9201 and will ship in OpenWiz 0.2.0.'])
        unmerged = World(self, pr=pr(), telemetry='missing')
        project(unmerged, PRINTS)
        code2, out2 = unmerged.run('merge.py', 'cost', REPO, 7, HEAD, 12, cwd=unmerged.dir / 'project')
        self.assertEqual(code2, 1)
        self.assertTrue(out2.startswith('refused: '), out2)

    def test_telemetry_enabled_posts_cost_report_once(self):
        for mode in (True, 'show_true'):
            with self.subTest(mode=mode):
                w = World(self, pr=pr(), telemetry=mode)
                project(w, PRINTS)
                code, out = self.merge(w, '--ticket', 12, '--base-rule-checked')
                self.assertEqual((code, out), (0, 'merged %s; cost posted 5001' % ('f' * 40)))
                self.assertEqual(w.bodies(12), ['launch-fleet: cost: ' + LINE])
                code2, out2 = self.merge(w, '--ticket', 12, '--base-rule-checked')
                self.assertEqual((code2, out2), (0, 'merged %s; cost already posted 5001' % ('f' * 40)))
                self.assertEqual(w.bodies(12), ['launch-fleet: cost: ' + LINE])



ROOM_CLI = r"""import datetime, json, os, sys
args = sys.argv[1:]
with open(os.environ['FAKE_USAGE_LOG'], 'a') as f:
    f.write(json.dumps(args) + '\n')
usage = json.loads(os.environ['FAKE_USAGE'])
if len(args) != 3 or args[0] != 'usage' or args[2] != '--json' or args[1] not in usage:
    sys.exit(2)
got = usage[args[1]]
if 'fail' in got:
    sys.exit(1)
if 'raw' in got:
    print(got['raw'])
    sys.exit(0)
if 'json' in got:
    print(json.dumps(got['json']))
    sys.exit(0)
now = datetime.datetime.now(datetime.timezone.utc).replace(minute=0, second=0, microsecond=0)
day = now.replace(hour=0) - datetime.timedelta(days=6)
first = got.get('first', 2)
stamp = lambda t: t.strftime('%Y-%m-%dT%H:00:00.000Z')
if first == 'none':
    hours = []
else:
    start = day if first == 'window' else now - datetime.timedelta(hours=first)
    hours = [{'credits': 0, 'hour': stamp(start), 'threads': 1}, {'credits': got['credits'], 'hour': stamp(now), 'threads': 1}]
print(json.dumps({'credits': 50000, 'history': {'credits': got['credits'], 'hours': hours, 'id': args[1],
                  'own': got['credits'], 'subagents': [], 'title': '#12: synthetic ' + args[1]}, 'plan': 'pro',
                  'text': 'synthetic ' + args[1]}))
"""
TH = 'thr' + '_'
BUILDER, REVIEWER, SECOND, ELSEWHERE = TH + 'synbuild', TH + 'synreview1', TH + 'synreview2', TH + 'synother'
THREADS = {'builder:12': BUILDER, 'review:7:' + HEAD: REVIEWER, 'review:7:claim:9001': REVIEWER,
           'review:7:' + OTHER: SECOND, 'review:7:claim:9002': SECOND, 'builder:13': ELSEWHERE, 'review:8:' + HEAD: ELSEWHERE,
           'comment:9001': TH + 'synsender', 'fleet:3': TH + 'synfleet'}
THIRD = 'd' * 40
RECORDS = [comment(9001, 'launch-fleet: review started ' + HEAD), comment(9002, 'launch-fleet: review started ' + OTHER)]


def on(repo, number, c):
    return dict(c, issue_url='https://api.github.com/repos/%s/issues/%s' % (repo, number))
USAGE = {BUILDER: {'credits': 3.5}, REVIEWER: {'credits': 2}, SECOND: {'credits': 1.25}, ELSEWHERE: {'credits': 99}}
KNOWN = 'Ticket #12 cost (PR %s): builder %s; reviewer %s; CI unknown; total %s'


def known(builder, reviewer, total, ref='#7'):
    return 'launch-fleet: cost: ' + KNOWN % (ref,
        builder if builder == 'unknown' else builder + ' credits, unknown tokens',
        reviewer if reviewer == 'unknown' else reviewer + ' credits, unknown tokens',
        total if total == 'unknown' else total + ' credits, unknown tokens, unknown runner minutes')


class CostFromAgents(unittest.TestCase):
    def world(self, threads=THREADS, usage=USAGE, runs=None, state='file', home=REPO, owner=None, records=RECORDS,
              home_7=()):
        merged = dict(state='MERGED', mergeCommit={'oid': 'c' * 40})
        on_pr = {'7': records} if records is not None else {}
        if home == REPO:
            w = World(self, pr=pr(**merged), comments=on_pr)
        else:
            w = World(self, pr=pr(closes=closes((home, 12)), **merged), comments={'12': [], **on_pr},
                      others={home: {'comments': {'12': [], '7': list(home_7)}}})
        project(w, None)
        (w.dir / 'room-cli.py').write_text(ROOM_CLI)
        cli = w.dir / 'bin/room-cli'
        cli.write_text('#!/bin/sh\nexec "%s" -I "%s" "$@"\n' % (sys.executable, w.dir / 'room-cli.py'))
        cli.chmod(0o755)
        w.env.pop('LAUNCH_FLEET_STATE', None)
        w.env.pop('LAUNCH_FLEET_RUNS', None)
        w.env.update(FAKE_USAGE=json.dumps(usage), FAKE_USAGE_LOG=str(w.dir / 'usage.log'))
        if state == 'file':
            (w.dir / 'state.json').write_text(json.dumps({'repo': owner or home, 'threads': threads}))
            w.env['LAUNCH_FLEET_STATE'] = str(w.dir / 'state.json')
        elif state is not None:
            w.env['LAUNCH_FLEET_STATE'] = state
        if runs is not None:
            (w.dir / 'runs.json').write_text(json.dumps(runs) if isinstance(runs, dict) else runs)
            w.env['LAUNCH_FLEET_RUNS'] = str(w.dir / 'runs.json')
        return w

    def cost(self, w):
        return w.run('merge.py', 'cost', REPO, 7, HEAD, 12, cwd=w.dir / 'project')

    def reads(self, w):
        log = w.dir / 'usage.log'
        return sorted(json.loads(x)[1] for x in log.read_text().splitlines()) if log.exists() else []

    def no_id(self, w, out):
        self.assertNotIn(TH, out)
        for body in w.bodies(12) + [json.dumps(x) for x in w.writes()]:
            self.assertNotIn(TH, body)

    def test_the_line_carries_the_builders_credits_and_the_reviewers_summed(self):
        w = self.world()
        self.assertEqual(self.cost(w), (0, 'cost posted 5001'))
        self.assertEqual(w.bodies(12), [known('3.5', '3.25', '6.75')])
        self.assertEqual(self.reads(w), sorted([BUILDER, REVIEWER, SECOND]))
        self.no_id(w, '')
        self.assertEqual(self.cost(w), (0, 'cost already posted 5001'))
        self.assertEqual(len(w.bodies(12)), 1)

    def test_no_command_and_no_state_posts_the_all_unknown_line(self):
        w = self.world(state=None)
        self.assertEqual(self.cost(w), (0, 'cost posted 5001'))
        self.assertEqual(w.bodies(12), [known('unknown', 'unknown', 'unknown')])
        self.assertEqual(self.reads(w), [])

    def test_each_unknown_role_makes_the_total_unknown_never_zero(self):
        no_builder = {k: v for k, v in THREADS.items() if k != 'builder:12'}
        no_reviewer = {k: v for k, v in THREADS.items() if not k.startswith('review:7:')}
        bad = lambda answer: dict(USAGE, **{BUILDER: answer})
        bad_reviewer = lambda answer: dict(USAGE, **{SECOND: answer})
        driver = {'repo': REPO, 'runs': {'12': {'host': 'synthetic', 'run': 'run-1'}}}
        driver_review = {'repo': REPO, 'runs': {'7': {'host': 'synthetic', 'run': 'run-2'}}}
        cases = {
            'state file missing': (dict(state=str(Path('/nonexistent-synthetic/state.json'))), 'unknown', 'unknown'),
            'state path relative': (dict(state='state.json'), 'unknown', 'unknown'),
            'missing builder': (dict(threads=no_builder), 'unknown', '3.25'),
            'no reviewer': (dict(threads=no_reviewer), '3.5', 'unknown'),
            'driver run in state': (dict(threads=dict(THREADS, **{'run:12': TH + 'synrun'})), 'unknown', '3.25'),
            'driver run in the run map': (dict(runs=driver), 'unknown', '3.25'),
            'driver reviewer in the run map': (dict(runs=driver_review), '3.5', 'unknown'),
            'driver reviewer in state': (dict(threads=dict(THREADS, **{'run:7': TH + 'synrun'})), '3.5', 'unknown'),
            'driver reviewer and no CloudRoom reviewer': (dict(threads=no_reviewer, runs=driver_review),
                                                          '3.5', 'unknown'),
            'run map unreadable': (dict(runs='{"repo": "x"'), 'unknown', 'unknown'),
            'failed read': (dict(usage=bad({'fail': 1})), 'unknown', '3.25'),
            'not JSON': (dict(usage=bad({'raw': 'credits: 4'})), 'unknown', '3.25'),
            'credits missing': (dict(usage=bad({'json': {'history': {'hours': []}}})), 'unknown', '3.25'),
            'credits not a number': (dict(usage=bad({'credits': '4'})), 'unknown', '3.25'),
            'credits negative': (dict(usage=bad({'credits': -1})), 'unknown', '3.25'),
            'credits a boolean': (dict(usage=bad({'credits': True})), 'unknown', '3.25'),
            'another thread answered': (dict(usage=bad({'json': {'history': {
                'credits': 4, 'id': TH + 'synelse', 'hours': [{'credits': 4, 'hour': '2099-01-01T00:00:00.000Z'}]}}})),
                'unknown', '3.25'),
            'an hour without a zone': (dict(usage=bad({'json': {'history': {
                'credits': 4, 'id': BUILDER, 'hours': [{'credits': 4, 'hour': '2099-01-01T00:00:00'}]}}})),
                'unknown', '3.25'),
            'no hours in the window': (dict(usage=bad({'credits': 0, 'first': 'none'})), 'unknown', '3.25'),
            'short window': (dict(usage=bad({'credits': 3.5, 'first': 'window'})), 'unknown', '3.25'),
            'one reviewer unread': (dict(usage=bad_reviewer({'fail': 1})), '3.5', 'unknown'),
            'one reviewer in a short window': (dict(usage=bad_reviewer({'credits': 1, 'first': 'window'})),
                                               '3.5', 'unknown'),
        }
        for name, (setup, builder, reviewer) in cases.items():
            with self.subTest(case=name):
                w = self.world(**setup)
                self.assertEqual(self.cost(w), (0, 'cost posted 5001'))
                self.assertEqual(w.bodies(12), [known(builder, reviewer, 'unknown')])
                self.no_id(w, '')

    def test_a_cross_repository_ticket_gets_its_agents_line_once(self):
        w = self.world(home=TICKETS)
        self.assertEqual(self.cost(w), (0, 'cost posted 5001'))
        line = known('3.5', '3.25', '6.75', ref='%s#7' % REPO)
        self.assertEqual(w.others[TICKETS].bodies(12), [line])
        self.assertEqual(w.bodies(12), [])
        self.assertEqual(self.reads(w), sorted([BUILDER, REVIEWER, SECOND]))
        self.no_id(w, '')
        self.assertEqual(self.cost(w), (0, 'cost already posted 5001'))
        self.assertEqual(w.others[TICKETS].bodies(12), [line])
        self.assertEqual(len(self.reads(w)), 3)

    def test_a_same_numbered_pull_request_elsewhere_adds_no_reviewer(self):
        theirs = [on(TICKETS, 7, comment(8001, 'launch-fleet: review started ' + THIRD))]
        mine = {'builder:12': BUILDER, 'review:7:' + HEAD: REVIEWER, 'review:7:claim:9001': REVIEWER}
        for name, commit in (('another head', THIRD), ('the same head', HEAD)):
            with self.subTest(case=name):
                same = dict(mine, **{'review:7:claim:8001': ELSEWHERE, 'review:7:' + commit: ELSEWHERE})
                w = self.world(home=TICKETS, threads=same, records=RECORDS[:1], home_7=theirs)
                self.assertEqual(self.cost(w), (0, 'cost posted 5001'))
                self.assertEqual(w.others[TICKETS].bodies(12), [known('3.5', '2', '5.5', ref='%s#7' % REPO)])
                self.assertEqual(self.reads(w), sorted([BUILDER, REVIEWER]))

    def test_a_reviewer_bound_to_no_claim_on_either_pull_request_is_unknown(self):
        mine = {'builder:12': BUILDER, 'review:7:claim:9001': REVIEWER}
        cases = {
            'a shared head with no claim': (TICKETS, dict(mine, **{'review:7:' + HEAD: ELSEWHERE}), RECORDS[:1]),
            'a claim whose record is gone': (REPO, THREADS, RECORDS[:1]),
            'a claim whose record is gone, elsewhere': (TICKETS, THREADS, RECORDS[:1]),
        }
        for name, (home, threads, records) in cases.items():
            with self.subTest(case=name):
                w = self.world(home=home, threads=threads, records=records)
                self.assertEqual(self.cost(w), (0, 'cost posted 5001'))
                ref = '#7' if home == REPO else '%s#7' % REPO
                target = w if home == REPO else w.others[TICKETS]
                self.assertEqual(target.bodies(12), [known('3.5', 'unknown', 'unknown', ref=ref)])

    def test_a_reviewer_the_pull_requests_records_cannot_vouch_for_is_unknown(self):
        driver = comment(9001, 'launch-fleet: review started %s\nDriver review: other-family' % HEAD)
        recheck = comment(9002, 'launch-fleet: re-check sent %s\nDriver re-check: other-family' % OTHER)
        cases = {
            'a short legacy commit key': dict(threads=dict(THREADS, **{'review:7:aaaaaaa': REVIEWER})),
            'a key of no known form': dict(threads=dict(THREADS, **{'review:7:synthetic': REVIEWER})),
            'no records on the pull request': dict(records=[]),
            "the pull request's records unreadable": dict(faults={'read_of': '7'}),
            "only another author's records": dict(records=[dict(c, user={'login': 'someone-else'}) for c in RECORDS]),
            'a driver review on the pull request': dict(records=[driver, RECORDS[1]]),
            'a driver re-check on the pull request': dict(records=[RECORDS[0], recheck]),
            'a pending driver start after a given-up reviewer': dict(records=[
                comment(9001, 'launch-fleet: review given up %s: synthetic quiet reviewer' % HEAD),
                RECORDS[1], comment(9003, 'launch-fleet: review starting %s\nDriver review: other-family' % HEAD),
                comment(9004, 'VERDICT: APPROVE at ' + HEAD)]),
        }
        for name, setup in cases.items():
            for home in (REPO, TICKETS):
                with self.subTest(case=name, home=home):
                    w = self.world(home=home, **{k: v for k, v in setup.items() if k != 'faults'})
                    if 'faults' in setup:
                        w.update(faults=setup['faults'])
                    self.assertEqual(self.cost(w), (0, 'cost posted 5001'))
                    ref = '#7' if home == REPO else '%s#7' % REPO
                    target = w if home == REPO else w.others[TICKETS]
                    self.assertEqual(target.bodies(12), [known('3.5', 'unknown', 'unknown', ref=ref)])
                    self.no_id(w, '')

    def test_the_tickets_run_map_names_no_driver_for_a_pull_request_elsewhere(self):
        runs = {'repo': TICKETS, 'runs': {'7': {'host': 'synthetic', 'run': 'run-2'}}}
        w = self.world(home=TICKETS, runs=runs)
        self.assertEqual(self.cost(w), (0, 'cost posted 5001'))
        self.assertEqual(w.others[TICKETS].bodies(12), [known('3.5', '3.25', '6.75', ref='%s#7' % REPO)])

    def test_a_cross_repository_state_must_be_the_tickets_fleet(self):
        w = self.world(home=TICKETS, owner=REPO)
        self.assertEqual(self.cost(w), (0, 'cost posted 5001'))
        self.assertEqual(w.others[TICKETS].bodies(12), [known('unknown', 'unknown', 'unknown', ref='%s#7' % REPO)])
        self.assertEqual(self.reads(w), [])

    def test_a_cross_repository_project_command_is_still_refused(self):
        w = self.world(home=TICKETS)
        (w.dir / 'project/tools/collector/cost_line.py').write_text(PRINTS)
        self.assertEqual(self.cost(w), (0, 'cost posted 5001'))
        self.assertEqual(w.others[TICKETS].bodies(12), [
            'launch-fleet: cost unknown (PR %s#7): the cost command costs only tickets in the pull '
            "request's repository" % REPO])
        self.assertEqual(self.reads(w), [])

    def test_the_projects_own_command_still_wins(self):
        w = self.world()
        (w.dir / 'project/tools/collector/cost_line.py').write_text(PRINTS)
        self.assertEqual(self.cost(w), (0, 'cost posted 5001'))
        self.assertEqual(w.bodies(12), ['launch-fleet: cost: ' + LINE])
        self.assertEqual(self.reads(w), [])

class Documented(unittest.TestCase):
    """#1622: SKILL.md's two merge commands, run as written from a consuming project's checkout
    (the installed skill lives outside it), so the project's FM4 command resolves there."""

    def commands(self):
        text = (HERE.parent / 'references/merging.md').read_text()
        found = re.findall(r'`(python3 -I [^`]*merge\.py"? (?:admit|merge) [^`]*)`', text)
        self.assertEqual(len(found), 2, found)
        values = {"<this skill's folder>": str(HERE.parent), '<owner>/<repo>': REPO, '<P>': '7',
                  '<commit>': HEAD, '<checks>': 'check',
                  '<the APPROVE and the plan approval it relies on>': 'APPROVE 1 and plan approval 2', '<N>': '12'}
        argvs = []
        for command in found:
            for name, value in values.items():
                command = command.replace(name, value)
            argv = shlex.split(command)
            self.assertNotRegex(' '.join(argv), r'<[^>]+>', 'a placeholder left unfilled')
            argvs.append([sys.executable] + argv[1:])
        return argvs

    def test_the_documented_commands_run_from_the_project_checkout(self):
        # catches: the merge commands naming scripts/merge.py relative to the consuming project,
        # which has no such file, so an approved green PR is never admitted or merged (#1622).
        w = World(self, pr=pr())
        root = project(w, PRINTS)
        admit, merge = self.commands()
        for argv, want in [(admit, 'base rule: no merge queue; mergeable: MERGEABLE'),
                           (merge + ['--base-rule-checked'], 'merged %s; cost posted 5001' % ('f' * 40))]:
            r = subprocess.run(argv, capture_output=True, text=True, env=w.env, cwd=root, timeout=60)
            self.assertEqual((r.returncode, r.stdout.strip()), (0, want), r.stderr)
        self.assertEqual(w.bodies(12), ['launch-fleet: cost: ' + LINE])


    def archive_rule(self):
        """The archive row's settle command, filled, and the results it may archive after."""
        row = next(x for x in (HERE.parent / 'references/merging.md').read_text().splitlines() if x.startswith('| `archive #N` |'))
        found = re.findall(r'`(python3 -I [^`]*merge\.py"? settle [^`]*)`', row)
        self.assertEqual(len(found), 1, row)
        command = found[0]
        for name, value in {"<this skill's folder>": str(HERE.parent), '<owner>/<repo>': REPO, '<P>': '7', '<N>': '12'}.items():
            command = command.replace(name, value)
        argv = shlex.split(command)
        self.assertNotRegex(' '.join(argv), r'<[^>]+>', 'a placeholder left unfilled')
        after = re.search(r'archives? only after ([^;.]*)', row)
        self.assertIsNotNone(after, 'the archive row names no settled results that let it archive')
        settled = [x.split(' <')[0] for x in re.findall(r'`([^`]+)`', after.group(1))]
        return [sys.executable] + argv[1:], settled

    def test_the_archive_row_archives_only_after_a_settled_cost(self):
        # catches: the archive row archiving on a settle result that confirms no cost record (an
        # `unknown:` read or write, a `refused:`), after which fleet.sh prints no archive line and
        # the queued merge's cost is never posted (#115 R2).
        argv, settled = self.archive_rule()
        receipt = comment(4000, 'launch-fleet: merge queued %s: APPROVE 1 and plan approval 2' % HEAD)
        merged = dict(state='MERGED', mergeCommit={'oid': 'c' * 40})
        # name: (pull request, its comments, the fault, archives now, archives on the next wake)
        cases = {
            'settled': (pr(**merged), [receipt], {}, True, True),
            'never queued': (pr(**merged), [], {}, True, True),
            'receipt read fails': (pr(**merged), [receipt], {'read': 'fail'}, False, True),
            'cost write fails': (pr(**merged), [receipt], {'post': 'fail'}, False, True),
            'cost write lost': (pr(**merged), [receipt], {'post': 'lost'}, False, True),
            'still queued': (pr(isMergeQueueEnabled=True, isInMergeQueue=True,
                                mergeQueueEntry={'headCommit': {'oid': HEAD}}), [receipt], {}, False, False),
        }
        for name, (value, comments, faults, now, later) in cases.items():
            with self.subTest(name):
                w = World(self, pr=value, comments={'7': comments}, faults=faults)
                root = project(w, PRINTS)
                for want in (now, later):  # this wake, then the next one, the fault gone
                    r = subprocess.run(argv, capture_output=True, text=True, env=w.env, cwd=root, timeout=60)
                    out = r.stdout.strip()
                    archives = any(out.startswith(x) for x in settled)
                    self.assertEqual(archives, want, (out, r.stderr))
                    # Never archived while a queued merge's cost is missing from the ticket.
                    costs = [b for b in w.bodies(12) if b.startswith('launch-fleet: cost')]
                    self.assertTrue(not archives or costs or not comments, (out, costs))


class CrossRepository(unittest.TestCase):
    """#1502: the pull request lives in one repository and closes a ticket in another."""

    def world(self, refs, **pr_changes):
        # The pull request's repository has its own issue #12 too.
        return World(self, pr=pr(closes=closes(*refs), **pr_changes), comments={'12': []},
                     others={TICKETS: {'comments': {'12': []}}})

    def test_the_cost_is_posted_on_the_tickets_own_repository_once(self):
        # catches: the cost looked up and posted on the PR repository's same-number issue (#1502).
        w = self.world([(TICKETS, 12)])
        project(w, PRINTS)
        merged = 'merged %s; ' % ('f' * 40)
        want = ('launch-fleet: cost unknown (PR %s#7): the cost command costs only tickets in the pull '
                "request's repository" % REPO)
        code, out = Merge.merge(self, w, '--ticket', 12, '--base-rule-checked')
        self.assertEqual((code, out), (0, merged + 'cost posted 5001'))
        self.assertEqual(w.others[TICKETS].bodies(12), [want])
        self.assertEqual(w.bodies(12), [])
        # The next wake finds that record on the ticket's repository and posts nothing again.
        code, out = Merge.merge(self, w, '--ticket', '%s#12' % TICKETS, '--base-rule-checked')
        self.assertEqual((code, out), (0, merged + 'cost already posted 5001'))
        self.assertEqual(w.others[TICKETS].bodies(12), [want])
        self.assertEqual(w.bodies(12), [])

    def test_a_ticket_the_pull_request_does_not_close_is_refused_before_any_write(self):
        # catches: a merge whose cost would land on an issue the PR doesn't close, or on the wrong
        # one of two same-number closing issues.
        for refs, ticket in (([(TICKETS, 13)], '12'), ([(TICKETS, 12)], '%s#12' % REPO),
                             ([(TICKETS, 12), (REPO, 12)], '12')):
            with self.subTest(refs=refs, ticket=ticket):
                w = self.world(refs)
                project(w, PRINTS)
                code, out = Merge.merge(self, w, '--ticket', ticket, '--base-rule-checked')
                self.assertEqual(code, 1)
                self.assertTrue(out.startswith('refused: '), out)
                self.assertEqual((w.writes(), w.others[TICKETS].writes()), ([], []))

    def test_a_wrong_ticket_on_a_queued_or_stopped_pull_request_writes_nothing(self):
        queued = dict(isMergeQueueEnabled=True, isInMergeQueue=True, mergeQueueEntry={'headCommit': {'oid': HEAD}})
        for name, changes in {'queued without its receipt': queued, 'stopped': dict(headRefOid=OTHER),
                              'closed': dict(state='CLOSED')}.items():
            with self.subTest(name):
                w = self.world([(TICKETS, 12)], **changes)
                project(w, PRINTS)
                code, out = Merge.merge(self, w, '--ticket', 13)
                self.assertEqual((code, out), (1, 'refused: PR #7 does not close 13'))
                self.assertEqual((w.writes(), w.others[TICKETS].writes()), ([], []))

    def test_the_named_one_of_two_same_number_tickets_gets_it(self):
        # catches: a qualified ticket ignored in favour of the PR repository's same number.
        w = self.world([(TICKETS, 12), (REPO, 12)], state='MERGED', mergeCommit={'oid': 'c' * 40})
        project(w, PRINTS)
        self.assertEqual(w.run('merge.py', 'cost', REPO, 7, HEAD, '%s#12' % TICKETS, cwd=w.dir / 'project'),
                         (0, 'cost posted 5001'))
        self.assertEqual(len(w.others[TICKETS].bodies(12)), 1)
        self.assertEqual(w.bodies(12), [])


    def merged_once(self):
        w = self.world([(TICKETS, 12)], state='MERGED', mergeCommit={'oid': 'c' * 40})
        project(w, PRINTS)
        self.assertEqual(w.run('merge.py', 'cost', REPO, 7, HEAD, 12, cwd=w.dir / 'project'), (0, 'cost posted 5001'))
        return w

    def test_a_case_variant_of_the_pull_requests_repository_finds_the_same_record(self):
        # catches: a retry with another letter case of the same PR repository posting a second
        # cost record on the ticket (R2).
        w = self.merged_once()
        self.assertEqual(w.run('merge.py', 'cost', REPO.upper(), 7, HEAD, 12, cwd=w.dir / 'project'),
                         (0, 'cost already posted 5001'))
        self.assertEqual(len(w.others[TICKETS].bodies(12)), 1)

    def test_an_unreadable_duplicate_lookup_posts_nothing(self):
        # catches: a failed read of the ticket's records taken as "none yet", so a retry posts a
        # second cost record (R2).
        w = self.merged_once()
        w.others[TICKETS].update(faults={'read': 'fail'})
        code, out = w.run('merge.py', 'cost', REPO, 7, HEAD, 12, cwd=w.dir / 'project')
        self.assertEqual(code, 1)
        self.assertTrue(out.startswith('unknown: '), out)
        self.assertEqual(len(w.others[TICKETS].bodies(12)), 1)


class PullRequestElsewhere(unittest.TestCase):
    def world(self, closing=((TICKETS, 12),), queue=True, **pr_changes):
        decoy = pr(headRefOid=OTHER, isMergeQueueEnabled=True, closes=closes((TICKETS, 12)))
        w = World(self, pr=pr(isMergeQueueEnabled=queue, closes=closes(*closing), **pr_changes),
                  comments={'7': [], '12': []}, others={TICKETS: {'pr': decoy, 'comments': {'7': [], '12': []}}})
        project(w, PRINTS)
        return w

    def merge(self, w, ticket='12', *extra):
        return w.run('merge.py', 'merge', TICKETS, REPO + '#7', HEAD, 'check', 'APPROVE 1 and plan approval 2',
                     '--ticket', ticket, *extra, cwd=w.dir / 'project')

    def test_the_enqueue_targets_the_pull_requests_own_repository_at_its_head(self):
        w = self.world()
        receipt = 'launch-fleet: merge queued %s: APPROVE 1 and plan approval 2' % HEAD
        self.assertEqual(self.merge(w), (0, 'queued; recorded 5001'))
        self.assertEqual(w.writes(), [{'enqueue': 'PR_synthetic7', 'head': HEAD}, {'post': 7, 'body': receipt}])
        self.assertEqual(w.others[TICKETS].writes(), [])
        self.assertEqual(w.others[TICKETS].load()['pr']['isInMergeQueue'], False)

    def test_a_direct_merge_lands_on_its_own_repository_and_the_cost_on_the_ticket(self):
        w = self.world(queue=False)
        code, out = self.merge(w, '12', '--base-rule-checked')
        self.assertEqual((code, out), (0, 'merged %s; cost posted 5001' % ('f' * 40)))
        self.assertEqual(w.load()['pr']['state'], 'MERGED')
        self.assertEqual(w.others[TICKETS].load()['pr']['state'], 'OPEN')
        self.assertEqual(w.bodies(12), [])
        self.assertEqual(len(w.others[TICKETS].bodies(12)), 1)
        self.assertEqual(w.others[TICKETS].bodies(7), [])

    def test_a_bare_ticket_means_the_ticket_repositorys_issue(self):
        w = self.world(closing=((REPO, 12),))
        self.assertEqual(self.merge(w), (1, 'refused: PR #7 does not close %s#12' % TICKETS))
        self.assertEqual((w.writes(), w.others[TICKETS].writes()), ([], []))

    def test_read_and_admit_read_its_own_repository(self):
        w = self.world()
        self.assertEqual(w.run('merge.py', 'read', TICKETS, REPO + '#7', HEAD),
                         (0, 'open, the merge queue is on'))
        self.assertEqual(w.run('merge.py', 'admit', TICKETS, REPO + '#7', HEAD, 'check'),
                         (0, 'admit: the merge queue re-tests it on the latest main'))

    def test_a_pull_request_read_from_another_repository_writes_nothing(self):
        w = self.world()
        w.update(repo='synthetic-owner/synthetic-elsewhere')
        code, out = self.merge(w)
        self.assertEqual((code, out), (1, 'stop: the pull request read as synthetic-owner/synthetic-elsewhere#7, '
                                          'not %s#7; nothing was written' % REPO))
        self.assertEqual((w.writes(), w.others[TICKETS].writes()), ([], []))

    def test_a_malformed_reference_is_a_usage_error_before_any_read(self):
        w = self.world()
        for ref in ('%s#0' % REPO, '%s#' % REPO, 'synthetic-owner#7', 'a/b/c#7', '#7', '%s#7#7' % REPO):
            with self.subTest(ref=ref):
                code, _ = w.run('merge.py', 'read', TICKETS, ref, HEAD)
                self.assertEqual(code, 2)
        self.assertEqual((w.writes(), w.others[TICKETS].writes()), ([], []))


class Enqueue(unittest.TestCase):
    def merge(self, w):
        return Merge.merge(self, w, '--ticket', 12)

    def running(self):
        return [{'__typename': 'CheckRun', 'name': 'check', 'status': 'COMPLETED', 'conclusion': 'SUCCESS'},
                {'__typename': 'CheckRun', 'name': 'check', 'status': 'IN_PROGRESS', 'conclusion': None}]

    def test_running_required_checks_are_refused_with_no_record(self):
        w = World(self, pr=pr(isMergeQueueEnabled=True, checks=self.running()))
        project(w, PRINTS)
        self.assertEqual(self.merge(w), (1, 'refused: its required checks are running: check; nothing was enqueued '
                                            'or recorded, so run it again once they finish'))
        self.assertEqual((w.bodies(7), w.writes()), ([], []))

    def test_a_pending_status_context_is_running_too(self):
        checks = pr()['checks'] + [{'__typename': 'StatusContext', 'context': 'check', 'state': 'PENDING'}]
        w = World(self, pr=pr(isMergeQueueEnabled=True, checks=checks))
        project(w, PRINTS)
        code, out = self.merge(w)
        self.assertEqual(code, 1)
        self.assertTrue(out.startswith('refused: its required checks are running: check;'), out)
        self.assertEqual((w.bodies(7), w.writes()), ([], []))

    def test_a_check_run_with_no_status_reads_as_running(self):
        real_at = '2026-12-16T01:27:51Z'
        suite_ok = {'status': 'COMPLETED', 'conclusion': 'SUCCESS'}
        cases = [
            ('bare-no-status', {'__typename': 'CheckRun', 'name': 'check', 'conclusion': 'SUCCESS'}),
            ('missing-status-with-finished-suite',
             {'__typename': 'CheckRun', 'databaseId': 201, 'name': 'check',
              'conclusion': 'SUCCESS', 'startedAt': '2026-12-16T01:27:46Z',
              'completedAt': real_at, 'checkSuite': suite_ok}),
            ('null-status-with-finished-suite',
             {'__typename': 'CheckRun', 'databaseId': 201, 'name': 'check', 'status': None,
              'conclusion': 'SUCCESS', 'startedAt': '2026-12-16T01:27:46Z',
              'completedAt': real_at, 'checkSuite': suite_ok}),
            ('unknown-status-with-finished-suite',
             {'__typename': 'CheckRun', 'databaseId': 201, 'name': 'check', 'status': 'UNKNOWN',
              'conclusion': 'SUCCESS', 'startedAt': '2026-12-16T01:27:46Z',
              'completedAt': real_at, 'checkSuite': suite_ok}),
            ('missing-status-with-terminal-failure',
             {'__typename': 'CheckRun', 'databaseId': 201, 'name': 'check',
              'conclusion': 'FAILURE', 'startedAt': '2026-12-16T01:27:46Z',
              'completedAt': real_at}),
        ]
        for label, check_run in cases:
            with self.subTest(case=label,
                              catches=f'merge.py lets {label} reach completion fallback instead of refusing as running'):
                w = World(self, pr=pr(isMergeQueueEnabled=True, checks=[check_run]))
                project(w, PRINTS)
                code, out = self.merge(w)
                self.assertEqual(code, 1)
                self.assertTrue(out.startswith('refused: its required checks are running: check;'), out)
                self.assertEqual((w.bodies(7), w.writes()), ([], []))

    def test_an_optional_running_check_does_not_hold_it(self):
        checks = pr()['checks'] + [{'__typename': 'CheckRun', 'name': 'extra', 'status': 'QUEUED', 'conclusion': None}]
        w = World(self, pr=pr(isMergeQueueEnabled=True, checks=checks))
        project(w, PRINTS)
        self.assertEqual(self.merge(w), (0, 'queued; recorded 5001'))
        self.assertEqual(w.writes()[0], {'enqueue': 'PR_synthetic7', 'head': HEAD})

    def test_green_checks_enqueue_pinned_and_the_receipt_follows_the_read_back(self):
        w = World(self, pr=pr(isMergeQueueEnabled=True))
        project(w, PRINTS)
        self.assertEqual(self.merge(w), (0, 'queued; recorded 5001'))
        receipt = 'launch-fleet: merge queued %s: APPROVE 1 and plan approval 2' % HEAD
        self.assertEqual(w.writes(), [{'enqueue': 'PR_synthetic7', 'head': HEAD}, {'post': 7, 'body': receipt}])
        self.assertEqual(w.bodies(7), [receipt])

    def test_a_refused_enqueue_writes_no_receipt(self):
        w = World(self, pr=pr(isMergeQueueEnabled=True), faults={'enqueue': 'fail'})
        project(w, PRINTS)
        self.assertEqual(self.merge(w), (1, 'not queued: GraphQL: Pull request is not ready to be enqueued; '
                                            'nothing was recorded, so run it again next wake'))
        self.assertEqual(w.bodies(7), [])
        self.assertEqual(self.merge(w), (0, 'queued; recorded 5001'))

    def test_an_enqueue_that_reads_back_unqueued_writes_no_receipt(self):
        w = World(self, pr=pr(isMergeQueueEnabled=True), faults={'enqueue': 'pending'})
        project(w, PRINTS)
        code, out = self.merge(w)
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith('pending: '), out)
        self.assertEqual(w.bodies(7), [])

    def test_a_lost_enqueue_response_is_read_back_before_the_receipt(self):
        w = World(self, pr=pr(isMergeQueueEnabled=True), faults={'enqueue': 'lost'})
        project(w, PRINTS)
        self.assertEqual(self.merge(w), (0, 'queued; recorded 5001'))
        self.assertEqual(w.bodies(7), ['launch-fleet: merge queued %s: APPROVE 1 and plan approval 2' % HEAD])

    def test_a_refused_enqueue_on_a_conflicting_pr_is_blocked_and_recorded(self):
        w = World(self, pr=pr(isMergeQueueEnabled=True, mergeable='CONFLICTING'), faults={'enqueue': 'fail'})
        project(w, PRINTS)
        self.assertEqual(self.merge(w), (1, 'blocked: not mergeable: CONFLICTING; recorded 5001'))
        blocked = 'launch-fleet: merge blocked %s: not mergeable: CONFLICTING' % HEAD
        self.assertEqual(w.writes(), [{'enqueue': 'PR_synthetic7', 'head': HEAD}, {'post': 7, 'body': blocked}])
        self.assertEqual(w.bodies(7), [blocked])

    def test_a_refused_enqueue_with_unknown_mergeability_stays_not_queued(self):
        w = World(self, pr=pr(isMergeQueueEnabled=True, mergeable='UNKNOWN'), faults={'enqueue': 'fail'})
        project(w, PRINTS)
        self.assertEqual(self.merge(w), (1, 'not queued: GraphQL: Pull request is not ready to be enqueued; '
                                            'nothing was recorded, so run it again next wake'))
        self.assertEqual(w.writes(), [{'enqueue': 'PR_synthetic7', 'head': HEAD}])
        self.assertEqual(w.bodies(7), [])

    def test_a_head_move_on_a_conflicting_pr_still_writes_no_blocked_record(self):
        w = World(self, pr=pr(isMergeQueueEnabled=True, mergeable='CONFLICTING'), faults={'enqueue': 'moved'})
        project(w, PRINTS)
        self.assertEqual(self.merge(w), (1, 'not queued: GraphQL: Pull request is not ready to be enqueued; '
                                            'it reads back as: its head is %s, not %s; nothing was recorded, '
                                            'so run it again next wake' % (OTHER, HEAD)))
        self.assertEqual(w.writes(), [{'enqueue': 'PR_synthetic7', 'head': HEAD}])
        self.assertEqual(w.bodies(7), [])


class Queue(unittest.TestCase):
    """#1616 and #1631: what the merge queue owes across wakes."""

    def merge(self, w):
        return Merge.merge(self, w, '--ticket', 12)

    def receipt(self):
        return 'launch-fleet: merge queued %s: APPROVE 1 and plan approval 2' % HEAD

    def test_a_queued_merge_gets_its_cost_before_the_archive(self):
        # catches: the queue merging between wakes, and the closed-ticket wake archiving with no
        # cost record (#1616).
        w = World(self, pr=pr(isMergeQueueEnabled=True))
        project(w, PRINTS)
        settle = lambda: w.run('merge.py', 'settle', REPO, 7, 12, cwd=w.dir / 'project')
        self.assertEqual(self.merge(w), (0, 'queued; recorded 5001'))
        # Still queued: nothing to cost yet, and nothing written.
        code, out = settle()
        self.assertEqual(code, 1)
        self.assertTrue(out.startswith('refused: '), out)
        self.assertEqual(len(w.writes()), 2)
        value = w.load()
        value['pr'].update(state='MERGED', mergeCommit={'oid': 'c' * 40}, isInMergeQueue=False, mergeQueueEntry=None)
        w.save(value)
        self.assertEqual(settle(), (0, 'cost posted 5002'))
        self.assertEqual(w.bodies(12), ['launch-fleet: cost: ' + LINE])
        self.assertEqual(settle(), (0, 'cost already posted 5002'))
        self.assertEqual(w.bodies(12), ['launch-fleet: cost: ' + LINE])

    def test_without_a_queue_receipt_there_is_nothing_to_settle(self):
        # catches: a settle that costs a pull request the fleet never queued, or one another
        # author claims to have queued.
        w = World(self, pr=pr(state='MERGED', mergeCommit={'oid': 'c' * 40}),
                  comments={'7': [comment(4000, self.receipt(), login='someone-else')]})
        project(w, PRINTS)
        self.assertEqual(w.run('merge.py', 'settle', REPO, 7, 12, cwd=w.dir / 'project'), (0, 'no queued merge'))
        self.assertEqual(w.writes(), [])

    def test_an_unconfirmed_queue_receipt_is_repaired_on_the_next_wake(self):
        w = World(self, pr=pr(isMergeQueueEnabled=True), faults={'post': 'fail'})
        project(w, PRINTS)
        code, out = self.merge(w)
        self.assertEqual(code, 1)
        self.assertTrue(out.startswith('queued; receipt unconfirmed '), out)
        self.assertEqual((w.bodies(7), w.load()['pr']['isInMergeQueue']), ([], True))
        self.assertEqual(self.merge(w), (0, 'queued; recorded 5001'))
        self.assertEqual(w.bodies(7), [self.receipt()])
        self.assertEqual(self.merge(w), (0, 'queued; the queue merges it or lets it go'))
        self.assertEqual(w.bodies(7), [self.receipt()])
        value = w.load()
        at = '2026-11-22T10:30:00Z'
        value['pr'].update(isInMergeQueue=False, mergeQueueEntry=None, checks=[run_of('SUCCESS', at)],
                           removals=[{'createdAt': at, 'reason': 'dequeued', 'actor': {'login': 'synthetic-person'}}])
        w.save(value)
        self.assertEqual(self.merge(w), (0, 'dropped; recorded 5002'))
        self.assertEqual(self.merge(w), (1, 'blocked: a person took it out of the queue (dequeued); recorded 5003'))
        self.assertEqual(sum('enqueue' in x for x in w.writes()), 1)

    def test_a_queue_merge_whose_receipt_failed_still_settles_its_cost(self):
        w = World(self, pr=pr(isMergeQueueEnabled=True), faults={'post': 'fail'})
        project(w, PRINTS)
        code, out = self.merge(w)
        self.assertEqual(code, 1)
        self.assertTrue(out.startswith('queued; receipt unconfirmed '), out)
        value = w.load()
        value['pr'].update(state='MERGED', mergeCommit={'oid': 'c' * 40}, isInMergeQueue=False, mergeQueueEntry=None)
        w.save(value)
        settle = lambda: w.run('merge.py', 'settle', REPO, 7, 12, cwd=w.dir / 'project')
        self.assertEqual(settle(), (0, 'cost posted 5001'))
        self.assertEqual(w.bodies(12), ['launch-fleet: cost: ' + LINE])
        self.assertEqual(settle(), (0, 'cost already posted 5001'))
        self.assertEqual(w.bodies(7), [])

    def test_a_merge_someone_else_enqueued_without_a_receipt_has_nothing_to_settle(self):
        w = World(self, pr=pr(state='MERGED', mergeCommit={'oid': 'c' * 40},
                              enqueued={'enqueuer': {'login': 'someone-else'}}))
        project(w, PRINTS)
        self.assertEqual(w.run('merge.py', 'settle', REPO, 7, 12, cwd=w.dir / 'project'), (0, 'no queued merge'))
        self.assertEqual(w.writes(), [])

    def test_an_app_enqueued_merge_with_null_enqueuer_still_settles_its_cost(self):
        for name, actor in (('bot actor', {'__typename': 'Bot', 'login': 'openwiz'}),
                            ('owner actor', {'__typename': 'User', 'login': 'synthetic-owner'})):
            with self.subTest(allowed=name):
                w = World(self, pr=pr(state='MERGED', mergeCommit={'oid': 'c' * 40},
                                      enqueued={'enqueuer': None, 'actor': actor}))
                project(w, PRINTS)
                settle = lambda: w.run('merge.py', 'settle', REPO, 7, 12, cwd=w.dir / 'project')
                self.assertEqual(settle(), (0, 'cost posted 5001'))
                self.assertEqual(w.bodies(12), ['launch-fleet: cost: ' + LINE])
                self.assertEqual(settle(), (0, 'cost already posted 5001'))
                self.assertEqual(w.bodies(7), [])
        for name, enqueued in (
                ('other bot actor', {'enqueuer': None, 'actor': {'__typename': 'Bot', 'login': 'other-app'}}),
                ('user with app slug', {'enqueuer': None, 'actor': {'__typename': 'User', 'login': 'openwiz'}}),
                ('null actor', {'enqueuer': None, 'actor': None}),
                ('outsider enqueuer overrides bot actor',
                 {'enqueuer': {'login': 'someone-else'}, 'actor': {'__typename': 'Bot', 'login': 'openwiz'}})):
            with self.subTest(refused=name):
                w = World(self, pr=pr(state='MERGED', mergeCommit={'oid': 'c' * 40}, enqueued=enqueued))
                project(w, PRINTS)
                self.assertEqual(w.run('merge.py', 'settle', REPO, 7, 12, cwd=w.dir / 'project'),
                                 (0, 'no queued merge'))
                self.assertEqual(w.writes(), [])

    def test_an_earlier_heads_removal_never_blocks_the_replacement_head(self):
        left = {'createdAt': '2026-01-01T00:00:00Z', 'reason': 'failed checks', 'beforeCommit': {'oid': OTHER}}
        w = World(self, pr=pr(isMergeQueueEnabled=True, left=left), comments={'7': [comment(4000, self.receipt())]})
        project(w, PRINTS)
        code, out = self.merge(w)
        self.assertEqual(code, 0, out)
        self.assertTrue(out.startswith('pending: '), out)
        self.assertEqual((w.writes(), w.bodies(7)), ([], [self.receipt()]))

    def test_the_replacement_heads_unconfirmed_receipt_is_retried_after_an_earlier_removal(self):
        left = {'createdAt': '2026-01-01T00:00:00Z', 'reason': 'failed checks', 'beforeCommit': {'oid': OTHER}}
        w = World(self, pr=pr(isMergeQueueEnabled=True, left=left), faults={'post': 'lost'}, me='someone-else')
        project(w, PRINTS)
        code, out = self.merge(w)
        self.assertEqual(code, 1)
        self.assertTrue(out.startswith('queued; receipt unconfirmed '), out)
        value = w.load()
        value['me'] = value['comments']['7'][0]['user']['login'] = 'openwiz[bot]'
        value['pr'].update(isInMergeQueue=False, mergeQueueEntry=None)
        w.save(value)
        code, out = self.merge(w)
        self.assertEqual(code, 0, out)
        self.assertTrue(out.startswith('pending: '), out)
        self.assertEqual(sum('enqueue' in x for x in w.writes()), 1)
        self.assertFalse(any(b.startswith('launch-fleet: merge blocked') for b in w.bodies(7)))

    def test_a_removal_whose_commit_cannot_be_read_writes_nothing(self):
        left = {'createdAt': '2026-01-01T00:00:00Z', 'reason': 'failed checks'}
        w = World(self, pr=pr(isMergeQueueEnabled=True, left=left), comments={'7': [comment(4000, self.receipt())]})
        project(w, PRINTS)
        code, out = self.merge(w)
        self.assertEqual(code, 1)
        self.assertTrue(out.startswith('unknown: '), out)
        self.assertEqual(w.writes(), [])

    def test_settling_after_the_fleets_direct_merge_posts_the_cost_it_still_owes(self):
        w = World(self, pr=pr())
        project(w, PRINTS)
        w.update(faults={'post': 'fail'})
        code, out = Merge.merge(self, w, '--ticket', 12, '--base-rule-checked')
        self.assertEqual(code, 1, out)
        self.assertEqual((w.load()['pr']['state'], w.bodies(12)), ('MERGED', []))
        settle = lambda: w.run('merge.py', 'settle', REPO, 7, 12, cwd=w.dir / 'project')
        self.assertEqual(settle(), (0, 'cost posted 5001'))
        self.assertEqual(w.bodies(12), ['launch-fleet: cost: ' + LINE])
        self.assertEqual(settle(), (0, 'cost already posted 5001'))
        self.assertEqual(w.bodies(12), ['launch-fleet: cost: ' + LINE])

    def test_a_direct_merge_after_an_earlier_heads_receipt_still_settles_its_cost(self):
        old = 'launch-fleet: merge queued %s: APPROVE 1 and plan approval 2' % OTHER
        w = World(self, pr=pr(), comments={'7': [comment(4000, old)]})
        project(w, PRINTS)
        w.update(faults={'post': 'fail'})
        code, out = Merge.merge(self, w, '--ticket', 12, '--base-rule-checked')
        self.assertEqual(code, 1, out)
        self.assertEqual((w.load()['pr']['state'], w.bodies(12)), ('MERGED', []))
        settle = lambda: w.run('merge.py', 'settle', REPO, 7, 12, cwd=w.dir / 'project')
        self.assertEqual(settle(), (0, 'cost posted 5001'))
        self.assertEqual(w.bodies(12), ['launch-fleet: cost: ' + LINE])
        self.assertEqual(settle(), (0, 'cost already posted 5001'))

    def test_a_queued_pull_request_without_its_receipt_gets_one(self):
        # catches: a pull request someone else queued staying without the receipt the removal guard
        # and settle read (#1631).
        queued = {'headCommit': {'oid': HEAD}}
        w = World(self, pr=pr(isMergeQueueEnabled=True, isInMergeQueue=True, mergeQueueEntry=queued))
        project(w, PRINTS)
        self.assertEqual(self.merge(w), (0, 'queued; recorded 5001'))
        self.assertEqual(self.merge(w), (0, 'queued; the queue merges it or lets it go'))
        self.assertEqual(w.bodies(7), [self.receipt()])

    def test_a_receipt_written_but_not_read_back_is_not_posted_twice(self):
        w = World(self, pr=pr(isMergeQueueEnabled=True), faults={'post': 'lost'}, me='someone-else')
        project(w, PRINTS)
        code, out = self.merge(w)
        self.assertEqual(code, 1)
        self.assertTrue(out.startswith('queued; receipt unconfirmed '), out)
        # The read-back missed it; the next wake reads it as the record author's.
        value = w.load()
        value['me'] = value['comments']['7'][0]['user']['login'] = 'openwiz[bot]'
        w.save(value)
        self.assertEqual(self.merge(w), (0, 'queued; the queue merges it or lets it go'))
        self.assertEqual(w.bodies(7), [self.receipt()])
        self.assertEqual(sum('enqueue' in x for x in w.writes()), 1)


# RC3 (#1831): the late look, read with the checkpoints contract's own forms
# (contracts/checkpoints.v1.md); the contract's synthetic decider `Robin` joins the decider list.
_merge = importlib.util.spec_from_file_location('launch_fleet_merge', HERE / 'merge.py')
M = importlib.util.module_from_spec(_merge)
_merge.loader.exec_module(M)
CONTRACT = M.CONTRACT
SPEC = '## Problem Statement\n\nA synthetic settings page.\n\n## Checkpoints\n\n- One-way door: %s\n- User-visible: %s\n'
VISIBLE, RELEASE, NEITHER = SPEC % ('no', 'yes'), SPEC % ('no', 'yes, a release'), SPEC % ('no', 'no')
ASKED = ('launch-fleet: late look asked #7 at %s\n\nEvidence: preview https://preview.example.test/settings\n'
         'Look for: the settings page saves a synthetic name.')
EVIDENCE = ('Evidence: preview https://preview.example.test/settings\n'
            'Look for: the settings page saves a synthetic name.\n')
LOOKED = ('**Late look by %s, 2030-01-05, #7 at %s:** %s: the settings page works as the evidence shows.\n'
          'Private record: https://github.com/jparker2006/ClosedWiz/issues/9001#issuecomment-9000000011')
MERGED = 'merged %s; cost posted ' % ('f' * 40)


def ticket(spec, siblings=(('CLOSED', 11),), repo=REPO, more=False):
    """Ticket #12 of spec #40: `spec` is the spec's body, `siblings` its other planned tickets, each
    (state, number) or (state, number, its closing pull requests as (number, state, in the merge queue))."""
    def node(state, n, prs=()):
        refs = [{'number': p, 'state': st, 'isInMergeQueue': q, 'repository': {'nameWithOwner': repo}}
                for p, st, q in prs]
        return {'number': n, 'state': state, 'repository': {'nameWithOwner': repo},
                'closedByPullRequestsReferences': {'pageInfo': {'hasNextPage': False}, 'nodes': refs}}
    nodes = [node(*x) for x in siblings]
    nodes.append(node('OPEN', 12, [(7, 'OPEN', False)]))
    return {'12': {'number': 12, 'parent': {'number': 40, 'body': spec, 'repository': {'nameWithOwner': repo},
                                            'subIssues': {'pageInfo': {'hasNextPage': more}, 'nodes': nodes}}}}


def said(login, body):
    return {'id': 0, 'body': body, 'user': {'login': login}, 'created_at': '2026-01-01T00:00:00Z'}


class LateLook(unittest.TestCase):
    """merge.py run in process, so the contract's path and its test decider can be set."""

    def run_merge(self, w, *argv):
        out = io.StringIO()
        cwd = os.getcwd()
        os.chdir(w.dir / 'project')
        try:
            with mock.patch.dict(os.environ, w.env), mock.patch.object(M, 'DECIDERS', M.DECIDERS + ('Robin',)), \
                    contextlib.redirect_stdout(out):
                code = M.main([str(a) for a in argv])
        finally:
            os.chdir(cwd)
        return code, out.getvalue().strip()

    def world(self, spec, comments=(), **extra):
        w = World(self, pr=pr(), tickets=ticket(spec, **extra))
        project(w, PRINTS)
        w.update(comments={'40': [dict(c, id=4000 + i) for i, c in enumerate(comments)]})
        return w

    def merge(self, w):
        return self.run_merge(w, 'merge', REPO, 7, HEAD, 'check', 'APPROVE 1 and plan approval 2', '--ticket', 12,
                              '--base-rule-checked')

    def ask(self, w, text=EVIDENCE):
        (w.dir / 'evidence.txt').write_text(text)
        return self.run_merge(w, 'ask', REPO, 7, HEAD, 'check', '--ticket', 12, w.dir / 'evidence.txt')

    def add(self, w, *comments):
        value = w.load()
        items = value['comments'].setdefault('40', [])
        for c in comments:
            value['next_id'] += 1
            items.append(dict(c, id=value['next_id']))
        w.save(value)

    def merges(self, w):
        return [x for x in w.writes() if 'merge' in x]

    def test_a_user_visible_specs_final_merge_waits_for_one_ask_and_the_late_look(self):
        # catches: the final merge of a user-visible spec landing before the owner looked at its
        # evidence, the ask posted twice for one head, or a "changes asked" look releasing it (P3).
        w = self.world(VISIBLE)
        self.assertEqual(self.merge(w), (1, 'held: ask-due: post the evidence ask on %s#40 with merge.py ask' % REPO))
        self.assertEqual(w.writes(), [])
        code, out = self.ask(w)
        self.assertEqual((code, out), (0, 'ask posted 5001'))
        self.assertEqual(w.bodies(40), [ASKED % HEAD])
        self.assertEqual(self.ask(w), (0, 'ask already posted 5001'))
        self.assertEqual(self.merge(w), (1, 'held: look-due: the late look asked on %s#40 is not recorded' % REPO))
        self.add(w, said('synthetic-owner', LOOKED % ('Robin', HEAD, 'changes asked')))
        self.assertEqual(self.merge(w), (1, 'held: changes-asked: the late look on %s#40 asked for changes' % REPO))
        self.assertEqual(self.merges(w), [])
        self.add(w, said('openwiz[bot]', LOOKED % ('Robin', HEAD, 'approved')))
        code, out = self.merge(w)
        self.assertEqual(code, 0, out)
        self.assertTrue(out.startswith(MERGED), out)
        self.assertEqual(len(self.merges(w)), 1)
        self.assertEqual(len([b for b in w.bodies(40) if b.startswith('launch-fleet: late look asked')]), 1)

    def test_a_release_spec_is_held_the_same_way(self):
        # catches: `User-visible: yes, a release` read as anything but user-visible, so a release
        # merges without the owner's late look.
        w = self.world(RELEASE)
        self.assertEqual(self.merge(w)[0], 1)
        self.assertEqual(self.ask(w), (0, 'ask posted 5001'))
        self.assertEqual(self.merge(w)[1], 'held: look-due: the late look asked on %s#40 is not recorded' % REPO)
        self.add(w, said('openwiz[bot]', LOOKED % ('Robin', HEAD, 'approved')))
        self.assertTrue(self.merge(w)[1].startswith(MERGED))

    def test_every_other_merge_flows_as_today(self):
        # catches: the hold reaching a merge the contract lets flow: a ticket that is not its spec's
        # last open one, a spec answered no, one-way door only, a spec planned before the contract (P4),
        # a template quoted in a fenced block, or a ticket with no spec.
        fenced = '## Problem\n\nThe template:\n\n```text\n## Checkpoints\n\n- One-way door: no\n- User-visible: yes\n```\n'
        cases = [('not final', dict(spec=VISIBLE, siblings=[('OPEN', 11)])),
                 ('both no', dict(spec=NEITHER)),
                 ('one-way door only', dict(spec=SPEC % ('yes', 'no'))),
                 ('absent', dict(spec='## Problem Statement\n\nPlanned before the contract.\n')),
                 ('fenced example', dict(spec=fenced))]
        for name, case in cases:
            with self.subTest(name):
                w = self.world(case.pop('spec'), **case)
                code, out = self.merge(w)
                self.assertEqual(code, 0, out)
                self.assertTrue(out.startswith(MERGED), out)
                self.assertEqual(w.bodies(40), [])
        with self.subTest('no spec'):
            w = self.world(VISIBLE)
            w.update(tickets={'12': {'number': 12, 'parent': None}})
            self.assertTrue(self.merge(w)[1].startswith(MERGED))

    def test_an_unreadable_answer_holds_like_a_yes(self):
        # catches: a near-miss heading, a bad answer line or a Checkpoints section behind an inline
        # code span (#1922) read as absent, so the final merge skips the late look.
        span = 'Status: ```synthetic status```\n\n' + VISIBLE
        for name, spec in [('near-miss heading', VISIBLE.replace('## Checkpoints', '## Checkpoint answers')),
                           ('bad answer', SPEC % ('no', 'maybe')), ('inline code span', span)]:
            with self.subTest(name):
                w = self.world(spec)
                self.assertEqual(self.merge(w)[1],
                                 'held: ask-due: post the evidence ask on %s#40 with merge.py ask' % REPO)
                self.assertEqual(self.merges(w), [])

    def test_only_the_owners_recorded_look_at_this_head_after_its_ask_releases_it(self):
        # catches: a merge released by a look at another head, a look before the ask, a look or ask
        # by someone who is not a record author, another decider's look, or an invalid record.
        ask = said('openwiz[bot]', ASKED % HEAD)
        good = LOOKED % ('Robin', HEAD, 'approved')
        quoted = good.replace('the settings page works', '"it works"')
        cases = [('another head', [said('openwiz[bot]', ASKED % OTHER), said('openwiz[bot]', LOOKED % ('Robin', OTHER, 'approved'))], 'ask-due'),
                 ('ask by a stranger', [said('synthetic-stranger', ASKED % HEAD)], 'ask-due'),
                 ('record before the ask', [said('openwiz[bot]', good), ask], 'look-due'),
                 ('record by a stranger', [ask, said('synthetic-stranger', good)], 'look-due'),
                 ('another decider', [ask, said('openwiz[bot]', LOOKED % ('Casey', HEAD, 'approved'))], 'look-due'),
                 ('quoted words', [ask, said('openwiz[bot]', quoted)], 'look-due'),
                 ('changes after approved', [ask, said('openwiz[bot]', good),
                                             said('openwiz[bot]', LOOKED % ('Robin', HEAD, 'changes asked'))],
                  'changes-asked')]
        for name, comments, why in cases:
            with self.subTest(name):
                w = self.world(VISIBLE, comments)
                code, out = self.merge(w)
                self.assertEqual((code, out.split(':')[:2]), (1, ['held', ' ' + why]), out)
                self.assertEqual(self.merges(w), [])

    def test_an_ask_that_shows_code_or_breaks_the_form_is_refused_before_any_write(self):
        # catches: an evidence ask that points the owner at code (a pull request, a file) or carries
        # extra lines, against the contract's "never code".
        w = self.world(VISIBLE)
        for text, code in [('Evidence: preview https://github.com/synthetic-owner/synthetic-repo/pull/7\n'
                            'Look for: the page.\n', 'evidence-code'),
                           ('Look for: the page.\n', 'evidence-missing'),
                           (EVIDENCE + '```diff\n```\n', 'ask-line')]:
            with self.subTest(code):
                self.assertEqual(self.ask(w, text), (1, 'refused: the evidence ask is invalid: ' + code))
        self.assertEqual(w.writes(), [])

    def test_no_ask_while_nothing_is_held(self):
        # catches: an ask posted for a merge that flows, which would ask the owner about a refactor.
        w = self.world(NEITHER)
        self.assertEqual(self.ask(w), (1, 'refused: no late look is due: the merge flows'))
        self.assertEqual(w.writes(), [])

    def test_the_ask_goes_to_the_specs_own_repository(self):
        # catches: the ask and the records read on the pull request's repository when the ticket and
        # its spec live in another, so the hold could never be released (or the ask lands nowhere).
        w = World(self, pr=pr(closes=closes((TICKETS, 12))), others={TICKETS: {'tickets': ticket(VISIBLE, repo=TICKETS)}})
        project(w, PRINTS)
        (w.dir / 'evidence.txt').write_text(EVIDENCE)
        self.assertEqual(self.run_merge(w, 'ask', REPO, 7, HEAD, 'check', '--ticket', '%s#12' % TICKETS, w.dir / 'evidence.txt'),
                         (0, 'ask posted 5001'))
        self.assertEqual(w.others[TICKETS].bodies(40), [ASKED % HEAD])
        self.assertEqual(w.bodies(40), [])

    def test_an_unreadable_spec_or_contract_merges_nothing(self):
        # catches: a spec whose planned tickets or comments can't be read whole, or a missing
        # contract, treated as "no late look", so a held merge slips through.
        w = self.world(VISIBLE, more=True)
        self.assertEqual(self.merge(w), (1, "unknown: spec %s#40's planned tickets could not be read whole; "
                                            'nothing was merged' % REPO))
        for name, change in [('a state it does not know', lambda t: t['parent']['subIssues']['nodes'][0].update(state='MERGED')),
                             ('no page info', lambda t: t['parent']['subIssues'].update(pageInfo=None)),
                             ('a body that is not text', lambda t: t['parent'].update(body=None)),
                             ('no such ticket', lambda t: t.clear())]:
            with self.subTest(name):
                w = self.world(VISIBLE)
                value = w.load()
                change(value['tickets']['12'])
                value['tickets'] = {k: v for k, v in value['tickets'].items() if v} or {'12': None}
                w.save(value)
                self.assertEqual(self.merge(w), (1, 'unknown: the spec of %s#12 could not be read; nothing was merged'
                                                 % REPO))
                self.assertEqual(self.merges(w), [])
        w = self.world(VISIBLE)
        w.update(faults={'read': 'fail'})
        self.assertEqual(self.merge(w), (1, 'unknown: the comments on %s#40 could not be read; nothing was merged'
                                         % REPO))
        partial = w.dir / 'partial.md'
        partial.write_text(CONTRACT.read_text().replace('  "record_pointer"', '  "record_pointer_gone"'))
        for contract in (w.dir / 'missing.md', partial):
            with self.subTest(contract.name):
                w = self.world(VISIBLE)
                with mock.patch.object(M, 'CONTRACT', contract):
                    out = io.StringIO()
                    with mock.patch.dict(os.environ, w.env), contextlib.redirect_stdout(out):
                        code = M.main(['merge', REPO, '7', HEAD, 'check', 'APPROVE 1', '--ticket', '12',
                                       '--base-rule-checked'])
                self.assertEqual((code, out.getvalue().strip()),
                                 (1, 'unknown: the checkpoints contract could not be read; nothing was merged'))
                self.assertEqual(self.merges(w), [])

    def test_a_sibling_already_queued_or_merged_makes_this_the_final_merge(self):
        # catches (review R1): two tickets of a user-visible spec both entering the merge queue while
        # each still sees the other open, so the final merge lands without the owner's late look.
        queued = [('OPEN', 11, [(6, 'OPEN', True)])]
        for name, siblings in [('queued', queued), ('merged, not yet closed', [('OPEN', 11, [(6, 'MERGED', False)])]),
                               ('queued, beside a closed one', [('CLOSED', 10)] + queued)]:
            with self.subTest(name):
                w = World(self, pr=pr(isMergeQueueEnabled=True), tickets=ticket(VISIBLE, siblings=siblings))
                project(w, PRINTS)
                code, out = self.run_merge(w, 'merge', REPO, 7, HEAD, 'check', 'APPROVE 1', '--ticket', 12)
                self.assertEqual((code, out), (1, 'held: ask-due: post the evidence ask on %s#40 with merge.py ask'
                                               % REPO))
                self.assertEqual(w.writes(), [])
        with self.subTest('a sibling still in review'):
            w = World(self, pr=pr(isMergeQueueEnabled=True),
                      tickets=ticket(VISIBLE, siblings=[('OPEN', 11, [(6, 'OPEN', False)])]))
            project(w, PRINTS)
            self.assertEqual(self.run_merge(w, 'merge', REPO, 7, HEAD, 'check', 'APPROVE 1', '--ticket', 12),
                             (0, 'queued; recorded 5001'))

    def test_an_ask_waits_for_a_green_mergeable_head(self):
        # catches (review R2): the owner asked to look at evidence for a head the fleet can't merge,
        # because a required check turned red or the head conflicts after the hold was read.
        w = self.world(VISIBLE)
        self.assertEqual(self.merge(w)[1], 'held: ask-due: post the evidence ask on %s#40 with merge.py ask' % REPO)
        value = w.load()
        value['pr']['checks'] = [{'__typename': 'CheckRun', 'name': 'check', 'conclusion': 'FAILURE'}]
        w.save(value)
        self.assertEqual(self.ask(w), (1, 'refused: no ask for a head that cannot merge: not every required check '
                                          'is green on it: check'))
        for state in ('CONFLICTING', 'UNKNOWN'):
            with self.subTest(state):
                w = self.world(VISIBLE)
                w.update(pr=pr(mergeable=state))
                self.assertEqual(self.ask(w), (1, 'refused: no ask for a head that cannot merge: mergeable: ' + state))
                self.assertEqual(w.writes(), [])
        with self.subTest('merge offers no ask for a conflicting head'):
            w = self.world(VISIBLE)
            w.update(pr=pr(mergeable='CONFLICTING'))
            self.assertEqual(self.merge(w), (1, 'blocked: not mergeable: CONFLICTING; recorded 5001'))
            self.assertEqual(w.bodies(40), [])
            self.assertEqual(self.merges(w), [])

    def test_the_documented_late_look_commands_run_as_written(self):
        # catches: reviews.md's `look` or `ask` command naming a verb, argument order or path
        # merge.py doesn't take, so a held merge's ask is never posted and it waits forever.
        text = (HERE.parent / 'references/reviews.md').read_text()
        found = dict((m.group(2), m.group(1)) for m in
                     re.finditer(r'`(python3 -I [^`]*merge\.py"? (look|ask) [^`]*)`', text))
        self.assertEqual(sorted(found), ['ask', 'look'])
        w = self.world(VISIBLE)
        (w.dir / 'evidence.txt').write_text(EVIDENCE)
        values = {"<this skill's folder>": str(HERE.parent), '<owner>/<repo>': REPO, '<P>': '7', '<commit>': HEAD,
                  '<checks>': 'check', '<N>': '12', '<file>': str(w.dir / 'evidence.txt')}
        for verb, want in [('look', 'held: ask-due: post the evidence ask on %s#40 with merge.py ask' % REPO),
                           ('ask', 'ask posted 5001'),
                           ('look', 'held: look-due: the late look asked on %s#40 is not recorded' % REPO)]:
            command = found[verb]
            for name, value in values.items():
                command = command.replace(name, value)
            argv = shlex.split(command)
            self.assertEqual(argv[:2], ['python3', '-I'])
            self.assertNotRegex(' '.join(argv), r'<[^>]+>', 'a placeholder left unfilled')
            self.assertEqual(self.run_merge(w, *argv[3:]), (0, want))


# The feedback-loop contract (v1, contracts/feedback-loop.v1.md in OpenWiz, FL1 #1840): its
# landed fixtures, as GitHub answers them. Every account, number and text is synthetic.
DEST = 'openwizdev/OpenWiz'
MARK = 'OpenWiz feedback operation 3f2a9c4e1b7d40a6958e0c2d7b1a4f63'
LANDED = 'Landed: the fix for this report merged in openwizdev/OpenWiz#9201 and will ship in OpenWiz 9.4.2.'
SKILLS = 'openwizdev/WizSkills'


def issue(number, body, login='openwiz[bot]', labels=(), milestone='9.4.2', **extra):
    value = {'number': number, 'user': {'login': login}, 'body': body, 'labels': [{'name': x} for x in labels],
             'milestone': milestone and {'title': milestone}}
    value.update(extra)
    return value


def brief(number, report=9101, **extra):
    return issue(number, 'Keep the approve button above the footer.\n\nReport: #%d' % report,
                 labels=['ready-for-agent'], **extra)


REPORT = issue(9101, 'On a 360-pixel screen the approve button sits under the footer.\n\n' + MARK,
               login='synthetic-user', labels=['feedback'])


class Landed(unittest.TestCase):
    """P4 (#1848): a merged fix posts the contract's landed comment on its report, once."""

    def world(self, issues, close=(9106, 9101), comments=None, repo=DEST, **extra):
        refs = [{'number': n, 'repository': {'nameWithOwner': repo},
                 'body': issues[str(n)]['body'] if str(n) in issues else ''} for n in close]
        value = pr(number=9201, closes=refs, state='MERGED', mergeCommit={'oid': 'c' * 40})
        return World(self, repo=repo, pr=value, issues=issues, comments=comments or {}, **extra)

    def merge(self, w, ticket=9106, repo=DEST):
        return w.run('merge.py', 'merge', repo, 9201, HEAD, 'check', 'APPROVE 1 and plan approval 2',
                     '--ticket', ticket, cwd=w.dir / 'project')

    def posts(self, w):
        return [(x['post'], x['body']) for x in w.writes() if 'post' in x and not x['body'].startswith('launch-fleet:')]

    def setUp(self):
        self.issues = {'9106': brief(9106), '9101': REPORT}

    def test_a_merged_fix_posts_one_landed_comment_and_a_second_run_posts_nothing(self):
        # catches: a merge that never tells the reporter, or tells them again on every later run
        # (a re-run after an unknown cost, or settle after the queue merged it).
        w = self.world(self.issues)
        project(w, None)
        code, out = self.merge(w)
        self.assertEqual((code, out.split('; ')[0]), (0, 'merged ' + 'c' * 40), out)
        self.assertEqual(self.posts(w), [(9101, LANDED)])
        self.assertTrue(out.endswith('; cost posted 5002; landed posted 5001 on openwizdev/OpenWiz#9101'), out)
        self.assertEqual(self.merge(w), (0, 'merged %s; cost already posted 5002; landed already posted 5001'
                                         % ('c' * 40)))
        self.assertEqual(w.run('merge.py', 'settle', DEST, 9201, 9106, cwd=w.dir / 'project'),
                         (0, 'no queued merge; landed already posted 5001'))
        self.assertEqual(self.posts(w), [(9101, LANDED)])
        self.assertEqual(w.bodies(9106), ['launch-fleet: cost: Ticket #9106 cost (PR #9201): builder unknown; reviewer unknown; CI unknown; total unknown'])

    def test_a_held_final_merge_tells_no_report_it_landed(self):
        # catches (RC3 #1831 with FL4 #1848): a user-visible spec's final merge posting its landed
        # comment, or merging, before the owner's late look releases it.
        w = self.world(self.issues)
        value = w.load()
        value['pr'].update(state='OPEN', mergeCommit=None)
        spec = ticket(VISIBLE, repo=DEST)['12']
        spec['parent']['subIssues']['nodes'][-1]['number'] = 9106
        value['tickets'] = {'9106': dict(spec, number=9106)}
        w.save(value)
        project(w, None)
        code, out = w.run('merge.py', 'merge', DEST, 9201, HEAD, 'check', 'APPROVE 1 and plan approval 2',
                          '--ticket', 9106, '--base-rule-checked', cwd=w.dir / 'project')
        self.assertEqual((code, out), (1, 'held: ask-due: post the evidence ask on %s#40 with merge.py ask' % DEST))
        self.assertEqual(w.writes(), [])

    def test_a_report_landed_by_an_earlier_fix_gets_nothing(self):
        # catches: the once-per-report rule read per pull request, so a second fix posts again.
        earlier = comment(4000, 'Landed: the fix for this report merged in openwizdev/WizSite#9200 '
                                'and will ship in OpenWiz 9.4.1.')
        w = self.world({'9108': brief(9108), '9101': REPORT}, close=(9108,), comments={'9101': [earlier]})
        project(w, None)
        self.assertEqual(self.merge(w, 9108)[1].split('; ')[-1], 'landed already posted 4000')
        self.assertEqual(self.posts(w), [])

    def test_only_a_record_authors_landed_comment_counts(self):
        # catches: anyone pasting the landed line on a report silencing the real one.
        forged = comment(4000, LANDED, login='synthetic-user')
        # Not the contract's form: the fix it names is outside openwizdev (amended FL1 2f54a80).
        elsewhere = comment(4001, LANDED.replace(DEST, 'synthetic-owner/OpenWiz'))
        w = self.world(self.issues, comments={'9101': [forged, elsewhere]})
        project(w, None)
        self.assertEqual(self.merge(w)[0], 0)
        self.assertEqual(self.posts(w), [(9101, LANDED)])

    def test_a_merge_that_closes_no_report_posts_nothing(self):
        # catches: a landed comment on an ordinary ticket, a forged or misplaced link, a link to
        # an issue that is no report, a pull request or a report with no version milestone.
        plain = issue(9107, 'An ordinary ticket.', labels=['ready-for-agent'])
        cases = {
            'ordinary ticket': ({'9107': plain}, (9107,), 9107),
            'report closed directly': ({'9101': REPORT}, (9101,), 9101),
            'forged link': ({'9109': brief(9109, login='synthetic-user'), '9101': REPORT}, (9109,), 9109),
            'link not last': ({'9109': issue(9109, 'Report: #9101\n\nMore words.'), '9101': REPORT}, (9109,), 9109),
            'two links': ({'9109': issue(9109, 'Report: #9100\n\nReport: #9101'), '9101': REPORT}, (9109,), 9109),
            'not a report': ({'9106': brief(9106), '9101': issue(9101, 'I saw this line:\n\n%s\n\nIs it a bug?' % MARK,
                                                                  login='synthetic-user')}, (9106,), 9106),
            'a pull request': ({'9106': brief(9106), '9101': dict(REPORT, pull_request={'url': 'x'})}, (9106,), 9106),
            'no milestone': ({'9106': brief(9106), '9101': dict(REPORT, milestone=None)}, (9106,), 9106),
            'not a version': ({'9106': brief(9106), '9101': dict(REPORT, milestone={'title': 'Later'})}, (9106,), 9106),
            'a bare milestone': ({'9106': brief(9106), '9101': dict(REPORT, milestone='9.4.2')}, (9106,), 9106),
        }
        for name, (issues, close, ticket) in cases.items():
            with self.subTest(name):
                w = self.world(issues, close=close)
                project(w, None)
                code, out = self.merge(w, ticket)
                self.assertEqual(code, 0, out)
                self.assertEqual(self.posts(w), [])

    def test_a_report_found_by_its_marker_alone_gets_it(self):
        # catches: an agent-route report, which carries the marker before triage labels it, missed.
        w = self.world({'9106': brief(9106), '9101': dict(REPORT, labels=[])})
        project(w, None)
        self.assertEqual(self.merge(w)[0], 0)
        self.assertEqual(self.posts(w), [(9101, LANDED)])

    def test_two_briefs_linking_one_report_lead_to_one_comment(self):
        # catches: one comment per brief instead of per report.
        w = self.world({'9106': brief(9106), '9108': brief(9108), '9101': REPORT}, close=(9106, 9108))
        project(w, None)
        self.assertEqual(self.merge(w)[0], 0)
        self.assertEqual(self.posts(w), [(9101, LANDED)])

    def cross(self, repo=SKILLS, issues=None, brief_repo=DEST, comments=None):
        """A fix merged in REPO that closes OpenWiz's brief and report (planner ruling 7040055832 on #1848)."""
        issues = issues or self.issues
        refs = [{'number': n, 'repository': {'nameWithOwner': brief_repo if n == 9106 else DEST},
                 'body': issues[str(n)]['body']} for n in (9106, 9101)]
        value = pr(number=9201, closes=refs, state='MERGED', mergeCommit={'oid': 'c' * 40})
        dest = {'issues': {} if brief_repo != DEST else issues, 'comments': comments or {}}
        others = {DEST: dest} if repo != DEST else {}
        w = World(self, repo=repo, pr=value, issues=issues if brief_repo != DEST else {}, others=others)
        project(w, None)
        code, out = self.merge(w, '%s#9106' % brief_repo, repo=repo)
        return code, out, w.others[DEST] if DEST in w.others else w

    def test_a_fix_merged_in_another_openwizdev_repository_names_it_in_full(self):
        # catches: a fix that lands in WizSkills or WizSite never telling the reporter, or the
        # comment's bare `#9201` naming OpenWiz's pull request 9201 instead of the fix.
        code, out, dest = self.cross()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.posts(dest), [(9101, LANDED.replace(DEST, SKILLS))])
        self.assertTrue(out.endswith('; landed posted 5001 on openwizdev/OpenWiz#9101'), out)

    def test_a_fix_outside_openwizdev_posts_nothing(self):
        # catches: another owner's merge (a fork, a lookalike repository) speaking on a report.
        code, out, dest = self.cross(repo='synthetic-owner/WizSkills')
        self.assertEqual(code, 0, out)
        self.assertEqual(self.posts(dest), [])

    def test_a_brief_outside_openwiz_posts_nothing(self):
        # catches: a report link on another repository's issue followed to an OpenWiz issue.
        code, out, dest = self.cross(brief_repo=SKILLS)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.posts(dest), [])

    def test_a_lost_landed_response_is_reconciled_never_posted_twice(self):
        # catches: a blind retry after the response was lost, so the reporter is told twice.
        w = self.world(self.issues)
        project(w, None)
        # The cost record posts first; lose the landed comment's response only.
        gh = w.dir / 'bin' / 'gh'
        head, rest = gh.read_text().split('\n', 1)
        lose = w.dir / 'lose.py'
        lose.write_text('import json, os\nw = json.load(open(os.environ["FAKE_WORLD"]))\n'
                        'w["faults"]["post"] = "lost"\njson.dump(w, open(os.environ["FAKE_WORLD"], "w"))\n')
        gh.write_text('%s\ncase " $* " in *" POST "*"issues/9101/comments"*) "%s" -I "%s";; esac\n%s'
                      % (head, sys.executable, lose, rest))
        code, out = self.merge(w)
        self.assertEqual(code, 0, out)
        self.assertTrue(out.split('; ')[-1].startswith('landed unknown: '), out)
        gh.write_text('%s\n%s' % (head, rest))
        self.assertEqual(self.merge(w)[1].split('; ')[-1], 'landed already posted 5001')
        self.assertEqual(self.posts(w), [(9101, LANDED)])

    def test_an_unreadable_report_posts_nothing_and_says_unknown(self):
        # catches: a failed read of the report's comments treated as none, then posting again.
        earlier = comment(4000, LANDED)
        w = self.world(self.issues, comments={'9101': [earlier]})
        project(w, None)
        value = w.load()
        value['comments']['9106'] = [comment(3999, 'launch-fleet: cost unknown (PR #9201): no cost command')]
        value['faults'] = {'read': 'fail'}
        w.save(value)
        code, out = self.merge(w)
        self.assertEqual(code, 0, out)
        self.assertTrue(out.split('; ')[-1].startswith('landed unknown: '), out)
        self.assertEqual(self.posts(w), [])

    def archive(self, w):
        """One wake's archive row, filled for this fix: (archives, its output) (#1848 R1)."""
        row = next(x for x in (HERE.parent / 'references/merging.md').read_text().splitlines() if x.startswith('| `archive #N` |'))
        command = re.findall(r'`(python3 -I [^`]*merge\.py"? settle [^`]*)`', row)[0]
        for name, value in {"<this skill's folder>": str(HERE.parent), '<owner>/<repo>': DEST, '<P>': '9201',
                            '<N>': '9106'}.items():
            command = command.replace(name, value)
        settled = [x.split(' <')[0] for x in re.findall(r'`([^`]+)`', re.search(r'archives? only after ([^;.]*)',
                                                                               row).group(1))]
        r = subprocess.run([sys.executable] + shlex.split(command)[1:], capture_output=True, text=True, env=w.env,
                           cwd=w.dir / 'project', timeout=60)
        out = r.stdout.strip()
        return any(out.startswith(x) for x in settled), out

    def test_a_transient_report_read_keeps_the_work_open_until_a_later_wake_lands_it(self):
        # catches: (#127 R1) a `landed unknown:` after a direct or a queued merge archived as
        # settled, so the reporter is never told; the archive row ran settle only after the queue.
        receipt = comment(4000, 'launch-fleet: merge queued %s: APPROVE 1 and plan approval 2' % HEAD)
        for name, comments in {'direct': {}, 'queued': {'9201': [receipt]}}.items():
            with self.subTest(name):
                w = self.world(self.issues, comments=comments, faults={'read_of': '9101'})
                project(w, None)
                if name == 'direct':
                    code, out = self.merge(w)
                    self.assertEqual(code, 0, out)
                    self.assertIn('; landed unknown: ', out)
                    w.update(faults={'read_of': '9101'})
                archives, out = self.archive(w)  # this wake: the report's comments can't be read
                self.assertFalse(archives, out)
                self.assertEqual(w.bodies(9101), [])
                archives, out = self.archive(w)  # the next wake re-checks the report and posts
                self.assertTrue(archives, out)
                self.assertEqual(w.bodies(9101), [LANDED])
                self.assertEqual(self.archive(w)[0], True)
                self.assertEqual(w.bodies(9101), [LANDED])
        # The row settles every merged pull request, so a direct merge's landed comment is retried too.
        row = next(x for x in (HERE.parent / 'references/merging.md').read_text().splitlines() if x.startswith('| `archive #N` |'))
        self.assertNotIn('through the merge queue', row)

    def test_two_runs_racing_on_one_report_leave_the_earliest_comment_only(self):
        # catches: (#127 R2) two runs both reading no landed comment, then both posting and each
        # reading back its own, so the reporter is told twice.
        w = self.world(self.issues)
        project(w, None)
        w.env['FAKE_RACE'] = '9101'
        runs = [subprocess.Popen([sys.executable, '-I', str(HERE / 'merge.py'), 'cost', DEST, '9201', HEAD, '9106'],
                                 stdout=subprocess.PIPE, text=True, env=w.env, cwd=w.dir / 'project')
                for _ in range(2)]
        outs = sorted(r.communicate(timeout=60)[0].strip().split('; ')[-1] for r in runs)
        kept = [c for c in w.load()['comments']['9101']]
        self.assertEqual([c['body'] for c in kept], [LANDED], outs)
        self.assertEqual(outs, ['landed already posted %d' % kept[0]['id'],
                                'landed posted %d on openwizdev/OpenWiz#9101' % kept[0]['id']])
        posted = [x['body'] for x in w.writes() if x.get('post') == 9101]
        deleted = [x['delete'] for x in w.writes() if 'delete' in x]
        self.assertEqual((len(posted), len(deleted)), (2, 1))
        self.assertGreater(deleted[0], kept[0]['id'])

    def test_a_refused_duplicate_delete_is_retried_and_keeps_the_settle_open(self):
        receipt = comment(4000, 'launch-fleet: merge queued %s: APPROVE 1 and plan approval 2' % HEAD)
        w = self.world(self.issues, comments={'9201': [receipt]}, faults={'delete': 'fail'})
        project(w, None)
        w.env['FAKE_RACE'] = '9101'
        runs = [subprocess.Popen([sys.executable, '-I', str(HERE / 'merge.py'), 'cost', DEST, '9201', HEAD, '9106'],
                                 stdout=subprocess.PIPE, text=True, env=w.env, cwd=w.dir / 'project')
                for _ in range(2)]
        outs = sorted(r.communicate(timeout=60)[0].strip().split('; ')[-1] for r in runs)
        del w.env['FAKE_RACE']
        first, later = [c['id'] for c in w.load()['comments']['9101']]
        self.assertTrue(outs[1].startswith('landed unknown: our duplicate %d ' % later), outs)
        self.assertEqual(w.bodies(9101), [LANDED, LANDED])
        settle = lambda: w.run('merge.py', 'settle', DEST, 9201, 9106, cwd=w.dir / 'project')
        w.update(faults={'delete': 'fail'})
        code, out = settle()
        self.assertEqual(code, 1, out)
        self.assertTrue(out.startswith('unknown: ') and '; landed unknown: ' in out, out)
        self.assertEqual(w.bodies(9101), [LANDED, LANDED])
        code, out = settle()
        self.assertEqual((code, out.split('; ')[-1]), (0, 'landed already posted %d' % first), out)
        self.assertEqual([c['id'] for c in w.load()['comments']['9101']], [first])
        self.assertEqual(settle()[1].split('; ')[-1], 'landed already posted %d' % first)
        self.assertEqual([x['delete'] for x in w.writes() if 'delete' in x], [later])
        self.assertEqual(len([x for x in w.writes() if x.get('post') == 9101]), 2)

    def test_a_duplicate_left_by_a_refused_delete_is_deleted_after_the_milestone_moves(self):
        receipt = comment(4000, 'launch-fleet: merge queued %s: APPROVE 1 and plan approval 2' % HEAD)
        w = self.world(self.issues, comments={'9201': [receipt]}, faults={'delete': 'fail'})
        project(w, None)
        w.env['FAKE_RACE'] = '9101'
        runs = [subprocess.Popen([sys.executable, '-I', str(HERE / 'merge.py'), 'cost', DEST, '9201', HEAD, '9106'],
                                 stdout=subprocess.PIPE, text=True, env=w.env, cwd=w.dir / 'project')
                for _ in range(2)]
        outs = sorted(r.communicate(timeout=60)[0].strip().split('; ')[-1] for r in runs)
        del w.env['FAKE_RACE']
        first, later = [c['id'] for c in w.load()['comments']['9101']]
        self.assertTrue(outs[1].startswith('landed unknown: our duplicate %d ' % later), outs)
        value = w.load()
        value['issues']['9101']['milestone'] = {'title': '9.5.0'}
        w.save(value)
        code, out = w.run('merge.py', 'settle', DEST, 9201, 9106, cwd=w.dir / 'project')
        self.assertEqual((code, out.split('; ')[-1]), (0, 'landed already posted %d' % first), out)
        self.assertEqual([c['id'] for c in w.load()['comments']['9101']], [first])
        self.assertEqual([x['delete'] for x in w.writes() if 'delete' in x], [later])

    def test_a_later_landed_comment_for_another_fix_is_left_alone(self):
        other = LANDED.replace('OpenWiz#9201', 'WizSite#9200')
        w = self.world(self.issues, comments={'9101': [comment(4000, LANDED), comment(4001, other)]})
        project(w, None)
        code, out = self.merge(w)
        self.assertEqual((code, out.split('; ')[-1]), (0, 'landed already posted 4000'), out)
        self.assertEqual(w.bodies(9101), [LANDED, other])
        self.assertFalse(any('delete' in x for x in w.writes()))


    def test_a_recorded_cooldown_refuses_the_landed_comment_and_its_delete_without_writing(self):
        until = int(time.time()) + 3600
        paced = 'refused: write paced, retry after ' + T.post_stamp(until)
        at = DEST + '#9101'
        w = stubbed(self.world(self.issues))
        project(w, None)
        T.seed(w, T.full([], until=until))
        self.assertEqual(self.merge(w), (1, '%s; landed unknown: the landed comment on %s was not posted (%s); '
                                            'a later run reads %s again' % (paced, at, paced, at)))
        self.assertEqual((w.writes(), w.bodies(9101)), ([], []))
        w = stubbed(self.world(self.issues, comments={'9101': [comment(4000, LANDED), comment(4001, LANDED)]}))
        project(w, None)
        T.seed(w, T.full([], until=until))
        self.assertEqual(self.merge(w), (1, '%s; landed unknown: our duplicate 4001 on %s could not be deleted (%s), '
                                            'so reconcile %s' % (paced, at, paced, at)))
        self.assertEqual((w.writes(), w.bodies(9101)), ([], [LANDED, LANDED]))
        T.seed(w, T.full([]))
        code, out = self.merge(w)
        self.assertEqual((code, out.split('; ')[-1]), (0, 'landed already posted 4000'), out)
        self.assertEqual(w.writes()[0], {'delete': 4001})
        self.assertEqual(w.bodies(9101), [LANDED])

class Help(unittest.TestCase):
    def test_the_merge_help_describes_the_current_merge_order(self):
        r = subprocess.run([sys.executable, '-I', str(HERE / 'merge.py'), '--help'], capture_output=True, text=True,
                           timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        text = ' '.join(r.stdout.split())
        self.assertIn('merge.py merge OWNER/NAME PR HEAD CHECKS BODY --ticket TICKET', text)
        order = [text.find(x) for x in ('refused: its required checks are running', 'expectedHeadOid',
                                        'queued; recorded <id>')]
        self.assertTrue(-1 not in order and order == sorted(order), order)
        self.assertIn('only after it reads the queue entry back', text)
        self.assertNotIn('recorded before the enqueue', text)
        self.assertNotIn('recorded before the enqueue', M.__doc__)


    def test_r3_r4_the_help_names_the_claim_and_its_attempted_enqueue_and_the_claim_only_read_back(self):
        r = subprocess.run([sys.executable, '-I', str(HERE / 'merge.py'), '--help'], capture_output=True, text=True,
                           timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        text = ' '.join(r.stdout.split())
        self.assertIn("A re-queue's read-back `pending: ...` comes after its claim was recorded and then its enqueue "
                      'attempted, and says so;', text)
        self.assertIn("A re-queue claim's own read-back `pending: ...` (an earlier run's claim counts, or its claim "
                      'is not confirmed as the only one) comes after it posts that claim and tries to delete it '
                      'when an earlier claim reads first; it enqueues nothing. Every other `pending: ...` comes '
                      "before any write, and apart from that claim's own cleanup only a wake that ends neither "
                      '`pending: ...` nor `unknown: ...` deletes later duplicates', text)
        self.assertNotIn('its claim and then its enqueue were written', text)
        self.assertNotIn('comes after two writes', text)

class WizSkillsRoute(unittest.TestCase):
    def route(self):
        text = (HERE.parents[2] / 'docs/agents/fleet.md').read_text()
        section = lambda name: text.split('\n## %s\n' % name, 1)[1].split('\n## ', 1)[0]
        checks = re.findall(r'^\| `([^`]+)` \|', section('CI checks'), re.M)
        found = re.findall(r'`(python3 -I [^`]*merge\.py"? merge [^`]*)`', section('Standing merge rules'))
        self.assertEqual(len(found), 1, "WizSkills' merge rule names no merge.py merge command: %r" % found)
        values = {"<launch-fleet's folder>": str(HERE.parent), '<P>': '7', '<commit>': HEAD,
                  '<checks>': ','.join(checks), '<the APPROVE and the plan approval it relies on>':
                  'APPROVE 1 and plan approval 2', '<N>': '12'}
        command = found[0]
        for name, value in values.items():
            command = command.replace(name, value)
        argv = shlex.split(command)
        self.assertNotRegex(' '.join(argv), r'<[^>]+>', 'a placeholder left unfilled')
        self.assertEqual(argv[3:6], ['merge', SKILLS, '7'])
        return [sys.executable] + argv[1:], text

    def test_an_approved_head_is_enqueued_pinned_and_recorded_only_after_the_read_back(self):
        argv, text = self.route()
        w = World(self, repo=SKILLS, fleet_md=text, comments={'7': []},
                  pr=pr(isMergeQueueEnabled=True, closes=closes((DEST, 12))), others={DEST: {'comments': {'12': []}}})
        root = project(w, PRINTS)
        r = subprocess.run(argv, capture_output=True, text=True, env=w.env, cwd=root, timeout=60)
        receipt = 'launch-fleet: merge queued %s: APPROVE 1 and plan approval 2' % HEAD
        self.assertEqual((r.returncode, r.stdout.strip()), (0, 'queued; recorded 5001'), r.stderr)
        self.assertEqual(w.writes(), [{'enqueue': 'PR_synthetic7', 'head': HEAD}, {'post': 7, 'body': receipt}])
        self.assertEqual((w.bodies(7), w.others[DEST].writes()), ([receipt], []))

    def test_a_pending_enqueue_through_the_documented_route_writes_no_receipt(self):
        argv, text = self.route()
        w = World(self, repo=SKILLS, fleet_md=text, comments={'7': []},
                  pr=pr(isMergeQueueEnabled=True, closes=closes((DEST, 12))),
                  others={DEST: {'comments': {'12': []}}}, faults={'enqueue': 'pending'})
        root = project(w, PRINTS)
        r = subprocess.run(argv, capture_output=True, text=True, env=w.env, cwd=root, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stdout.strip().startswith('pending: '), r.stdout)
        self.assertEqual(w.writes(), [{'enqueue': 'PR_synthetic7', 'head': HEAD}])
        self.assertEqual((w.bodies(7), w.others[DEST].writes()), ([], []))

    def test_before_the_queue_is_on_it_prints_the_fallback_line_and_writes_nothing(self):
        argv, text = self.route()
        fallback = re.search(r'While `merge\.py` prints `([^`]+)`', text)
        self.assertIsNotNone(fallback, "WizSkills' merge rule names no fallback for a repository without the queue")
        w = World(self, repo=SKILLS, fleet_md=text, comments={'7': []},
                  pr=pr(closes=closes((DEST, 12))), others={DEST: {'comments': {'12': []}}})
        root = project(w, PRINTS)
        r = subprocess.run(argv, capture_output=True, text=True, env=w.env, cwd=root, timeout=60)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertTrue(r.stdout.startswith(fallback.group(1) + ';'), r.stdout)
        self.assertEqual((w.writes(), w.others[DEST].writes()), ([], []))


BOT = {'login': 'github-merge-queue'}
QUEUED_AT, REMOVED_AT = '2026-11-22T09:49:14Z', '2026-11-22T10:00:03Z'
ENQUEUED = {'id': 'AE0', 'createdAt': QUEUED_AT, 'enqueuer': {'login': 'openwiz[bot]'}}
CLAIMED = 'launch-fleet: merge re-queue claimed %s: branch_protection_failure at %s' % (HEAD, REMOVED_AT)


def run_of(conclusion, at, name='check'):
    return {'__typename': 'CheckRun', 'name': name, 'status': 'COMPLETED', 'conclusion': conclusion, 'startedAt': at}


class Drops(unittest.TestCase):
    receipt = 'launch-fleet: merge queued %s: APPROVE 1 and plan approval 2' % HEAD

    def merge(self, w):
        return Merge.merge(self, w, '--ticket', 12)

    def world(self, reason='branch_protection_failure', actor=BOT, checks=None, recorded=False, **extra):
        receipt = dict(comment(4000, self.receipt), created_at='2026-11-22T09:49:10Z')
        drop = 'launch-fleet: merge dropped %s: %s at %s' % (HEAD, reason, REMOVED_AT)
        comments = [receipt] + ([comment(4001, drop)] if recorded else [])
        runs = checks if checks is not None else [run_of('CANCELLED', '2026-11-22T09:33:53Z'),
                                                  run_of('SUCCESS', '2026-11-22T09:43:56Z')]
        w = World(self, pr=pr(isMergeQueueEnabled=True, added_at=QUEUED_AT, checks=runs, enqueued=ENQUEUED,
                              removals=[{'createdAt': REMOVED_AT, 'reason': reason, 'actor': actor}]),
                  comments={'7': comments}, **extra)
        project(w, PRINTS)
        return w

    def change(self, w, **pr_changes):
        value = w.load()
        value['pr'].update(pr_changes)
        w.save(value)

    def enqueues(self, w):
        return [x for x in w.writes() if 'enqueue' in x]

    def test_2253_is_recorded_once_waits_while_red_and_goes_back_in_once_when_green(self):
        w = self.world()
        drop = 'launch-fleet: merge dropped %s: branch_protection_failure at %s' % (HEAD, REMOVED_AT)
        self.assertEqual(self.merge(w), (0, 'dropped; recorded 5001'))
        self.assertEqual(w.bodies(7), [self.receipt, drop])
        self.assertEqual(self.merge(w), (0, 'waiting: branch_protection_failure at %s may still stand: '
                                            'check last ran before it' % REMOVED_AT))
        runs = w.load()['pr']['checks'] + [run_of('FAILURE', '2026-11-22T10:05:00Z')]
        self.change(w, checks=runs)
        self.assertEqual(self.merge(w), (0, 'waiting: not green on it: check (FAILURE)'))
        self.assertEqual((w.bodies(7), self.enqueues(w)), ([self.receipt, drop], []))
        self.change(w, checks=runs + [run_of('SUCCESS', '2026-11-22T10:20:00Z')])
        self.assertEqual(self.merge(w), (0, 're-queued; its receipt 4000 still names %s' % HEAD))
        self.assertEqual(self.enqueues(w), [{'enqueue': 'PR_synthetic7', 'head': HEAD}])
        self.assertEqual(w.bodies(7), [self.receipt, drop, CLAIMED])
        self.assertEqual(self.merge(w), (0, 'queued; the queue merges it or lets it go'))
        self.assertEqual(len(self.enqueues(w)), 1)

    def test_a_second_drop_at_the_same_head_blocks_and_never_enqueues_again(self):
        green = [run_of('SUCCESS', '2026-11-22T10:20:00Z')]
        w = self.world(checks=green, recorded=True)
        self.assertEqual(self.merge(w), (0, 're-queued; its receipt 4000 still names %s' % HEAD))
        again = {'createdAt': '2026-11-22T10:40:00Z', 'reason': 'failed_checks', 'actor': BOT}
        self.change(w, isInMergeQueue=False, mergeQueueEntry=None, removals=w.load()['pr']['removals'] + [again])
        self.assertEqual(self.merge(w), (0, 'dropped; recorded 5002'))
        self.assertEqual(w.bodies(7)[-1], 'launch-fleet: merge dropped %s: failed_checks at 2026-11-22T10:40:00Z' % HEAD)
        self.assertEqual(self.merge(w), (1, 'blocked: dropped twice at this head; recorded 5003'))
        self.assertEqual(w.bodies(7)[-1], 'launch-fleet: merge blocked %s: dropped twice at this head' % HEAD)
        self.assertEqual(len(self.enqueues(w)), 1)

    def test_a_drop_right_after_the_re_queue_is_recorded_at_once(self):
        again = {'createdAt': '2026-11-22T10:30:00Z', 'reason': 'failed_checks', 'actor': BOT}
        w = self.world(checks=[run_of('SUCCESS', '2026-11-22T10:20:00Z')], recorded=True, faults={'enqueue': again})
        self.assertEqual(self.merge(w), (0, 'dropped; recorded 5002'))
        self.assertEqual(w.bodies(7)[-1], 'launch-fleet: merge dropped %s: failed_checks at 2026-11-22T10:30:00Z' % HEAD)
        self.assertEqual(self.merge(w), (1, 'blocked: dropped twice at this head; recorded 5003'))
        self.assertEqual(len(self.enqueues(w)), 1)

    def test_app_bot_actor_with_null_enqueuer_is_recognized_in_tied_and_retried(self):
        green = [run_of('SUCCESS', '2026-11-22T09:40:00Z')]
        removal = {'createdAt': REMOVED_AT, 'reason': 'failed_checks', 'actor': BOT}
        bot_actor = {'__typename': 'Bot', 'login': 'openwiz'}

        with self.subTest('tied accepts Bot actor when enqueuer is null'):
            w = World(self, pr=pr(isMergeQueueEnabled=True, checks=green, removals=[removal],
                                  enqueued={'id': 'AE1', 'createdAt': QUEUED_AT, 'enqueuer': None, 'actor': bot_actor}),
                      comments={'7': []})
            project(w, PRINTS)
            self.assertEqual(self.merge(w), (0, 'dropped; recorded 5001'))

        with self.subTest('tied stays pending when both enqueuer and actor are null'):
            w = World(self, pr=pr(isMergeQueueEnabled=True, checks=green, removals=[removal],
                                  enqueued={'id': 'AE1', 'createdAt': QUEUED_AT, 'enqueuer': None, 'actor': None}),
                      comments={'7': []})
            project(w, PRINTS)
            code, out = self.merge(w)
            self.assertEqual(code, 0, out)
            self.assertTrue(out.startswith('pending: '), out)

        with self.subTest('tied does not attribute User actor with app slug or outsider enqueuer to the fleet'):
            for enqueued in (
                {'id': 'AE1', 'createdAt': QUEUED_AT, 'enqueuer': None,
                 'actor': {'__typename': 'User', 'login': 'openwiz'}},
                {'id': 'AE1', 'createdAt': QUEUED_AT, 'enqueuer': {'login': 'someone-else'}, 'actor': bot_actor},
            ):
                w = World(self, pr=pr(isMergeQueueEnabled=True, checks=green, removals=[removal], enqueued=enqueued),
                          comments={'7': []})
                project(w, PRINTS)
                code, out = self.merge(w)
                self.assertEqual((code, out), (0, 'queued; recorded 5001'))

        with self.subTest('retried accepts Bot actor when enqueuer is null'):
            again = {'createdAt': '2026-11-22T10:30:00Z', 'reason': 'failed_checks', 'actor': BOT, 'hidden': True}
            w = self.world(checks=[run_of('SUCCESS', '2026-11-22T10:20:00Z')], recorded=True, faults={'enqueue': again})
            receipt, drop = w.bodies(7)
            self.add(w, comment(4002, drop))
            self.merge(w)
            value = w.load()
            value['comments']['7'][-1]['created_at'] = '2026-11-22T10:24:00Z'
            w.save(value)
            self.change(w, enqueued={'id': 'AE9', 'createdAt': '2026-11-22T10:25:00Z',
                                     'enqueuer': None, 'actor': bot_actor},
                        added_at='2026-11-22T10:25:00Z')
            self.assertEqual(self.merge(w), (0, 'dropped; recorded 5002'))
            self.assertEqual(w.bodies(7), [receipt, drop, CLAIMED,
                                           'launch-fleet: merge dropped %s: failed_checks at 2026-11-22T10:30:00Z' % HEAD])

    def test_a_merge_conflict_or_a_persons_removal_blocks_with_no_enqueue(self):
        for reason, actor, why in [
                ('merge_conflict', BOT, 'merge_conflict needs its builder to merge main in'),
                ('dequeued', {'login': 'synthetic-person'}, 'a person took it out of the queue (dequeued)'),
                ('failed_checks', {'login': 'synthetic-person'}, 'a person took it out of the queue (failed_checks)')]:
            with self.subTest(reason=reason, actor=actor['login']):
                w = self.world(reason, actor, checks=[run_of('SUCCESS', '2026-11-22T10:20:00Z')])
                self.assertEqual(self.merge(w), (0, 'dropped; recorded 5001'))
                self.assertEqual(self.merge(w), (1, 'blocked: %s; recorded 5002' % why))
                self.assertEqual(w.bodies(7)[-1], 'launch-fleet: merge blocked %s: %s' % (HEAD, why))
                self.assertEqual(self.enqueues(w), [])

    def test_an_unreadable_queue_read_writes_nothing_and_enqueues_nothing(self):
        for recorded in (False, True):
            with self.subTest(recorded=recorded):
                w = self.world(checks=[run_of('SUCCESS', '2026-11-22T10:20:00Z')], recorded=recorded,
                               faults={'queue': 'fail'})
                before = w.bodies(7)
                self.assertEqual(self.merge(w), (0, 'pending: the queue facts could not be read; read it again next wake'))
                self.assertEqual((w.bodies(7), w.writes()), (before, []))

    def test_a_drop_record_that_does_not_land_enqueues_nothing_and_is_tried_next_wake(self):
        w = self.world(faults={'post': 'fail'})
        code, out = self.merge(w)
        self.assertEqual(code, 1)
        self.assertTrue(out.startswith('dropped; not recorded (') and out.endswith('; run it again next wake'), out)
        self.assertEqual((w.bodies(7), self.enqueues(w)), ([self.receipt], []))
        self.assertEqual(self.merge(w), (0, 'dropped; recorded 5001'))

    def test_green_reruns_on_the_head_inside_the_queue_window_never_re_queue_it(self):
        runs = [run_of('CANCELLED', '2026-11-22T09:55:00Z'), run_of('SUCCESS', '2026-11-22T09:56:00Z')]
        w = self.world('failed_checks', checks=runs, recorded=True)
        code, out = self.merge(w)
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith('waiting: '), out)
        self.assertIn('ran again after the removal', out)
        self.assertEqual((self.enqueues(w), len(w.bodies(7))), ([], 2))

    def test_a_drop_right_after_the_first_enqueue_is_recorded_from_an_empty_history(self):
        again = {'createdAt': '2026-11-22T09:50:00Z', 'reason': 'failed_checks', 'actor': BOT, 'addedAt': QUEUED_AT}
        w = World(self, pr=pr(isMergeQueueEnabled=True, checks=[run_of('SUCCESS', '2026-11-22T09:40:00Z')]),
                  comments={'7': []}, faults={'enqueue': again})
        project(w, PRINTS)
        drop = 'launch-fleet: merge dropped %s: failed_checks at 2026-11-22T09:50:00Z' % HEAD
        self.assertEqual(self.merge(w), (0, 'dropped; recorded 5001'))
        self.assertEqual(w.bodies(7), [drop])
        self.assertEqual(self.merge(w), (0, 'waiting: failed_checks at 2026-11-22T09:50:00Z may still stand: '
                                            'check last ran before it'))
        self.assertEqual((w.bodies(7), len(self.enqueues(w))), ([drop], 1))

    def test_a_receipted_head_out_of_the_queue_before_its_removal_reads_is_pending(self):
        w = self.world(checks=[run_of('SUCCESS', '2026-11-22T09:43:56Z')])
        self.change(w, removals=[])
        code, out = self.merge(w)
        self.assertEqual(code, 0, out)
        self.assertTrue(out.startswith('pending: ') and 'no removal after its receipt' in out, out)
        self.assertEqual((w.bodies(7), w.writes()), ([self.receipt], []))

    def test_an_unreadable_or_inconsistent_queue_flag_is_pending_and_records_nothing(self):
        for name, changes in {'unreadable flag': dict(isInMergeQueue=None),
                              'queued at another head': dict(isInMergeQueue=True,
                                                             mergeQueueEntry={'headCommit': {'oid': OTHER}}),
                              'unreadable queue setting': dict(isMergeQueueEnabled=None)}.items():
            with self.subTest(name):
                w = self.world()
                self.change(w, **changes)
                code, out = self.merge(w)
                self.assertEqual(code, 0, out)
                self.assertTrue(out.startswith('pending: '), out)
                self.assertEqual((w.bodies(7), w.writes()), ([self.receipt], []))

    def test_an_exact_head_removal_whose_enqueue_does_not_read_yet_stays_pending(self):
        green = [run_of('SUCCESS', '2026-11-22T09:40:00Z')]
        removal = {'createdAt': REMOVED_AT, 'reason': 'failed_checks', 'actor': BOT}
        for name, enqueued in {'no enqueue reads': None,
                               'enqueued again after it': {'id': 'AE1', 'createdAt': '2026-11-22T10:05:00Z',
                                                           'enqueuer': {'login': 'openwiz[bot]'}},
                               'no enqueuer reads': {'id': 'AE1', 'createdAt': QUEUED_AT, 'enqueuer': None}}.items():
            with self.subTest(name):
                w = World(self, pr=pr(isMergeQueueEnabled=True, checks=green, removals=[removal], enqueued=enqueued),
                          comments={'7': []})
                project(w, PRINTS)
                code, out = self.merge(w)
                self.assertEqual(code, 0, out)
                self.assertTrue(out.startswith('pending: '), out)
                self.assertEqual((w.bodies(7), w.writes()), ([], []))
        hidden = dict(removal, createdAt='2026-11-22T09:50:00Z', hidden=True)
        w = World(self, pr=pr(isMergeQueueEnabled=True, checks=green), comments={'7': []}, faults={'enqueue': hidden})
        project(w, PRINTS)
        for _ in range(2):
            code, out = self.merge(w)
            self.assertEqual(code, 0, out)
            self.assertTrue(out.startswith('pending: '), out)
            self.assertEqual((w.bodies(7), len(self.enqueues(w))), ([], 1))
        self.change(w, added_at=QUEUED_AT, enqueued={'id': 'AE1', 'createdAt': QUEUED_AT,
                                                     'enqueuer': {'login': 'openwiz[bot]'}})
        self.assertEqual(self.merge(w), (0, 'dropped; recorded 5001'))
        self.assertEqual(len(self.enqueues(w)), 1)

    def test_queue_facts_that_disagree_are_pending_on_the_first_read_and_the_read_back(self):
        green = [run_of('SUCCESS', '2026-11-22T09:40:00Z')]
        entry = {'headCommit': {'oid': HEAD}}
        for name, changes in {'queued with the queue off': dict(isInMergeQueue=True, mergeQueueEntry=entry,
                                                                isMergeQueueEnabled=False),
                              'queued with the queue setting unread': dict(isInMergeQueue=True, mergeQueueEntry=entry,
                                                                           isMergeQueueEnabled=None),
                              'out of the queue with an entry': dict(mergeQueueEntry=entry)}.items():
            with self.subTest(name):
                w = World(self, pr=pr(**dict(dict(isMergeQueueEnabled=True, checks=green), **changes)),
                          comments={'7': []})
                project(w, PRINTS)
                code, out = self.merge(w)
                self.assertEqual(code, 0, out)
                self.assertTrue(out.startswith('pending: '), out)
                self.assertEqual((w.bodies(7), w.writes()), ([], []))
        for name, w in {'first enqueue': World(self, pr=pr(isMergeQueueEnabled=True, checks=green), comments={'7': []},
                                               faults={'enqueue': 'half'}),
                        're-queue': self.world(checks=[run_of('SUCCESS', '2026-11-22T10:20:00Z')], recorded=True,
                                               faults={'enqueue': 'half'})}.items():
            with self.subTest(name):
                if not (w.dir / 'project').exists():
                    project(w, PRINTS)
                before = w.bodies(7)
                code, out = self.merge(w)
                self.assertEqual(code, 0, out)
                self.assertTrue(out.startswith('pending: '), out)
                self.assertEqual(len(self.enqueues(w)), 1)
                self.assertFalse([b for b in w.bodies(7) if b not in before and not b.startswith(CLAIMED)])

    def test_a_claimed_re_queue_is_spent_and_unconfirmed_it_waits_for_a_person(self):
        w = self.world(checks=[run_of('SUCCESS', '2026-11-22T10:20:00Z')], recorded=True, faults={'enqueue': 'pending'})
        drop = w.bodies(7)[1]
        code, out = self.merge(w)
        self.assertEqual(code, 0, out)
        self.assertTrue(out.startswith('pending: '), out)
        self.assertEqual((w.bodies(7), len(self.enqueues(w))), ([self.receipt, drop, CLAIMED], 1))
        self.assertEqual(self.merge(w), (1, 'blocked: re-queue claimed but not confirmed; recorded 5002'))
        self.assertEqual(w.bodies(7)[-1], 'launch-fleet: merge blocked %s: re-queue claimed but not confirmed' % HEAD)
        self.assertEqual(len(self.enqueues(w)), 1)

    def test_a_claim_is_never_acted_on_twice_however_old_it_is(self):
        green = [run_of('SUCCESS', '2026-11-22T10:20:00Z')]
        w = self.world(checks=green, recorded=True)
        w.update(comments={'7': w.load()['comments']['7'] + [dict(comment(4002, CLAIMED), created_at='2026-11-01T00:00:00Z')]})
        self.assertEqual(self.merge(w), (1, 'blocked: re-queue claimed but not confirmed; recorded 5001'))
        self.assertEqual(self.enqueues(w), [])
        w = self.world(checks=green, recorded=True)
        w.update(comments={'7': w.load()['comments']['7'] + [comment(4002, CLAIMED)]})
        self.change(w, added_at='2026-11-22T10:25:00Z', enqueued={'id': 'AE1', 'createdAt': '2026-11-22T10:25:00Z',
                                                                  'enqueuer': {'login': 'openwiz[bot]'}})
        code, out = self.merge(w)
        self.assertEqual(code, 0, out)
        self.assertTrue(out.startswith('pending: '), out)
        self.assertEqual(w.writes(), [])
        again = {'createdAt': '2026-11-22T10:40:00Z', 'reason': 'failed_checks', 'actor': BOT}
        self.change(w, removals=w.load()['pr']['removals'] + [again])
        self.assertEqual(self.merge(w), (0, 'dropped; recorded 5001'))
        self.assertEqual(self.merge(w), (1, 'blocked: dropped twice at this head; recorded 5002'))
        self.assertEqual(self.enqueues(w), [])

    def test_two_runners_claiming_at_once_act_only_on_the_earliest_claim(self):
        w = self.world(checks=[run_of('SUCCESS', '2026-11-22T10:20:00Z')], recorded=True, faults={'twin': CLAIMED})
        drop = w.bodies(7)[1]
        code, out = self.merge(w)
        self.assertEqual(code, 0, out)
        self.assertTrue(out.startswith('pending: ') and '5001' in out, out)
        self.assertEqual((w.bodies(7), self.enqueues(w)), ([self.receipt, drop, CLAIMED], []))
        self.assertIn({'delete': 5002}, w.writes())
        self.assertEqual([c['id'] for c in w.load()['comments']['7']], [4000, 4001, 5001])

    def test_a_claim_that_does_not_land_enqueues_nothing(self):
        w = self.world(checks=[run_of('SUCCESS', '2026-11-22T10:20:00Z')], recorded=True, faults={'post': 'fail'})
        code, out = self.merge(w)
        self.assertEqual(code, 1, out)
        self.assertTrue(out.startswith('not re-queued: its re-queue claim was not recorded'), out)
        self.assertEqual(self.enqueues(w), [])

    def test_every_wake_reconciles_duplicate_records_and_retries_a_refused_delete(self):
        w = self.world(recorded=True, faults={'delete': 'fail'})
        receipt, drop = w.bodies(7)
        w.update(comments={'7': w.load()['comments']['7'] + [comment(4002, receipt), comment(4003, drop),
                                                             comment(4004, CLAIMED), comment(4005, CLAIMED)]})
        waiting = (0, 'waiting: branch_protection_failure at %s may still stand: check last ran before it' % REMOVED_AT)
        self.assertEqual(self.merge(w), waiting)
        self.assertEqual([c['id'] for c in w.load()['comments']['7']], [4000, 4001, 4002, 4004])
        self.assertEqual(self.merge(w), waiting)
        self.assertEqual([c['id'] for c in w.load()['comments']['7']], [4000, 4001, 4004])
        self.assertEqual(w.writes(), [{'delete': 4003}, {'delete': 4005}, {'delete': 4002}])
        self.assertEqual(w.bodies(7), [receipt, drop, CLAIMED])
        q = World(self, pr=pr(isMergeQueueEnabled=True, isInMergeQueue=True, mergeQueueEntry={'headCommit': {'oid': HEAD}}),
                  comments={'7': [comment(4000, receipt), comment(4002, receipt)]}, faults={'delete': 'fail'})
        project(q, PRINTS)
        for _ in range(2):
            self.assertEqual(self.merge(q), (0, 'queued; the queue merges it or lets it go'))
        self.assertEqual((q.writes(), q.bodies(7)), ([{'delete': 4002}], [receipt]))

    def test_a_re_queue_rechecks_the_late_look_first(self):
        w = self.world(checks=[run_of('SUCCESS', '2026-11-22T10:20:00Z')], recorded=True, tickets=ticket(VISIBLE))
        self.assertEqual(self.merge(w), (1, 'held: ask-due: post the evidence ask on %s#40 with merge.py ask' % REPO))
        self.assertEqual(self.enqueues(w), [])
        w.update(comments=dict(w.load()['comments'], **{'40': []}), faults={'read_of': '40'})
        code, out = self.merge(w)
        self.assertEqual(code, 1, out)
        self.assertTrue(out.startswith('unknown: '), out)
        self.assertEqual((self.enqueues(w), len(w.bodies(7))), ([], 2))

    def add(self, w, *items):
        w.update(comments={'7': w.load()['comments']['7'] + list(items)})

    def test_r1_records_never_override_an_exact_head_removal_whose_enqueue_does_not_read(self):
        drop = 'launch-fleet: merge dropped %s: branch_protection_failure at %s' % (HEAD, REMOVED_AT)
        for name, recorded, extra in [('receipt', False, []), ('receipt and drop record', True, []),
                                      ('receipt, drop record and claim', True, [comment(4002, CLAIMED)]),
                                      ('receipt and a duplicate drop record', True, [comment(4002, drop)])]:
            with self.subTest(name):
                w = self.world(checks=[run_of('SUCCESS', '2026-11-22T10:20:00Z')], recorded=recorded)
                self.add(w, *extra)
                self.change(w, enqueued=None)
                before = w.bodies(7)
                code, out = self.merge(w)
                self.assertEqual(code, 0, out)
                self.assertTrue(out.startswith('pending: ') and 'the enqueue it left does not read yet' in out, out)
                self.assertEqual((w.bodies(7), w.writes()), (before, []))

    def test_r2_a_refused_re_queue_whose_read_back_is_pending_returns_pending(self):
        w = self.world(checks=[run_of('SUCCESS', '2026-11-22T10:20:00Z')], recorded=True, faults={'enqueue': 'half lost'})
        drop = w.bodies(7)[1]
        code, out = self.merge(w)
        self.assertEqual((code, out.split(' (')[0]), (0, 'pending: its queue facts disagree'), out)
        self.assertEqual((w.bodies(7), len(self.enqueues(w))), ([self.receipt, drop, CLAIMED], 1))

    def test_r6_a_wake_that_ends_pending_deletes_no_duplicate(self):
        w = self.world(recorded=True, faults={'queue': 'fail'})
        receipt, drop = w.bodies(7)
        self.add(w, comment(4002, drop))
        self.assertEqual(self.merge(w), (0, 'pending: the queue facts could not be read; read it again next wake'))
        self.assertEqual(([c['id'] for c in w.load()['comments']['7']], w.writes()), ([4000, 4001, 4002], []))
        self.assertEqual(self.merge(w), (0, 'waiting: branch_protection_failure at %s may still stand: '
                                            'check last ran before it' % REMOVED_AT))
        self.assertEqual((w.bodies(7), w.writes()), ([receipt, drop], [{'delete': 4002}]))

    def test_r1_a_drop_is_recorded_only_once_its_retry_enqueue_reads(self):
        again = {'createdAt': '2026-11-22T10:30:00Z', 'reason': 'failed_checks', 'actor': BOT, 'hidden': True}
        w = self.world(checks=[run_of('SUCCESS', '2026-11-22T10:20:00Z')], recorded=True, faults={'enqueue': again})
        receipt, drop = w.bodies(7)
        self.add(w, comment(4002, drop))
        code, out = self.merge(w)
        self.assertEqual((code, out), (0, 'pending: its removal at 2026-11-22T10:30:00Z does not read as its '
                                          're-queue yet; its claim was recorded and then its enqueue attempted, so '
                                          'its one re-queue is spent, and nothing more is written until it reads, '
                                          'so read it again next wake'))
        self.assertEqual(w.writes(), [{'post': 7, 'body': CLAIMED}, {'enqueue': 'PR_synthetic7', 'head': HEAD}])
        self.assertEqual([c['id'] for c in w.load()['comments']['7']], [4000, 4001, 4002, 5001])
        value = w.load()
        value['comments']['7'][-1]['created_at'] = '2026-11-22T10:24:00Z'
        w.save(value)
        code, out = self.merge(w)
        self.assertEqual((code, out), (0, 'pending: its removal at 2026-11-22T10:30:00Z does not read as a re-queue '
                                          'after its claim yet; nothing was written, so read it again next wake'))
        self.assertEqual(len(w.writes()), 2)
        self.change(w, enqueued={'id': 'AE9', 'createdAt': '2026-11-22T10:25:00Z', 'enqueuer': {'login': 'openwiz[bot]'}},
                    added_at='2026-11-22T10:25:00Z')
        self.assertEqual(self.merge(w), (0, 'dropped; recorded 5002'))
        self.assertEqual(w.bodies(7), [receipt, drop, CLAIMED,
                                       'launch-fleet: merge dropped %s: failed_checks at 2026-11-22T10:30:00Z' % HEAD])
        self.assertEqual(w.writes()[-1], {'delete': 4002})
        self.assertEqual(self.merge(w), (1, 'blocked: dropped twice at this head; recorded 5003'))
        self.assertEqual(len(self.enqueues(w)), 1)

    def test_r2_a_retry_transport_error_with_an_unreadable_verdict_is_pending_and_keeps_the_records(self):
        w = self.world(checks=[run_of('SUCCESS', '2026-11-22T10:20:00Z')], recorded=True, faults={'enqueue': 'blind'})
        receipt, drop = w.bodies(7)
        self.add(w, comment(4002, drop))
        code, out = self.merge(w)
        self.assertEqual((code, out), (0, 'pending: the queue facts could not be read; its claim was recorded and then '
                                          'its enqueue attempted, so its one re-queue is spent, and nothing more is '
                                          'written until it reads, so read it again next wake'))
        self.assertEqual(w.writes(), [{'post': 7, 'body': CLAIMED}, {'enqueue': 'PR_synthetic7', 'head': HEAD}])
        self.assertEqual([c['id'] for c in w.load()['comments']['7']], [4000, 4001, 4002, 5001])

    def test_a_recorded_cooldown_refuses_a_duplicate_receipt_delete_without_writing(self):
        entry = {'headCommit': {'oid': HEAD}}
        q = World(self, pr=pr(isMergeQueueEnabled=True, isInMergeQueue=True, mergeQueueEntry=entry),
                  comments={'7': [comment(4000, self.receipt), comment(4002, self.receipt)]})
        project(stubbed(q), PRINTS)
        T.seed(q, T.full([], until=int(time.time()) + 3600))
        self.assertEqual(self.merge(q), (0, 'queued; the queue merges it or lets it go'))
        self.assertEqual((q.writes(), q.bodies(7)), ([], [self.receipt, self.receipt]))
        T.seed(q, T.full([]))
        self.assertEqual(self.merge(q), (0, 'queued; the queue merges it or lets it go'))
        self.assertEqual((q.writes(), q.bodies(7)), ([{'delete': 4002}], [self.receipt]))

    def test_r3_a_blind_retry_enqueue_says_the_claim_was_recorded_and_the_enqueue_attempted(self):
        w = stubbed(self.world(checks=[run_of('SUCCESS', '2026-11-22T10:20:00Z')], recorded=True,
                               faults={'enqueue': 'blind'}))
        self.add(w, comment(4002, w.bodies(7)[1]))
        code, out = self.merge(w)
        self.assertEqual((code, out), (0, 'pending: the queue facts could not be read; its claim was recorded and then '
                                          'its enqueue attempted, so its one re-queue is spent, and nothing more is '
                                          'written until it reads, so read it again next wake'))
        self.assertEqual(w.writes(), [{'post': 7, 'body': CLAIMED}, {'enqueue': 'PR_synthetic7', 'head': HEAD}])

    def pending_templates_merge_returns(self):
        found = set()
        for node in ast.walk(ast.parse((HERE / 'merge.py').read_text())):
            value = node.value if isinstance(node, ast.Return) else None
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                text = value.value
            elif isinstance(value, ast.JoinedStr):
                text = ''.join(v.value if isinstance(v, ast.Constant) else '{}' for v in value.values)
            else:
                continue
            if text.startswith('pending: '):
                found.add(text)
        return found

    def test_every_pending_exit_comes_before_any_write(self):
        green = [run_of('SUCCESS', '2026-11-22T10:20:00Z')]
        drop = 'launch-fleet: merge dropped %s: branch_protection_failure at %s' % (HEAD, REMOVED_AT)
        entry = {'headCommit': {'oid': HEAD}}
        removal = {'createdAt': REMOVED_AT, 'reason': 'branch_protection_failure', 'actor': BOT}

        def fresh(**changes):
            faults = changes.pop('faults', {})
            w = World(self, pr=pr(**dict(dict(isMergeQueueEnabled=True, checks=green), **changes)),
                      comments={'7': []}, faults=faults)
            project(w, PRINTS)
            return w

        def records(changes=None, extra=(), recorded=True, **world):
            w = self.world(checks=green, recorded=recorded, **world)
            self.add(w, comment(4005, drop if recorded else self.receipt), *extra)
            self.change(w, **(changes or {}))
            return w

        def stray_drop():
            w = self.world(checks=green)
            self.add(w, dict(comment(4001, drop), id='4001'))
            return w

        def unrecorded_enqueue():
            w = self.world(checks=green, recorded=True)
            w.update(comments={'7': [comment(4001, CLAIMED), comment(4005, CLAIMED)]})
            self.change(w, enqueued=dict(ENQUEUED, enqueuer={'login': 'synthetic-person'}))
            return w

        def claimed_before_its_enqueue_reads():
            w = records(dict(removals=[removal, again]))
            self.add(w, dict(comment(4006, CLAIMED), created_at='2026-11-22T10:24:00Z'))
            return w

        again = {'createdAt': '2026-11-22T10:30:00Z', 'reason': 'failed_checks', 'actor': BOT}
        written = 'pending: {}; {}, and nothing more is written until it reads, so read it again next wake'
        disagree = ('pending: its queue facts disagree (in the merge queue: {}, merge queue on: {}, queue entry: {}); '
                    'nothing was written, so read it again next wake')
        unread = ('pending: {} left the merge queue at {}, and the enqueue it left does not read yet; '
                  'nothing was written, so read it again next wake')
        cases = [
            (disagree, 'first read, no records', lambda: fresh(mergeQueueEntry=entry), (), None),
            (disagree, 'first read, duplicate records', lambda: records(dict(mergeQueueEntry=entry)), (), None),
            (written, 'first enqueue read back', lambda: fresh(faults={'enqueue': 'half'}), (), 'enqueue'),
            (written, 'refused re-queue read back', lambda: records(faults={'enqueue': 'half lost'}), (), 'enqueue'),
            (written, 'R1: re-queue read back, a removal its enqueue does not explain',
             lambda: records(faults={'enqueue': dict(again, hidden=True)}), (), 'enqueue'),
            ('pending: its removal at {} does not read as a re-queue after its claim yet; nothing was written, '
             'so read it again next wake', 'R1: a later wake, claimed after the enqueue that reads',
             claimed_before_its_enqueue_reads, (), None),
            (written, 'R2: re-queue transport error, queue verdict unreadable',
             lambda: records(faults={'enqueue': 'blind'}), (), 'enqueue'),
            ('pending: the commit that last left the merge queue does not read; nothing was written, '
             'so read it again next wake', 'unreadable removed commit',
             lambda: fresh(removals=[dict(removal, beforeCommit={'oid': None})]), (), None),
            ('pending: an earlier commit that left the merge queue does not read; nothing was written, '
             'so read it again next wake', 'unreadable earlier removed commit',
             lambda: fresh(removals=[
                 {'createdAt': '2026-11-22T09:55:00Z', 'reason': 'failed_checks', 'actor': BOT,
                  'beforeCommit': {'oid': HEAD, 'parents': {'nodes': [None]}}},
                 dict(removal, beforeCommit={'oid': OTHER})]), (), None),
            (unread, 'receipt, drop record, claim and duplicate',
             lambda: records(dict(enqueued=None), [comment(4006, CLAIMED)]), (), None),
            (written, 'first enqueue read back, its removal before its enqueue reads',
             lambda: fresh(faults={'enqueue': dict(removal, hidden=True)}), (),
             'enqueue'),
            ('pending: its removal at {} does not read on the pull request yet; read it again next wake',
             'removal not on the timeline',
             lambda: records(dict(removals=[dict(removal, timeline=False)]), recorded=False), (), None),
            ('pending: its removal at {} took {} out of the queue, not {}; read it again next wake',
             'removal of another commit',
             lambda: records(dict(removals=[dict(removal, beforeCommit={'oid': OTHER})]), recorded=False), (), None),
            ('pending: its drop record does not read yet; read it again next wake', 'drop record id unread',
             stray_drop, (), None),
            ('pending: its claim {} was not confirmed as the only one ({}); nothing was enqueued', 'twin undeletable',
             lambda: records(faults={'twin': CLAIMED, 'delete': 'fail'}), (), 'claim'),
            ('pending: an earlier run claimed its one re-queue in {}; this run enqueued nothing', 'twin claim',
             lambda: records(faults={'twin': CLAIMED}), (), 'claim'),
            ('pending: {}; read it again next wake', 'queue facts unreadable', lambda: records(faults={'queue': 'fail'}),
             (), None),
            ('pending: the queue reads {}; read it again next wake', 'enqueued by a person', unrecorded_enqueue, (),
             None),
            (written, 'accepted re-queue', lambda: records(faults={'enqueue': 'pending'}), (), 'enqueue'),
            ('pending: {}; nothing was recorded, so read it again next wake', 'first enqueue, queue unreadable',
             lambda: fresh(faults={'enqueue': 'pending', 'queue': 'fail'}), (), 'enqueue'),
            ('pending: the merge command succeeded but it still reads open; read it again next wake',
             'base-rule merge', lambda: fresh(isMergeQueueEnabled=False, faults={'merge': 'pending'}),
             ('--base-rule-checked',), 'merge'),
        ]
        self.assertEqual(self.pending_templates_merge_returns(), {template for template, *_ in cases})
        for template, name, build, flags, mutation in cases:
            with self.subTest(name, template=template):
                w = build()
                before = w.bodies(7)
                code, out = Merge.merge(self, w, '--ticket', 12, *flags)
                pattern = '.+'.join(re.escape(part) for part in template.split('{}'))
                self.assertEqual(code, 0, out)
                self.assertRegex(out, '^' + pattern + '$')
                writes = w.writes()
                if mutation is None:
                    self.assertEqual((w.bodies(7), writes), (before, []))
                    continue
                claims = [x for x in writes if x.get('body') == CLAIMED]
                self.assertEqual(writes[:len(claims)], claims, 'its claim is the first write')
                if template == written:
                    told = ('its claim was recorded and then its enqueue attempted, so its one re-queue is spent'
                            if claims else 'its enqueue was sent')
                    self.assertIn('; %s, and nothing more is written' % told, out)
                rest = writes[len(claims):]
                if mutation == 'claim':
                    self.assertEqual(len(claims), 1)
                    self.assertTrue(all('delete' in x for x in rest), rest)
                    self.assertGreater(min([x['delete'] for x in rest] or [10 ** 9]), 5000)
                else:
                    self.assertEqual([next(iter(x)) for x in rest], [mutation], 'the mutation is the last write')
                self.assertFalse([b for b in w.bodies(7) if b not in before and b != CLAIMED])

    def side_by_side(self, w):
        runs = []
        for i in range(2):
            env = dict(w.env, FAKE_RACE='7', TMPDIR=str(w.dir / ('machine%d' % i)))
            Path(env['TMPDIR']).mkdir()
            runs.append(subprocess.Popen([sys.executable, '-I', str(HERE / 'merge.py'), 'merge', REPO, '7', HEAD,
                                          'check', 'APPROVE 1 and plan approval 2', '--ticket', '12'],
                                         stdout=subprocess.PIPE, text=True, env=env, cwd=w.dir / 'project'))
        return sorted(r.communicate(timeout=90)[0].strip() for r in runs)

    def test_two_overlapping_wakes_post_one_drop_record_and_one_queue_receipt(self):
        w = self.world()
        drop = 'launch-fleet: merge dropped %s: branch_protection_failure at %s' % (HEAD, REMOVED_AT)
        self.assertEqual(self.side_by_side(w), ['dropped; recorded 5001'] * 2)
        self.assertEqual(w.bodies(7), [self.receipt, drop])
        q = World(self, pr=pr(isMergeQueueEnabled=True, isInMergeQueue=True, mergeQueueEntry={'headCommit': {'oid': HEAD}}),
                  comments={'7': []})
        project(q, PRINTS)
        self.assertEqual(self.side_by_side(q), ['queued; recorded 5001'] * 2)
        self.assertEqual(q.bodies(7), [self.receipt])

    def test_a_second_wake_on_the_same_machine_waits_for_the_first(self):
        import fcntl
        w = self.world()
        path = Path(w.env['TMPDIR']) / ('openwiz-merge-%s-7.lock' % REPO.replace('/', '-'))
        with open(path, 'a') as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            run = subprocess.Popen([sys.executable, '-I', str(HERE / 'merge.py'), 'merge', REPO, '7', HEAD, 'check',
                                    'APPROVE 1 and plan approval 2', '--ticket', '12'],
                                   stdout=subprocess.PIPE, text=True, env=w.env, cwd=w.dir / 'project')
            try:
                run.wait(timeout=3)
            except subprocess.TimeoutExpired:
                pass
            self.assertIsNone(run.poll())
            self.assertEqual(w.writes(), [])
        self.assertEqual(run.communicate(timeout=60)[0].strip(), 'dropped; recorded 5001')

    def test_a_refused_requeue_on_a_conflicting_pr_is_blocked_as_conflicting(self):
        w = self.world(checks=[run_of('SUCCESS', '2026-11-22T10:20:00Z')], recorded=True, faults={'enqueue': 'fail'})
        self.change(w, mergeable='CONFLICTING')
        self.assertEqual(self.merge(w), (1, 'blocked: not mergeable: CONFLICTING; recorded 5002'))
        blocked = 'launch-fleet: merge blocked %s: not mergeable: CONFLICTING' % HEAD
        self.assertEqual(w.bodies(7)[-2:], [CLAIMED, blocked])
        self.assertEqual(self.enqueues(w), [{'enqueue': 'PR_synthetic7', 'head': HEAD}])

    def test_3131_null_before_commit_removal_requeues_newer_approved_head(self):
        green = [run_of('SUCCESS', '2026-11-22T10:10:00Z')]
        approve = dict(comment(4010, 'VERDICT: APPROVE at %s\n\nNext: none open.' % HEAD),
                       created_at='2026-11-22T10:15:00Z')
        null_removal = {'createdAt': REMOVED_AT, 'reason': 'merge_conflict', 'actor': BOT, 'beforeCommit': None}
        pending = ('pending: the commit that last left the merge queue does not read; nothing was written, '
                   'so read it again next wake')
        for name, removals in [
                ('null beforeCommit', [null_removal]),
                ('null beforeCommit.oid', [dict(null_removal, beforeCommit={'oid': None})]),
                ('earlier other-head removal then null removal',
                 [{'createdAt': '2026-11-22T09:55:00Z', 'reason': 'failed_checks', 'actor': BOT,
                   'beforeCommit': {'oid': OTHER}}, null_removal])]:
            with self.subTest(case=name):
                w = World(self, pr=pr(isMergeQueueEnabled=True, checks=green, removals=removals),
                          comments={'7': [approve]})
                project(w, PRINTS)
                self.assertEqual(self.merge(w), (0, 'queued; recorded 5001'))
                self.assertEqual(w.writes(), [{'enqueue': 'PR_synthetic7', 'head': HEAD},
                                              {'post': 7, 'body': self.receipt}])
                self.assertEqual(w.bodies(7), [approve['body'], self.receipt])
        for name, removals, comments in [
                ('older approval', [null_removal],
                 [dict(comment(4010, 'VERDICT: APPROVE at ' + HEAD), created_at='2026-11-22T09:50:00Z')]),
                ('same-second approval', [null_removal],
                 [dict(comment(4010, 'VERDICT: APPROVE at ' + HEAD), created_at=REMOVED_AT)]),
                ('outsider approval', [null_removal],
                 [dict(comment(4010, 'VERDICT: APPROVE at ' + HEAD, login='someone-else'),
                       created_at='2026-11-22T10:15:00Z')]),
                ('approval at another head', [null_removal],
                 [dict(comment(4010, 'VERDICT: APPROVE at ' + OTHER), created_at='2026-11-22T10:15:00Z')]),
                ('newer changes after approval', [null_removal],
                 [approve, dict(comment(4011, 'VERDICT: CHANGES at ' + HEAD), created_at='2026-11-22T10:16:00Z')]),
                ('earlier removal named this head',
                 [{'createdAt': '2026-11-22T09:55:00Z', 'reason': 'failed_checks', 'actor': BOT,
                   'beforeCommit': {'oid': HEAD}}, null_removal],
                 [approve]),
                ('malformed non-null oid', [dict(null_removal, beforeCommit={'oid': 'not-a-sha'})], [approve])]:
            with self.subTest(refused=name):
                w = World(self, pr=pr(isMergeQueueEnabled=True, checks=green, removals=removals),
                          comments={'7': comments})
                project(w, PRINTS)
                self.assertEqual(self.merge(w), (0, pending))
                self.assertEqual(w.writes(), [])
        w = World(self, pr=pr(isMergeQueueEnabled=True, checks=green, removals=[null_removal]),
                  comments={'7': [dict(comment(4000, self.receipt), created_at='2026-11-22T09:49:10Z'), approve]})
        project(w, PRINTS)
        self.assertEqual(self.merge(w), (1, 'unknown: the commit that left the merge queue could not be read; '
                                            'nothing was enqueued or recorded, so run it again next wake'))
        self.assertEqual(w.writes(), [])

    def test_4823_merge_group_before_commit_matches_second_parent(self):
        base = '1' * 40
        combined = 'c' * 40
        old_combined = 'd' * 40
        green = [run_of('SUCCESS', '2026-11-22T09:45:00Z')]
        enqueued = {'id': 'ATMQE_syn1', 'createdAt': '2026-11-22T09:50:00Z',
                    'enqueuer': {'login': 'openwiz[bot]'},
                    'actor': {'__typename': 'Bot', 'login': 'openwiz'}}
        merge_commit = {'oid': combined, 'parents': {'nodes': [{'oid': base}, {'oid': HEAD}]}}
        old_merge_commit = {'oid': old_combined, 'parents': {'nodes': [{'oid': base}, {'oid': OTHER}]}}
        base_only_commit = {'oid': old_combined, 'parents': {'nodes': [{'oid': HEAD}, {'oid': OTHER}]}}
        drop = {'createdAt': REMOVED_AT, 'reason': 'failed_checks', 'actor': BOT, 'beforeCommit': merge_commit}
        expected_drop = f'launch-fleet: merge dropped {HEAD}: failed_checks at {REMOVED_AT}'

        with self.subTest('receipted removal matches merge-group second parent'):
            w = World(self, pr=pr(isMergeQueueEnabled=True, checks=green, enqueued=enqueued, removals=[drop]),
                      comments={'7': [dict(comment(4000, self.receipt), created_at='2026-11-22T09:50:10Z')]})
            project(w, PRINTS)
            self.assertEqual(self.merge(w), (0, 'dropped; recorded 5001'))
            self.assertEqual(w.writes(), [{'post': 7, 'body': expected_drop}])

        with self.subTest('untied removal without receipt matches merge-group second parent'):
            w = World(self, pr=pr(isMergeQueueEnabled=True, checks=green, enqueued=enqueued, removals=[drop]))
            project(w, PRINTS)
            self.assertEqual(self.merge(w), (0, 'dropped; recorded 5001'))
            self.assertEqual(w.writes(), [{'post': 7, 'body': expected_drop}])

        with self.subTest('direct two-parent PR head still matches by oid'):
            direct = dict(drop, beforeCommit={'oid': HEAD, 'parents': {'nodes': [{'oid': OTHER}, {'oid': base}]}})
            w = World(self, pr=pr(isMergeQueueEnabled=True, checks=green, enqueued=enqueued, removals=[direct]),
                      comments={'7': [dict(comment(4000, self.receipt), created_at='2026-11-22T09:50:10Z')]})
            project(w, PRINTS)
            self.assertEqual(self.merge(w), (0, 'dropped; recorded 5001'))
            self.assertEqual(w.writes(), [{'post': 7, 'body': expected_drop}])

        with self.subTest('older head merge-group removal does not block newer head'):
            old_drop = dict(drop, beforeCommit=old_merge_commit)
            w = World(self, pr=pr(isMergeQueueEnabled=True, checks=green, enqueued=enqueued, removals=[old_drop]))
            project(w, PRINTS)
            self.assertEqual(self.merge(w), (0, 'queued; recorded 5001'))
            self.assertEqual(w.writes(), [{'enqueue': 'PR_synthetic7', 'head': HEAD},
                                          {'post': 7, 'body': self.receipt}])

        with self.subTest('first-parent match alone does not count as this head'):
            base_drop = dict(drop, beforeCommit=base_only_commit)
            w = World(self, pr=pr(isMergeQueueEnabled=True, checks=green, enqueued=enqueued, removals=[base_drop]),
                      comments={'7': [dict(comment(4000, self.receipt), created_at='2026-11-22T09:50:10Z')]})
            project(w, PRINTS)
            self.assertEqual(
                self.merge(w),
                (0, f'pending: its removal at {REMOVED_AT} took {old_combined} out of the queue, not {HEAD}; '
                    'read it again next wake'))
            self.assertEqual(w.writes(), [])

        with self.subTest('null beforeCommit guard refuses when earlier merge-group removal named this head'):
            approve = dict(comment(4010, f'VERDICT: APPROVE at {HEAD}\n\nNext: none open.'),
                           created_at='2026-11-22T10:15:00Z')
            null_removal = {'createdAt': REMOVED_AT, 'reason': 'merge_conflict', 'actor': BOT, 'beforeCommit': None}
            earlier = {'createdAt': '2026-11-22T09:55:00Z', 'reason': 'failed_checks', 'actor': BOT,
                       'beforeCommit': merge_commit}
            w = World(self, pr=pr(isMergeQueueEnabled=True, checks=[run_of('SUCCESS', '2026-11-22T10:10:00Z')],
                                  removals=[earlier, null_removal]),
                      comments={'7': [approve]})
            project(w, PRINTS)
            self.assertEqual(
                self.merge(w),
                (0, 'pending: the commit that last left the merge queue does not read; nothing was written, '
                    'so read it again next wake'))
            self.assertEqual(w.writes(), [])

        for label, bad_commit in [
                ('non-sha parent oid', {'oid': combined, 'parents': {'nodes': [{'oid': base}, {'oid': 'bad'}]}}),
                ('non-dict parents', {'oid': combined, 'parents': 'bad'})]:
            with self.subTest(malformed=label):
                bad_drop = dict(drop, beforeCommit=bad_commit)
                w = World(self, pr=pr(isMergeQueueEnabled=True, checks=green, enqueued=enqueued, removals=[bad_drop]),
                          comments={'7': [dict(comment(4000, self.receipt), created_at='2026-11-22T09:50:10Z')]})
                project(w, PRINTS)
                self.assertEqual(
                    self.merge(w),
                    (1, 'unknown: the commit that left the merge queue could not be read; '
                        'nothing was enqueued or recorded, so run it again next wake'))
                self.assertEqual(w.writes(), [])

    def test_4823_unreadable_earlier_removal_never_counts_as_non_match(self):
        base = '1' * 40
        combined = 'c' * 40
        old_combined = 'd' * 40
        green = [run_of('SUCCESS', '2026-11-22T10:10:00Z')]
        approve = dict(comment(4010, f'VERDICT: APPROVE at {HEAD}\n\nNext: none open.'),
                       created_at='2026-11-22T10:15:00Z')
        null_removal = {'createdAt': REMOVED_AT, 'reason': 'merge_conflict', 'actor': BOT, 'beforeCommit': None}
        other_removal = {'createdAt': REMOVED_AT, 'reason': 'failed_checks', 'actor': BOT,
                         'beforeCommit': {'oid': old_combined,
                                          'parents': {'nodes': [{'oid': base}, {'oid': OTHER}]}}}
        pending_last = ('pending: the commit that last left the merge queue does not read; nothing was written, '
                        'so read it again next wake')
        pending_earlier = ('pending: an earlier commit that left the merge queue does not read; nothing was written, '
                           'so read it again next wake')
        unreadable_earlier = [
            ('current oid with null parent node', {'oid': HEAD, 'parents': {'nodes': [None]}}),
            ('null first parent with current head second', {'oid': combined, 'parents': {'nodes': [None, {'oid': HEAD}]}}),
            ('null second parent', {'oid': combined, 'parents': {'nodes': [{'oid': base}, None]}}),
            ('malformed parents value', {'oid': combined, 'parents': 'bad'}),
            ('earlier null beforeCommit', None),
        ]
        for label, bad_before in unreadable_earlier:
            earlier = {'createdAt': '2026-11-22T09:55:00Z', 'reason': 'failed_checks', 'actor': BOT,
                       'beforeCommit': bad_before}
            with self.subTest(case=f'null-fallback: {label}',
                              catches=f'{label} treated as confirmed non-match in null-beforeCommit fallback'):
                w = World(self, pr=pr(isMergeQueueEnabled=True, checks=green, removals=[earlier, null_removal]),
                          comments={'7': [approve]})
                project(w, PRINTS)
                self.assertEqual(self.merge(w), (0, pending_last))
                self.assertEqual(w.writes(), [])
            with self.subTest(case=f'readable-latest: {label}',
                              catches=f'{label} treated as confirmed non-match before a readable other-head removal'):
                w = World(self, pr=pr(isMergeQueueEnabled=True, checks=green, removals=[earlier, other_removal]),
                          comments={'7': [approve]})
                project(w, PRINTS)
                self.assertEqual(self.merge(w), (0, pending_earlier))
                self.assertEqual(w.writes(), [])

        with self.subTest(case='null oid with non-null parents',
                          catches='null oid with populated parents bypasses pending guard'):
            weird_null = dict(null_removal,
                              beforeCommit={'oid': None, 'parents': {'nodes': [{'oid': base}, {'oid': HEAD}]}})
            w = World(self, pr=pr(isMergeQueueEnabled=True, checks=green, removals=[weird_null]),
                      comments={'7': [approve]})
            project(w, PRINTS)
            self.assertEqual(self.merge(w), (0, pending_last))
            self.assertEqual(w.writes(), [])

        with self.subTest(case='confirmed other-head merge-group removal before null removal enqueues',
                          catches='valid confirmed non-match merge-group removal wrongly blocked by null fallback'):
            earlier_other = {'createdAt': '2026-11-22T09:55:00Z', 'reason': 'failed_checks', 'actor': BOT,
                             'beforeCommit': {'oid': old_combined,
                                              'parents': {'nodes': [{'oid': base}, {'oid': OTHER}]}}}
            w = World(self, pr=pr(isMergeQueueEnabled=True, checks=green, removals=[earlier_other, null_removal]),
                      comments={'7': [approve]})
            project(w, PRINTS)
            self.assertEqual(self.merge(w), (0, 'queued; recorded 5001'))
            self.assertEqual(w.writes(), [{'enqueue': 'PR_synthetic7', 'head': HEAD},
                                          {'post': 7, 'body': self.receipt}])


class SharedCheckEvaluation(unittest.TestCase):
    def test_zero_start_time_is_rejected_by_merge_check_evaluation(self):
        spec = importlib.util.spec_from_file_location('merge_zero_time', HERE / 'merge.py')
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        for bad in (
            '0001-01-01T00:00:00Z',
            '0001-01-01T00:00:00.000Z',
            '0001-01-01T00:00:00+00:00',
            '0001-01-01T00:00:00-00:00',
            '0001-01-01T01:00:00+01:00',
            '2026-12-16T01:27:51+01:99',
            '2026-12-16T01:27:51-01:99',
            '2026-12-16T01:27:51+24:00',
            '0001-01-01T00:00:00+01:00',
            '9999-12-31T23:59:59-01:00',
        ):
            with self.subTest(stamp=bad, catches=f'iso_stamp accepts or crashes on invalid/zero timestamp {bad}'):
                self.assertIsNone(mod.iso_stamp(bad))
        with self.subTest(stamp='valid-offset', catches='iso_stamp breaks valid non-Z UTC offsets'):
            self.assertEqual(mod.iso_stamp('2026-12-16T02:27:51+01:00'), mod.iso_stamp('2026-12-16T01:27:51Z'))
        success = {'__typename': 'CheckRun', 'name': 'ci', 'status': 'COMPLETED',
                   'conclusion': 'SUCCESS', 'startedAt': '2026-01-01T00:00:00Z'}
        queued = {'__typename': 'CheckRun', 'name': 'ci', 'status': 'QUEUED',
                  'conclusion': None, 'startedAt': '0001-01-01T00:00:00Z'}
        self.assertIsNone(mod.latest_check([queued, success]))
        with self.subTest(case='latest-check-tie-missing-status',
                          catches='latest_check treats missing-status tie winner as completed'):
            no_status = {'__typename': 'CheckRun', 'databaseId': 201, 'name': 'ci',
                         'conclusion': 'SUCCESS', 'startedAt': '2026-01-01T00:00:00Z',
                         'completedAt': '2026-01-01T00:05:00Z',
                         'checkSuite': {'status': 'COMPLETED', 'conclusion': 'SUCCESS'}}
            done = dict(no_status, status='COMPLETED')
            self.assertIsNone(mod.latest_check([no_status, done]))

    def test_6063_not_completed_check_runs_in_merge_and_fleet_sh(self):
        real_at = '2026-12-16T01:27:51Z'
        zero_at = '0001-01-01T00:00:00Z'
        suite_ok = {'status': 'COMPLETED', 'conclusion': 'SUCCESS'}
        suite_running = {'status': 'IN_PROGRESS', 'conclusion': None}
        suite_failed = {'status': 'COMPLETED', 'conclusion': 'FAILURE'}

        zombie_pass = {'__typename': 'CheckRun', 'databaseId': 201, 'name': 'check', 'status': 'IN_PROGRESS',
                       'conclusion': 'SUCCESS', 'startedAt': '2026-12-16T01:27:46Z', 'completedAt': real_at,
                       'checkSuite': suite_ok}
        suite_still_running = dict(zombie_pass, checkSuite=suite_running)
        null_completed = dict(zombie_pass, completedAt=None)
        zero_completed = dict(zombie_pass, completedAt=zero_at)
        plain_running = {'__typename': 'CheckRun', 'databaseId': 202, 'name': 'check', 'status': 'IN_PROGRESS',
                         'conclusion': None, 'startedAt': '2026-12-16T01:27:46Z', 'completedAt': None,
                         'checkSuite': suite_running}

        with self.subTest(case='merge-753-shape-admitted-and-enqueued',
                          catches='merge.py stalls on an in-progress SUCCESS run whose suite finished SUCCESS'):
            w = World(self, pr=pr(isMergeQueueEnabled=True, checks=[zombie_pass]))
            self.assertEqual(w.run('merge.py', 'admit', REPO, 7, HEAD, 'check'),
                             (0, 'admit: the merge queue re-tests it on the latest main'))
            code, out = w.run('merge.py', 'merge', REPO, 7, HEAD, 'check',
                              'APPROVE 1 and plan approval 2', '--ticket', 12)
            self.assertEqual((code, out), (0, 'queued; recorded 5001'))

        with self.subTest(case='merge-753-shape-paginated-checks-query',
                          catches='merge.py CHECKS_QUERY omits completedAt or checkSuite on paged check runs'):
            pages = [
                {'hasNextPage': True, 'endCursor': 'c1',
                 'nodes': [{'__typename': 'CheckRun', 'databaseId': 1, 'name': 'other', 'status': 'COMPLETED',
                            'conclusion': 'SUCCESS', 'startedAt': '2026-12-16T01:27:00Z'}]},
                {'hasNextPage': False, 'endCursor': None, 'nodes': [zombie_pass]},
            ]
            w = World(self, pr=pr(isMergeQueueEnabled=True, check_pages=pages))
            self.assertEqual(w.run('merge.py', 'admit', REPO, 7, HEAD, 'check'),
                             (0, 'admit: the merge queue re-tests it on the latest main'))

        for label, check_run in (
            ('612-shape-suite-running', suite_still_running),
            ('suite-completed-failure', dict(zombie_pass, checkSuite=suite_failed)),
            ('missing-suite', dict(zombie_pass, checkSuite=None)),
            ('null-completedAt', null_completed),
            ('zero-completedAt', zero_completed),
            ('zero-ms-completedAt', dict(zombie_pass, completedAt='0001-01-01T00:00:00.000Z')),
            ('zero-plus-offset-completedAt', dict(zombie_pass, completedAt='0001-01-01T00:00:00+00:00')),
            ('zero-minus-offset-completedAt', dict(zombie_pass, completedAt='0001-01-01T00:00:00-00:00')),
            ('zero-shifted-offset-completedAt', dict(zombie_pass, completedAt='0001-01-01T01:00:00+01:00')),
            ('invalid-offset-completedAt', dict(zombie_pass, completedAt='2026-12-16T01:27:51+01:99')),
            ('underflow-offset-completedAt', dict(zombie_pass, completedAt='0001-01-01T00:00:00+01:00')),
            ('overflow-offset-completedAt', dict(zombie_pass, completedAt='9999-12-31T23:59:59-01:00')),
            ('failure-zero-ms-completedAt',
             dict(zombie_pass, conclusion='FAILURE', completedAt='0001-01-01T00:00:00.000Z', checkSuite=suite_running)),
            ('failure-invalid-offset-completedAt',
             dict(zombie_pass, conclusion='FAILURE', completedAt='2026-12-16T01:27:51+01:99', checkSuite=suite_running)),
            ('plain-in-progress', plain_running),
        ):
            with self.subTest(case=f'merge-{label}-stays-pending',
                              catches=f'merge.py prematurely treats {label} as done or green'):
                w = World(self, pr=pr(isMergeQueueEnabled=True, checks=[check_run]))
                self.assertEqual(w.run('merge.py', 'admit', REPO, 7, HEAD, 'check'),
                                 (0, 'wait: not every required check is green on it: check'))
                code, out = w.run('merge.py', 'merge', REPO, 7, HEAD, 'check',
                                  'APPROVE 1 and plan approval 2', '--ticket', 12)
                self.assertEqual(code, 1)
                self.assertTrue(out.startswith('refused: its required checks are running: check;'), out)

        for conclusion in ('FAILURE', 'CANCELLED', 'TIMED_OUT', 'ACTION_REQUIRED', 'STARTUP_FAILURE', 'STALE'):
            with self.subTest(case=f'merge-terminal-{conclusion.lower()}-counts-as-failed-not-running',
                              catches=f'merge.py leaves in-progress {conclusion} with real completedAt as running'):
                failed = {'__typename': 'CheckRun', 'databaseId': 203, 'name': 'check', 'status': 'IN_PROGRESS',
                          'conclusion': conclusion, 'startedAt': '2026-12-16T01:27:46Z', 'completedAt': real_at,
                          'checkSuite': suite_running}
                w = World(self, pr=pr(isMergeQueueEnabled=True, checks=[failed]))
                self.assertEqual(w.run('merge.py', 'admit', REPO, 7, HEAD, 'check'),
                                 (0, 'wait: not every required check is green on it: check'))
                code, out = w.run('merge.py', 'merge', REPO, 7, HEAD, 'check',
                                  'APPROVE 1 and plan approval 2', '--ticket', 12)
                self.assertEqual(code, 1)
                self.assertIn('blocked: not every required check is green on it: check', out)

        fleet_text = (HERE / 'fleet.sh').read_text(encoding='utf-8')
        checkrun_lines = [line for line in fleet_text.splitlines() if '... on CheckRun {' in line]
        with self.subTest(case='fleet-sh-queries-fetch-suite-status-and-conclusion',
                          catches='fleet.sh GraphQL CheckRun queries omit completedAt or checkSuite status/conclusion'):
            self.assertEqual(len(checkrun_lines), 2)
            for line in checkrun_lines:
                self.assertIn('completedAt', line)
                self.assertRegex(line, r'checkSuite\s*\{[^}]*\bstatus\b[^}]*\bconclusion\b')

        jq_defs = (
            fleet_text[fleet_text.index('def among($xs):'):fleet_text.index('\n# A start or review CloudRoom refused')]
            + '\n'
            + fleet_text[fleet_text.index('def failing_checks($c):'):fleet_text.index('\ndef base_state(')]
        )

        def eval_fleet_ci(check_run):
            payload = {'checks': ['ci'], 'commit': {'statusCheckRollup': {'contexts': {'nodes': [check_run]}}}}
            prog = (jq_defs + '\n{ci: ($W.commit.statusCheckRollup | required_ci($W.checks)), '
                    'fails: failing_checks($W.commit)}')
            r = subprocess.run(['jq', '-nc', '--argjson', 'W', json.dumps(payload), prog],
                               text=True, capture_output=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            return json.loads(r.stdout)

        no_status_pass = {k: v for k, v in dict(zombie_pass, name='ci').items() if k != 'status'}
        fleet_cases = [
            ('753-shape-green', dict(zombie_pass, name='ci'), 'green', []),
            ('753-shape-valid-offset-green', dict(zombie_pass, name='ci', completedAt='2026-12-16T02:27:51+01:00'), 'green', []),
            ('missing-status-with-suite-pending', no_status_pass, 'pending', []),
            ('null-status-with-suite-pending', dict(zombie_pass, name='ci', status=None), 'pending', []),
            ('unknown-status-with-suite-pending', dict(zombie_pass, name='ci', status='UNKNOWN'), 'pending', []),
            ('missing-status-with-failure-pending',
             dict(no_status_pass, conclusion='FAILURE', checkSuite=suite_running), 'pending', []),
            ('612-shape-pending', dict(suite_still_running, name='ci'), 'pending', []),
            ('suite-failed-pending', dict(zombie_pass, name='ci', checkSuite=suite_failed), 'pending', []),
            ('missing-suite-pending', dict(zombie_pass, name='ci', checkSuite=None), 'pending', []),
            ('null-completedAt-pending', dict(null_completed, name='ci'), 'pending', []),
            ('zero-completedAt-pending', dict(zero_completed, name='ci'), 'pending', []),
            ('zero-ms-completedAt-pending', dict(zombie_pass, name='ci', completedAt='0001-01-01T00:00:00.000Z'), 'pending', []),
            ('zero-plus-offset-completedAt-pending', dict(zombie_pass, name='ci', completedAt='0001-01-01T00:00:00+00:00'), 'pending', []),
            ('zero-minus-offset-completedAt-pending', dict(zombie_pass, name='ci', completedAt='0001-01-01T00:00:00-00:00'), 'pending', []),
            ('zero-shifted-offset-completedAt-pending', dict(zombie_pass, name='ci', completedAt='0001-01-01T01:00:00+01:00'), 'pending', []),
            ('invalid-offset-completedAt-pending', dict(zombie_pass, name='ci', completedAt='2026-12-16T01:27:51+01:99'), 'pending', []),
            ('underflow-offset-completedAt-pending', dict(zombie_pass, name='ci', completedAt='0001-01-01T00:00:00+01:00'), 'pending', []),
            ('overflow-offset-completedAt-pending', dict(zombie_pass, name='ci', completedAt='9999-12-31T23:59:59-01:00'), 'pending', []),
            ('invalid-date-completedAt-pending', dict(zombie_pass, name='ci', completedAt='2026-02-30T00:00:00Z'), 'pending', []),
            ('plain-in-progress-pending', dict(plain_running, name='ci'), 'pending', []),
            ('failure-null-completedAt-pending',
             dict(zombie_pass, name='ci', conclusion='FAILURE', completedAt=None, checkSuite=suite_running), 'pending', []),
            ('failure-overflow-offset-completedAt-pending',
             dict(zombie_pass, name='ci', conclusion='FAILURE', completedAt='9999-12-31T23:59:59-01:00', checkSuite=suite_running),
             'pending', []),
        ]
        for conclusion in ('FAILURE', 'CANCELLED', 'TIMED_OUT', 'ACTION_REQUIRED', 'STARTUP_FAILURE', 'STALE'):
            fleet_cases.append((
                f'terminal-{conclusion.lower()}-failed',
                dict(zombie_pass, name='ci', conclusion=conclusion, checkSuite=suite_running),
                'failed',
                [{'name': 'ci', 'completed': real_at}],
            ))
        for label, check_run, want_ci, want_fails in fleet_cases:
            with self.subTest(case=f'fleet-sh-{label}',
                              catches=f'fleet.sh required_ci/failing_checks misclassifies {label}'):
                got = eval_fleet_ci(check_run)
                self.assertEqual(got, {'ci': want_ci, 'fails': want_fails}, label)


class CommaCheckNames(unittest.TestCase):
    COMMA_CHECK = 'Build, links, resources and privacy'

    def comma_pr(self, **extra):
        checks = [{'__typename': 'CheckRun', 'name': self.COMMA_CHECK, 'status': 'COMPLETED', 'conclusion': 'SUCCESS'}]
        return pr(checks=checks, **extra)

    def test_admit_and_merge_accept_comma_check_name_via_json_and_check_flag(self):
        want_admit = 'base rule: no merge queue; mergeable: MERGEABLE'
        for args in (
            [json.dumps([self.COMMA_CHECK])],
            ['--check', self.COMMA_CHECK],
        ):
            with self.subTest(admit=args):
                w = World(self, pr=self.comma_pr())
                self.assertEqual(w.run('merge.py', 'admit', REPO, 7, HEAD, *args), (0, want_admit))
            with self.subTest(merge=args):
                w = World(self, pr=self.comma_pr())
                project(w, PRINTS)
                code, out = w.run('merge.py', 'merge', REPO, 7, HEAD, *args,
                                  'APPROVE 1 and plan approval 2', '--ticket', 12, '--base-rule-checked')
                self.assertEqual(code, 0, out)
                self.assertTrue(out.startswith('merged '), out)
            with self.subTest(cross_repo_merge=args):
                w = World(self, pr=self.comma_pr(closes=closes((TICKETS, 12))),
                          comments={'7': [], '12': []},
                          others={TICKETS: {'pr': pr(headRefOid=OTHER), 'comments': {'7': [], '12': []}}})
                project(w, PRINTS)
                code, out = w.run('merge.py', 'merge', TICKETS, f'{REPO}#7', HEAD, *args,
                                  'APPROVE 1 and plan approval 2', '--ticket', 12, '--base-rule-checked')
                self.assertEqual(code, 0, out)
                self.assertTrue(out.startswith('merged '), out)

    def test_malformed_checks_refused_with_exit_2_without_reads(self):
        for bad in (
            ['admit', REPO, '7', HEAD, ''],
            ['admit', REPO, '7', HEAD, 'ci,,privacy'],
            ['admit', REPO, '7', HEAD, 'ci,ci'],
            ['admit', REPO, '7', HEAD, '[]'],
            ['admit', REPO, '7', HEAD, '["a","a"]'],
            ['admit', REPO, '7', HEAD, '["a",""]'],
            ['admit', REPO, '7', HEAD, '[bad'],
            ['admit', REPO, '7', HEAD, '--check'],
            ['admit', REPO, '7', HEAD, '--check', ''],
            ['admit', REPO, '7', HEAD, '--check', 'a', '--check', 'a'],
            ['merge', REPO, '7', HEAD, 'check', '--check', 'other', 'APPROVE 1', '--ticket', '12'],
        ):
            with self.subTest(bad=bad):
                w = World(self, pr=self.comma_pr())
                code, out = w.run('merge.py', *bad)
                self.assertEqual(code, 2, (bad, out))
                self.assertEqual(w.writes(), [])


class PartOfTicketLinks(unittest.TestCase):
    def world(self, body, *, closing=(), queue=True, **pr_changes):
        decoy = pr(headRefOid=OTHER, isMergeQueueEnabled=True, closes=closes((TICKETS, 12)))
        w = World(self, pr=pr(isMergeQueueEnabled=queue, closes=closes(*closing), body=body, **pr_changes),
                  comments={'7': [], '12': []}, others={TICKETS: {'pr': decoy, 'comments': {'7': [], '12': []}}})
        project(w, PRINTS)
        return w

    def test_part_of_and_refs_admit_merge_queue_direct_merge_look_and_cost(self):
        for label, body in (
            ('part_of', f'Part of {TICKETS}#12\n\n## Summary\n'),
            ('refs_crlf_padded', f'  Refs\t{TICKETS}#12 \r\n\r\n## Summary\r\n'),
            ('part_of_case_variant', f'Part of {TICKETS.upper()}#12\n'),
        ):
            with self.subTest(queued=label):
                w = self.world(body, queue=True)
                receipt = f'launch-fleet: merge queued {HEAD}: APPROVE 1 and plan approval 2'
                self.assertEqual(
                    w.run('merge.py', 'merge', TICKETS, f'{REPO}#7', HEAD, 'check',
                          'APPROVE 1 and plan approval 2', '--ticket', '12', cwd=w.dir / 'project'),
                    (0, 'queued; recorded 5001'),
                )
                self.assertEqual(w.writes(), [{'enqueue': 'PR_synthetic7', 'head': HEAD}, {'post': 7, 'body': receipt}])
            with self.subTest(direct_and_look=label):
                w = self.world(body, queue=False)
                self.assertEqual(
                    w.run('merge.py', 'look', TICKETS, f'{REPO}#7', HEAD, '--ticket', '12'),
                    (0, f'flows: {TICKETS}#12 has no spec'),
                )
                code, out = w.run('merge.py', 'merge', TICKETS, f'{REPO}#7', HEAD, 'check',
                                  'APPROVE 1 and plan approval 2', '--ticket', '12', '--base-rule-checked',
                                  cwd=w.dir / 'project')
                self.assertEqual((code, out), (0, f'merged {"f" * 40}; cost posted 5001'))
                self.assertEqual(len(w.others[TICKETS].bodies(12)), 1)

    def test_closing_and_explicit_same_ticket_with_different_case_deduplicates(self):
        w = self.world(f'Part of {TICKETS.upper()}#12\nRefs {TICKETS}#12\n', closing=((TICKETS, 12),), queue=True)
        self.assertEqual(
            w.run('merge.py', 'look', REPO, 7, HEAD, '--ticket', '12'),
            (0, f'flows: {TICKETS}#12 has no spec'),
        )

    def test_part_of_does_not_post_landed_report_notice(self):
        dest = 'openwizdev/OpenWiz'
        w = World(self, repo=REPO,
                  pr=pr(state='MERGED', mergeCommit={'oid': 'c' * 40}, closes=[], body=f'Part of {dest}#9106\n'),
                  comments={'7': []},
                  others={dest: {'issues': {'9106': brief(9106), '9101': REPORT}, 'comments': {'9106': [], '9101': []}}})
        project(w, PRINTS)
        code, out = w.run('merge.py', 'cost', dest, f'{REPO}#7', HEAD, '9106', cwd=w.dir / 'project')
        self.assertEqual((code, out), (0, 'cost posted 5001'))
        self.assertEqual(len(w.others[dest].bodies(9106)), 1)
        self.assertEqual(w.others[dest].bodies(9101), [])

    def test_malformed_fenced_unqualified_and_ambiguous_explicit_links_fail_closed(self):
        bad_bodies = {
            'unqualified_part_of': 'Part of #12\n',
            'unqualified_refs': 'Refs #12\n',
            'trailing_period': f'Part of {TICKETS}#12.\n',
            'trailing_tokens': f'Part of {TICKETS}#12 and #13\n',
            'inline_prose': f'See Part of {TICKETS}#12\n',
            'negated': f'Not Part of {TICKETS}#12\n',
            'backtick_fence': f'## Notes\n\n```markdown\nPart of {TICKETS}#12\n```\n',
            'tilde_fence': f'## Notes\n\n~~~\nRefs {TICKETS}#12\n~~~\n',
            'wrong_repo': f'Part of {REPO}#12\n',
            'wrong_number': f'Part of {TICKETS}#13\n',
        }
        for name, body in bad_bodies.items():
            with self.subTest(bad=name):
                w = self.world(body, queue=True)
                self.assertEqual(
                    w.run('merge.py', 'merge', TICKETS, f'{REPO}#7', HEAD, 'check',
                          'APPROVE 1 and plan approval 2', '--ticket', '12', cwd=w.dir / 'project'),
                    (1, f'refused: PR #7 does not close {TICKETS}#12'),
                )
                self.assertEqual((w.writes(), w.others[TICKETS].writes()), ([], []))

        with self.subTest('ambiguous_bare_ticket_across_repos'):
            w = self.world(f'Part of {TICKETS}#12\nPart of {REPO}#12\n', queue=True)
            self.assertEqual(
                w.run('merge.py', 'look', REPO, 7, HEAD, '--ticket', '12'),
                (1, 'refused: PR #7 closes two issues numbered 12; name it as OWNER/NAME#12'),
            )

        with self.subTest('truncated_closing_refs_still_fails_closed'):
            w = self.world(f'Part of {TICKETS}#12\n', queue=True, more_closes=True)
            self.assertEqual(
                w.run('merge.py', 'look', TICKETS, f'{REPO}#7', HEAD, '--ticket', '12'),
                (1, 'refused: the issues PR #7 closes could not be read whole'),
            )

    def test_list_nested_fences_and_indented_code_blocks_fail_closed_while_padded_links_pass(self):
        rejected = {
            'numbered_list_4sp_fence': f'1. Example:\n\n    ```text\n    Part of {TICKETS}#12\n    ```\n',
            'numbered_list_two_digit_fence': f'10. Example:\n\n    ```\n    Part of {TICKETS}#12\n    ```\n',
            'nested_list_tilde_fence': f'- Outer\n  1. Inner\n\n     ~~~\n     Refs {TICKETS}#12\n     ~~~\n',
            'list_tab_indented_fence': f'1. Example:\n\n\t```\n\tPart of {TICKETS}#12\n\t```\n',
            'ordered_marker_same_line_fence': f'1. ```text\n   Part of {TICKETS}#12\n   ```\n',
            'bullet_marker_same_line_tilde_fence': f'- ~~~\n  Refs {TICKETS}#12\n  ~~~\n',
            'indented_code_4sp': f'## Example\n\n    Part of {TICKETS}#12\n',
            'indented_code_after_heading': f'## Example\n    Part of {TICKETS}#12\n',
            'indented_code_tab': f'\tRefs {TICKETS}#12\n',
            'list_indented_code': f'1. Example:\n\n       Part of {TICKETS}#12\n',
        }
        for name, body in rejected.items():
            with self.subTest(rejected=name):
                w = self.world(body, queue=True)
                self.assertEqual(
                    w.run('merge.py', 'look', TICKETS, f'{REPO}#7', HEAD, '--ticket', '12'),
                    (1, f'refused: PR #7 does not close {TICKETS}#12'),
                )
                self.assertEqual((w.writes(), w.others[TICKETS].writes()), ([], []))

        admitted = {
            'three_space_padded_standalone': f'   Part of {TICKETS}#12 \n',
            'after_closed_list_fence': (
                f'10. Example:\n\n    ```\n    Part of {REPO}#99\n    ```\n\nPart of {TICKETS}#12\n'
            ),
            'after_unclosed_list_fence_ended_by_dedent': (
                f'1. ```text\n   Part of {REPO}#99\n\nPart of {TICKETS}#12\n'
            ),
            'after_indented_code_containing_backticks': (
                f'Example:\n\n    ```\n    not a fence\n\n  Refs {TICKETS}#12 \n'
            ),
        }
        for name, body in admitted.items():
            with self.subTest(admitted=name):
                w = self.world(body, queue=False)
                self.assertEqual(
                    w.run('merge.py', 'look', TICKETS, f'{REPO}#7', HEAD, '--ticket', '12'),
                    (0, f'flows: {TICKETS}#12 has no spec'),
                )


if __name__ == '__main__':
    unittest.main()
