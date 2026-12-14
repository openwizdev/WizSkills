#!/usr/bin/env python3
"""ownership.py on synthetic private records (#5823). Run from anywhere:
    python3 -I skills/launch-fleet/scripts/test-ownership.py
test.sh runs it as its `ownership` case, so CI's launch-fleet shard runs it.

It is also the synthetic private repository test.sh's claims read:
    test-ownership.py --scenarios DIR      writes one answer file per scenario
    test-ownership.py --fake-gh FILE ARGS  answers one `gh api` read from FILE
Every value is synthetic: synthetic-owner, private-records, synthetic paths.
"""
import copy
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('ownership', HERE / 'ownership.py')
ownership = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ownership)

NOW = 1793534400  # 2026-11-01T12:00:00Z, test.sh's "now"
TICKET_REPO = 'synthetic-owner/synthetic-repo'
PRIVATE = 'synthetic-owner/private-records'
ISSUE, RECORD, CLAIM = 9, 1290, 1301
POINTER = ('private ownership: [private record](https://github.com/%s/issues/%d#issuecomment-%d)'
           % (PRIVATE, ISSUE, RECORD))
SECRET_PATH = 'src/synthetic-hidden/'
AUTHOR = 'synthetic-factory[bot]'


def record_body(scope='- `src/other/`', revision='unedited', expires='2026-11-08T12:00:00Z', ticket=13):
    return ('Private ownership: %s#%d\nRevision: %s\nExpires: %s\n%s\n'
            % (TICKET_REPO, ticket, revision, expires, scope))


def comment(cid, body, user=AUTHOR, created='2026-11-01T11:40:00Z', updated=None):
    return {'id': cid, 'body': body, 'user': {'login': user},
            'issue_url': 'https://api.github.com/repos/%s/issues/%d' % (PRIVATE, ISSUE),
            'created_at': created, 'updated_at': updated or created}


def answers(body=None, **change):
    """The private repository's answers, keyed by the REST path ownership.py reads."""
    rec = comment(RECORD, body if body is not None else record_body())
    a = {'repos/%s' % PRIVATE: {'full_name': PRIVATE, 'private': True},
         'repos/%s/issues/comments/%d' % (PRIVATE, RECORD): rec,
         'repos/%s/issues/%d' % (PRIVATE, ISSUE): {'comments': 1},
         'repos/%s/issues/%d/comments?per_page=100&page=1' % (PRIVATE, ISSUE): [rec]}
    a.update(change)
    return a


def revoked():
    a = answers()
    rev = comment(1295, 'Private ownership revoked: %d\n' % RECORD, created='2026-11-01T11:45:00Z')
    a['repos/%s/issues/%d' % (PRIVATE, ISSUE)] = {'comments': 2}
    a['repos/%s/issues/%d/comments?per_page=100&page=1' % (PRIVATE, ISSUE)] = [a['repos/%s/issues/comments/%d' % (PRIVATE, RECORD)], rev]
    return a


SCENARIOS = {
    'disjoint': answers(),
    'collide': answers(record_body('- `src/page/a.md`')),
    'revoked': revoked(),
}


def fake_gh(path_file, args):
    """One `gh api -H <accept> -- <path>` read from the answer file; HTTP 404 when absent."""
    if len(args) != 5 or args[:4] != ['api', '-H', 'Accept: application/vnd.github+json', '--']:
        sys.stderr.write('fake private gh: unexpected call\n')
        return 1
    with open(path_file) as f:
        table = json.load(f)
    with open(Path(path_file).with_name('calls'), 'a') as log:
        log.write(args[4] + '\n')
    got = table.get(args[4])
    if isinstance(got, dict) and 'sleep' in got:
        time.sleep(got['sleep'])
    if got is None:
        sys.stderr.write('gh: Not Found (HTTP 404)\n')
        return 1
    if isinstance(got, dict) and got.get('fail'):
        sys.stderr.write('gh: synthetic HTTP 502\n')
        return 1
    sys.stdout.write(json.dumps(got) + '\n')
    return 0


