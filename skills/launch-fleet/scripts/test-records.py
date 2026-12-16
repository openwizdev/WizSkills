#!/usr/bin/env python3
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
SHA = '31' * 20
NEW = ('31f' * 14)[:40]
THREAD = 'thr_synreviewer'


class PublicRecords(unittest.TestCase):
    def test_record_table_uses_the_contract_public_forms_word_for_word(self):
        contract = (ROOT / 'contracts/open-development.v1.md').read_text()
        section = contract.split('## Fleet records\n')[1].split('\n**Finding')[0]
        forms = re.findall(r'^\| `[^`]+` \| `([^`]+)` \|$', section, re.M)
        self.assertEqual(len(forms), 9)
        table = (HERE.parent / 'references/records.md').read_text().split('## Records\n')[1].split('\n## ')[0]
        for form in forms:
            with self.subTest(form=form):
                self.assertIn('`' + form.removeprefix('launch-fleet: ') + '`', table.replace('`launch-fleet: ', '`'))
        self.assertNotRegex(table, r', thread <|fleet thread <id>|old builder archived, thread')


class Fleet(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.world = json.loads((HERE / 'fixtures/check.json').read_text())
        self.world['private'] = False
        self.world['repo'] = 'example/public'
        for issue in self.world['issues']:
            issue['comments'] = [c for c in issue['comments'] if issue['number'] == 10]
        ticket = self.issue(12)
        ticket['comments'] = [dict(id=1201, at='2026-11-01T09:40:00Z',
            body='launch-fleet: start checked, branch room/12-synthetic')]
        self.world['pulls'].append(dict(number=31, state='OPEN', draft=False, base='main', head=SHA,
            committed='2026-11-01T10:30:00Z', headline='#12: green', closes=[12], rollup='SUCCESS',
            checks=[dict(name=n, status='COMPLETED', conclusion='SUCCESS', run='2026-11-01T11:00:00Z') for n in ['build','test']],
            mergedAt=None, updatedAt='2026-11-01T11:00:00Z', comments=[], files=[]))
        self.pr = self.world['pulls'][-1]
        self.threads = [dict(id='thr_synbuilder', title='#12: Synthetic', branch='room/12-synthetic', archivedAt=None),
                        dict(id=THREAD, title='Review #31 at ' + SHA[:8], branch=None, archivedAt=None)]
        (self.dir / 'bin').mkdir()
        for name, source in [('gh', HERE / 'fixtures/gh.py'), ('room-cli', HERE / 'fixtures/room.py')]:
            (self.dir / 'bin' / name).write_text('#!/bin/sh\nexec ' + sys.executable + ' -I -S ' + str(source) + ' "$@"\n')
            (self.dir / 'bin' / name).chmod(0o755)
        self.env = dict(os.environ, PATH=str(self.dir / 'bin') + ':' + os.environ['PATH'],
            GH_REPO=self.world['repo'], FAKE_GH_WORLD=str(self.dir / 'world.json'), FAKE_GH_LOG=str(self.dir / 'gh.log'),
            LAUNCH_FLEET_NOW='1793534400', LAUNCH_FLEET_CACHE=str(self.dir / 'cache'),
            LAUNCH_FLEET_REVISION=str(HERE / 'fixtures/revision.sh'), FLEET_THREADS=str(self.dir / 'threads.json'))

    def issue(self, n):
        return next(i for i in self.world['issues'] if i['number'] == n)

    def say(self, body, n=3101, at='11:10'):
        self.pr['comments'].append(dict(id=n, at='2026-11-01T' + at + ':00Z', body='launch-fleet: ' + body))

    def run_fleet(self, *args):
        (self.dir / 'world.json').write_text(json.dumps(self.world))
        (self.dir / 'threads.json').write_text(json.dumps(self.threads))
        r = subprocess.run(['sh', os.environ.get('FLEET_SH', str(HERE / 'fleet.sh')), *args], env=self.env, cwd=self.dir, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_builder_with_a_driver_run_is_told_through_its_driver(self):
        self.pr['checks'][0]['conclusion'] = 'FAILURE'
        self.threads = self.threads[1:]
        runs = self.dir / 'runs.json'
        self.env['LAUNCH_FLEET_RUNS'] = str(runs)
        runs.write_text(json.dumps({'repo': 'example/public', 'runs': {'12': {'host': 'local', 'run': 'run-0a1b'}}}))
        self.assertEqual(self.run_fleet('wake', '12'), f'CI failed #31 for #12 at {SHA}: tell its builder, thread run:12\n')
        runs.write_text(json.dumps({'repo': 'example/other', 'runs': {}}))
        self.assertEqual(self.run_fleet('wake', '12'), 'look #12: the private runs file is unreadable\n')
        runs.unlink()
        self.assertEqual(self.run_fleet('wake', '12'), 'look #12: the private run map LAUNCH_FLEET_RUNS was not '
                                                       'restored from the private state\n')
        del self.env['LAUNCH_FLEET_RUNS']
        self.assertEqual(self.run_fleet('wake', '12'), 'look #12: no thread matches builder:12, and no private run '
                                                       'map LAUNCH_FLEET_RUNS was restored\n')

    def test_builder_found_by_title_and_checked_branch(self):
        self.pr['checks'][0]['conclusion'] = 'FAILURE'
        self.assertEqual(self.run_fleet('wake', '12'), f'CI failed #31 for #12 at {SHA}: tell its builder, thread thr_synbuilder\n')

    def test_builder_found_through_a_local_bare_list_or_a_cloud_children_answer_without_include_hidden(self):
        self.pr['checks'][0]['conclusion'] = 'FAILURE'
        for cli in ('local', 'cloud'):
            with self.subTest(cli=cli):
                self.env['FAKE_ROOM_CLI'] = cli
                self.threads[0]['hidden'] = cli == 'local'
                self.assertEqual(self.run_fleet('wake', '12'),
                                 f'CI failed #31 for #12 at {SHA}: tell its builder, thread thr_synbuilder\n')

    def test_a_cloud_answer_without_a_thread_list_is_out_of_reach(self):
        self.pr['checks'][0]['conclusion'] = 'FAILURE'
        self.env['FAKE_ROOM_CLI'] = 'cloud'
        for threads in ({'id': 'thr_synbuilder'}, 'thr_synbuilder', [{'title': '#12: Synthetic'}]):
            with self.subTest(threads=threads):
                self.threads = threads
                empty = json.dumps({'repo': self.world['repo'], 'threads': {}})
                self.assertEqual(self.run_fleet('wake', '12'),
                                 'look #12: private thread map LAUNCH_FLEET_STATE is unset; create it outside the '
                                 f'checkout with {empty}\n')

    def test_fresh_install_without_private_routing_files_discovers_builder_on_cloudroom(self):
        self.pr['checks'][0]['conclusion'] = 'FAILURE'
        self.env['FAKE_ROOM_CLI'] = 'cloud'
        self.env.pop('LAUNCH_FLEET_STATE', None)
        self.env.pop('LAUNCH_FLEET_RUNS', None)
        builder = self.threads[0]['id']
        self.assertEqual(self.run_fleet('wake', '12'),
                         f'CI failed #31 for #12 at {SHA}: tell its builder, thread {builder}\n')

    def test_missing_or_unreadable_private_thread_map_names_file_and_creation_shape(self):
        self.pr['checks'][0]['conclusion'] = 'FAILURE'
        (self.dir / 'world.json').write_text(json.dumps(self.world))
        (self.dir / 'threads.json').write_text(json.dumps(self.threads))
        expected_json = json.dumps({'repo': self.world['repo'], 'threads': {}})
        missing = self.dir / 'missing-state.json'
        self.env['LAUNCH_FLEET_STATE'] = str(missing)
        r = subprocess.run(['sh', os.environ.get('FLEET_SH', str(HERE / 'fleet.sh')), 'wake', '12'],
                           env=self.env, cwd=self.dir, capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)
        self.assertIn(f'records: private thread map LAUNCH_FLEET_STATE is missing; create it with {expected_json}',
                      r.stderr)
        self.assertNotIn(str(missing), r.stderr)

        missing.write_text(expected_json)
        builder = self.threads[0]['id']
        self.assertEqual(self.run_fleet('wake', '12'),
                         f'CI failed #31 for #12 at {SHA}: tell its builder, thread {builder}\n')

        self.env['LAUNCH_FLEET_STATE'] = 'relative-state.json'
        r = subprocess.run(['sh', os.environ.get('FLEET_SH', str(HERE / 'fleet.sh')), 'wake', '12'],
                           env=self.env, cwd=self.dir, capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)
        self.assertIn(
            f'records: LAUNCH_FLEET_STATE needs an absolute path; create it outside the checkout with {expected_json}',
            r.stderr)
        self.assertNotIn('relative-state.json', r.stderr)

        for bad_content in ('not-json-secret-value', json.dumps({'repo': 'example/other', 'threads': {}})):
            with self.subTest(bad_content=bad_content):
                missing.write_text(bad_content)
                self.env['LAUNCH_FLEET_STATE'] = str(missing)
                r = subprocess.run(['sh', os.environ.get('FLEET_SH', str(HERE / 'fleet.sh')), 'wake', '12'],
                                   env=self.env, cwd=self.dir, capture_output=True, text=True)
                self.assertEqual(r.returncode, 2)
                self.assertIn(
                    f'records: private thread map LAUNCH_FLEET_STATE could not be read; expected {expected_json}',
                    r.stderr)
                self.assertNotIn(str(missing), r.stderr)
                self.assertNotIn('not-json-secret-value', r.stderr)

    def test_driver_review_rechecks_nudges_and_archives_the_pull_request_run(self):
        runs = self.dir / 'runs.json'
        self.env['LAUNCH_FLEET_RUNS'] = str(runs)
        runs.write_text(json.dumps({'repo': 'example/public', 'runs': {
            '12': {'host': 'local', 'run': 'builder-run'},
            '31': {'host': 'local', 'run': 'reviewer-run'},
        }}))
        self.threads = []
        self.say(f'review started {SHA}\nDriver review: other-family')
        self.pr['head'] = NEW
        self.assertEqual(self.run_fleet('wake', '12'),
                         f're-check #31 for #12 at {NEW}: tell its reviewer, thread run:31\n')
        self.say('re-check sent ' + NEW, 3102, '11:15')
        self.assertEqual(self.run_fleet('wake', '12'),
                         f'check review #31 for #12 at {NEW}: no verdict 30 minutes after '
                         f'"re-check sent {NEW}"; read thread run:31 and tell it again (its record: comment 3102)\n')
        self.say('review told again ' + NEW, 3103, '11:20')
        self.assertEqual(self.run_fleet('wake', '12'),
                         f'check review #31 for #12 at {NEW}: still no verdict 30 minutes after it was told again; '
                         'archive thread run:31 and record review given up (its record: comment 3102)\n')
        self.issue(12)['state'] = 'CLOSED'
        self.pr.update(state='MERGED', mergedAt='2026-11-01T11:58:00Z')
        self.assertEqual(self.run_fleet('wake', '12'), 'archive #12: closed; archive run:12, run:31\n')

    def test_new_fleet_can_wake_a_driver_review_started_by_its_predecessor(self):
        runs = self.dir / 'runs.json'
        self.env['LAUNCH_FLEET_RUNS'] = str(runs)
        runs.write_text(json.dumps({'repo': 'example/public', 'runs': {
            '12': {'host': 'local', 'run': 'builder-run'},
            '31': {'host': 'local', 'run': 'reviewer-run'},
        }}))
        self.threads = []
        self.issue(10)['comments'].append(dict(id=1002, at='2026-11-01T11:15:00Z',
                                               body='launch-fleet: fleet active, loop fleet-10'))
        self.say(f'review started {SHA}\nDriver review: other-family')
        for head, expected in (
            (SHA, f'check review #31 for #12 at {SHA}: no verdict 30 minutes after "review started {SHA}"; '
                  'read thread run:31 and tell it again (its record: comment 3101)'),
            (NEW, f're-check #31 for #12 at {NEW}: tell its reviewer, thread run:31'),
        ):
            with self.subTest(head=head):
                self.pr['head'] = head
                lines = [line for line in self.run_fleet('spec', '10').splitlines() if '#31 for #12' in line]
                self.assertEqual(lines, [expected])

    def test_stopped_driver_review_cannot_borrow_a_replacements_run(self):
        runs = self.dir / 'runs.json'
        self.env['LAUNCH_FLEET_RUNS'] = str(runs)
        self.threads = [dict(id=THREAD, title='Review #31 at ' + NEW[:8], branch=None, archivedAt=None)]
        self.say(f'review given up {NEW}: no verdict\nDriver review: other-family')
        self.say(f'review told again {NEW}', 3102, '11:20')
        self.say(f'review started {NEW}\nDriver review: same-family', 3103, '11:30')
        runs.write_text(json.dumps({'repo': 'example/public', 'runs': {
            '12': {'host': 'local', 'run': 'builder-run'},
            '31': {'host': 'local', 'run': 'replacement-run'},
        }}))
        self.pr['head'] = NEW
        self.assertEqual(self.run_fleet('wake', '12'),
                         f'check review #31 for #12 at {NEW}: no verdict 30 minutes after '
                         f'"review started {NEW}"; read thread run:31 and tell it again (its record: comment 3103)\n')
        self.issue(12)['state'] = 'CLOSED'
        self.pr.update(state='MERGED', mergedAt='2026-11-01T11:58:00Z')
        self.assertEqual(self.run_fleet('wake', '12'), 'archive #12: closed; archive run:12, run:31\n')

    def test_finished_driver_review_without_live_run_allows_fresh_review_and_claim(self):
        runs = self.dir / 'runs.json'
        self.threads = [self.threads[0]]
        self.say(f'review started {SHA}\nDriver review: other-family')
        self.pr['comments'].append(dict(id=3102, at='2026-11-01T11:15:00Z', body=f'VERDICT: CHANGES at {SHA}'))
        self.pr['head'] = NEW
        for mode in ('stopped', 'unset'):
            with self.subTest(mode=mode):
                if mode == 'stopped':
                    self.env['LAUNCH_FLEET_RUNS'] = str(runs)
                    runs.write_text(json.dumps({'repo': 'example/public', 'runs': {
                        '12': {'host': 'local', 'run': 'builder-run'},
                        '31': {'host': 'local', 'run': 'reviewer-run', 'stopped': True},
                    }}))
                else:
                    self.env.pop('LAUNCH_FLEET_RUNS', None)
                self.assertEqual(self.run_fleet('wake', '12'),
                                 f'review #31 for #12 at {NEW}: a fresh reviewer\n')
                self.say('review starting ' + NEW, 3105, '11:20')
                try:
                    self.assertEqual(self.run_fleet('claim', '31', '3105'), 'go #31\n')
                finally:
                    self.pr['comments'].pop()

    def test_finished_driver_review_without_live_run_allows_merge(self):
        self.threads = [self.threads[0]]
        self.env.pop('LAUNCH_FLEET_RUNS', None)
        self.say(f'review started {SHA}\nDriver review: other-family')
        self.pr['comments'].append(dict(id=3102, at='2026-11-01T11:15:00Z', body=f'VERDICT: APPROVE at {SHA}'))
        out = self.run_fleet('wake', '12')
        self.assertTrue(out.startswith(f'merge #31 for #12 at {SHA}:'), out)

    def test_finished_driver_review_settled_after_recheck_allows_merge(self):
        self.threads = [self.threads[0]]
        self.env.pop('LAUNCH_FLEET_RUNS', None)
        self.say(f'review started {SHA}\nDriver review: other-family')
        self.pr['head'] = NEW
        self.say(f're-check sent {NEW}', 3102, '11:10')
        self.pr['comments'].append(dict(id=3103, at='2026-11-01T11:15:00Z', body=f'VERDICT: APPROVE at {NEW}'))
        out = self.run_fleet('wake', '12')
        self.assertTrue(out.startswith(f'merge #31 for #12 at {NEW}:'), out)

    def test_settled_non_driver_review_without_thread_allows_fresh_review_and_claim(self):
        self.threads = [self.threads[0]]
        self.say(f'review started {SHA}')
        self.pr['comments'].append(dict(id=3102, at='2026-11-01T11:15:00Z', body=f'VERDICT: CHANGES at {SHA}'))
        self.pr['head'] = NEW
        self.assertEqual(self.run_fleet('wake', '12'),
                         f'review #31 for #12 at {NEW}: a fresh reviewer\n')
        self.say('review starting ' + NEW, 3105, '11:20')
        try:
            self.assertEqual(self.run_fleet('claim', '31', '3105'), 'go #31\n')
        finally:
            self.pr['comments'].pop()

    def test_settled_non_driver_review_without_thread_allows_merge(self):
        self.threads = [self.threads[0]]
        self.say(f'review started {SHA}')
        self.pr['comments'].append(dict(id=3102, at='2026-11-01T11:15:00Z', body=f'VERDICT: APPROVE at {SHA}'))
        out = self.run_fleet('wake', '12')
        self.assertTrue(out.startswith(f'merge #31 for #12 at {SHA}:'), out)

    def test_settled_non_driver_review_after_recheck_allows_merge(self):
        self.threads = [self.threads[0]]
        self.say(f'review started {SHA}')
        self.pr['head'] = NEW
        self.say(f're-check sent {NEW}', 3102, '11:10')
        self.pr['comments'].append(dict(id=3103, at='2026-11-01T11:15:00Z', body=f'VERDICT: APPROVE at {NEW}'))
        out = self.run_fleet('wake', '12')
        self.assertTrue(out.startswith(f'merge #31 for #12 at {NEW}:'), out)

    def test_recheck_finds_original_reviewer(self):
        for private, suffix in [(False, ''), (True, ''),
                                (True, '\nSynthetic note'), (True, ' (synthetic note)')]:
            with self.subTest(private=private, suffix=suffix):
                self.world.update(private=private, repo='example/private' if private else 'example/public')
                self.env['GH_REPO'] = self.world['repo']
                self.env['LAUNCH_FLEET_NOW'] = '1793534400'
                self.pr['comments'] = []
                self.say('review started ' + SHA + (', thread ' + THREAD if private else '') + suffix)
                self.pr['head'] = NEW
                self.assertEqual(self.run_fleet('wake', '12'),
                    f're-check #31 for #12 at {NEW}: tell its reviewer, thread {THREAD}\n')
                self.say('re-check sent ' + NEW, 3102, '11:59')
                self.assertEqual(self.run_fleet('wake', '12'), '')
                self.env['LAUNCH_FLEET_NOW'] = '1793536200'
                self.assertEqual(self.run_fleet('wake', '12'),
                    f'check review #31 for #12 at {NEW}: no verdict 30 minutes after '
                    f'"re-check sent {NEW}"; read thread {THREAD} and tell it again (its record: comment 3102)\n')

    def test_quiet_reviewer_then_told_again(self):
        self.say('review started ' + SHA)
        out = self.run_fleet('wake', '12')
        self.assertIn('read thread ' + THREAD + ' and tell it again', out)
        self.say('review told again ' + SHA, 3102, '11:20')
        self.assertIn('archive thread ' + THREAD + ' and record review given up', self.run_fleet('wake', '12'))

    def test_given_up_at_later_commit_closes_whole_span(self):
        for private in [False, True]:
            with self.subTest(private=private):
                self.pr['comments'] = []
                self.say('review started ' + SHA)
                self.say('review given up ' + NEW + ': no verdict', 3102, '11:20')
                self.say('review told again ' + NEW, 3103, '11:30')
                self.pr['head'] = NEW
                if private:
                    path = self.dir / 'state.json'
                    path.write_text(json.dumps({'repo': self.world['repo'], 'threads': {f'review:31:{SHA}': THREAD, f'review:31:{NEW}': THREAD}}))
                    self.env['LAUNCH_FLEET_STATE'] = str(path)
                out = self.run_fleet('wake', '12')
                self.assertIn('a fresh reviewer', out)
                self.assertNotIn(THREAD, out)

    def test_edited_give_up_keeps_retired_identity_for_closure_only(self):
        for replacement in (SHA, NEW):
            for discovery in (True, False):
                with self.subTest(replacement=replacement, discovery=discovery):
                    self.pr['comments'] = []
                    self.pr.update(state='OPEN', mergedAt=None, head=replacement)
                    self.issue(12)['state'] = 'OPEN'
                    self.say('review given up ' + replacement + ': archive failed')
                    self.say('review told again ' + replacement, 3102, '11:20')
                    self.say('review started ' + replacement, 3103, '11:30')
                    fresh = 'thr_synfresh'
                    self.threads = [dict(id='thr_synbuilder', title='#12: Synthetic', branch='room/12-synthetic', archivedAt=None),
                        dict(id=THREAD, title='Review #31 at ' + SHA[:8], branch=None, archivedAt=None),
                        dict(id=fresh, title='Review #31 at ' + replacement[:8], branch=None, archivedAt=None)] if discovery else []
                    path = self.dir / 'private.json'
                    path.write_text(json.dumps({'repo': self.world['repo'], 'threads': {
                        'builder:12': 'thr_synbuilder',
                        'review:31:claim:3101': THREAD,
                        'review:31:claim:3103': fresh,
                        'review:31:' + replacement: fresh}}))
                    self.env['LAUNCH_FLEET_STATE'] = str(path)
                    active = self.run_fleet('wake', '12')
                    self.assertNotIn(THREAD, active)
                    self.pr['head'] = '42' * 20
                    self.assertEqual(self.run_fleet('wake', '12'),
                        f're-check #31 for #12 at {"42" * 20}: tell its reviewer, thread {fresh}\n')
                    self.issue(12)['state'] = 'CLOSED'
                    self.pr.update(state='MERGED', mergedAt='2026-11-01T11:58:00Z')
                    self.assertEqual(self.run_fleet('wake', '12'),
                        f'archive #12: closed; archive thr_synbuilder, {fresh}, {THREAD}\n')

    def test_replacement_edited_to_given_up_keeps_its_own_archive_identity(self):
        self.say('review started ' + SHA)
        self.say('review given up ' + SHA + ': archive failed', 3102, '11:15')
        self.say('review given up ' + SHA + ': replacement archive failed', 3103, '11:20')
        self.say('review told again ' + SHA, 3104, '11:25')
        self.say('review started ' + SHA, 3105, '11:30')
        second, fresh = 'thr_synsecond', 'thr_synfresh'
        self.threads.extend(dict(id=t, title='Review #31 at ' + SHA[:8], branch=None, archivedAt=None)
                            for t in (second, fresh))
        path = self.dir / 'private.json'
        path.write_text(json.dumps({'repo': self.world['repo'], 'threads': {
            'review:31:claim:3101': THREAD, 'review:31:claim:3103': second,
            'review:31:claim:3105': fresh, 'review:31:' + SHA: fresh}}))
        self.env['LAUNCH_FLEET_STATE'] = str(path)
        self.pr['head'] = NEW
        self.assertEqual(self.run_fleet('wake', '12'),
            f're-check #31 for #12 at {NEW}: tell its reviewer, thread {fresh}\n')
        self.issue(12)['state'] = 'CLOSED'
        self.pr.update(state='MERGED', mergedAt='2026-11-01T11:58:00Z')
        self.assertEqual(self.run_fleet('wake', '12'),
            f'archive #12: closed; archive thr_synbuilder, {fresh}, {THREAD}, {second}\n')

    def test_edited_give_up_can_archive_from_older_commit_map(self):
        self.issue(12)['state'] = 'CLOSED'
        self.pr.update(state='MERGED', mergedAt='2026-11-01T11:58:00Z', head=NEW)
        self.say('review given up ' + SHA + ': archive failed')
        self.say('review started ' + NEW, 3102, '11:20')
        fresh = 'thr_synfresh'
        self.threads.append(dict(id=fresh, title='Review #31 at ' + NEW[:8], branch=None, archivedAt=None))
        path = self.dir / 'private.json'
        path.write_text(json.dumps({'repo': self.world['repo'], 'threads': {
            'review:31:' + SHA: THREAD, 'review:31:' + NEW: fresh}}))
        self.env['LAUNCH_FLEET_STATE'] = str(path)
        self.assertEqual(self.run_fleet('wake', '12'),
            f'archive #12: closed; archive thr_synbuilder, {fresh}, {THREAD}\n')

    def test_ambiguous_builder_becomes_thread_free_look(self):
        self.pr['checks'][0]['conclusion'] = 'FAILURE'
        self.threads.append(dict(self.threads[0], id='thr_synduplicate'))
        out = self.run_fleet('wake', '12')
        self.assertIn('look #12:', out)
        self.assertNotRegex(out, r'\bthr_[A-Za-z0-9]')
        self.assertNotIn('tell its builder', out)

    def test_retried_builder_ignores_archived_quota_errored_thread(self):
        self.issue(12)['comments'] = [
            dict(id=1201, at='2026-11-01T10:00:00Z',
                 body='launch-fleet: start not tried: quota, resets 2026-11-01T11:30:00Z'),
            dict(id=1202, at='2026-11-01T11:35:00Z', body='launch-fleet: started'),
        ]
        self.threads = [
            dict(id='thr_syn-quota', title='#12: Synthetic', branch=None, archivedAt='2026-11-01T10:01:00Z'),
            dict(id='thr_syn-retry', title='#12: Synthetic', branch='room/12-retry', archivedAt=None),
            dict(id=THREAD, title='Review #31 at ' + SHA[:8], branch=None, archivedAt=None),
        ]
        path = self.dir / 'state.json'
        path.write_text(json.dumps({'repo': self.world['repo'], 'threads': {'builder:12': 'thr_syn-retry'}}))
        self.env['LAUNCH_FLEET_STATE'] = str(path)
        for cli in ('local', 'cloud'):
            with self.subTest(cli=cli):
                self.env['FAKE_ROOM_CLI'] = cli
                out = self.run_fleet('wake', '12')
                self.assertNotIn('two threads match builder:12', out)
                self.assertIn(f'review #31 for #12 at {SHA}:', out)
        self.threads.append(dict(id='thr_syn-secondlive', title='#12: Synthetic', branch=None, archivedAt=None))
        self.assertIn('look #12: two threads match builder:12', self.run_fleet('wake', '12'))

    def test_private_map_and_discovery_disagreement_is_a_look(self):
        self.pr['checks'][0]['conclusion'] = 'FAILURE'
        path = self.dir / 'state.json'
        path.write_text(json.dumps({'repo': self.world['repo'], 'threads': {'builder:12': 'thr_synother'}}))
        self.env['LAUNCH_FLEET_STATE'] = str(path)
        out = self.run_fleet('wake', '12')
        self.assertIn('look #12: private state and CloudRoom disagree', out)
        self.assertNotRegex(out, r'\bthr_[A-Za-z0-9]')

    def test_helper_titles_and_wrong_branches_are_not_builder_matches(self):
        self.pr['checks'][0]['conclusion'] = 'FAILURE'
        self.threads[0]['title'] = '#12 helper scout'
        out = self.run_fleet('wake', '12')
        self.assertIn('look #12: no thread matches builder:12', out)
        self.threads[0]['title'] = '#12: Builder'
        self.threads[0]['branch'] = 'room/12-wrong'
        self.assertIn('look #12: no thread matches builder:12', self.run_fleet('wake', '12'))

    def test_public_repo_refuses_legacy_record(self):
        self.issue(12)['comments'][0]['body'] = 'launch-fleet: started, thread thr_synbuilder'
        self.pr['checks'][0]['conclusion'] = 'FAILURE'
        out = self.run_fleet('wake', '12')
        self.assertIn('look #12: legacy thread record is not accepted in public', out)
        self.assertNotRegex(out, r'\bthr_[A-Za-z0-9]')

    def test_public_nightly_claim_is_reconciled_without_repeating_delivery(self):
        self.world['runs'] = [dict(id=801, run_attempt=1, head_sha='81' * 20, head_branch='main', path='.github/workflows/ci.yml', event='schedule', status='completed', conclusion='failure')]
        self.world['commitComments'] = [dict(id=9001, commit_id='81' * 20, body='launch-fleet: nightly telling 801 attempt 1')]
        out = self.run_fleet('check')
        self.assertIn('; reconcile comment 9001; sender in private state', out)
        self.world['commitComments'].append(dict(id=9002, commit_id='81' * 20, body='launch-fleet: nightly uncertain 801 attempt 1'))
        self.assertNotIn('nightly red', self.run_fleet('check'))

    def test_interrupted_parked_review_gets_one_claimed_retry(self):
        self.say(f'review started {SHA}')
        self.pr['comments'] += [
            dict(id=3102, at='2026-11-01T10:30:00Z',
                 body=f'VERDICT: CHANGES at {SHA}\n\nNext: park R2 as a decision for Jake.'),
            dict(id=3103, at='2026-11-01T10:35:00Z',
                 body=f'**Orchestrator decision:** log and merge: R2 at {SHA}. Polish issues: #64. Why: synthetic.'),
        ]
        due = f"decision #31 for #12 at {SHA}: Jake's answer in comment 3103"
        self.assertIn(due + '; act on it', self.run_fleet('wake', '31'))

        self.say(f'findings sent {SHA}: decision 3103: log and merge', 3104, '11:40')
        self.assertEqual(self.run_fleet('wake', '31'), '')
        self.env['LAUNCH_FLEET_NOW'] = str(1793534400 + 600)
        self.assertEqual(self.run_fleet('wake', '31'),
                         f're-check #31 for #12 at {SHA}: parked decision 3103 still needs a replacement report\n')

        self.say(f'review starting {SHA}\nDecision retry: 3103', 3105, '12:10')
        self.assertEqual(self.run_fleet('claim', '31', '3105'), 'go #31\n')
        self.say(f'review starting {SHA}\nDecision retry: 3103', 3106, '12:11')
        self.assertIn('withdraw #31:', self.run_fleet('claim', '31', '3106'))
        self.assertEqual(self.run_fleet('wake', '31'), '')

        self.env['LAUNCH_FLEET_NOW'] = str(1793534400 + 2400)
        self.assertEqual(self.run_fleet('wake', '31'),
                         f'look #31: decision 3103 still needs a replacement review at {SHA} after its retry\n')

        self.pr['comments'] = self.pr['comments'][:4]
        self.pr['comments'].append(dict(id=3107, at='2026-11-01T12:11:00Z',
                                        body=f'VERDICT: APPROVE at {SHA}'))
        self.assertNotIn('decision #31', self.run_fleet('wake', '31'))

    def test_public_resume_claim_wins_once(self):
        self.issue(12)['comments'] += [dict(id=1202, at='2026-11-01T11:00:00Z', body='launch-fleet: waiting for #11'),
            dict(id=1203, at='2026-11-01T11:59:00Z', body='launch-fleet: resume starting 1202 for #11')]
        self.assertEqual(self.run_fleet('claim', '12', '1203'), 'go #12\n')


    def test_long_form_resume_claim_keeps_its_private_thread(self):
        outs = []
        for ref in ('#11', 'Example/Public#11'):
            with self.subTest(ref=ref):
                self.issue(12)['comments'] = self.issue(12)['comments'][:1] + [
                    dict(id=1202, at='2026-11-01T11:00:00Z', body='launch-fleet: waiting for #11'),
                    dict(id=1203, at='2026-11-01T11:40:00Z', body=f'launch-fleet: resume starting 1202 for {ref}')]
                path = self.dir / 'private.json'
                path.write_text(json.dumps({'repo': self.world['repo'], 'threads': {'comment:1203': THREAD}}))
                self.env['LAUNCH_FLEET_STATE'] = str(path)
                outs.append(self.run_fleet('wake', '12'))
        self.assertIn('reconcile resume #12: wait comment 1202 for #11; reconcile comment 1203', outs[0])
        self.assertEqual(outs[1], outs[0])

def load(path, name):
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class OpsPass(unittest.TestCase):
    ACTIONS = ('builder_start', 'review_start', 'delivery', 'hold_release', 'merge')

    @classmethod
    def setUpClass(cls):
        cls.records = load(HERE / 'records.py', 'fleet_records')
        cls.effects = load(HERE / 'effects.py', 'fleet_effects')
        cls.examples = json.loads((HERE.parent / 'test/ops-protocol/examples.json').read_text())

    def setUp(self):
        self.refs = {}
        self.called = []
        self.generations = [self.generation(1, 'primary')]

    def generation(self, n, owner):
        claim = dict(self.examples['generation'], id=f'generation-{n}', generation=n,
                     previous_generation=n - 1, owner=owner)
        claim['ref'] = self.effects.claim_ref(claim)
        return claim

    def snapshot(self, generation, owner, intents=()):
        snapshot = dict(self.examples['snapshot'], generation=generation, owner=owner, holds=[],
                        intents=list(intents))
        return snapshot

    def operation(self, action, generation, owner, sequence=1, ticket=None):
        intent = dict(self.examples['intent'], id=f'intent-{action.replace("_", "-")}', action=action,
                      sequence=sequence)
        if ticket:
            intent['ticket'] = ticket
        intent['operation_key'] = self.effects.operation_key(intent)
        claim = dict(self.examples['operation'], id=f'claim-{action.replace("_", "-")}-g{generation}',
                     generation=generation, previous_generation=generation - 1, owner=owner,
                     intent_id=intent['id'], operation_key=intent['operation_key'], ticket=intent['ticket'])
        claim['ref'] = self.effects.claim_ref(claim)
        return dict(intent=intent, claim=claim, history=[], snapshot=self.snapshot(generation, owner, [intent]))

    def create(self, ref, commit):
        if ref in self.refs:
            return 'exists'
        self.refs[ref] = commit
        return 'created'

    def run_pass(self, generation, owner, operations):
        view = {'pass': {'generation': generation, 'owner': owner},
                'generations': self.generations, 'operations': operations}
        return self.records.ops_pass(view, lambda *args: self.called.append(args))

    def states(self, results):
        return [(r['state'], r['reason']) for r in results]

    def take_over(self):
        claim = self.generation(2, 'standby')
        snapshot = self.snapshot(1, 'primary')
        self.assertEqual(self.effects.admit_claim(claim, snapshot, 'e' * 40, self.create), 'admitted')
        rival = dict(claim, id='generation-2-rival', owner='primary')
        self.assertEqual(self.effects.admit_claim(rival, snapshot, 'f' * 40, self.create), 'duplicate')
        self.generations.append(claim)

    def test_takeover_fences_the_old_generation_before_every_effect(self):
        primary = [self.operation(a, 1, 'primary') for a in self.ACTIONS]
        self.assertEqual(self.states(self.run_pass(1, 'primary', primary)), [('disabled', 'unfenced_effect')] * 5)
        self.take_over()
        self.assertEqual(self.states(self.run_pass(1, 'primary', primary)), [('refused', 'stale_claim')] * 5)
        standby = [self.operation(a, 2, 'standby') for a in self.ACTIONS]
        self.assertEqual(self.states(self.run_pass(2, 'standby', standby)), [('disabled', 'unfenced_effect')] * 5)
        self.assertEqual(self.states(self.run_pass(2, 'primary', standby)), [('refused', 'stale_claim')] * 5)
        stale_read = self.operation('builder_start', 2, 'standby')
        stale_read['snapshot'] = dict(stale_read['snapshot'], generation=1, owner='primary')
        self.assertEqual(self.states(self.run_pass(2, 'standby', [stale_read])), [('refused', 'stale_claim')])
        self.assertEqual(self.called, [])

    def test_project_and_spec_paths_cannot_both_dispatch_one_operation(self):
        project = self.operation('review_start', 1, 'primary')
        spec = self.operation('review_start', 1, 'primary')
        self.assertEqual(project['intent']['operation_key'], spec['intent']['operation_key'])
        results = self.run_pass(1, 'primary', [project, spec])
        self.assertEqual(self.states(results), [('disabled', 'unfenced_effect'), ('duplicate', 'record_only')])
        self.assertEqual(len({r['operation_key'] for r in results}), 1)
        self.assertEqual(project['claim']['ref'], spec['claim']['ref'])
        for path, want in ((project, 'admitted'), (spec, 'duplicate')):
            admit = self.effects.admit_claim(path['claim'], path['snapshot'], 'e' * 40, self.create)
            self.assertEqual(admit, want)
        self.assertEqual(self.called, [])

    def test_takeover_keeps_intentional_stops_and_uncertain_starts(self):
        self.take_over()
        paused = self.operation('builder_start', 2, 'standby')
        paused['snapshot']['paused'] = True
        uncertain = self.operation('builder_start', 2, 'standby', ticket=9002)
        uncertain['snapshot'] = dict(uncertain['snapshot'], ticket=9002)
        transport = dict(self.examples['transport'], intent_id=uncertain['intent']['id'], ticket=9002,
                         operation_key=uncertain['intent']['operation_key'], state='accepted', generation=1)
        uncertain['history'] = [transport]
        self.assertEqual(self.states(self.run_pass(2, 'standby', [paused, uncertain])),
                         [('refused', 'paused_or_revoked'), ('reconcile', 'uncertain_outcome')])
        self.assertEqual(self.called, [])

    def test_failed_operation_does_not_block_unrelated_due_work(self):
        broken = self.operation('delivery', 1, 'primary', ticket=9002)
        broken['intent'] = dict(broken['intent'], sequence=0)
        later = self.operation('review_start', 1, 'primary')
        results = self.run_pass(1, 'primary', [broken, later])
        self.assertEqual(self.states(results), [('refused', 'incomplete_read'), ('disabled', 'unfenced_effect')])

    def test_incomplete_or_forked_generation_history_selects_no_owner(self):
        for history in ([self.generation(1, 'primary'), self.generation(3, 'standby')],
                        [self.generation(1, 'primary'), self.generation(1, 'standby')],
                        [dict(self.generation(1, 'primary'), scope='operation')]):
            with self.subTest(history=[(c['generation'], c['owner']) for c in history]):
                self.generations = history
                with self.assertRaises(ValueError):
                    self.run_pass(1, 'primary', [self.operation('builder_start', 1, 'primary')])
        self.generations = []
        self.assertEqual(self.states(self.run_pass(0, None, [self.operation('builder_start', 1, 'primary')])),
                         [('refused', 'stale_claim')])

    def test_r5_owner_from_another_fleet_is_foreign(self):
        for field, value in (('spec', 9999), ('repository', 'synthetic/other')):
            with self.subTest(field=field):
                foreign = dict(self.generation(1, 'primary'), **{field: value})
                foreign['ref'] = self.effects.claim_ref(foreign)
                self.generations = [foreign]
                results = self.run_pass(1, 'primary', [self.operation(a, 1, 'primary') for a in self.ACTIONS])
                self.assertEqual(self.states(results), [('refused', 'stale_claim')] * 5)
        self.assertEqual(self.called, [])

    def accepted(self, operation, generation=1):
        return dict(self.examples['transport'], intent_id=operation['intent']['id'],
                    operation_key=operation['intent']['operation_key'], state='accepted', generation=generation)

    def test_r6_uncertainty_wins_over_stale_and_duplicate_classification(self):
        old = self.operation('builder_start', 1, 'primary')
        old['history'] = [self.accepted(old)]
        self.take_over()
        self.assertEqual(self.states(self.run_pass(1, 'primary', [old])), [('reconcile', 'uncertain_outcome')])
        first = self.operation('review_start', 2, 'standby')
        second = self.operation('review_start', 2, 'standby')
        second['history'] = [self.accepted(second, 2)]
        self.assertEqual(self.states(self.run_pass(2, 'standby', [first, second])),
                         [('reconcile', 'uncertain_outcome'), ('duplicate', 'record_only')])
        self.assertEqual(self.called, [])

    def test_r6_malformed_first_copy_does_not_consume_the_key(self):
        bad = self.operation('delivery', 1, 'primary')
        bad['claim'] = dict(bad['claim'], generation=7)
        good = self.operation('delivery', 1, 'primary')
        self.assertEqual(self.states(self.run_pass(1, 'primary', [bad, good])),
                         [('refused', 'incomplete_read'), ('disabled', 'unfenced_effect')])
        mismatched = self.operation('delivery', 1, 'primary')
        mismatched['claim'] = dict(mismatched['claim'], intent_id='intent-other')
        self.assertEqual(self.states(self.run_pass(1, 'primary', [mismatched, good])),
                         [('refused', 'stale_binding'), ('disabled', 'unfenced_effect')])

    def test_r6_stale_or_mismatched_first_copy_never_hides_current_work(self):
        self.take_over()
        stale = self.operation('delivery', 1, 'primary')
        current = self.operation('delivery', 2, 'standby')
        self.assertEqual(stale['intent']['operation_key'], current['intent']['operation_key'])
        self.assertEqual(self.states(self.run_pass(2, 'standby', [stale, current])),
                         [('refused', 'stale_claim'), ('disabled', 'unfenced_effect')])
        mismatched = self.operation('review_start', 2, 'standby')
        mismatched['claim'] = dict(mismatched['claim'], intent_id='intent-other')
        mismatched['history'] = [self.accepted(mismatched, 2)]
        valid = self.operation('review_start', 2, 'standby')
        self.assertEqual(self.states(self.run_pass(2, 'standby', [mismatched, valid])),
                         [('refused', 'stale_binding'), ('reconcile', 'uncertain_outcome')])
        self.assertEqual(self.called, [])

    def test_r6_stale_claim_with_a_current_snapshot_consumes_nothing(self):
        self.take_over()
        stale = self.operation('delivery', 1, 'primary')
        current = self.operation('delivery', 2, 'standby')
        stale['snapshot'] = current['snapshot']
        self.assertEqual(self.states(self.run_pass(2, 'standby', [stale, current])),
                         [('refused', 'stale_claim'), ('disabled', 'unfenced_effect')])
        self.assertEqual(self.called, [])

    def test_standby_reconstructs_builder_and_reviewer_routes_from_durable_state(self):
        saved = {'builder:12': 'thr_synbuilder', f'review:31:{SHA}': THREAD}
        threads = [dict(id='thr_synbuilder', title='#12: Synthetic', branch='room/12-synthetic'),
                   dict(id=THREAD, title='Review #31 at ' + SHA[:8], branch=None)]
        for discovered in (threads, None):
            self.assertEqual(self.records.builder_thread(12, 'room/12-synthetic', discovered, saved),
                             ('thr_synbuilder', None))
            self.assertEqual(self.records.reviewer_thread(31, SHA, discovered, saved), (THREAD, None))
        unset = ('private thread map LAUNCH_FLEET_STATE is unset; create it outside the checkout with '
                 + json.dumps({'repo': '<owner/name>', 'threads': {}}))
        self.assertEqual(self.records.builder_thread(12, 'room/12-synthetic', None, {}), (None, unset))
        self.env_state = os.environ.get('LAUNCH_FLEET_STATE')
        os.environ['LAUNCH_FLEET_STATE'] = '/tmp/openwiz-routing-present.json'
        try:
            self.assertEqual(self.records.builder_thread(12, 'room/12-synthetic', None, {}),
                             (None, 'thread discovery is out of reach'))
        finally:
            if self.env_state is None:
                os.environ.pop('LAUNCH_FLEET_STATE', None)
            else:
                os.environ['LAUNCH_FLEET_STATE'] = self.env_state

    def test_command_line_pass_prints_one_result_per_operation(self):
        view = {'pass': {'generation': 1, 'owner': 'primary'}, 'generations': self.generations,
                'operations': [self.operation('merge', 1, 'primary')]}
        done = subprocess.run([sys.executable, '-I', str(HERE / 'records.py'), 'ops-pass'],
                              input=json.dumps(view), capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        [line] = done.stdout.splitlines()
        result = self.effects.read_record(line)
        self.assertEqual((result['state'], result['reason'], result['effects']), ('disabled', 'unfenced_effect', []))
        view['generations'] = [self.generation(2, 'standby')]
        done = subprocess.run([sys.executable, '-I', str(HERE / 'records.py'), 'ops-pass'],
                              input=json.dumps(view), capture_output=True, text=True, timeout=30)
        self.assertEqual((done.returncode, done.stdout), (2, ''))


def wake_steps():
    section = (HERE.parent / 'SKILL.md').read_text().split('\n## Each wake\n')[1].split('\n| Line |')[0]
    steps = []
    for line in section.splitlines():
        if re.match(r'\d+\. ', line):
            steps.append(line)
        elif steps and line.startswith('   '):
            steps[-1] += '\n' + line
    return steps


def step_with(text):
    found = [i for i, step in enumerate(wake_steps()) if text in step]
    assert len(found) == 1, (text, found)
    return found[0]


class CrossRepositoryReviews(unittest.TestCase):
    TOOLS, LOCAL = 'thr_t-tools31', 'thr_l-local31'

    @classmethod
    def setUpClass(cls):
        cls.records = load(HERE / 'records.py', 'fleet_records_cross')

    def pull(self, repository, records):
        return dict(number=31, repository=dict(nameWithOwner=repository), commits={'nodes': []},
                    comments={'nodes': [dict(databaseId=i, createdAt=f'2026-11-01T11:{i % 100:02d}:00Z', body=b)
                                        for i, b in records]})

    def routes(self, state, *pulls, threads=None):
        ticket = dict(number=12, comments={'nodes': []}, closedByPullRequestsReferences={'nodes': list(pulls)})
        world = self.records.annotate({'specs': [], 'singles': [ticket]}, 'example/public', False, threads, state)
        return [[(c['resolvedThread'], c['recordError']) for c in p['comments']['nodes'][1:]]
                for p in world['singles'][0]['closedByPullRequestsReferences']['nodes']]

    def test_another_repositorys_pull_request_reads_its_own_qualified_key(self):
        started = [(3101, 'launch-fleet: review started ' + SHA), (3102, 'launch-fleet: re-check sent ' + NEW)]
        state = {f'review:31:{SHA}': self.LOCAL, f'review:Example/Tools#31:{SHA}': self.TOOLS}
        self.assertEqual(self.routes(state, self.pull('example/public', started), self.pull('example/tools', started)),
                         [[(self.LOCAL, None)], [(self.TOOLS, None)]])

    def test_this_repositorys_bare_key_never_routes_a_same_numbered_pull_request_elsewhere(self):
        started = [(3101, 'launch-fleet: review started ' + SHA), (3102, 'launch-fleet: re-check sent ' + NEW)]
        unset = ('private thread map LAUNCH_FLEET_STATE is unset; create it outside the checkout with '
                 + json.dumps({'repo': 'example/public', 'threads': {}}))
        self.assertEqual(self.routes({f'review:31:{SHA}': self.LOCAL}, self.pull('example/tools', started)),
                         [[(None, unset)]])
        self.assertEqual(self.routes({f'review:31:{SHA}': self.LOCAL}, self.pull('Example/Public', started)),
                         [[(self.LOCAL, None)]])

    def test_discovery_never_gives_another_repositorys_pull_request_this_repositorys_reviewer(self):
        started = [(3101, 'launch-fleet: review started ' + SHA), (3102, 'launch-fleet: re-check sent ' + NEW)]
        local = dict(id=self.LOCAL, title='Review #31 at ' + SHA[:8], branch=None)
        tools = dict(id=self.TOOLS, title='Review Example/Tools#31 at ' + SHA[:8], branch=None)
        self.assertEqual(self.routes({}, self.pull('example/public', started), self.pull('example/tools', started),
                                     threads=[local]),
                         [[(self.LOCAL, None)], [(None, f'no thread matches review:example/tools#31:{SHA}')]])
        self.assertEqual(self.routes({}, self.pull('example/public', started), self.pull('example/tools', started),
                                     threads=[local, tools]),
                         [[(self.LOCAL, None)], [(self.TOOLS, None)]])

    def test_another_repositorys_edited_give_up_archives_from_its_own_claim_key(self):
        gave_up = [(3101, f'launch-fleet: review given up {SHA}: no verdict'),
                   (3102, f'launch-fleet: review told again {SHA}')]
        state = {'review:31:claim:3101': self.LOCAL, 'review:example/tools#31:claim:3101': self.TOOLS}
        ticket = dict(number=12, comments={'nodes': []},
                      closedByPullRequestsReferences={'nodes': [self.pull('example/tools', gave_up)]})
        world = self.records.annotate({'specs': [], 'singles': [ticket]}, 'example/public', False, [], state)
        first = world['singles'][0]['closedByPullRequestsReferences']['nodes'][0]['comments']['nodes'][0]
        self.assertEqual(first.get('archiveThread'), self.TOOLS)


class Dispatcher(unittest.TestCase):

    def test_a_nightly_only_tick_reaches_its_alert_and_the_status_check_before_any_no_work_exit(self):
        r = subprocess.run(['sh', str(HERE / 'fleet.sh'), 'wake'], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 2, 'fleet.sh wake with no numbers is a usage refusal')
        tick = next(x for x in wake_steps()[step_with('Read what is due')].splitlines() if 'safety-net tick' in x)
        self.assertRegex(tick, r'`fleet\.sh wake <numbers>`[^;]*only when',
                         'the safety net runs fleet.sh wake only when its lines name numbers')
        self.assertIn('`nightly red` lines', tick)
        exit_step = step_with('--reason "nothing due"')
        self.assertGreater(exit_step, step_with('status.py repair'), 'the no-work exit comes before the status check')
        self.assertGreater(exit_step, step_with('**Do every line**'), 'the no-work exit comes before the due lines')

    def test_only_the_claimable_lines_claim_and_merge_and_archive_keep_their_own_guards(self):
        step = wake_steps()[step_with('fleet.sh claim')]
        sentence = next(x for x in re.split(r'(?<=\.) ', step) if 'fleet.sh claim' in x)
        scoped = set(re.findall(r'`(start|review|resume|release|merge|archive|nightly red|re-test|CI failed)\b[^`]*`',
                                sentence))
        self.assertEqual(scoped, {'start', 'review', 'resume', 'release'}, sentence)
        self.assertRegex(step, r'`merge`[^.]*Merging', 'a merge line keeps its own guards')
        self.assertRegex(step, r'`archive`', 'an archive line keeps its own guard')


    def test_the_archive_settles_with_the_flow_inputs_and_never_archives_on_a_refused_settlement(self):
        lines = (HERE.parent / 'references/merging.md').read_text().splitlines()
        row = next(x for x in lines if x.startswith('| `archive #N` |'))
        merge = next(x for x in lines if x.startswith('4. **Merge:**'))
        self.assertIn("private flow files after `--`", merge)
        settle = row.split('merge.py" settle', 1)[1]
        self.assertRegex(settle.split('Archive the agents')[0], r"private flow files after `--`",
                         'settle gets the same flow inputs as merge')
        refused = settle.split('`refused:`', 1)[1].split('Archive the agents')[0]
        self.assertNotIn('archive goes ahead', refused)
        self.assertRegex(refused, r'leaves? the `archive` line for a later wake',
                         'a refused settlement keeps its retry: the archive waits')


class RoutedStartedClaim(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.records = load(HERE / 'records.py', 'fleet_records_routed')

    def test_routed_model_on_line_two_still_resolves_builder_thread(self):
        builder = 'thr_b-routed7'
        thread = dict(id=builder, title='#7: synthetic ticket', branch=None)
        routed = dict(number=7, comments={'nodes': [
            dict(databaseId=701, createdAt='2026-11-01T11:01:00Z', body='launch-fleet: started\nrouted: neon')
        ]}, closedByPullRequestsReferences={'nodes': []})
        world = self.records.annotate({'specs': [], 'singles': [routed]}, 'example/public', False, [thread], {})
        comment = world['singles'][0]['comments']['nodes'][0]
        self.assertEqual(comment['resolvedThread'], builder)
        self.assertIsNone(comment['recordError'])

        inline = dict(number=7, comments={'nodes': [
            dict(databaseId=702, createdAt='2026-11-01T11:02:00Z', body='launch-fleet: started (routed: neon)')
        ]}, closedByPullRequestsReferences={'nodes': []})
        bad = self.records.annotate({'specs': [], 'singles': [inline]}, 'example/public', False, [thread], {})
        self.assertIsNone(bad['singles'][0]['comments']['nodes'][0].get('resolvedThread'))


class FinishedDriverReview(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.records = load(HERE / 'records.py', 'fleet_records_driver_finished')

    def annotate(self, comment_rows, runs_payload=None, unreadable=False, missing=False):
        with tempfile.TemporaryDirectory() as tmp:
            old_runs = os.environ.get('LAUNCH_FLEET_RUNS')
            try:
                if missing:
                    os.environ['LAUNCH_FLEET_RUNS'] = str(Path(tmp) / 'missing-runs.json')
                elif unreadable:
                    path = Path(tmp) / 'runs.json'
                    path.write_text('{not-json')
                    os.environ['LAUNCH_FLEET_RUNS'] = str(path)
                elif runs_payload is not None:
                    path = Path(tmp) / 'runs.json'
                    path.write_text(json.dumps(runs_payload))
                    os.environ['LAUNCH_FLEET_RUNS'] = str(path)
                else:
                    os.environ.pop('LAUNCH_FLEET_RUNS', None)
                pr = dict(number=31, commits={'nodes': []}, comments={'nodes': [
                    dict(databaseId=i, createdAt=f'2026-11-01T11:{i % 60:02d}:00Z', body=b)
                    for i, b in comment_rows
                ]})
                ticket = dict(number=12, comments={'nodes': []}, closedByPullRequestsReferences={'nodes': [pr]})
                world = self.records.annotate({'specs': [], 'singles': [ticket]}, 'example/public', False, [], {})
                return world['singles'][0]['closedByPullRequestsReferences']['nodes'][0]['comments']['nodes']
            finally:
                if old_runs is None:
                    os.environ.pop('LAUNCH_FLEET_RUNS', None)
                else:
                    os.environ['LAUNCH_FLEET_RUNS'] = old_runs

    def test_settled_driver_review_closes_without_error_when_run_is_stopped_or_absent(self):
        rows = [
            (1, f'launch-fleet: review started {SHA}\nDriver review: other-family'),
            (2, f'VERDICT: CHANGES at {SHA}\n\n- R1 finding'),
        ]
        for payload in (None, {'repo': 'example/public', 'runs': {'31': {'host': 'local', 'run': 'r1', 'stopped': True}}}):
            nodes = self.annotate(rows, runs_payload=payload)
            self.assertIsNone(nodes[0]['resolvedThread'])
            self.assertIsNone(nodes[0]['recordError'])
            self.assertTrue(nodes[0].get('reviewClosed'))

    def test_live_driver_review_keeps_run_route_even_after_verdict(self):
        rows = [
            (1, f'launch-fleet: review started {SHA}\nDriver review: other-family'),
            (2, f'VERDICT: CHANGES at {SHA}'),
        ]
        nodes = self.annotate(rows, runs_payload={'repo': 'example/public', 'runs': {'31': {'host': 'local', 'run': 'r1'}}})
        self.assertEqual(nodes[0]['resolvedThread'], 'run:31')
        self.assertIsNone(nodes[0]['recordError'])
        self.assertFalse(nodes[0].get('reviewClosed'))

    def test_unsettled_prose_verdict_second_round_and_unreadable_runs_keep_error(self):
        no_verdict = [(1, f'launch-fleet: review started {SHA}\nDriver review: other-family')]
        self.assertEqual(self.annotate(no_verdict)[0]['recordError'], 'no live private driver run for reviewer #31')

        prose_verdict = [
            (1, f'launch-fleet: review started {SHA}\nDriver review: other-family'),
            (2, f'Example:\n\nVERDICT: CHANGES at {SHA}'),
        ]
        self.assertEqual(self.annotate(prose_verdict)[0]['recordError'], 'no live private driver run for reviewer #31')

        earlier_verdict = [
            (1, f'VERDICT: CHANGES at {SHA}'),
            (2, f'launch-fleet: review started {SHA}\nDriver review: other-family'),
        ]
        self.assertEqual(self.annotate(earlier_verdict)[1]['recordError'], 'no live private driver run for reviewer #31')

        round_two_open = [
            (1, f'launch-fleet: review started {SHA}\nDriver review: other-family'),
            (2, f'VERDICT: CHANGES at {SHA}'),
            (3, f'launch-fleet: re-check sent {NEW}'),
        ]
        nodes = self.annotate(round_two_open)
        self.assertIsNone(nodes[0]['recordError'])
        self.assertTrue(nodes[0].get('reviewClosed'))
        self.assertEqual(nodes[2]['recordError'], 'no live private driver run for reviewer #31')

        settled = [
            (1, f'launch-fleet: review started {SHA}\nDriver review: other-family'),
            (2, f'VERDICT: CHANGES at {SHA}'),
        ]
        self.assertEqual(self.annotate(settled, unreadable=True)[0]['recordError'],
                         'no live private driver run for reviewer #31')
        self.assertEqual(self.annotate(settled, missing=True)[0]['recordError'],
                         'no live private driver run for reviewer #31')

    def test_settled_recheck_closes_earlier_span_records_without_closing_later_open_round(self):
        third = '3' * 40
        settled_recheck = [
            (1, f'launch-fleet: review started {SHA}\nDriver review: other-family'),
            (2, f'launch-fleet: re-check sent {NEW}'),
            (3, f'VERDICT: APPROVE at {NEW}\n\nLooks good.'),
        ]
        for payload in (None, {'repo': 'example/public', 'runs': {'31': {'host': 'local', 'run': 'r1', 'stopped': True}}}):
            nodes = self.annotate(settled_recheck, runs_payload=payload)
            for idx in (0, 1):
                self.assertIsNone(nodes[idx]['resolvedThread'])
                self.assertIsNone(nodes[idx]['recordError'])
                self.assertTrue(nodes[idx].get('reviewClosed'))

        live_nodes = self.annotate(settled_recheck, runs_payload={'repo': 'example/public', 'runs': {'31': {'host': 'local', 'run': 'r1'}}})
        for idx in (0, 1):
            self.assertEqual(live_nodes[idx]['resolvedThread'], 'run:31')
            self.assertIsNone(live_nodes[idx]['recordError'])
            self.assertFalse(live_nodes[idx].get('reviewClosed'))

        self.assertEqual(self.annotate(settled_recheck, unreadable=True)[0]['recordError'],
                         'no live private driver run for reviewer #31')
        self.assertEqual(self.annotate(settled_recheck, missing=True)[1]['recordError'],
                         'no live private driver run for reviewer #31')

        round_three_open = [
            (1, f'launch-fleet: review started {SHA}\nDriver review: other-family'),
            (2, f'launch-fleet: review told again {SHA}'),
            (3, f'launch-fleet: re-check sent {NEW}'),
            (4, f'VERDICT: CHANGES at {NEW}\n\n- R1 finding'),
            (5, f'launch-fleet: re-check sent {third}'),
        ]
        nodes = self.annotate(round_three_open)
        for idx in (0, 1, 2):
            self.assertIsNone(nodes[idx]['resolvedThread'])
            self.assertIsNone(nodes[idx]['recordError'])
            self.assertTrue(nodes[idx].get('reviewClosed'))
        self.assertEqual(nodes[4]['recordError'], 'no live private driver run for reviewer #31')
        self.assertFalse(nodes[4].get('reviewClosed'))


class FinishedNonDriverReview(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.records = load(HERE / 'records.py', 'fleet_records_non_driver_finished')

    def annotate(self, comment_rows, threads=(), state=None, pr_repo=None, state_env=None):
        old_state = os.environ.get('LAUNCH_FLEET_STATE')
        try:
            if state_env is None:
                os.environ.pop('LAUNCH_FLEET_STATE', None)
            else:
                os.environ['LAUNCH_FLEET_STATE'] = state_env
            pr = dict(number=31, commits={'nodes': []}, comments={'nodes': [
                dict(databaseId=i, createdAt=f'2026-11-01T11:{i % 60:02d}:00Z', body=b)
                for i, b in comment_rows
            ]})
            if pr_repo:
                pr['repository'] = {'nameWithOwner': pr_repo}
            ticket = dict(number=12, comments={'nodes': []}, closedByPullRequestsReferences={'nodes': [pr]})
            thread_list = None if threads is None else list(threads)
            world = self.records.annotate(
                {'specs': [], 'singles': [ticket]}, 'example/public', False, thread_list, dict(state or {}))
            return world['singles'][0]['closedByPullRequestsReferences']['nodes'][0]['comments']['nodes']
        finally:
            if old_state is None:
                os.environ.pop('LAUNCH_FLEET_STATE', None)
            else:
                os.environ['LAUNCH_FLEET_STATE'] = old_state

    def test_settled_non_driver_review_closes_without_error_when_no_thread_matches(self):
        for verdict in ('CHANGES', 'APPROVE'):
            for pr_repo in (None, 'example/skills'):
                with self.subTest(verdict=verdict, pr_repo=pr_repo):
                    rows = [
                        (1, f'launch-fleet: review started {SHA}'),
                        (2, f'VERDICT: {verdict} at {SHA}\n\nSummary.'),
                    ]
                    nodes = self.annotate(rows, threads=[], pr_repo=pr_repo)
                    self.assertIsNone(nodes[0]['resolvedThread'])
                    self.assertIsNone(nodes[0]['recordError'])
                    self.assertTrue(nodes[0].get('reviewClosed'))

    def test_live_non_driver_thread_keeps_route_even_after_verdict(self):
        rows = [
            (1, f'launch-fleet: review started {SHA}'),
            (2, f'VERDICT: CHANGES at {SHA}'),
        ]
        threads = [{'id': 'thr_synreviewer', 'title': f'Review #31 at {SHA[:12]}'}]
        nodes = self.annotate(rows, threads=threads)
        self.assertEqual(nodes[0]['resolvedThread'], 'thr_synreviewer')
        self.assertIsNone(nodes[0]['recordError'])
        self.assertFalse(nodes[0].get('reviewClosed'))

    def test_unsettled_ambiguous_disagreeing_and_unreachable_cases_keep_error(self):
        no_verdict = [(1, f'launch-fleet: review started {SHA}')]
        self.assertEqual(self.annotate(no_verdict, threads=[])[0]['recordError'],
                         f'no thread matches review:31:{SHA}')

        prose_verdict = [
            (1, f'launch-fleet: review started {SHA}'),
            (2, f'Example:\n\nVERDICT: CHANGES at {SHA}'),
        ]
        self.assertEqual(self.annotate(prose_verdict, threads=[])[0]['recordError'],
                         f'no thread matches review:31:{SHA}')

        earlier_verdict = [
            (1, f'VERDICT: CHANGES at {SHA}'),
            (2, f'launch-fleet: review started {SHA}'),
        ]
        self.assertEqual(self.annotate(earlier_verdict, threads=[])[1]['recordError'],
                         f'no thread matches review:31:{SHA}')

        settled = [
            (1, f'launch-fleet: review started {SHA}'),
            (2, f'VERDICT: APPROVE at {SHA}'),
        ]
        self.assertEqual(
            self.annotate(settled, threads=None, state_env='/tmp/state.json')[0]['recordError'],
            'thread discovery is out of reach',
        )
        two_threads = [
            {'id': 'thr_synreviewer', 'title': f'Review #31 at {SHA[:12]}'},
            {'id': 'thr_synsecond', 'title': f'Review #31 at {SHA[:12]}'},
        ]
        self.assertEqual(
            self.annotate(settled, threads=two_threads)[0]['recordError'],
            f'two threads match review:31:{SHA}',
        )
        disagree = [{'id': 'thr_synsecond', 'title': f'Review #31 at {SHA[:12]}'}]
        self.assertEqual(
            self.annotate(settled, threads=disagree, state={f'review:31:{SHA}': 'thr_synreviewer'})[0]['recordError'],
            f'private state and CloudRoom disagree for review:31:{SHA}',
        )

    def test_settled_non_driver_recheck_closes_earlier_span_without_closing_later_open_round(self):
        third = '3' * 40
        settled_recheck = [
            (1, f'launch-fleet: review started {SHA}'),
            (2, f'launch-fleet: review told again {SHA}'),
            (3, f'launch-fleet: re-check sent {NEW}'),
            (4, f'VERDICT: CHANGES at {NEW}\n\n- R1 finding'),
            (5, f'launch-fleet: re-check sent {third}'),
        ]
        nodes = self.annotate(settled_recheck, threads=[])
        for idx in (0, 1, 2):
            self.assertIsNone(nodes[idx]['resolvedThread'])
            self.assertIsNone(nodes[idx]['recordError'])
            self.assertTrue(nodes[idx].get('reviewClosed'))
        self.assertEqual(nodes[4]['recordError'], f'no thread matches review:31:{SHA}')
        self.assertFalse(nodes[4].get('reviewClosed'))


def workers():
    # Like test.sh, respect a container quota smaller than the visible CPU count.
    count = os.cpu_count() or 1
    try:
        quota, period = Path('/sys/fs/cgroup/cpu.max').read_text().split()
        return min(count, max(1, int(quota) // int(period)))
    except (OSError, ValueError, ZeroDivisionError):
        return count


def run_method(name):
    # A fresh interpreter keeps environment changes and class fixtures local.
    with tempfile.TemporaryDirectory() as directory:
        return subprocess.run([sys.executable, '-I', str(HERE / 'test-records.py'), '--method', name],
                              env=dict(os.environ, TMPDIR=directory), capture_output=True, text=True)


class RecordsSuite(unittest.TestSuite):
    def run(self, result, debug=False):
        # Start the two 12-call wake matrices first so neither runs alone at the end.
        heavy = {'Fleet.test_recheck_finds_original_reviewer',
                 'Fleet.test_edited_give_up_keeps_retired_identity_for_closure_only'}
        cases = sorted(self, key=lambda case: case.id().removeprefix(__name__ + '.') not in heavy)
        names = [case.id().removeprefix(__name__ + '.') for case in cases]
        with ThreadPoolExecutor(max_workers=workers()) as pool:
            pending = [pool.submit(run_method, name) for name in names]
            for case, name, future in zip(cases, names, pending):
                result.startTest(case)
                try:
                    child = future.result()
                    if child.returncode:
                        raise AssertionError(f'{name} exited {child.returncode}\n{child.stderr}')
                    if child.stdout != name + '\n':
                        raise AssertionError(f'expected exactly one successful execution of {name}')
                except AssertionError:
                    result.addFailure(case, sys.exc_info())
                except Exception:
                    result.addError(case, sys.exc_info())
                else:
                    result.addSuccess(case)
                finally:
                    result.stopTest(case)
        return result


def load_tests(loader, tests, pattern):
    # Both check/run.py's file loader and unittest.main call this hook.
    cases = [case for group in tests for case in group]
    if not cases or len({case.id() for case in cases}) != tests.countTestCases():
        raise ValueError('empty or duplicate records inventory')
    return RecordsSuite(cases)


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--method':
        class Receipt(unittest.TextTestResult):
            def addSuccess(self, test):
                super().addSuccess(test)
                print(test.id().removeprefix('__main__.'))

        suite = unittest.defaultTestLoader.loadTestsFromName(sys.argv[2], sys.modules[__name__])
        outcome = unittest.TextTestRunner(resultclass=Receipt).run(suite)
        sys.exit(0 if outcome.wasSuccessful() and outcome.testsRun == 1 else 1)
    unittest.main()
