#!/usr/bin/env python3
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True

SCRIPTS = Path(__file__).resolve().parent
FLEET = SCRIPTS / 'fleet.sh'
FIX = SCRIPTS / 'fixtures'
GH_PY = FIX / 'gh.py'
REV_SH = FIX / 'revision.sh'
BASE_WORLD = json.loads((FIX / 'check.json').read_text(encoding='utf-8'))
NOW = '1793534400'
SIBLING_REPO = 'synthetic-owner/sibling-repo'
TRACKER_REPO = 'synthetic-owner/tracker-repo'


def sha(n):
    return (str(n) * 40)[:40]


def make_pr(number, closes, *, facts_not_found=False, state='OPEN'):
    pr = {
        'number': number,
        'state': state,
        'draft': False,
        'base': 'main',
        'head': sha(number),
        'headline': f'#{number}: cross-repo fix, green',
        'closes': closes,
        'rollup': 'SUCCESS',
        'checks': [
            {'name': 'build', 'status': 'COMPLETED', 'conclusion': 'SUCCESS'},
            {'name': 'test', 'status': 'COMPLETED', 'conclusion': 'SUCCESS'},
        ],
        'comments': [],
        'files': [{'filename': 'src/plugin.py', 'status': 'modified'}],
    }
    if state == 'CLOSED':
        pr['closedAt'] = '2026-11-01T11:00:00Z'
    if facts_not_found:
        pr['factsNotFound'] = True
    return pr


def make_issue(number, repo, *, approved=True, state='OPEN', title='Cross-repo approved ticket',
               parent=None, parent_repo=None, parent_not_found=False, started=True):
    comments = []
    if approved and parent is None:
        comments.append({
            'id': number * 100 + 2,
            'at': '2026-11-01T10:30:00Z',
            'body': '**Approved on its own by Robin, 2026-11-01:** "approved"\n\nOwned paths: `src/plugin.py`\nRelies on: nothing\n',
        })
    if approved and started:
        comments.append({
            'id': number * 100 + 3,
            'at': '2026-11-01T10:35:00Z',
            'body': f'launch-fleet: start checked, thread thr_syn{number}, branch room/{number}-cross',
        })
    issue = {
        'number': number,
        'repo': repo,
        'title': title,
        'state': state,
        'parent': parent,
        'labels': ['ready-for-agent', 'bug'] if approved else [],
        'blockedBy': [],
        'updatedAt': '2026-11-01T10:35:00Z',
        'body': '**What to build:** fix.\n\n## Owned paths\n\n- `src/plugin.py`\n\n**Relies on:** nothing\n',
        'comments': comments,
    }
    if parent_repo is not None:
        issue['parentRepo'] = parent_repo
    if parent_not_found:
        issue['parentNotFound'] = True
    return issue


def plan_fingerprint(spec_number, spec_body, tickets):
    def h(text):
        return hashlib.sha256((text + '\n').encode('utf-8')).hexdigest()

    lines = [
        'plan-graph revision v2',
        f'spec #{spec_number} body sha256 {h(spec_body)}',
    ]
    for t in sorted(tickets, key=lambda x: x['number']):
        lines.append(
            f'ticket #{t["number"]} blocked-by none body sha256 {h(t["body"])} title {t["title"]}'
        )
    return hashlib.sha256(('\n'.join(lines) + '\n').encode('utf-8')).hexdigest()


def make_spec(number, repo, tickets, *, approved=True, state='OPEN', title='Cross-repo spec', body='The cross-repo spec.'):
    comments = []
    if approved:
        rows = '\n'.join(
            f'| #{t["number"]} | {t["title"]} | none | ready-for-agent |'
            for t in sorted(tickets, key=lambda x: x['number'])
        )
        fp = plan_fingerprint(number, body, tickets)
        comments.append({
            'id': number * 100 + 1,
            'at': '2026-11-01T08:00:00Z',
            'body': (
                '**Plan graph approved by Robin, 2026-11-01, revision 1:** "approved"\n\n'
                '| Ticket | Title | Blocked by | Label |\n'
                '| --- | --- | --- | --- |\n'
                f'{rows}\n\n'
                f'Fingerprint: `{fp}`'
            ),
        })
    return {
        'number': number,
        'repo': repo,
        'title': title,
        'state': state,
        'parent': None,
        'labels': [],
        'blockedBy': [],
        'updatedAt': '2026-11-01T08:00:00Z',
        'body': body,
        'comments': comments,
    }