def ticket(number=13, body=None, edited=None, prs=None, repo=None):
    t = {'number': number, 'body': body if body is not None else '## Owned paths\n\n- %s\n\n**Relies on:** nothing\n' % POINTER,
         'lastEditedAt': edited,
         'closedByPullRequestsReferences': prs if prs is not None else {'pageInfo': {'hasNextPage': False}, 'nodes': []}}
    if repo:
        t['repository'] = {'nameWithOwner': repo}
    return t


def world(*ts, claim=None):
    return {'now': NOW, 'repo': TICKET_REPO, 'authors': [AUTHOR, 'synthetic-owner'], 'specs': [],
            'singles': list(ts), 'active': [], 'claim': claim}


class Fake:
    """A PATH with a `gh` that answers from one table, as the real subprocess call sees it."""

    def __init__(self, table):
        self.dir = tempfile.TemporaryDirectory()
        d = Path(self.dir.name)
        (d / 'answers.json').write_text(json.dumps(table))
        gh = d / 'gh'
        gh.write_text('#!/bin/sh\nexec "%s" -I "%s" --fake-gh "%s" "$@"\n' % (sys.executable, __file__, d / 'answers.json'))
        gh.chmod(0o755)
        self.log = d / 'calls'

    def __enter__(self):
        self.old = os.environ.get('PATH', '')
        os.environ['PATH'] = self.dir.name + os.pathsep + self.old
        return self

    def __exit__(self, *exc):
        os.environ['PATH'] = self.old
        self.dir.cleanup()


def resolve(table, w, **kw):
    with Fake(table):
        return ownership.resolve(w, **kw)


KEY = '%s#13' % TICKET_REPO


