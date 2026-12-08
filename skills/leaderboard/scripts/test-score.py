"""Proof for score.py: the leaderboard's shipped-work score (openwiz.leaderboard.v1).

Every handle, repository, login and count here is synthetic. The fake `gh`
serves canned reads and fails the run on any write.
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCORE = HERE / 'score.py'
spec = importlib.util.spec_from_file_location('score', SCORE)
score = importlib.util.module_from_spec(spec)
spec.loader.exec_module(score)

A, B = 'a' * 40, 'b' * 40
FULL = {'owners': 1, 'other_contributors': 2, 'stars': 0, 'forks': 0}
SOLO = {'owners': 1, 'other_contributors': 0, 'stars': 0, 'forks': 0}
PERIOD = {'from': '2030-01-01', 'to': '2030-01-07'}
PUBLISHED = ['version', 'handle', 'period', 'pull_requests', 'points', 'by_size']


def entry(number, lines, merged='2030-01-02T10:00:00Z', repo='synthetic-owner/synthetic-repo',
          facts=FULL, reviews=(('APPROVED', A, 'anthropic'),)):
    return {'repository': repo, 'number': number, 'merged_at': merged, 'head': A, 'builder_family': 'openai',
            'additions': lines, 'deletions': 0, 'repository_facts': facts,
            'reviews': [{'state': s, 'commit': c, 'family': f} for s, c, f in reviews]}


def claimed(count, points, s=0, m=0, l=0):
    return {'version': 'openwiz.leaderboard.v1', 'handle': 'synthetic-ada', 'period': PERIOD,
            'pull_requests': count, 'points': points, 'by_size': {'S': s, 'M': m, 'L': l}}


# The valid score rule cases of OpenWiz contracts/fixtures/leaderboard/valid/case-*.json at e277ce4,
# each entry and claim restated field for field; the claims are the contract's, not computed here.
CASES = {
    'case-review (R3)': ([entry(1, 40), entry(2, 40, reviews=[('APPROVED', A, 'openai')]),
                          entry(3, 40, reviews=[('APPROVED', B, 'anthropic')]),
                          entry(4, 40, reviews=[('COMMENTED', A, 'anthropic')]),
                          entry(5, 40, reviews=[('APPROVED', A, None)]), entry(6, 40, merged=None)],
                         claimed(1, 1, s=1)),
    'case-size-weights (R4)': ([entry(1, 100), entry(2, 101), entry(3, 501)], claimed(3, 7, 1, 1, 1)),
    'case-daily-cap (R5)': ([entry(n, 600, merged='2030-01-03T0%d:00:00Z' % n) for n in (1, 2, 3, 4)],
                            claimed(4, 12, l=4)),
    'case-solo-half (R6)': ([entry(1, 200, facts=SOLO),
                             entry(2, 200, repo='synthetic-owner/synthetic-starred', facts=dict(SOLO, stars=1))],
                            claimed(2, 3, m=2)),
    'case-counted-once (R7)': ([entry(7, 40), entry(7, 40, repo='Synthetic-Owner/Synthetic-Repo')],
                               claimed(1, 1, s=1)),
}

FAKE_GH = r'''#!/usr/bin/env python3
import json, os, sys, time
args = sys.argv[1:]
with open(os.environ['FAKE_GH_LOG'], 'a') as log:
    log.write(json.dumps(args) + '\n')
writes = {'-X', '--method', '-f', '-F', '--field', '--raw-field', '--input', 'create', 'comment', 'edit',
          'merge', 'close', 'delete', 'review'}
if args[:1] not in (['api'], ['pr']) or writes & set(args) or (args[0] == 'pr' and args[1] != 'list'):
    with open(os.environ['FAKE_GH_LOG'], 'a') as log:
        log.write('WRITE ' + json.dumps(args) + '\n')
    sys.exit(99)
time.sleep(float(os.environ.get('FAKE_GH_SLEEP', '0')))
world = json.load(open(os.environ['FAKE_GH_WORLD']))
key = args[1] if args[0] == 'api' else 'pr list ' + args[args.index('--repo') + 1]
answer = world.get(key.lower())
if answer is None:
    sys.stderr.write('HTTP 502: synthetic failure\n')
    sys.exit(1)
sys.stdout.write(json.dumps(answer))
'''

NOTE = '<!-- openwiz:status v1 -->\nagent: %s\nstate: done\nharness: %s\nmodel: Synthetic\nskills: x@0.1.0\nstep: s\ntime: 2030-01-01T00:00:00Z'
BOT = 'synthetic-bot'


def note(agent, harness, author=BOT):
    return {'user': {'login': author}, 'body': NOTE % (agent, harness)}


def verdict(commit, extra='', author=BOT, word='APPROVE'):
    return {'user': {'login': author}, 'body': 'VERDICT: %s at %s\n%sreviewer: Synthetic\nNo findings.' % (word, commit, extra)}


def world():
    """One synthetic factory repository with five merged pull requests in the period."""
    w = {'repos/synthetic-owner/synthetic-repo': {'owner': {'login': 'synthetic-owner', 'type': 'User'},
                                                  'stargazers_count': 0, 'forks_count': 0},
         'repos/synthetic-owner/synthetic-repo/contributors?per_page=100': [[
             {'login': 'synthetic-owner', 'type': 'User'}, {'login': 'synthetic-bot[bot]', 'type': 'Bot'},
             {'login': 'synthetic-friend', 'type': 'User'}]]}
    prs = []
    # number, lines, ticket, reviewer harness, verdict comments
    rows = [(1, 40, 101, 'Claude Code', [verdict(A)]),                      # counts: S
            (2, 40, 102, 'Codex', [verdict(A)]),                            # same family
            (3, 40, 103, 'Claude Code', []),                                # unreviewed merge
            (4, 40, 104, 'Claude Code', [verdict(B)]),                      # approval of an old head
            (5, 40, 105, 'Claude Code', [verdict(A, author='synthetic-stranger')]),  # not a record author
            (6, 40, 106, 'Claude Code', [verdict(A, 'same-family review\n')])]       # marked same family
    for number, lines, ticket, harness, comments in rows:
        prs.append({'number': number, 'mergedAt': '2030-01-02T10:00:00Z', 'headRefOid': A, 'additions': lines,
                    'deletions': 0, 'body': 'Secret title text\n\nCloses #%d\n' % ticket})
        w['repos/synthetic-owner/synthetic-repo/issues/%d/comments?per_page=100' % number] = [comments]
        w['repos/synthetic-owner/synthetic-repo/issues/%d/comments?per_page=100' % ticket] = [
            [note('builder', 'Codex'), note('reviewer', harness)]]
    prs.append({'number': 9, 'mergedAt': '2029-12-25T10:00:00Z', 'headRefOid': A, 'additions': 900,
                'deletions': 0, 'body': 'Closes #101'})  # merged before the period
    w['pr list synthetic-owner/synthetic-repo'] = prs
    return w


class Fixtures(unittest.TestCase):
    def test_the_contract_cases_score_as_claimed(self):
        for name, (prs, claim) in CASES.items():
            with self.subTest(name):
                got = score.score_rule({'version': 'openwiz.leaderboard.v1', 'period': PERIOD,
                                        'pull_requests': prs}, 'synthetic-ada')
                self.assertEqual(got, claim)


class EntryPoint(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        (self.dir / 'bin').mkdir()
        gh = self.dir / 'bin' / 'gh'
        gh.write_text(FAKE_GH)
        gh.chmod(0o755)
        self.log = self.dir / 'gh.log'
        self.world = self.dir / 'world.json'
        self.save(world())
        self.out = self.dir / 'home' / 'score.json'
        self.out.parent.mkdir()
        self.old = json.dumps(claimed(9, 9, s=9)).encode()
        self.out.write_bytes(self.old)
        self.other = self.out.parent / 'opt-in.json'
        self.other.write_bytes(b'{"keep": "these bytes"}')

    def save(self, w):
        self.world.write_text(json.dumps(w))

    def run_score(self, *extra, repos=('synthetic-owner/synthetic-repo',), sleep='0'):
        env = dict(os.environ, PATH='%s%s%s' % (self.dir / 'bin', os.pathsep, os.environ['PATH']),
                   FAKE_GH_LOG=str(self.log), FAKE_GH_WORLD=str(self.world), FAKE_GH_SLEEP=sleep)
        args = [sys.executable, '-I', str(SCORE), '--handle', 'synthetic-ada', '--from', '2030-01-01',
                '--to', '2030-01-07', '--record-author', BOT, '--out', str(self.out)]
        for repo in repos:
            args += ['--repo', repo]
        return subprocess.run(args + list(extra), env=env, capture_output=True, text=True, timeout=60)

    def assert_no_write(self):
        lines = self.log.read_text().splitlines() if self.log.exists() else []
        self.assertTrue(lines, 'the fake gh was never called')
        self.assertEqual([l for l in lines if l.startswith('WRITE')], [], 'score.py tried a GitHub write')

    def assert_kept(self):
        self.assertEqual(self.out.read_bytes(), self.old)
        self.assertEqual(self.other.read_bytes(), b'{"keep": "these bytes"}')
        self.assertEqual(sorted(p.name for p in self.out.parent.iterdir()), ['opt-in.json', 'score.json'])

    def test_only_the_other_family_exact_head_approval_counts_and_replaces_the_saved_score(self):
        r = self.run_score(repos=('synthetic-owner/synthetic-repo', 'Synthetic-Owner/Synthetic-Repo'))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(self.out.read_text()), claimed(1, 1, s=1))
        self.assertEqual(self.other.read_bytes(), b'{"keep": "these bytes"}')
        self.assert_no_write()

    def test_no_published_field_carries_a_repository_name_path_title_or_code(self):
        self.assertEqual(self.run_score().returncode, 0)
        record = json.loads(self.out.read_text())
        self.assertEqual(list(record), PUBLISHED)
        text = self.out.read_text().lower()
        for private in ('synthetic-owner', 'synthetic-repo', 'secret title', 'closes', '/', '#', BOT, A[:7]):
            self.assertNotIn(private, text)

    def test_a_github_write_fails_the_run_and_is_never_sent(self):
        self.log.write_text('')
        with self.assertRaises(score.Refused):
            score.gh(['api', '-X', 'POST', 'repos/synthetic-owner/synthetic-repo/issues/1/comments'], 5)
        with self.assertRaises(score.Refused):
            score.gh(['pr', 'comment', '1', '--body', 'x'], 5)
        self.assertEqual(self.log.read_text(), '', 'a refused write still reached gh')

    def test_a_failed_read_keeps_the_saved_score_and_a_retry_updates_only_it(self):
        broken = world()
        del broken['repos/synthetic-owner/synthetic-repo/issues/103/comments?per_page=100']
        self.save(broken)
        r = self.run_score()
        self.assertEqual((r.returncode, r.stdout), (2, ''))
        self.assertIn('synthetic failure', r.stderr)
        self.assert_kept()
        self.save(world())
        self.assertEqual(self.run_score().returncode, 0)
        self.assertEqual(json.loads(self.out.read_text()), claimed(1, 1, s=1))
        self.assertEqual(self.other.read_bytes(), b'{"keep": "these bytes"}')

    def test_a_list_that_may_be_cut_short_is_an_incomplete_read(self):
        full = world()
        full['pr list synthetic-owner/synthetic-repo'] *= 200  # reaches the list limit
        self.save(full)
        r = self.run_score()
        self.assertEqual(r.returncode, 2)
        self.assertIn('incomplete', r.stderr)
        self.assert_kept()

    def test_the_total_time_budget_stops_the_read_and_keeps_the_saved_score(self):
        r = self.run_score('--budget', '1', sleep='2')
        self.assertEqual(r.returncode, 2)
        self.assertIn('time budget', r.stderr)
        self.assert_kept()

    def test_another_handle_or_file_needs_the_users_replace(self):
        self.old = json.dumps(dict(claimed(9, 9, s=9), handle='synthetic-bea')).encode()
        self.out.write_bytes(self.old)
        r = self.run_score()
        self.assertEqual(r.returncode, 1)
        self.assertIn('--replace', r.stderr)
        self.assert_kept()
        self.assertEqual(self.run_score('--replace').returncode, 0)
        self.assertEqual(json.loads(self.out.read_text())['handle'], 'synthetic-ada')
        self.old = b'not a score record'
        self.out.write_bytes(self.old)
        self.assertEqual(self.run_score('--replace').returncode, 1)
        self.assert_kept()

    def test_bad_arguments_are_refused_before_any_read(self):
        for extra in (['--handle=-bad-'], ['--from', '2030-01-09'], ['--from', '2030-02-30'], ['--budget', '0'],
                      ['--repo', 'not a repo'], ['--unknown']):
            with self.subTest(extra):
                r = self.run_score(*extra)
                self.assertEqual((r.returncode, r.stdout), (1, ''))
                self.assertFalse(self.log.exists())
                self.assert_kept()


if __name__ == '__main__':
    unittest.main()