def run_wake(world, *wake_args, extra_env=None):
    with tempfile.TemporaryDirectory(prefix='cross-repo-facts-') as tmp:
        root = Path(tmp)
        bin_dir = root / 'bin'
        bin_dir.mkdir()
        gh_wrap = bin_dir / 'gh'
        gh_wrap.write_text(f'#!/bin/sh\nexec "{sys.executable}" -I "{GH_PY}" "$@"\n', encoding='utf-8')
        gh_wrap.chmod(0o755)
        world_path = root / 'world.json'
        world_path.write_text(json.dumps(world), encoding='utf-8')
        log_path = root / 'gh.log'
        http_log = root / 'http.log'
        cache_dir = root / 'cache'
        cache_dir.mkdir()
        env = {
            'PATH': f'{bin_dir}:{os.environ.get("PATH", "")}',
            'HOME': str(root),
            'GH_REPO': world['repo'],
            'FAKE_GH_WORLD': str(world_path),
            'FAKE_GH_LOG': str(log_path),
            'FAKE_GH_HTTP_LOG': str(http_log),
            'LAUNCH_FLEET_NOW': NOW,
            'LAUNCH_FLEET_CACHE': str(cache_dir),
            'LAUNCH_FLEET_REVISION': str(REV_SH),
        }
        if extra_env:
            env.update(extra_env)
        proc = subprocess.run(
            ['sh', str(FLEET), 'wake', *[str(a) for a in wake_args]],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        log = log_path.read_text(encoding='utf-8') if log_path.is_file() else ''
        return proc.returncode, proc.stdout, proc.stderr, log


def sibling_world(issues, pulls, **extra):
    world = {
        'repo': SIBLING_REPO,
        'default': 'main',
        'files': dict(BASE_WORLD['files']),
        'issues': issues,
        'pulls': pulls,
        'refs': [],
    }
    world.update(extra)
    return world


class CrossRepoWakeFactsTests(unittest.TestCase):
    def test_cross_repo_linked_issue_absent_from_pr_repo_wakes_cleanly(self):
        world = sibling_world(
            issues=[make_issue(70, TRACKER_REPO)],
            pulls=[make_pr(306, [{'repo': TRACKER_REPO, 'number': 70}])],
        )
        rc, out, err, _ = run_wake(world, 306)
        self.assertEqual(rc, 0, f'stderr={err!r} out={out!r}')
        self.assertEqual(out.strip(), f'review #306 for #70 at {sha(306)}: first review')
        self.assertNotIn('skipping unreadable', err)

    def test_cross_repo_linked_issue_reads_from_issue_repo_not_same_number_decoy(self):
        world = sibling_world(
            issues=[
                make_issue(70, SIBLING_REPO, approved=False, state='CLOSED', title='Decoy in sibling repo'),
                make_issue(70, TRACKER_REPO, approved=True, state='OPEN', title='Real tracker ticket'),
            ],
            pulls=[make_pr(306, [{'repo': TRACKER_REPO, 'number': 70}])],
        )
        rc, out, err, _ = run_wake(world, 306)
        self.assertEqual(rc, 0, f'stderr={err!r} out={out!r}')
        self.assertEqual(out.strip(), f'review #306 for #70 at {sha(306)}: first review')

    def test_linked_issue_404_reports_once_and_exits_zero(self):
        world = sibling_world(
            issues=[],
            pulls=[make_pr(306, [{'repo': TRACKER_REPO, 'number': 999, 'notFound': True}])],
        )
        rc, out, err, _ = run_wake(world, 306)
        self.assertEqual(rc, 0, f'stderr={err!r} out={out!r}')
        self.assertEqual(out, '')
        self.assertEqual(err.count(f'{TRACKER_REPO}#999'), 1, f'stderr={err!r}')

    def test_linked_issue_404_keeps_other_readable_linked_issue_and_retry_is_stable(self):
        world = sibling_world(
            issues=[make_issue(70, TRACKER_REPO)],
            pulls=[make_pr(306, [
                {'repo': TRACKER_REPO, 'number': 999, 'notFound': True},
                {'repo': TRACKER_REPO, 'number': 70},
            ])],
        )
        first = run_wake(world, 306)
        second = run_wake(world, 306)
        for rc, out, err, _ in (first, second):
            self.assertEqual(rc, 0, f'stderr={err!r} out={out!r}')
            self.assertEqual(out.strip(), f'review #306 for #70 at {sha(306)}: first review')
            self.assertEqual(err.count(f'{TRACKER_REPO}#999'), 1, f'stderr={err!r}')

    def test_duplicate_unreadable_linked_issue_named_once_across_two_prs(self):
        world = sibling_world(
            issues=[],
            pulls=[
                make_pr(306, [{'repo': TRACKER_REPO, 'number': 999, 'notFound': True}]),
                make_pr(307, [{'repo': TRACKER_REPO, 'number': 999, 'notFound': True}]),
            ],
        )
        rc, out, err, _ = run_wake(world, 306, 307)
        self.assertEqual(rc, 0, f'stderr={err!r} out={out!r}')
        self.assertEqual(out, '')
        self.assertEqual(err.count(f'{TRACKER_REPO}#999'), 1, f'stderr={err!r}')

    def test_404_on_pull_request_itself_still_stops_wake(self):
        world = sibling_world(
            issues=[make_issue(70, TRACKER_REPO)],
            pulls=[make_pr(306, [{'repo': TRACKER_REPO, 'number': 70}], facts_not_found=True)],
        )
        rc, out, err, _ = run_wake(world, 306)
        self.assertEqual(rc, 2, f'stderr={err!r} out={out!r}')
        self.assertEqual(out, '')
        self.assertIn('Facts', err)

    def test_non_not_found_error_alongside_404_still_stops_wake(self):
        world = sibling_world(
            issues=[make_issue(70, TRACKER_REPO)],
            pulls=[make_pr(306, [
                {'repo': TRACKER_REPO, 'number': 999, 'notFound': True},
                {'repo': TRACKER_REPO, 'number': 70},
            ])],
            dependencyResponses={'70': False},
        )
        rc, out, err, _ = run_wake(world, 306)
        self.assertEqual(rc, 2, f'stderr={err!r} out={out!r}')
        self.assertEqual(out, '')

    def test_r1_foreign_sub_issue_with_readable_parent_spec_wakes_cleanly(self):
        """catches: parent spec missing repository in Item query causing 404 in wake repo and aborting wake"""
        child = make_issue(70, TRACKER_REPO, parent=10, title='Foreign planned ticket')
        parent = make_spec(10, TRACKER_REPO, [child])
        world = sibling_world(
            issues=[parent, child],
            pulls=[make_pr(306, [{'repo': TRACKER_REPO, 'number': 70}])],
        )
        rc, out, err, _ = run_wake(world, 306)
        self.assertEqual(rc, 0, f'stderr={err!r} out={out!r}')
        self.assertEqual(out.strip(), f'review #306 for #70 at {sha(306)}: first review')
        self.assertNotIn(f'{SIBLING_REPO}#10', err)

        # Also prove a same-number decoy in the sibling repo is not read as the foreign parent.
        decoy = make_spec(10, SIBLING_REPO, [], approved=False, title='Decoy sibling spec')
        world_with_decoy = sibling_world(
            issues=[decoy, parent, child],
            pulls=[make_pr(306, [{'repo': TRACKER_REPO, 'number': 70}])],
        )
        rc2, out2, err2, _ = run_wake(world_with_decoy, 306)
        self.assertEqual(rc2, 0, f'stderr={err2!r} out={out2!r}')
        self.assertEqual(out2.strip(), f'review #306 for #70 at {sha(306)}: first review')

    def test_r1_upgraded_foreign_parent_spec_reads_spec_and_fingerprint_from_tracker_repo(self):
        """catches: upgraded foreign parent spec reading Spec query or revision.sh from wake repo instead of parent repo"""
        child70 = make_issue(70, TRACKER_REPO, parent=10, started=False, title='Foreign start candidate')
        child71 = make_issue(71, TRACKER_REPO, parent=10, started=False, title='Unmentioned sibling ticket')
        parent = make_spec(10, TRACKER_REPO, [child70, child71], body='Tracker spec body.')
        decoy = make_spec(10, SIBLING_REPO, [], approved=False, title='Decoy sibling spec', body='Decoy body.')
        world = sibling_world(
            issues=[decoy, parent, child70, child71],
            pulls=[make_pr(306, [{'repo': TRACKER_REPO, 'number': 70}], state='CLOSED')],
        )
        rc, out, err, log = run_wake(world, 306)
        self.assertEqual(rc, 0, f'stderr={err!r} out={out!r}')
        self.assertIn('start #70:', out)
        self.assertNotIn('#71', out)
        self.assertIn('graphql Spec number=10', log)
        self.assertIn('issue view 10 subIssues', log)

    def test_r1_same_number_parent_specs_in_two_repos_do_not_collide(self):
        """catches: wake_world grouping partial parent specs by number alone across repositories"""
        tracker_child = make_issue(70, TRACKER_REPO, parent=10, title='Tracker child')
        tracker_parent = make_spec(10, TRACKER_REPO, [tracker_child], title='Tracker spec 10')
        sibling_child = make_issue(71, SIBLING_REPO, parent=10, title='Sibling child')
        sibling_parent = make_spec(10, SIBLING_REPO, [sibling_child], title='Sibling spec 10')
        world = sibling_world(
            issues=[tracker_parent, tracker_child, sibling_parent, sibling_child],
            pulls=[
                make_pr(306, [{'repo': TRACKER_REPO, 'number': 70}]),
                make_pr(307, [{'repo': SIBLING_REPO, 'number': 71}]),
            ],
        )
        rc, out, err, _ = run_wake(world, 306, 307)
        self.assertEqual(rc, 0, f'stderr={err!r} out={out!r}')
        lines = sorted(out.strip().splitlines())
        self.assertEqual(lines, sorted([
            f'review #306 for #70 at {sha(306)}: first review',
            f'review #307 for #71 at {sha(307)}: first review',
        ]))

    def test_r1_404_on_foreign_parent_spec_skips_child_and_continues_wake(self):
        """catches: 404 on a foreign parent spec leaving unhydrated parent without facts and aborting wake"""
        orphan_child = make_issue(70, TRACKER_REPO, parent=10, parent_not_found=True, title='Child with 404 parent')
        readable_single = make_issue(71, TRACKER_REPO, title='Readable standalone ticket')
        world = sibling_world(
            issues=[orphan_child, readable_single],
            pulls=[
                make_pr(306, [{'repo': TRACKER_REPO, 'number': 70}]),
                make_pr(307, [{'repo': TRACKER_REPO, 'number': 71}]),
            ],
        )
        rc, out, err, _ = run_wake(world, 306, 307)
        self.assertEqual(rc, 0, f'stderr={err!r} out={out!r}')
        self.assertEqual(out.strip(), f'review #307 for #71 at {sha(307)}: first review')
        self.assertEqual(err.count(f'{TRACKER_REPO}#10'), 1, f'stderr={err!r}')

    def test_r2_batch_wake_keeps_same_number_standalone_tickets_across_repos(self):
        """catches: wake_world deduplicating standalone tickets by number alone and dropping a due review"""
        world = sibling_world(
            issues=[
                make_issue(70, SIBLING_REPO, title='Sibling standalone 70'),
                make_issue(70, TRACKER_REPO, title='Tracker standalone 70'),
            ],
            pulls=[
                make_pr(306, [{'repo': SIBLING_REPO, 'number': 70}]),
                make_pr(307, [{'repo': TRACKER_REPO, 'number': 70}]),
            ],
        )
        want = sorted([
            f'review #306 for #70 at {sha(306)}: first review',
            f'review #307 for #70 at {sha(307)}: first review',
        ])
        for args in ((306, 307), (307, 306)):
            rc, out, err, _ = run_wake(world, *args)
            self.assertEqual(rc, 0, f'args={args} stderr={err!r} out={out!r}')
            self.assertEqual(sorted(out.strip().splitlines()), want, f'args={args} out={out!r}')

    def test_r2_batch_wake_keeps_same_number_sub_issues_across_repos(self):
        """catches: wake_world deduplicating partial-spec sub-issues by number alone across repositories"""
        sibling_child = make_issue(70, SIBLING_REPO, parent=10, parent_repo=TRACKER_REPO, title='Sibling child 70')
        tracker_child = make_issue(70, TRACKER_REPO, parent=10, title='Tracker child 70')
        parent = make_spec(10, TRACKER_REPO, [tracker_child])
        world = sibling_world(
            issues=[parent, sibling_child, tracker_child],
            pulls=[
                make_pr(306, [{'repo': SIBLING_REPO, 'number': 70}]),
                make_pr(307, [{'repo': TRACKER_REPO, 'number': 70}]),
            ],
        )
        rc, out, err, _ = run_wake(world, 306, 307)
        self.assertEqual(rc, 0, f'stderr={err!r} out={out!r}')
        self.assertEqual(sorted(out.strip().splitlines()), sorted([
            f'review #306 for #70 at {sha(306)}: first review',
            f'review #307 for #70 at {sha(307)}: first review',
        ]))


if __name__ == '__main__':
    unittest.main()