class Ownership(unittest.TestCase):
    def why(self, table, w=None):
        return resolve(table, w or world(ticket())).get(KEY)

    def test_complete_current_record_resolves(self):
        # catches: a verified record still read as an unreadable bullet.
        self.assertEqual(self.why(answers()), {'entries': [{'repo': TICKET_REPO, 'path': 'src/other/', 'shared': False}],
                                               'record': RECORD})

    def test_scope_shapes(self):
        # catches: shared flags, other repositories and bare changes/ read unlike fleet.sh's public bullets.
        body = record_body('- `src/page/` (shared)\n- `docs/x.md` in `synthetic-owner/Other-Repo`\n- `changes/`')
        self.assertEqual(self.why(answers(body))['entries'],
                         [{'repo': TICKET_REPO, 'path': 'src/page/', 'shared': True},
                          {'repo': 'synthetic-owner/other-repo', 'path': 'docs/x.md', 'shared': False},
                          {'repo': TICKET_REPO, 'path': 'changes/13.md', 'shared': False}])

    def test_refusals(self):
        # catches: any one piece of evidence missing, stale, untrusted or incomplete still admitted.
        rec = 'repos/%s/issues/comments/%d' % (PRIVATE, RECORD)
        listing = 'repos/%s/issues/%d/comments?per_page=100&page=1' % (PRIVATE, ISSUE)
        cases = {
            'missing': ({k: v for k, v in answers().items() if k != rec}, 'missing'),
            'public repository': (answers(**{'repos/%s' % PRIVATE: {'full_name': PRIVATE, 'private': False}}), 'untrusted'),
            'renamed repository': (answers(**{'repos/%s' % PRIVATE: {'full_name': 'synthetic-owner/moved', 'private': True}}), 'untrusted'),
            'other author': (answers(**{rec: comment(RECORD, record_body(), user='synthetic-stranger')}), 'untrusted'),
            'other issue': (answers(**{rec: dict(comment(RECORD, record_body()), issue_url='https://api.github.com/repos/%s/issues/8' % PRIVATE)}), 'untrusted'),
            'edited': (answers(**{rec: comment(RECORD, record_body(), updated='2026-11-01T11:41:00Z')}), 'edited'),
            'expired': (answers(record_body(expires='2026-11-01T12:00:00Z')), 'expired'),
            'stale revision': (answers(record_body(revision='2026-11-01T10:00:00Z')), 'stale'),
            'other ticket': (answers(record_body(ticket=14)), 'stale'),
            'malformed header': (answers('Private ownership: nonsense\n'), 'malformed'),
            'malformed date': (answers(record_body(expires='2026-13-45T99:00:00Z')), 'malformed'),
            'empty scope': (answers(record_body(scope='')), 'malformed'),
            'empty body': (answers(''), 'malformed'),
            'parent path': (answers(record_body('- `src/../etc/`')), 'malformed'),
            'absolute path': (answers(record_body('- `/etc/`')), 'malformed'),
            'extra text': (answers(record_body('- `src/other/`\nand more')), 'malformed'),
            'revoked': (revoked(), 'revoked'),
            'listing short': (answers(**{'repos/%s/issues/%d' % (PRIVATE, ISSUE): {'comments': 2}}), 'unread'),
            'listing failed': (answers(**{listing: {'fail': True}}), 'unread'),
            'listing lacks record': (answers(**{listing: [comment(1291, 'other')]}), 'unread'),
            'repository read failed': (answers(**{'repos/%s' % PRIVATE: {'fail': True}}), 'unread'),
        }
        for name, (table, want) in cases.items():
            with self.subTest(name):
                self.assertEqual(self.why(table), {'why': want})

    def test_revocation_by_stranger_is_discussion(self):
        # catches: anyone able to comment on the private issue revoking ownership.
        a = revoked()
        page = 'repos/%s/issues/%d/comments?per_page=100&page=1' % (PRIVATE, ISSUE)
        a[page][1]['user'] = {'login': 'synthetic-stranger'}
        self.assertIn('entries', self.why(a))

    def test_revision_bound_to_ticket_edit(self):
        # catches: a record written before the ticket's last edit still trusted.
        edited = '2026-11-01T11:30:00Z'
        w = world(ticket(edited=edited))
        self.assertIn('entries', self.why(answers(record_body(revision=edited)), w))
        self.assertEqual(self.why(answers(record_body()), w), {'why': 'stale'})
        late = answers(record_body(revision='2026-11-01T11:50:00Z'))
        self.assertEqual(self.why(late, world(ticket(edited='2026-11-01T11:50:00Z'))), {'why': 'stale'})

    def test_record_newer_than_claim(self):
        # catches: evidence posted after a claim changing the scope that claim was made against.
        self.assertIn('entries', self.why(answers(), world(ticket(), claim={'n': 13, 'id': CLAIM, 'repo': None})))
        self.assertEqual(self.why(answers(), world(ticket(), claim={'n': 13, 'id': RECORD - 1, 'repo': None})), {'why': 'stale'})
        # Another ticket's claim binds nothing here.
        self.assertIn('entries', self.why(answers(), world(ticket(), claim={'n': 14, 'id': RECORD - 1, 'repo': None})))

    def test_linked_pull_requests_read_in_full(self):
        # catches: a ticket whose linked pull requests were not all read trusted anyway.
        cut = {'pageInfo': {'hasNextPage': True}, 'nodes': []}
        headless = {'pageInfo': {'hasNextPage': False}, 'nodes': [{'state': 'OPEN', 'headRefOid': None}]}
        for name, prs in (('truncated', cut), ('no head', headless), ('unread', {})):
            with self.subTest(name):
                self.assertEqual(self.why(answers(), world(ticket(prs=prs))), {'why': 'unread'})

    def test_duplicate_and_conflicting_pointers(self):
        # catches: two records for one ticket, or one ticket read twice differently, picking either.
        twice = ticket(body='## Owned paths\n\n- %s\n- %s\n' % (POINTER, POINTER))
        self.assertEqual(self.why(answers(), world(twice))['record'], RECORD)
        other = POINTER.replace(str(RECORD), '1291')
        both = ticket(body='## Owned paths\n\n- %s\n- %s\n' % (POINTER, other))
        self.assertEqual(self.why(answers(), world(both)), {'why': 'conflicting'})
        w = world(ticket())
        w['active'] = [ticket(edited='2026-11-01T11:00:00Z')]
        self.assertEqual(self.why(answers(), w), {'why': 'conflicting'})
        # The same ticket read twice the same way is one ticket.
        w['active'] = [ticket()]
        self.assertIn('entries', self.why(answers(), w))

    def test_public_tickets_read_nothing(self):
        # catches: ordinary public claims paying private reads or changing.
        w = world(ticket(body='## Owned paths\n\n- `src/page/`\n'), ticket(14, body='No section.'))
        with Fake({}) as f:
            self.assertEqual(ownership.resolve(w), {})
            self.assertFalse(f.log.exists())
        self.assertEqual(ownership.resolve(world(ticket()), read=False), {KEY: {'why': 'unread'}})

    def test_budgets(self):
        # catches: a hung read holding the claim past its budget, or a slow run trusted past the whole-run budget.
        slow = answers(**{'repos/%s' % PRIVATE: {'sleep': 3}})
        old = ownership.CALL_SECONDS
        ownership.CALL_SECONDS = 1
        try:
            started = time.monotonic()
            self.assertEqual(self.why(slow), {'why': 'unread'})
            self.assertLess(time.monotonic() - started, 2.5)
        finally:
            ownership.CALL_SECONDS = old
        clock = iter([0, ownership.TOTAL_SECONDS + 1])
        with Fake(answers()):
            reader = ownership.Reader(True, now=lambda: next(clock))
            self.assertEqual(ownership.resolve(world(ticket()), reader=reader), {KEY: {'why': 'unread'}})

    def test_cli_and_privacy(self):
        # catches: private paths, authors or record text in the output, a zero exit on an unreadable world.
        table = answers(record_body('- `%s`' % SECRET_PATH))
        table['repos/%s/issues/comments/%d' % (PRIVATE, RECORD)]['user']['login'] = 'synthetic-stranger'
        with Fake(table):
            run = subprocess.run([sys.executable, '-I', str(HERE / 'ownership.py')], input=json.dumps(world(ticket())),
                                 capture_output=True, text=True, timeout=60)
        self.assertEqual((run.returncode, json.loads(run.stdout), run.stderr), (0, {KEY: {'why': 'untrusted'}}, ''))
        for text in (run.stdout, run.stderr):
            self.assertNotIn(SECRET_PATH, text)
            self.assertNotIn('stranger', text)
        for bad_input in ('', 'not json', '[]', '{"repo": "x"}'):
            with self.subTest(bad_input):
                run = subprocess.run([sys.executable, '-I', str(HERE / 'ownership.py')], input=bad_input,
                                     capture_output=True, text=True, timeout=60)
                self.assertEqual((run.returncode, run.stdout), (2, ''))
        run = subprocess.run([sys.executable, '-I', str(HERE / 'ownership.py'), '--read'], input='{}',
                             capture_output=True, text=True, timeout=60)
        self.assertEqual((run.returncode, run.stdout), (2, ''))

    def test_input_world_untouched(self):
        # catches: resolving rewriting the world fleet.sh keeps using.
        w = world(ticket())
        before = copy.deepcopy(w)
        resolve(answers(), w)
        self.assertEqual(w, before)


if __name__ == '__main__':
    if sys.argv[1:2] == ['--fake-gh']:
        sys.exit(fake_gh(sys.argv[2], sys.argv[3:]))
    if sys.argv[1:2] == ['--scenarios'] and len(sys.argv) == 3:
        for name, table in SCENARIOS.items():
            Path(sys.argv[2], name + '.json').write_text(json.dumps(table))
        sys.exit(0)
    unittest.main()
