#!/usr/bin/env python3
import base64
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / 'ticket.py'
FAKE = HERE / 'fixtures' / 'gh.py'
REPO = 'example/project'
HEAD = 'a' * 40
OLD = 'b' * 40

BODY = """## Parent

Ticket X1 of spec #40.

## Owned paths

- `src/export/` in `example/project`
- `docs/export.md` (shared with #43: its own section)
- its suite in `example/project`

**Relies on:** `docs/guide.md`

## Acceptance criteria

- [ ] Export refuses an existing destination
"""

START = 'launch-fleet: started'
NOREPLY = '7+jparker@users.noreply.github.com'
PERSONAL = 'pat@example.invalid'
GLOBAL = f'[user]\n\tname = Pat Person\n\temail = {PERSONAL}\n'


def issue(state='OPEN', labels=('ready-for-agent',), blockers=(), body=BODY, number=41):
    return {'number': number, 'title': 'Export refuses an existing destination', 'state': state,
            'labels': [{'name': n} for n in labels], 'body': body, 'parent': {'number': 40},
            'blockedBy': {'nodes': [{'number': n, 'state': s,
                                     'url': f'https://github.com/{REPO}/issues/{n}'}
                                    for n, s, _ in blockers],
                          'totalCount': len(blockers)},
            'blocking': {'nodes': [{'number': 44, 'state': 'OPEN'}], 'totalCount': 1}}


FLEET = """# Fleet settings

## GitHub identity

| Setting | Value |
| --- | --- |
| Record authors | `example[bot]`, `Owner-1` |
"""


def last(out):
    lines = out.splitlines()
    return lines[-1] if lines else ''


def catches(reason):
    if not reason.startswith('catches: '):
        raise ValueError(reason)

    def decorate(fn):
        fn.catches = reason
        return fn

    return decorate


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.bin = self.dir / 'bin'
        self.bin.mkdir()
        gh = self.bin / 'gh'
        gh.write_text(f'#!/bin/sh\nexec "{sys.executable}" -I "{FAKE}" "$@"\n')
        gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
        self.world = self.dir / 'world.json'
        self.save({'issues': {'41': issue()}, 'user': {'login': 'jparker', 'id': 7},
                   'comments': {'41': [{'id': 1, 'user': {'login': 'example[bot]'}, 'body': START}]},
                   'pr_head': HEAD, 'checkout_repo': REPO})
        self.gitconfig = self.dir / 'global.gitconfig'
        self.gitconfig.write_text(GLOBAL)
        self.origin = self.dir / 'origin.git'
        subprocess.run(['git', 'init', '-q', '--bare', str(self.origin)], check=True, env=self.env())
        self.repo = self.dir / 'checkout'
        self.repo.mkdir()
        self.git('init', '-q', '-b', 'main')
        self.git('config', 'user.name', 'jparker')
        self.git('config', 'user.email', NOREPLY)
        self.git('remote', 'add', 'origin', str(self.origin))
        self.write('docs/agents/fleet.md', FLEET)
        self.write('src/export/run.py', 'x = 1\n')
        self.write('src/other.py', 'y = 1\n')
        self.git('add', '.')
        self.git('commit', '-q', '-m', 'base')
        self.git('push', '-q', 'origin', 'main')
        self.git('fetch', '-q', 'origin')
        self.git('checkout', '-q', '-b', 'work')

    def tearDown(self):
        self.tmp.cleanup()

    def save(self, world):
        self.world.write_text(json.dumps(world))

    def load(self):
        return json.loads(self.world.read_text())

    def update(self, **values):
        world = self.load()
        world.update(values)
        self.save(world)

    def set_issue(self, n, value):
        world = self.load()
        world['issues'][str(n)] = value
        self.save(world)

    def comments(self, number, *items):
        world = self.load()
        world['comments'][str(number)] = [
            {'id': i, 'user': ({'login': login} if login else None), 'body': body}
            for i, (login, body) in enumerate(items, 1)]
        self.save(world)

    def env(self, **extra):
        env = {k: v for k, v in os.environ.items()
               if k not in ('GH_TOKEN', 'GITHUB_TOKEN') and not k.startswith(('GIT_AUTHOR_', 'GIT_COMMITTER_'))}
        env.update(GIT_CONFIG_GLOBAL=str(self.gitconfig), GIT_CONFIG_NOSYSTEM='1', **extra)
        return env

    def git(self, *args, **extra):
        return subprocess.run(['git', *args], cwd=self.repo, check=True, capture_output=True,
                              text=True, env=self.env(**extra)).stdout

    def write(self, rel, text):
        path = self.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def commit(self, message='change', trailer='Built-by: claude-opus-5-5', **extra):
        if trailer and not re.search(r'^(?:Built-by|Fixed-by):', message, re.I | re.M):
            sep = '\n' if '\n\n' in message else '\n\n'
            message = f'{message}{sep}{trailer}'
        self.git('add', '-A')
        self.git('commit', '-q', '-m', message, **extra)

    def run_ticket(self, *args, timeout=60, cwd=None, **extra):
        env = self.env(**extra)
        env['PATH'] = f'{self.bin}{os.pathsep}{env.get("PATH", "")}'
        env['FAKE_GH_WORLD'] = str(self.world)
        r = subprocess.run([sys.executable, '-I', str(SCRIPT), *args],
                           cwd=self.repo if cwd is None else cwd, env=env,
                           capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout, r.stderr


class Read(Case):
    def test_read_lists_owned_paths_and_readiness(self):
        code, out, err = self.run_ticket('read', REPO, '41')
        self.assertEqual(code, 0, err)
        lines = out.splitlines()
        self.assertIn('owned: src/export/ in example/project', lines)
        self.assertIn('owned: docs/export.md in example/project (shared with #43: its own section)', lines)
        self.assertIn('owned, not a path: its suite in `example/project`', lines)
        self.assertNotIn('owned: example/project in example/project', lines)
        self.assertIn('spec: #40', lines)
        self.assertIn('blocks: #44 OPEN', lines)
        self.assertIn('start: comment 1 by example[bot]: launch-fleet: started', lines)
        self.assertEqual(last(out), 'ready: yes')

    def test_read_keeps_repository_binding_and_annotated_lists(self):
        body = BODY.replace('- its suite in `example/project`\n',
                            '- `tools/` in `example/other`\n'
                            '- the pin and its readers (shared: only what changes): '
                            '`pin.lock`; `tests/checks/skills.rs`, each where the lookup changes\n')
        self.set_issue(41, issue(body=body))
        code, out, err = self.run_ticket('read', REPO, '41')
        self.assertEqual(code, 0, err)
        lines = out.splitlines()
        self.assertIn('owned: tools/ in example/other', lines)
        self.assertIn('owned, check the bullet: pin.lock in example/project', lines)
        self.assertIn('owned, check the bullet: tests/checks/skills.rs in example/project', lines)
        self.assertIn('bullet: the pin and its readers (shared: only what changes): '
                      '`pin.lock`; `tests/checks/skills.rs`, each where the lookup changes', lines)

    def test_read_ignores_backticked_prose_inside_parenthetical_notes(self):
        body = BODY.replace(
            '- its suite in `example/project`\n',
            '- `scripts/check.py` in `example/site` (shared: the `og:image` check)\n'
            '- `profile/README.md` in `example/.github` (shared: only the line)\n'
            '- `.changeset/` (one new note in `example/skills`)\n')
        self.set_issue(41, issue(body=body))
        code, out, err = self.run_ticket('read', REPO, '41')
        self.assertEqual(code, 0, err)
        lines = out.splitlines()
        self.assertIn('owned: scripts/check.py in example/site (shared: the `og:image` check)', lines)
        self.assertNotIn('owned: og:image in example/site', lines)
        self.assertIn('owned: profile/README.md in example/.github (shared: only the line)', lines)
        self.assertIn('owned: .changeset/ in example/skills (one new note in `example/skills`)', lines)

    def test_read_preserves_parentheses_in_owned_paths(self):
        body = BODY.replace(
            '- its suite in `example/project`\n',
            '- `app/(marketing)/page.tsx`\n'
            '- `app/(support)/page.tsx` in `example/site` '
            '(shared: the `format(value)` check (one line))\n')
        self.set_issue(41, issue(body=body))
        code, out, err = self.run_ticket('read', REPO, '41')
        self.assertEqual(code, 0, err)
        paths = [line for line in out.splitlines() if 'app/' in line]
        self.assertEqual(paths, [
            'owned: app/(marketing)/page.tsx in example/project',
            'owned: app/(support)/page.tsx in example/site '
            '(shared: the `format(value)` check (one line))',
        ])

    def test_read_refuses_an_open_blocker(self):
        self.set_issue(41, issue(blockers=((39, 'CLOSED', 'COMPLETED'), (42, 'OPEN', None))))
        self.set_issue(39, {'state': 'CLOSED', 'stateReason': 'COMPLETED'})
        code, out, _ = self.run_ticket('read', REPO, '41')
        self.assertEqual(code, 1)
        self.assertEqual(last(out), 'ready: no: #42 is open')

    def test_read_requires_completed_blockers_and_the_fleet_start(self):
        self.set_issue(41, issue(blockers=((39, 'CLOSED', 'NOT_PLANNED'),)))
        self.set_issue(39, {'state': 'CLOSED', 'stateReason': 'NOT_PLANNED'})
        code, out, _ = self.run_ticket('read', REPO, '41')
        self.assertEqual((code, last(out)), (1, 'ready: no: #39 was closed as NOT_PLANNED'))
        self.set_issue(39, {'state': 'CLOSED', 'stateReason': 'COMPLETED'})
        self.comments(41, ('stranger', START), ('example[bot]', 'launch-fleet: start refused: quota'))
        code, out, _ = self.run_ticket('read', REPO, '41')
        self.assertEqual((code, last(out)), (1, 'ready: no: no launch-fleet start record from a record author'))
        self.comments(41, ('owner-1', 'launch-fleet: start checked, branch room/41-x'))
        code, out, _ = self.run_ticket('read', REPO, '41')
        self.assertEqual((code, last(out)), (0, 'ready: yes'))

    def test_read_refuses_incomplete_blocker_data(self):
        for broken in ({}, {'nodes': [], 'totalCount': 1}):
            value = issue()
            value['blockedBy'] = broken
            self.set_issue(41, value)
            code, out, err = self.run_ticket('read', REPO, '41')
            self.assertEqual((code, out), (2, ''), broken)
            self.assertIn('incomplete blocker data', err)

    def test_read_refuses_a_ticket_not_released_to_agents(self):
        for state, labels, reason in (('CLOSED', ('ready-for-agent',), 'the ticket is CLOSED'),
                                      ('OPEN', ('needs-triage',), 'no ready-for-agent label'),
                                      ('OPEN', ('ready-for-agent', 'needs-info'), 'needs-info is open')):
            self.set_issue(41, issue(state=state, labels=labels))
            code, out, _ = self.run_ticket('read', REPO, '41')
            self.assertEqual((code, last(out)), (1, f'ready: no: {reason}'), state)

    def test_read_without_owned_paths_refuses(self):
        self.set_issue(41, issue(body='## What to build\n\nSomething.\n'))
        code, out, _ = self.run_ticket('read', REPO, '41')
        self.assertEqual((code, last(out)), (1, 'ready: no: no owned paths'))

    def test_unreadable_ticket_exits_2(self):
        code, out, err = self.run_ticket('read', REPO, '99')
        self.assertEqual((code, out), (2, ''))
        self.assertIn('cannot read', err)

    def test_read_refuses_conflicting_hold_and_triage_labels(self):
        for label, reason in (('held', 'ticket is held'),
                              ('needs-triage', 'needs-triage is open'),
                              ('ready-for-human', 'ticket is ready-for-human'),
                              ('wontfix', 'ticket is wontfix')):
            self.set_issue(41, issue(labels=('ready-for-agent', label)))
            code, out, _ = self.run_ticket('read', REPO, '41')
            self.assertEqual((code, last(out)), (1, f'ready: no: {reason}'), label)

    def test_read_and_records_fall_back_to_ticket_repo_fleet_when_local_repo_has_none(self):
        self.git('rm', '-q', 'docs/agents/fleet.md')
        self.commit('remove local fleet')
        self.git('push', '-q', 'origin', 'HEAD:main')
        self.git('fetch', '-q', 'origin')
        encoded = base64.b64encode(FLEET.encode('utf-8')).decode('ascii')
        self.update(
            repos={f'repos/{REPO}': {'default_branch': 'main'}},
            contents={f'repos/{REPO}/contents/docs/agents/fleet.md?ref=main': {
                'encoding': 'base64', 'content': encoded[:20] + '\n' + encoded[20:]}},
        )
        code, out, err = self.run_ticket('read', REPO, '41')
        self.assertEqual((code, last(out)), (0, 'ready: yes'), out + err)
        code, out, err = self.run_ticket('records', REPO, '41', '--ticket')
        self.assertEqual(code, 0, out + err)
        self.assertIn('authors: example[bot], owner-1', out.splitlines())

    def test_fleet_fallback_fails_closed_on_missing_ref_malformed_local_or_rate_limit(self):
        encoded = base64.b64encode(FLEET.encode('utf-8')).decode('ascii')
        remote = {
            'repos': {f'repos/{REPO}': {'default_branch': 'main'}},
            'contents': {f'repos/{REPO}/contents/docs/agents/fleet.md?ref=main': {
                'encoding': 'base64', 'content': encoded}},
        }
        with self.subTest('malformed local fleet.md never falls back'):
            self.write('docs/agents/fleet.md', '# Fleet\n\n## GitHub identity\n\n| Record authors | |\n')
            self.commit('malformed local fleet')
            self.git('push', '-q', 'origin', 'HEAD:main')
            self.git('fetch', '-q', 'origin')
            self.update(**remote)
            code, out, err = self.run_ticket('read', REPO, '41')
            self.assertEqual(code, 2)
            self.assertNotIn('ready:', out)
            self.assertIn('trust nobody', err)
        with self.subTest('missing local ref never falls back'):
            self.update(**remote)
            code, out, err = self.run_ticket('read', REPO, '41', '--fleet-ref', 'refs/heads/missing')
            self.assertEqual(code, 2)
            self.assertNotIn('ready:', out)
            self.assertIn('cannot read docs/agents/fleet.md', err)
        self.git('rm', '-q', 'docs/agents/fleet.md')
        self.commit('drop local fleet')
        self.git('push', '-q', 'origin', 'HEAD:main')
        self.git('fetch', '-q', 'origin')
        with self.subTest('missing remote fleet.md exits 2'):
            self.update(repos={f'repos/{REPO}': {'default_branch': 'main'}}, contents={})
            code, out, err = self.run_ticket('read', REPO, '41')
            self.assertEqual(code, 2)
            self.assertNotIn('ready:', out)
            self.assertIn('cannot read docs/agents/fleet.md', err)
        with self.subTest('rate-limited remote fleet.md exits 3'):
            self.update(
                rest_rate_limit=True,
                rate_limit={'core': {'limit': 5000, 'remaining': 0, 'reset': 1795824000}},
                **remote,
            )
            code, out, err = self.run_ticket('read', REPO, '41')
            self.assertEqual(code, 3, out + err)
            self.assertNotIn('ready:', out)
            self.assertIn('rate limit', last(err).lower())
            self.assertIn('2026-11-28T00:00:00Z', last(err))

    @catches('catches: ticket.py read/records/post-receipt failing in a non-git directory or a checkout without origin/main when --fleet-ref is omitted.')
    def test_read_and_records_fall_back_to_remote_fleet_in_non_git_dir_or_without_origin_main(self):
        encoded = base64.b64encode(FLEET.encode('utf-8')).decode('ascii')
        self.update(
            repos={f'repos/{REPO}': {'default_branch': 'main'}},
            contents={f'repos/{REPO}/contents/docs/agents/fleet.md?ref=main': {
                'encoding': 'base64', 'content': encoded}},
        )
        outside = self.dir / 'outside'
        outside.mkdir()
        receipt = self.dir / 'standalone-receipt.txt'
        receipt.write_text(f'First successful push: {HEAD} at 2026-01-01T00:00:00Z\n')
        with self.subTest('non-git directory'):
            code, out, err = self.run_ticket('read', REPO, '41', cwd=outside)
            self.assertEqual((code, last(out)), (0, 'ready: yes'), out + err)
            code, out, err = self.run_ticket('records', REPO, '41', '--ticket', cwd=outside)
            self.assertEqual(code, 0, out + err)
            self.assertIn('authors: example[bot], owner-1', out.splitlines())
            code, out, err = self.run_ticket('post-receipt', REPO, '7', str(receipt), cwd=outside)
            self.assertEqual(code, 0, out + err)
            self.assertIn('receipt posted: comment 9000', out)

        standalone = self.dir / 'standalone'
        standalone.mkdir()
        subprocess.run(['git', 'init', '-q', '-b', 'topic'], cwd=standalone, check=True, env=self.env())
        subprocess.run(['git', 'config', 'user.name', 'jparker'], cwd=standalone, check=True, env=self.env())
        subprocess.run(['git', 'config', 'user.email', NOREPLY], cwd=standalone, check=True, env=self.env())
        (standalone / 'README.md').write_text('hi\n')
        subprocess.run(['git', 'add', '.'], cwd=standalone, check=True, env=self.env())
        subprocess.run(['git', 'commit', '-q', '-m', 'init'], cwd=standalone, check=True, env=self.env())
        with self.subTest('git checkout without origin/main'):
            code, out, err = self.run_ticket('read', REPO, '41', cwd=standalone)
            self.assertEqual((code, last(out)), (0, 'ready: yes'), out + err)
            code, out, err = self.run_ticket('records', REPO, '41', '--ticket', cwd=standalone)
            self.assertEqual(code, 0, out + err)
            self.assertIn('authors: example[bot], owner-1', out.splitlines())

    @catches('catches: explicit --fleet-ref silently falling back to remote fleet.md, or standalone read/records masking missing or rate-limited remote fleet.md.')
    def test_standalone_fleet_fallback_fails_closed_on_explicit_ref_missing_remote_or_rate_limit(self):
        encoded = base64.b64encode(FLEET.encode('utf-8')).decode('ascii')
        remote = {
            'repos': {f'repos/{REPO}': {'default_branch': 'main'}},
            'contents': {f'repos/{REPO}/contents/docs/agents/fleet.md?ref=main': {
                'encoding': 'base64', 'content': encoded}},
        }
        outside = self.dir / 'outside-strict'
        outside.mkdir()
        fleet_url = f'repos/{REPO}/contents/docs/agents/fleet.md?ref=main'

        with self.subTest('explicit --fleet-ref missing in non-git dir fails closed without remote read'):
            self.update(calls=[], **remote)
            code, out, err = self.run_ticket('read', REPO, '41', '--fleet-ref', 'refs/heads/missing', cwd=outside)
            self.assertEqual(code, 2, out + err)
            self.assertNotIn('ready:', out)
            self.assertIn('cannot read docs/agents/fleet.md', err)
            self.assertFalse(any(fleet_url in c for c in self.load().get('calls', [])))

        with self.subTest('explicit --fleet-ref origin/main in non-git dir fails closed without remote read'):
            self.update(calls=[], **remote)
            code, out, err = self.run_ticket('records', REPO, '41', '--ticket', '--fleet-ref', 'origin/main', cwd=outside)
            self.assertEqual((code, out), (2, ''), out + err)
            self.assertIn('cannot read docs/agents/fleet.md', err)
            self.assertFalse(any(fleet_url in c for c in self.load().get('calls', [])))

        with self.subTest('explicit --fleet-ref pointing to commit without fleet.md fails closed'):
            self.git('checkout', '-q', '-b', 'no-fleet', 'main')
            self.git('rm', '-q', 'docs/agents/fleet.md')
            self.commit('drop fleet on branch')
            self.update(calls=[], **remote)
            code, out, err = self.run_ticket('read', REPO, '41', '--fleet-ref', 'no-fleet')
            self.assertEqual(code, 2, out + err)
            self.assertNotIn('ready:', out)
            self.assertIn('cannot read docs/agents/fleet.md', err)
            self.assertFalse(any(fleet_url in c for c in self.load().get('calls', [])))

        with self.subTest('explicit empty --fleet-ref fails closed without remote read'):
            self.update(calls=[], **remote)
            code, out, err = self.run_ticket('read', REPO, '41', '--fleet-ref', '', cwd=outside)
            self.assertEqual(code, 2, out + err)
            self.assertNotIn('ready:', out)
            self.assertIn('cannot read docs/agents/fleet.md', err)
            self.assertFalse(any(fleet_url in c for c in self.load().get('calls', [])))

        with self.subTest('explicit --fleet-ref on post-receipt fails closed without writing'):
            receipt = self.dir / 'strict-receipt.txt'
            receipt.write_text(f'First successful push: {HEAD} at 2026-01-01T00:00:00Z\n')
            self.update(calls=[], **remote)
            code, out, err = self.run_ticket('post-receipt', REPO, '7', str(receipt),
                                             '--fleet-ref', 'refs/heads/missing', cwd=outside)
            self.assertEqual((code, out), (2, ''), out + err)
            self.assertIn('cannot read docs/agents/fleet.md', err)
            self.assertFalse(any(fleet_url in c for c in self.load().get('calls', [])))

        with self.subTest('standalone missing remote fleet.md exits 2 and safe retry recovers'):
            self.update(repos={f'repos/{REPO}': {'default_branch': 'main'}}, contents={})
            code, out, err = self.run_ticket('read', REPO, '41', cwd=outside)
            self.assertEqual(code, 2, out + err)
            self.assertNotIn('ready:', out)
            self.assertIn('cannot read docs/agents/fleet.md', err)
            self.update(**remote)
            code, out, err = self.run_ticket('read', REPO, '41', cwd=outside)
            self.assertEqual((code, last(out)), (0, 'ready: yes'), out + err)

        with self.subTest('standalone rate-limited remote fleet.md exits 3'):
            self.update(
                rest_rate_limit=True,
                rate_limit={'core': {'limit': 5000, 'remaining': 0, 'reset': 1795824000}},
                **remote,
            )
            code, out, err = self.run_ticket('records', REPO, '41', '--ticket', cwd=outside)
            self.assertEqual((code, out), (3, ''), out + err)
            self.assertIn('rate limit', last(err).lower())
            self.assertIn('2026-11-28T00:00:00Z', last(err))


class Scope(Case):
    def test_scope_passes_owned_and_named_supporting_edits_only(self):
        self.write('src/export/run.py', 'x = 2\n')
        self.write('tests/export_test.py', 'pass\n')
        self.commit()
        code, out, err = self.run_ticket('scope', REPO, '41', '--supporting', 'tests/export_test.py')
        self.assertEqual(code, 0, out + err)
        self.assertIn('owned: src/export/run.py', out.splitlines())
        self.assertIn('supporting: tests/export_test.py', out.splitlines())
        self.assertEqual(last(out), 'scope: ok')

    def test_scope_flags_every_unowned_side(self):
        self.git('mv', 'src/export/run.py', 'src/moved.py')
        self.git('commit', '-q', '-m', 'rename out')
        self.write('src/other.py', 'y = 2\n')
        self.write('src/export-extra/x.py', 'z\n')
        self.write('docs/export.md.bak', 'z\n')
        code, out, _ = self.run_ticket('scope', REPO, '41')
        lines = out.splitlines()
        self.assertEqual(code, 1)
        for path in ('src/moved.py', 'src/other.py', 'src/export-extra/x.py', 'docs/export.md.bak'):
            self.assertIn(f'OUT: {path}', lines)
        self.assertIn('owned: src/export/run.py', lines)
        self.assertEqual(last(out), 'scope: 4 path(s) outside the owned paths: ask first')

    def test_scope_applies_owned_paths_only_in_their_repository(self):
        self.set_issue(41, issue(body=BODY.replace('- its suite in `example/project`\n',
                                                   '- `src/other.py` in `example/elsewhere`\n')))
        self.write('src/other.py', 'y = 2\n')
        self.commit()
        code, out, _ = self.run_ticket('scope', REPO, '41')
        self.assertEqual(code, 1)
        self.assertIn('OUT: src/other.py', out.splitlines())

    def test_scope_accepts_annotated_and_hand_resolved_paths(self):
        body = BODY.replace('- its suite in `example/project`\n',
                            '- the pin and its readers (shared: only what changes): `pin.lock`; '
                            '`tools/eval/cases.json` and `provenance.json`\n')
        self.set_issue(41, issue(body=body))
        self.write('pin.lock', 'v2\n')
        self.write('tools/eval/provenance.json', '{}\n')
        self.commit()
        code, out, _ = self.run_ticket('scope', REPO, '41')
        self.assertEqual(code, 1)
        self.assertIn('owned, check the bullet: pin.lock', out.splitlines())
        self.assertIn('OUT: tools/eval/provenance.json', out.splitlines())
        code, out, err = self.run_ticket('scope', REPO, '41', '--owned', 'tools/eval/provenance.json')
        self.assertEqual(code, 0, out + err)
        self.assertIn('owned, resolved by hand: tools/eval/provenance.json', out.splitlines())
        self.set_issue(41, issue())
        code, _, err = self.run_ticket('scope', REPO, '41', '--owned', 'tools/eval/provenance.json')
        self.assertEqual(code, 2)
        self.assertIn('no annotated owned bullet', err)

    def test_scope_refuses_an_unknown_base(self):
        code, _, err = self.run_ticket('scope', REPO, '41', '--base', 'origin/missing')
        self.assertEqual(code, 2)
        self.assertIn('cannot read', err)

    def base_fleet(self, text):
        self.write('docs/agents/fleet.md', text)
        self.git('add', '-A')
        self.git('commit', '-q', '-m', 'base fleet')
        self.git('push', '-q', 'origin', 'HEAD:main')
        self.git('fetch', '-q', 'origin')

    def grant(self, *lines):
        return [('example[bot]', START)] + list(lines)

    def comment_reads(self):
        return [c[-1] for c in self.load()['calls'] if c[:1] == ['api'] and c[-1].endswith('/comments')]

    def test_scope_counts_a_record_author_f4_grant_on_the_ticket_only(self):
        self.write('notes/granted.md', 'x\n')
        self.commit()
        grant = '**F4 supporting edit granted:** `notes/granted.md`'
        self.comments(41, *self.grant(('owner-1', grant)))
        code, out, err = self.run_ticket('scope', REPO, '41')
        self.assertEqual((code, last(out)), (0, 'scope: ok'), out + err)
        self.assertIn('supporting: notes/granted.md (F4 grant)', out.splitlines())
        self.assertEqual(self.comment_reads(), [f'repos/{REPO}/issues/41/comments'])
        for name, body in (('this repository named', f'{grant} in `{REPO}`'),
                           ('a backticked note after the path', f'{grant} (only the `scope` reader)')):
            with self.subTest(name):
                self.comments(41, *self.grant(('owner-1', body)))
                code, out, err = self.run_ticket('scope', REPO, '41')
                self.assertEqual((code, last(out)), (0, 'scope: ok'), out + err)
        refused = {
            'a pull request comment': (self.grant(), {'7': [('owner-1', grant)]}),
            'another issue': (self.grant(), {'42': [('owner-1', grant)]}),
            'an author outside Record authors': (self.grant(('stranger', grant)), {}),
            'another repository': (self.grant(('owner-1', f'{grant} in `example/elsewhere`')), {}),
            'another repository unquoted': (self.grant(('owner-1', f'{grant} in example/elsewhere')), {}),
            'the marker quoted inside a line': (self.grant(('owner-1', f'Body: {grant}')), {}),
            'a second path on the line': (self.grant(('owner-1', '**F4 supporting edit granted:** '
                                                       '`src/other.py` and `notes/granted.md`')), {}),
            'a comment the owned-paths check drops for naming another repository': (self.grant(
                ('owner-1', '**F4 supporting edit granted:** `src/other.py` (the parsing stays in `lib/core`)\n'
                 + grant)), {}),
            'a deleted author': (self.grant((None, grant)), {}),
        }
        for name, (ticket_comments, elsewhere) in refused.items():
            with self.subTest(name):
                self.comments(41, *ticket_comments)
                for number, items in elsewhere.items():
                    self.comments(int(number), *items)
                code, out, err = self.run_ticket('scope', REPO, '41')
                self.assertEqual(code, 1, out + err)
                self.assertIn('OUT: notes/granted.md', out.splitlines())
                self.assertEqual(last(out), 'scope: 1 path(s) outside the owned paths: ask first')
                self.assertTrue(all(p.endswith('/issues/41/comments') for p in self.comment_reads()))
                for number in elsewhere:
                    self.comments(int(number))

    def test_scope_counts_fleet_md_supporting_edits_at_the_base_only(self):
        self.base_fleet(FLEET + '\n## Supporting edits\n\n'
                        '1. **Its changelog line** as `changes/<ticket>.md`.\n'
                        '2. **Its own changeset** under `.changeset/`, naming only its skills.\n'
                        '- `docs/bullet.md` is not a numbered item.\n')
        value = issue()
        value['milestone'] = {'title': '0.2.0'}
        self.set_issue(41, value)
        self.write('changes/41.md', 'x\n')
        self.write('.changeset/41-scope.md', 'x\n')
        self.commit()
        code, out, err = self.run_ticket('scope', REPO, '41')
        self.assertEqual((code, last(out)), (0, 'scope: ok'), out + err)
        self.assertIn('supporting: changes/41.md (fleet.md)', out.splitlines())
        self.assertIn('supporting: .changeset/41-scope.md (fleet.md)', out.splitlines())
        self.assertEqual(self.comment_reads(), [])
        self.write('.changeset/410-other.md', 'x\n')
        self.write('.changeset/42-other.md', 'x\n')
        self.write('.changeset/sub/41-deep.md', 'x\n')
        self.write('docs/bullet.md', 'x\n')
        self.write('docs/head-only.md', 'x\n')
        self.write('docs/agents/fleet.md', FLEET + '\n## Supporting edits\n\n'
                   '1. **Anything** in `docs/head-only.md`, `.changeset/` and `docs/bullet.md`.\n')
        self.commit()
        code, out, err = self.run_ticket('scope', REPO, '41')
        self.assertEqual(code, 1, out + err)
        for path in ('.changeset/410-other.md', '.changeset/42-other.md', '.changeset/sub/41-deep.md',
                     'docs/bullet.md', 'docs/head-only.md', 'docs/agents/fleet.md'):
            self.assertIn(f'OUT: {path}', out.splitlines())
        self.assertIn('supporting: changes/41.md (fleet.md)', out.splitlines())
        self.assertEqual(last(out), 'scope: 6 path(s) outside the owned paths: ask first')

    def test_scope_grants_fail_closed_on_untrusted_or_unreadable_sources(self):
        self.write('notes/granted.md', 'x\n')
        self.commit()
        self.comments(41, *self.grant(('owner-1', '**F4 supporting edit granted:** `notes/granted.md`')))
        with self.subTest('a failed comment read stops the scope'):
            self.update(rest_rate_limit=True)
            code, out, err = self.run_ticket('scope', REPO, '41')
            self.assertEqual(code, 3, out + err)
            self.assertNotIn('scope: ok', out.splitlines())
            self.assertNotIn('supporting: notes/granted.md (F4 grant)', out.splitlines())
            self.update(rest_rate_limit=False)
        with self.subTest('a malformed Record authors row trusts no grant'):
            self.base_fleet('# Fleet\n\n## GitHub identity\n\n| Record authors | owner-1 |\n')
            self.write('notes/granted.md', 'y\n')
            self.commit()
            code, out, err = self.run_ticket('scope', REPO, '41')
            self.assertEqual(code, 1, out + err)
            self.assertIn('OUT: notes/granted.md', out.splitlines())
            self.assertIn('scope: note: malformed Record authors row: no F4 grant is trusted', out.splitlines())
        with self.subTest('two Record authors rows trust no grant'):
            self.base_fleet(FLEET + '| Record authors | `stranger` |\n')
            self.write('notes/granted.md', 'w\n')
            self.commit()
            code, out, err = self.run_ticket('scope', REPO, '41')
            self.assertEqual(code, 1, out + err)
            self.assertIn('OUT: notes/granted.md', out.splitlines())
            self.assertIn('scope: note: no single Record authors row in the GitHub identity table: '
                          'no F4 grant is trusted', out.splitlines())
        with self.subTest('no fleet.md at the base trusts no grant'):
            self.git('rm', '-q', 'docs/agents/fleet.md')
            self.git('commit', '-q', '-m', 'drop fleet')
            self.git('push', '-q', 'origin', 'HEAD:main')
            self.git('fetch', '-q', 'origin')
            self.write('notes/granted.md', 'z\n')
            self.commit()
            code, out, err = self.run_ticket('scope', REPO, '41')
            self.assertEqual(code, 1, out + err)
            self.assertIn('OUT: notes/granted.md', out.splitlines())
            self.assertIn('scope: note: no docs/agents/fleet.md at origin/main: no F4 grant is trusted',
                          out.splitlines())


SIZED = BODY.replace('Ticket X1 of spec #40.', 'Ticket X1 of spec #40. Size: S.')
S_PLAN = 'S: about 200 lines and 10 files'


def lines(n, tag='x'):
    return ''.join(f'{tag}{i} = {i}\n' for i in range(n))


class Size(Case):
    def test_size_counts_tests_apart_and_passes_a_small_change(self):
        self.set_issue(41, issue(body=SIZED))
        self.write('src/export/run.py', lines(150))
        self.write('src/export/test_run.py', lines(300))
        self.write('tests/fixtures/big.json', lines(500))
        self.commit()
        code, out, err = self.run_ticket('size', REPO, '41')
        self.assertEqual(code, 0, out + err)
        self.assertIn('changed: 151 lines in 1 files; tests apart: 800 lines in 2 files', out.splitlines())
        self.assertIn(f'plan: {S_PLAN}', out.splitlines())
        self.assertEqual(last(out), 'size: ok')

    def test_size_is_over_on_lines_or_files_against_an_s_plan(self):
        self.set_issue(41, issue(body=SIZED))
        self.write('src/export/run.py', lines(201))
        self.commit()
        code, out, _ = self.run_ticket('size', REPO, '41')
        self.assertEqual(code, 1, out)
        self.assertEqual(last(out), f'size: over (202 lines, 1 files against {S_PLAN})')
        self.git('reset', '-q', '--soft', 'main')
        self.git('checkout', '-q', 'main', '--', 'src/export/run.py')
        for i in range(11):
            self.write(f'src/export/part{i}.py', 'v = 1\n')
        self.commit()
        code, out, _ = self.run_ticket('size', REPO, '41')
        self.assertEqual(code, 1, out)
        self.assertEqual(last(out), f'size: over (11 lines, 11 files against {S_PLAN})')

    def test_size_allows_about_400_lines_only_for_an_m_with_its_why_line(self):
        self.write('src/export/run.py', lines(300))
        self.commit()
        why = SIZED.replace('Size: S.', 'Size: M.\nWhy M: one parser and its only caller.')
        self.set_issue(41, issue(body=why))
        code, out, err = self.run_ticket('size', REPO, '41')
        self.assertEqual(code, 0, out + err)
        self.assertIn('plan: M: about 400 lines and 10 files', out.splitlines())
        self.assertEqual(last(out), 'size: ok')
        self.set_issue(41, issue(body=SIZED.replace('Size: S.', 'Size: M.')))
        code, out, _ = self.run_ticket('size', REPO, '41')
        self.assertEqual(code, 1, out)
        self.assertIn('plan: M without a `Why M:` line, judged as S', out.splitlines())
        self.assertEqual(last(out), f'size: over (301 lines, 1 files against {S_PLAN})')

    def test_size_counts_only_this_branch_against_origin_main(self):
        self.set_issue(41, issue(body=SIZED))
        self.git('checkout', '-q', 'main')
        self.write('src/other.py', lines(400))
        self.commit('main moves on')
        self.git('push', '-q', 'origin', 'main')
        self.git('fetch', '-q', 'origin')
        self.git('checkout', '-q', 'work')
        self.git('mv', 'src/export/run.py', 'src/export/moved.py')
        self.commit()
        code, out, err = self.run_ticket('size', REPO, '41')
        self.assertEqual(code, 0, out + err)
        self.assertIn('changed: 0 lines in 1 files; tests apart: 0 lines in 0 files', out.splitlines())

    def test_size_counts_a_rename_by_both_paths_across_production_and_tests(self):
        self.set_issue(41, issue(body=SIZED))
        self.git('checkout', '-q', 'main')
        self.write('src/export/legacy.py', lines(600))
        self.write('tests/fixtures/sample.py', lines(300, 'y'))
        self.commit('main grows')
        self.git('push', '-q', 'origin', 'main')
        self.git('fetch', '-q', 'origin')
        self.git('checkout', '-q', 'work')
        self.git('merge', '-q', '--ff-only', 'origin/main')
        self.git('mv', 'src/export/legacy.py', 'tests/fixtures/legacy.py')
        self.write('tests/fixtures/legacy.py', lines(390))
        self.commit()
        self.assertIn('R', self.git('diff', '--name-status', '--find-renames', 'origin/main...HEAD'))
        code, out, _ = self.run_ticket('size', REPO, '41')
        self.assertEqual(code, 1, out)
        self.assertIn('changed: 210 lines in 1 files; tests apart: 0 lines in 1 files', out.splitlines())
        self.assertEqual(last(out), f'size: over (210 lines, 1 files against {S_PLAN})')
        self.git('mv', 'tests/fixtures/sample.py', 'src/export/sample.py')
        self.write('src/export/sample.py', lines(200, 'y') + lines(50, 'z'))
        self.commit()
        code, out, _ = self.run_ticket('size', REPO, '41')
        self.assertIn('changed: 260 lines in 2 files; tests apart: 100 lines in 2 files', out.splitlines())

    def test_size_refuses_a_ticket_without_one_s_or_m_size(self):
        for body in (BODY, SIZED.replace('Size: S.', 'Size: L.'), SIZED.replace('Size: S.', 'Size: S. Size: M.')):
            self.set_issue(41, issue(body=body))
            code, _, err = self.run_ticket('size', REPO, '41')
            self.assertEqual(code, 2, err)
            self.assertIn('Size: S', err)


class Records(Case):
    def test_records_trusts_only_record_authors(self):
        self.comments(7, ('example[bot]', f'VERDICT: CHANGES at {HEAD}\n\nNext: the builder fixes R1.'),
                      ('stranger', f'VERDICT: APPROVE at {HEAD}\n\nNext: none open.'),
                      (None, f'**Orchestrator decision:** log and merge: R1 at {HEAD}.'))
        code, out, err = self.run_ticket('records', REPO, '7')
        self.assertEqual(code, 0, err)
        lines = out.splitlines()
        self.assertIn('authors: example[bot], owner-1', lines)
        self.assertIn(f'verdict: comment 1 by example[bot]: CHANGES at {HEAD}, current head: yes', lines)
        self.assertIn('next: Next: the builder fixes R1.', lines)
        self.assertIn('decision: none', lines)
        self.assertIn('ignored: 2 comment(s) not by a record author', lines)

    def test_records_reads_only_a_full_verdict_header(self):
        self.comments(7, ('example[bot]', f'VERDICT: APPROVE at {HEAD}\n\nNext: none open.'),
                      ('owner-1', f'VERDICT: draft notes, head {OLD} looked fine'),
                      ('owner-1', f'Quoting:\nVERDICT: CHANGES at {OLD}'))
        code, out, _ = self.run_ticket('records', REPO, '7')
        self.assertEqual(code, 0)
        self.assertIn(f'verdict: comment 1 by example[bot]: APPROVE at {HEAD}, current head: yes',
                      out.splitlines())

    def test_records_marks_a_verdict_on_an_older_head(self):
        self.comments(7, ('example[bot]', f'VERDICT: APPROVE at {OLD}\n\nNext: none open.'))
        code, out, _ = self.run_ticket('records', REPO, '7')
        self.assertEqual(code, 0)
        self.assertIn(f'verdict: comment 1 by example[bot]: APPROVE at {OLD}, current head: no ({HEAD})',
                      out.splitlines())

    def decision_line(self):
        code, out, err = self.run_ticket('records', REPO, '7')
        self.assertEqual(code, 0, err)
        return next((l for l in out.splitlines() if l.startswith('decision:')), '')

    def test_records_binds_a_decision_to_its_parked_finding_and_head(self):
        park = f'VERDICT: CHANGES at {OLD}\n\nNext: park R2 as a decision for Jake.'
        cases = ((f'fix once more: R2 at {OLD}. Why: x', f'bound: no: {OLD} is not the current head'),
                 (f'log and merge: R3 at {HEAD}. Polish issues: #9. Why: x',
                  f'bound: no: R3 was not parked at {HEAD}'),
                 ('fix once more R2', 'bound: no: not a decision line'),
                 (f'fix once more: R2 at {HEAD}. Why: x', 'bound: yes'))
        for decision, expected in cases:
            self.comments(7, ('example[bot]', park.replace(OLD, HEAD) if HEAD in decision else park),
                          ('owner-1', f'**Orchestrator decision:** {decision}'))
            line = self.decision_line()
            self.assertTrue(line.startswith('decision: comment 2 by owner-1: '), line)
            self.assertTrue(line.endswith(expected), (decision, line))

    def test_records_binds_only_a_later_decision_naming_exactly_the_terminal_park(self):
        report = (f'VERDICT: CHANGES at {HEAD}\n\n- **R1 [blocking]** x\n  Risk: security: y\n'
                  f'- **R2 [blocking]** x\n  Risk: security: y\n\nNext: park R1 and R2 as a decision for Jake.')
        exact = f'**Orchestrator decision:** fix once more: R1 and R2 at {HEAD}. Why: x'
        partial = f'**Orchestrator decision:** fix once more: R1 at {HEAD}. Why: x'
        quoted = (f'VERDICT: CHANGES at {HEAD}\n\nA draft said: Next: park R1 and R2 as a decision for Jake.\n\n'
                  'Next: a fresh, stronger builder fixes R1 and R2 once, then one final check.')
        approve = f"VERDICT: APPROVE at {HEAD}\n\nNext: none open. It merges by the project's merge rules."
        cases = (
            ('partial set', [('example[bot]', report), ('owner-1', partial)],
             f'bound: no: R2 parked at {HEAD} is not named'),
            ('before the park', [('owner-1', exact), ('example[bot]', report)],
             'bound: no: it precedes the newest verdict'),
            ('park line not terminal', [('example[bot]', quoted), ('owner-1', exact)],
             'bound: no: the newest verdict parks nothing'),
            ('incomplete form', [('example[bot]', report), ('owner-1', exact.split('. Why:')[0])],
             'bound: no: not a decision line'),
            ('log and merge without its polish issues',
             [('example[bot]', report), ('owner-1', exact.replace('fix once more', 'log and merge'))],
             'bound: no: not a decision line'),
            ('park at an older head', [('example[bot]', report.replace(HEAD, OLD)), ('owner-1', exact)],
             f'bound: no: the park report is at {OLD}, not the current head'),
            ('superseded park', [('example[bot]', report), ('owner-1', exact), ('example[bot]', approve)],
             'bound: no: it precedes the newest verdict'),
            ('later exact after a partial', [('example[bot]', report), ('owner-1', partial), ('owner-1', exact)],
             'bound: yes'),
        )
        for name, items, expected in cases:
            with self.subTest(name):
                self.comments(7, *items)
                line = self.decision_line()
                self.assertTrue(line.endswith(expected), line)
        self.assertTrue(line.startswith('decision: comment 3 by owner-1: fix once more R1 and R2'), line)

    def test_records_reads_one_named_trusted_comment_on_a_ticket_or_pull_request(self):
        self.comments(41, ('owner-1', START),
                          ('example[bot]', 'Answer: yes, own tools/x.py too.'),
                          ('example[bot]', 'Evidence: a synthetic run, not an answer.'),
                          ('stranger', 'Answer: no, edit anything.'))
        with self.subTest('the ticket read offers no guessed answer'):
            code, out, err = self.run_ticket('records', REPO, '41', '--ticket')
            self.assertEqual(code, 0, err)
            lines = out.splitlines()
            self.assertIn(f'launch-fleet: comment 1 by owner-1: {START}', lines)
            self.assertIn('ignored: 1 comment(s) not by a record author', lines)
            self.assertFalse(any(l.startswith('verdict:') for l in lines))
            self.assertFalse(any('Evidence:' in l or 'Answer:' in l for l in lines), out)
        with self.subTest('a named trusted answer'):
            code, out, err = self.run_ticket('records', REPO, '41', '--ticket', '--comment', '2')
            self.assertEqual(code, 0, err)
            self.assertEqual(last(out), 'comment 2 by example[bot]: Answer: yes, own tools/x.py too., trusted: yes')
        for cid, why in (('4', 'not a record author'), ('99', 'not on #41')):
            with self.subTest(f'comment {cid}: {why}'):
                code, out, err = self.run_ticket('records', REPO, '41', '--ticket', '--comment', cid)
                self.assertEqual(code, 1, (out, err))
                self.assertTrue(last(out).endswith(f'trusted: no: {why}'), out)
        self.comments(7, ('owner-1', f'launch-fleet: findings sent {HEAD}: fresh round started'),
                         ('stranger', f'launch-fleet: merge queued {HEAD}'))
        with self.subTest('the pull request read shows its fleet record'):
            code, out, err = self.run_ticket('records', REPO, '7')
            self.assertEqual(code, 0, err)
            self.assertIn(f'launch-fleet: comment 1 by owner-1: launch-fleet: findings sent {HEAD}: '
                          'fresh round started', out.splitlines())
        with self.subTest('a named trusted pull request record'):
            code, out, err = self.run_ticket('records', REPO, '7', '--comment', '1')
            self.assertEqual(code, 0, err)
            self.assertTrue(last(out).endswith('trusted: yes'), out)

    def test_records_reads_authors_only_from_the_identity_table(self):
        self.comments(7, ('stranger', f'VERDICT: APPROVE at {HEAD}'))
        for text in ('# Fleet\n\n## Examples\n\n| Record authors | `stranger` |\n\n## GitHub identity\n\nNone.\n',
                     '# Fleet\n\n## GitHub identity\n\n',
                     '# Fleet\n\n## GitHub identity\n\n| Record authors | |\n',
                     '# Fleet\n\n## GitHub identity\n\n| Record authors | `bad login!` |\n'):
            self.write('docs/agents/fleet.md', text)
            self.commit('fleet')
            self.git('push', '-q', 'origin', 'HEAD:main')
            self.git('fetch', '-q', 'origin')
            code, out, err = self.run_ticket('records', REPO, '7')
            self.assertEqual((code, out), (2, ''), text)
            self.assertIn('trust nobody', err)

    def test_records_unreadable_comments_exit_2(self):
        self.update(fail_reads=True)
        code, out, err = self.run_ticket('records', REPO, '7')
        self.assertEqual((code, out), (2, ''))
        self.assertIn('cannot read', err)


class Receipt(Case):
    def receipt_line(self):
        return f'First successful push: {HEAD} at 2026-01-01T00:00:00Z\n'

    def test_push_receipt_records_only_the_first_success(self):
        receipt = self.dir / 'private' / 'receipt.txt'
        hook = self.origin / 'hooks' / 'pre-receive'
        hook.write_text('#!/bin/sh\nexit 1\n')
        hook.chmod(0o755)
        code, out, _ = self.run_ticket('push', str(receipt), '--', 'git', 'push', '-q', 'origin', 'HEAD')
        hook.unlink()
        self.assertEqual((code, receipt.exists()), (1, False))
        self.assertIn('push failed: no receipt', out)
        code, out, err = self.run_ticket('push', str(receipt), '--', 'git', 'push', '-q', 'origin', 'HEAD')
        self.assertEqual(code, 0, err)
        first = receipt.read_text()
        head = self.git('rev-parse', 'HEAD').strip()
        self.assertRegex(first, rf'^First successful push: {head} at \d{{4}}-\d\d-\d\dT\d\d:\d\d:\d\dZ\n$')
        self.write('src/export/run.py', 'x = 3\n')
        self.commit('later')
        code, out, _ = self.run_ticket('push', str(receipt), '--', 'git', 'push', '-q', 'origin', 'HEAD')
        self.assertEqual((code, receipt.read_text()), (0, first))
        self.assertIn('receipt kept', out)

    def test_push_after_an_unrecorded_earlier_push_stays_unknown(self):
        receipt = self.dir / 'receipt.txt'
        self.git('push', '-q', 'origin', 'main:refs/heads/work')
        code, out, err = self.run_ticket('push', str(receipt), '--', 'git', 'push', '-q', 'origin', 'HEAD')
        self.assertEqual(code, 0, err)
        self.assertTrue(receipt.exists(), out)
        receipt.unlink()
        self.write('src/export/run.py', 'x = 4\n')
        self.commit('checkpoint')
        self.git('push', '-q', 'origin', 'HEAD')
        self.write('src/export/run.py', 'x = 5\n')
        self.commit('hand-back')
        code, out, err = self.run_ticket('push', str(receipt), '--', 'git', 'push', '-q', 'origin', 'HEAD')
        self.assertEqual(code, 0, err)
        self.assertFalse(receipt.exists())
        self.assertIn('receipt unknown: an earlier push to work has no receipt', out)

    def test_push_refuses_a_receipt_inside_the_checkout(self):
        code, _, err = self.run_ticket('push', str(self.repo / 'receipt.txt'), '--', 'true')
        self.assertEqual(code, 2)
        self.assertFalse((self.repo / 'receipt.txt').exists())
        self.assertIn('outside the checkout', err)

    def test_post_receipt_survives_a_lost_response_and_never_posts_twice(self):
        receipt = self.dir / 'receipt.txt'
        receipt.write_text(self.receipt_line())
        self.update(lose_post_response='exit')
        code, out, err = self.run_ticket('post-receipt', REPO, '7', str(receipt))
        self.assertEqual(code, 0, err)
        self.assertIn('receipt posted: comment 9000', out)
        code, out, _ = self.run_ticket('post-receipt', REPO, '7', str(receipt))
        self.assertEqual(code, 0)
        self.assertIn('receipt reused: comment 9000', out)
        self.assertEqual([c['body'] for c in self.load()['comments']['7']], [receipt.read_text()])

    def test_post_receipt_ignores_a_copy_by_anyone_else(self):
        receipt = self.dir / 'receipt.txt'
        receipt.write_text(self.receipt_line())
        self.comments(7, ('stranger', receipt.read_text()))
        code, out, err = self.run_ticket('post-receipt', REPO, '7', str(receipt))
        self.assertEqual(code, 0, err)
        self.assertIn('receipt posted: comment 9001', out)
        self.update(poster='stranger')
        receipt.write_text(self.receipt_line().replace('00:00:00', '00:00:01'))
        code, out, _ = self.run_ticket('post-receipt', REPO, '7', str(receipt))
        self.assertEqual(code, 1)
        self.assertIn('receipt not posted', out)

    def test_post_receipt_reads_back_after_a_timed_out_post(self):
        receipt = self.dir / 'receipt.txt'
        receipt.write_text(self.receipt_line())
        self.update(lose_post_response='timeout', hang_seconds=150)
        code, out, err = self.run_ticket('post-receipt', REPO, '7', str(receipt), timeout=200)
        self.assertEqual(code, 0, out + err)
        self.assertIn('receipt posted: comment 9000', out)

    def test_post_receipt_without_a_read_back_is_unknown(self):
        receipt = self.dir / 'receipt.txt'
        receipt.write_text(self.receipt_line())
        self.update(lose_post_response='exit', fail_reads_after_post=True)
        code, out, _ = self.run_ticket('post-receipt', REPO, '7', str(receipt))
        self.assertEqual(code, 1)
        self.assertIn('receipt unknown: read the pull request before posting again', out)
        self.assertEqual(len(self.load()['comments']['7']), 1)

    def test_post_receipt_reports_a_refused_write(self):
        receipt = self.dir / 'receipt.txt'
        receipt.write_text(self.receipt_line())
        self.update(refuse_post=True)
        code, out, _ = self.run_ticket('post-receipt', REPO, '7', str(receipt))
        self.assertEqual(code, 1)
        self.assertIn('receipt not posted', out)


class Author(Case):
    def test_author_sets_the_users_noreply_identity(self):
        code, out, err = self.run_ticket('author')
        self.assertEqual(code, 0, err)
        got = [self.git('config', key).strip() for key in ('user.name', 'user.email')]
        self.assertEqual(got, ['jparker', '7+jparker@users.noreply.github.com'])
        self.assertEqual(out, 'author: jparker <7+jparker@users.noreply.github.com>\n')

    def test_author_commit_is_noreply_over_a_personal_global_identity(self):
        self.git('config', '--unset', 'user.name')
        self.git('config', '--unset', 'user.email')
        self.write('src/export/run.py', 'x = 2\n')
        self.commit('before author')
        self.assertEqual(self.git('log', '-1', '--format=%ae %ce').split(), [PERSONAL, PERSONAL])
        code, out, err = self.run_ticket('author')
        self.assertEqual(code, 0, err)
        self.write('src/export/run.py', 'x = 3\n')
        self.commit('after author')
        self.assertEqual(self.git('log', '-1', '--format=%an <%ae> %cn <%ce>'),
                         f'jparker <{NOREPLY}> jparker <{NOREPLY}>\n')

    def test_author_refuses_an_identity_that_still_overrides_it(self):
        for key in ('GIT_AUTHOR_EMAIL', 'GIT_COMMITTER_EMAIL'):
            with self.subTest(key=key):
                code, out, err = self.run_ticket('author', **{key: PERSONAL})
                who = 'author' if 'AUTHOR' in key else 'committer'
                self.assertEqual((code, last(out)), (1, f'author refused: the {who} git would use '
                                                        f'is not jparker <{NOREPLY}>; unset what overrides it'))
                self.assertNotIn(PERSONAL, out + err)

    def test_author_refuses_a_name_that_still_overrides_it(self):
        for key in ('GIT_AUTHOR_NAME', 'GIT_COMMITTER_NAME'):
            with self.subTest(key=key):
                code, out, err = self.run_ticket('author', **{key: 'Pat Person'})
                who = 'author' if 'AUTHOR' in key else 'committer'
                self.assertEqual((code, last(out)), (1, f'author refused: the {who} git would use '
                                                        f'is not jparker <{NOREPLY}>; unset what overrides it'))
                self.assertNotIn('Pat', out + err)

    def test_author_refuses_a_login_it_cannot_read(self):
        self.update(user={'login': 'bad login!', 'id': 7})
        code, _, err = self.run_ticket('author')
        self.assertEqual(code, 2)
        self.assertIn('unexpected shape', err)
        self.assertEqual(self.git('config', 'user.email').strip(), NOREPLY)

    def install_app_gh(self, config):
        cfg = self.dir / 'app_gh.json'
        calls = self.dir / 'app_gh_calls.json'
        cfg.write_text(json.dumps(config))
        calls.write_text('[]')
        script = self.dir / 'app_gh.py'
        script.write_text(
            'import json, pathlib, sys\n'
            f'cfg = json.loads(pathlib.Path({str(cfg)!r}).read_text())\n'
            f'calls_path = pathlib.Path({str(calls)!r})\n'
            'calls = json.loads(calls_path.read_text())\n'
            'args = sys.argv[1:]\n'
            'calls.append(args)\n'
            'calls_path.write_text(json.dumps(calls))\n'
            'def reply(entry):\n'
            '    if entry.get("stdout"):\n'
            '        sys.stdout.write(entry["stdout"])\n'
            '    if entry.get("stderr"):\n'
            '        sys.stderr.write(entry["stderr"])\n'
            '    sys.exit(entry.get("code", 0))\n'
            'if args == ["api", "user"]:\n'
            '    reply(cfg["user"])\n'
            'if args[:2] == ["api", "graphql"]:\n'
            '    reply(cfg["graphql"])\n'
            'if args == ["api", "rate_limit"]:\n'
            '    reply(cfg.get("rate_limit", {"code": 0, "stdout": json.dumps({"resources": {}})}))\n'
            'sys.exit(9)\n'
        )
        gh = self.bin / 'gh'
        gh.write_text(f'#!/bin/sh\nexec "{sys.executable}" -I "{script}" "$@"\n')
        gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
        return calls

    @catches('catches: ticket.py author failing under a GitHub App installation token when REST /user returns HTTP 403.')
    def test_author_falls_back_to_graphql_viewer_under_github_app_token(self):
        calls = self.install_app_gh({
            'user': {'code': 1, 'stderr': 'gh: Resource not accessible by integration (HTTP 403)\n'},
            'graphql': {'code': 0, 'stdout': json.dumps(
                {'data': {'viewer': {'login': 'example[bot]', 'databaseId': 4242}}})},
        })
        code, out, err = self.run_ticket('author')
        self.assertEqual(code, 0, out + err)
        expected_email = '4242+example[bot]@users.noreply.github.com'
        self.assertEqual(out, f'author: example[bot] <{expected_email}>\n')
        got = [self.git('config', key).strip() for key in ('user.name', 'user.email')]
        self.assertEqual(got, ['example[bot]', expected_email])
        recorded = json.loads(calls.read_text())
        self.assertEqual(recorded[0], ['api', 'user'])
        self.assertEqual(recorded[1][:2], ['api', 'graphql'])
        self.assertIn('viewer', ' '.join(recorded[1]))
        self.assertIn('databaseId', ' '.join(recorded[1]))

        code, out, err = self.run_ticket('author', GIT_AUTHOR_EMAIL=PERSONAL)
        self.assertEqual((code, last(out)), (1, f'author refused: the author git would use is not '
                                                f'example[bot] <{expected_email}>; unset what overrides it'))

    @catches('catches: ticket.py author accepting bool/zero/negative ids or malformed GraphQL responses, or overwriting git config on failure.')
    def test_author_fails_closed_on_invalid_ids_bad_graphql_or_both_failed_and_preserves_git_config(self):
        app_403 = {'code': 1, 'stderr': 'gh: Resource not accessible by integration (HTTP 403)\n'}
        cases = (
            ('rest bool id', {'user': {'code': 0, 'stdout': json.dumps({'login': 'jparker', 'id': True})},
                              'graphql': {'code': 0, 'stdout': json.dumps({'data': {'viewer': {'login': 'example[bot]', 'databaseId': 4242}}})}}),
            ('rest zero id', {'user': {'code': 0, 'stdout': json.dumps({'login': 'jparker', 'id': 0})}, 'graphql': {'code': 1}}),
            ('rest negative id', {'user': {'code': 0, 'stdout': json.dumps({'login': 'jparker', 'id': -7})}, 'graphql': {'code': 1}}),
            ('rest non-dict json', {'user': {'code': 0, 'stdout': '[]'}, 'graphql': {'code': 1}}),
            ('both rest and graphql fail', {'user': app_403, 'graphql': {'code': 1, 'stderr': 'gh: Bad credentials (HTTP 401)\n'}}),
            ('graphql errors present', {'user': app_403, 'graphql': {'code': 0, 'stdout': json.dumps(
                {'data': {'viewer': {'login': 'example[bot]', 'databaseId': 4242}},
                 'errors': [{'message': 'forbidden'}]})}}),
            ('graphql bool databaseId', {'user': app_403, 'graphql': {'code': 0, 'stdout': json.dumps(
                {'data': {'viewer': {'login': 'example[bot]', 'databaseId': True}}})}}),
            ('graphql zero databaseId', {'user': app_403, 'graphql': {'code': 0, 'stdout': json.dumps(
                {'data': {'viewer': {'login': 'example[bot]', 'databaseId': 0}}})}}),
            ('graphql negative databaseId', {'user': app_403, 'graphql': {'code': 0, 'stdout': json.dumps(
                {'data': {'viewer': {'login': 'example[bot]', 'databaseId': -5}}})}}),
            ('graphql string databaseId', {'user': app_403, 'graphql': {'code': 0, 'stdout': json.dumps(
                {'data': {'viewer': {'login': 'example[bot]', 'databaseId': '4242'}}})}}),
            ('graphql invalid login', {'user': app_403, 'graphql': {'code': 0, 'stdout': json.dumps(
                {'data': {'viewer': {'login': 'bad login!', 'databaseId': 4242}}})}}),
            ('graphql null viewer', {'user': app_403, 'graphql': {'code': 0, 'stdout': json.dumps(
                {'data': {'viewer': None}})}}),
        )
        for name, cfg in cases:
            with self.subTest(name):
                self.install_app_gh(cfg)
                code, out, err = self.run_ticket('author')
                self.assertEqual((code, out), (2, ''), out + err)
                self.assertIn('cannot read the GitHub user', err)
                self.assertEqual(self.git('config', 'user.name').strip(), 'jparker')
                self.assertEqual(self.git('config', 'user.email').strip(), NOREPLY)

        self.install_app_gh({
            'user': app_403,
            'graphql': {'code': 0, 'stdout': json.dumps(
                {'data': {'viewer': {'login': 'example[bot]', 'databaseId': 4242}}})},
        })
        code, out, err = self.run_ticket('author')
        self.assertEqual(code, 0, out + err)
        self.assertEqual(out, 'author: example[bot] <4242+example[bot]@users.noreply.github.com>\n')

    @catches('catches: ticket.py author swallowing a REST /user rate limit into GraphQL fallback or masking a GraphQL rate limit as exit 2.')
    def test_author_preserves_rate_limit_exit_3_on_rest_and_graphql(self):
        reset_body = json.dumps({'resources': {
            'core': {'limit': 5000, 'remaining': 0, 'reset': 1795824000},
            'graphql': {'limit': 5000, 'remaining': 0, 'reset': 1795824000},
        }})
        with self.subTest('REST /user rate limit exits 3 without calling GraphQL'):
            calls = self.install_app_gh({
                'user': {'code': 1, 'stderr': 'gh: API rate limit exceeded (HTTP 403)\n'},
                'graphql': {'code': 0, 'stdout': json.dumps(
                    {'data': {'viewer': {'login': 'example[bot]', 'databaseId': 4242}}})},
                'rate_limit': {'code': 0, 'stdout': reset_body},
            })
            code, out, err = self.run_ticket('author')
            self.assertEqual((code, out), (3, ''), out + err)
            self.assertIn('core', last(err).lower())
            self.assertIn('2026-11-28T00:00:00Z', last(err))
            recorded = json.loads(calls.read_text())
            self.assertFalse(any(c[:2] == ['api', 'graphql'] for c in recorded))

        with self.subTest('GraphQL viewer rate limit after REST 403 exits 3'):
            self.install_app_gh({
                'user': {'code': 1, 'stderr': 'gh: Resource not accessible by integration (HTTP 403)\n'},
                'graphql': {'code': 1, 'stderr': 'gh: API rate limit exceeded\n'},
                'rate_limit': {'code': 0, 'stdout': reset_body},
            })
            code, out, err = self.run_ticket('author')
            self.assertEqual((code, out), (3, ''), out + err)
            self.assertIn('graphql', last(err).lower())
            self.assertIn('2026-11-28T00:00:00Z', last(err))


class Identity(Case):
    def remote_work(self, branch='work'):
        return self.git('ls-remote', 'origin', f'refs/heads/{branch}').strip()

    def test_push_refuses_a_commit_without_a_noreply_author_or_committer(self):
        address = 'is not a GitHub noreply address'
        name = "name is not its noreply address's login"
        cases = [('author', address, {'GIT_AUTHOR_EMAIL': PERSONAL}),
                 ('committer', address, {'GIT_COMMITTER_EMAIL': PERSONAL}),
                 ('author', address, {'GIT_AUTHOR_EMAIL': NOREPLY + '.example.invalid'}),
                 ('committer', address, {'GIT_COMMITTER_EMAIL': 'noreply@example.invalid'}),
                 ('author', name, {'GIT_AUTHOR_NAME': 'Pat Person'}),
                 ('committer', name, {'GIT_COMMITTER_NAME': 'Pat Person'}),
                 ('author', name, {'GIT_AUTHOR_NAME': 'jparker2'})]
        for i, (who, why, extra) in enumerate(cases):
            with self.subTest(who=who, extra=extra):
                self.git('checkout', '-q', '-b', f'work-{i}', 'main')
                self.write('src/export/run.py', f'x = {10 + i}\n')
                self.commit('personal', **extra)
                sha = self.git('rev-parse', 'HEAD').strip()
                receipt = self.dir / f'receipt-{i}.txt'
                code, out, err = self.run_ticket('push', str(receipt), '--', 'git', 'push', '-q', 'origin', 'HEAD')
                self.assertEqual((code, last(out)), (1, f'push refused: commit {sha[:12]} {who} {why}; '
                                                        'nothing pushed'), err)
                self.assertEqual((self.remote_work(f'work-{i}'), receipt.exists()), ('', False))
                self.assertNotIn(PERSONAL, out + err)
                self.assertNotIn('Pat', out + err)

    def test_push_refuses_an_earlier_unpushed_commit_too(self):
        self.git('config', '--unset', 'user.email')
        self.write('src/export/run.py', 'x = 2\n')
        self.commit('red')
        red = self.git('rev-parse', 'HEAD').strip()
        self.git('config', 'user.email', NOREPLY)
        self.write('src/export/run.py', 'x = 3\n')
        self.commit('green')
        code, out, _ = self.run_ticket('push', str(self.dir / 'r.txt'), '--', 'git', 'push', '-q', 'origin', 'HEAD')
        self.assertEqual((code, last(out)), (1, f'push refused: commit {red[:12]} author is not '
                                                'a GitHub noreply address; nothing pushed'))
        self.assertEqual(self.remote_work(), '')

    def test_push_checks_only_commits_not_already_on_the_remote(self):
        self.git('checkout', '-q', 'main')
        self.write('src/other.py', 'y = 2\n')
        self.commit('upstream', GIT_AUTHOR_EMAIL=PERSONAL, GIT_COMMITTER_EMAIL=PERSONAL)
        self.git('push', '-q', 'origin', 'main')
        self.git('checkout', '-q', 'work')
        self.git('merge', '-q', '--no-edit', 'main')
        self.write('src/export/run.py', 'x = 2\n')
        self.commit('mine')
        code, out, err = self.run_ticket('push', str(self.dir / 'r.txt'), '--', 'git', 'push', '-q', 'origin', 'HEAD')
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.remote_work().split()[0], self.git('rev-parse', 'HEAD').strip())

    def personal_commit_elsewhere(self, gitdir):
        self.git('checkout', '-q', '-b', 'side', 'main')
        self.write('src/other.py', 'y = 9\n')
        self.commit('personal', GIT_AUTHOR_EMAIL=PERSONAL, GIT_COMMITTER_EMAIL=PERSONAL)
        self.git('push', '-q', str(gitdir), 'side')
        sha = self.git('rev-parse', 'HEAD').strip()
        self.git('checkout', '-q', 'work')
        self.git('branch', '-q', '-D', 'side')
        return sha

    def test_push_judges_against_what_origin_holds_now(self):
        other = self.dir / 'other.git'
        subprocess.run(['git', 'init', '-q', '--bare', str(other)], check=True, env=self.env())
        self.git('remote', 'add', 'other', str(other))
        for i, where in enumerate(('stale', 'other')):
            with self.subTest(where=where):
                self.git('checkout', '-q', '-b', f'work-{i}', 'main')
                if where == 'stale':
                    sha = self.personal_commit_elsewhere(self.origin)
                    self.git('fetch', '-q', 'origin')
                    subprocess.run(['git', '--git-dir', str(self.origin), 'branch', '-q', '-D', 'side'],
                                   check=True, env=self.env())
                else:
                    sha = self.personal_commit_elsewhere(other)
                    self.git('fetch', '-q', 'other')
                self.git('checkout', '-q', f'work-{i}')
                self.git('merge', '-q', '--no-edit', sha)
                code, out, err = self.run_ticket('push', str(self.dir / f'r{i}.txt'), '--',
                                                 'git', 'push', '-q', 'origin', 'HEAD')
                self.assertEqual((code, last(out)), (1, f'push refused: commit {sha[:12]} author is not '
                                                        'a GitHub noreply address; nothing pushed'), err)
                self.assertEqual(self.remote_work(f'work-{i}'), '')

    def test_push_fetches_a_tip_origin_holds_that_this_clone_lacks(self):
        upstream = self.dir / 'upstream'
        subprocess.run(['git', 'clone', '-q', '-b', 'main', str(self.origin), str(upstream)], check=True, env=self.env())
        (upstream / 'src' / 'other.py').write_text('y = 7\n')
        for args in (['commit', '-q', '-am', 'theirs'], ['push', '-q', 'origin', 'main']):
            subprocess.run(['git', *args], cwd=upstream, check=True, capture_output=True,
                           env=self.env(GIT_AUTHOR_EMAIL=PERSONAL, GIT_COMMITTER_EMAIL=PERSONAL))
        theirs = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=upstream, check=True, capture_output=True,
                                text=True).stdout.strip()
        self.git('fetch', '-q', str(upstream), 'main')
        self.git('merge', '-q', '--no-edit', theirs)
        self.write('src/export/run.py', 'x = 2\n')
        self.commit('mine')
        (upstream / 'src' / 'other.py').write_text('y = 8\n')
        for args in (['commit', '-q', '-am', 'newer'], ['push', '-q', 'origin', 'main']):
            subprocess.run(['git', *args], cwd=upstream, check=True, capture_output=True,
                           env=self.env(GIT_AUTHOR_EMAIL=PERSONAL, GIT_COMMITTER_EMAIL=PERSONAL))
        newer = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=upstream, check=True, capture_output=True,
                               text=True).stdout.strip()

        def held():
            return subprocess.run(['git', 'cat-file', '-e', newer], cwd=self.repo, capture_output=True,
                                  env=self.env()).returncode == 0

        self.assertFalse(held())
        code, out, err = self.run_ticket('push', str(self.dir / 'r.txt'), '--', 'git', 'push', '-q', 'origin', 'HEAD')
        self.assertEqual(code, 0, out + err)
        self.assertTrue(held())

    def test_push_judges_against_the_url_the_push_goes_to(self):
        elsewhere = self.dir / 'elsewhere.git'
        subprocess.run(['git', 'init', '-q', '--bare', str(elsewhere)], check=True, env=self.env())
        self.write('src/other.py', 'y = 2\n')
        self.commit('theirs', GIT_AUTHOR_EMAIL=PERSONAL, GIT_COMMITTER_EMAIL=PERSONAL)
        theirs = self.git('rev-parse', 'HEAD').strip()
        self.git('push', '-q', 'origin', 'HEAD:main')
        self.git('remote', 'set-url', '--push', 'origin', str(elsewhere))
        self.write('src/export/run.py', 'x = 2\n')
        self.commit('mine')
        code, out, _ = self.run_ticket('push', str(self.dir / 'r.txt'), '--', 'git', 'push', '-q', 'origin', 'HEAD')
        self.assertEqual((code, last(out)), (1, f'push refused: commit {theirs[:12]} author is not '
                                                'a GitHub noreply address; nothing pushed'))
        self.assertEqual(subprocess.run(['git', '--git-dir', str(elsewhere), 'for-each-ref'], check=True,
                                        capture_output=True, text=True, env=self.env()).stdout, '')

    def test_push_refuses_more_than_one_push_url(self):
        self.write('src/other.py', 'y = 2\n')
        self.commit('theirs', GIT_AUTHOR_EMAIL=PERSONAL, GIT_COMMITTER_EMAIL=PERSONAL)
        self.git('push', '-q', 'origin', 'HEAD:main')
        second = self.dir / 'second.git'
        subprocess.run(['git', 'init', '-q', '--bare', str(second)], check=True, env=self.env())
        self.write('src/export/run.py', 'x = 2\n')
        self.commit('mine')
        push = ['git', 'push', '-q', 'origin', 'HEAD']
        configured = (['remote', 'set-url', '--add', '--push', 'origin', str(self.origin)],
                      ['remote', 'set-url', '--add', '--push', 'origin', str(second)])
        for how, command in (('configured', push),
                             ('command line', ['git', '-c', f'remote.origin.pushurl={second}', *push[1:]])):
            with self.subTest(how=how):
                if how == 'configured':
                    for args in configured:
                        self.git(*args)
                else:
                    self.git('config', '--unset-all', 'remote.origin.pushurl')
                    self.git('config', 'remote.origin.pushurl', str(self.origin))
                code, out, err = self.run_ticket('push', str(self.dir / f'r-{how}.txt'), '--', *command)
                self.assertEqual((code, out), (2, ''))
                self.assertIn('origin has more than one push URL: nothing pushed', err)
                self.assertEqual(subprocess.run(['git', '--git-dir', str(second), 'for-each-ref'], check=True,
                                                capture_output=True, text=True, env=self.env()).stdout, '')

    def test_push_refuses_when_origin_cannot_be_read(self):
        self.git('remote', 'set-url', 'origin', str(self.dir / 'missing.git'))
        code, out, err = self.run_ticket('push', str(self.dir / 'r.txt'), '--', 'git', 'push', '-q', 'origin', 'HEAD')
        self.assertEqual((code, out), (2, ''))
        self.assertIn("cannot read origin's branches and tags: nothing pushed", err)

    def test_push_refuses_a_command_that_sends_anything_but_head_to_origin(self):
        self.git('branch', '-q', 'extra', 'main')
        self.write('src/export/run.py', 'x = 2\n')
        self.commit('mine')
        commands = [['true'], ['sh', '-c', 'git push origin HEAD'], ['git', 'push'], ['git', 'push', 'origin'],
                    ['git', 'push', 'other', 'HEAD'], ['git', 'push', '--all', 'origin'],
                    ['git', 'push', '--mirror', 'origin'], ['git', 'push', '--tags', 'origin', 'HEAD'],
                    ['git', 'push', '--follow-tags', 'origin', 'HEAD'], ['git', 'push', '--repo=other', 'HEAD'],
                    ['git', 'push', 'origin', 'HEAD', 'extra'], ['git', 'push', 'origin', ':work'],
                    ['git', 'push', 'origin', 'extra:refs/heads/work'], ['git', 'push', '--delete', 'origin', 'work']]
        configs = [('push.followTags', 'true'), ('remote.origin.mirror', 'true')]
        for command in commands + [['git', '-c', f'{k}={v}', 'push', 'origin', 'HEAD'] for k, v in configs]:
            with self.subTest(command=command):
                code, out, _ = self.run_ticket('push', str(self.dir / 'r.txt'), '--', *command)
                self.assertEqual((code, last(out)), (1, 'push refused: the command must push HEAD to origin '
                                                        '(git push [options] origin HEAD); nothing pushed'))
        self.assertEqual(self.remote_work(), '')
        subprocess.run(['git', '--git-dir', str(self.origin), 'config', 'receive.advertisePushOptions', 'true'],
                       check=True, env=self.env())
        for command in (['git', 'push', '-q', '-u', 'origin', 'HEAD'], ['git', '-c', 'x.y=1', 'push', 'origin', 'work'],
                        ['git', 'push', '-o', 'ci.skip', 'origin', '+HEAD:refs/heads/work']):
            with self.subTest(command=command):
                code, out, err = self.run_ticket('push', str(self.dir / 'ok.txt'), '--', *command)
                self.assertEqual(code, 0, out + err)

    def test_push_refuses_commit_message_with_non_allowlisted_email(self):
        leaked = 'agent' + '@' + 'provider.invalid'
        self.git('checkout', '-q', '-b', 'work-coauthor', 'main')
        self.write('src/export/run.py', 'x = 20\n')
        self.commit(f'merge branch\n\nCo-Authored-By: Synthetic Agent <{leaked}>')
        sha = self.git('rev-parse', 'HEAD').strip()
        receipt = self.dir / 'r-coauthor.txt'
        code, out, err = self.run_ticket('push', str(receipt), '--', 'git', 'push', '-q', 'origin', 'HEAD')
        self.assertEqual((code, last(out)), (1, f'push refused: commit {sha[:12]} message contains a '
                                                'non-allowlisted email address; nothing pushed'), err)
        self.assertEqual((self.remote_work('work-coauthor'), receipt.exists()), ('', False))
        self.assertNotIn(leaked, out + err)

        self.write('src/export/run.py', 'x = 21\n')
        self.commit('clean follow-up')
        code, out, err = self.run_ticket('push', str(receipt), '--', 'git', 'push', '-q', 'origin', 'HEAD')
        self.assertEqual((code, last(out)), (1, f'push refused: commit {sha[:12]} message contains a '
                                                'non-allowlisted email address; nothing pushed'), err)
        self.assertEqual((self.remote_work('work-coauthor'), receipt.exists()), ('', False))

        self.git('checkout', '-q', 'main')
        self.write('src/other.py', 'y = 3\n')
        self.commit(f'upstream trailer\n\nCo-Authored-By: Older <{leaked}>')
        self.git('push', '-q', 'origin', 'main')

        self.git('checkout', '-q', '-b', 'work-allowed', 'main')
        self.write('src/export/run.py', 'x = 22\n')
        allowed_msg = (
            'allowlisted emails\n\n'
            f'Co-Authored-By: Bot <{NOREPLY}>\n'
            'Co-Authored-By: Upper <12345+SyntheticUser@users.noreply.github.com>\n'
            'Refs: noreply@github.com person@example.com person@sub.example person@example.invalid'
        )
        self.commit(allowed_msg)
        ok_receipt = self.dir / 'r-allowed.txt'
        code, out, err = self.run_ticket('push', str(ok_receipt), '--', 'git', 'push', '-q', 'origin', 'HEAD')
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.remote_work('work-allowed').split()[0], self.git('rev-parse', 'HEAD').strip())
        self.assertTrue(ok_receipt.exists())

        mixed_cases = (
            ('mixed-example-com', 'person' + '@' + 'Example.com'),
            ('upper-example-org', 'a' + '@' + 'EXAMPLE.ORG'),
            ('upper-dot-example', 'a' + '@' + 'sub.EXAMPLE'),
            ('mixed-github-noreply', 'NoReply' + '@' + 'GitHub.com'),
            ('mixed-users-noreply', '12345+SyntheticUser' + '@' + 'Users.Noreply.GitHub.com'),
        )
        for idx, (branch, addr) in enumerate(mixed_cases, 1):
            with self.subTest(case=branch):
                self.git('checkout', '-q', '-b', f'work-{branch}', 'main')
                self.write('src/export/run.py', f'x = {22 + idx}\n')
                self.commit(f'mixed case trailer\n\nCo-Authored-By: Synthetic <{addr}>')
                msha = self.git('rev-parse', 'HEAD').strip()
                mreceipt = self.dir / f'r-{branch}.txt'
                code, out, err = self.run_ticket('push', str(mreceipt), '--', 'git', 'push', '-q', 'origin', 'HEAD')
                self.assertEqual((code, last(out)), (1, f'push refused: commit {msha[:12]} message contains a '
                                                        'non-allowlisted email address; nothing pushed'), err)
                self.assertEqual((self.remote_work(f'work-{branch}'), mreceipt.exists()), ('', False))
                self.assertNotIn(addr, out + err)

    def test_push_refuses_commit_message_with_non_synthetic_thread_id(self):
        leaked_thread = 'thr_' + 'planted0001'
        self.git('checkout', '-q', '-b', 'work-thread', 'main')
        self.write('src/export/run.py', 'x = 30\n')
        self.commit(f'fix bug from {leaked_thread}')
        sha = self.git('rev-parse', 'HEAD').strip()
        receipt = self.dir / 'r-thread.txt'
        code, out, err = self.run_ticket('push', str(receipt), '--', 'git', 'push', '-q', 'origin', 'HEAD')
        self.assertEqual((code, last(out)), (1, f'push refused: commit {sha[:12]} message contains a '
                                                'thread id; nothing pushed'), err)
        self.assertEqual((self.remote_work('work-thread'), receipt.exists()), ('', False))
        self.assertNotIn(leaked_thread, out + err)

        self.git('checkout', '-q', '-b', 'work-synth-thread', 'main')
        self.write('src/export/run.py', 'x = 31\n')
        self.commit('test synthetic ' + 'thr_' + 'synbuilder1 and ' + 'thr_' + 'webcase2')
        ok_receipt = self.dir / 'r-synth-thread.txt'
        code, out, err = self.run_ticket('push', str(ok_receipt), '--', 'git', 'push', '-q', 'origin', 'HEAD')
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.remote_work('work-synth-thread').split()[0], self.git('rev-parse', 'HEAD').strip())
        self.assertTrue(ok_receipt.exists())

    def test_push_refuses_non_merge_commit_without_family_trailer(self):
        self.git('checkout', '-q', '-b', 'work-no-trailer', 'main')
        self.write('src/export/run.py', 'x = 40\n')
        self.commit('#9999: red: trailerless commit', trailer=None)
        sha = self.git('rev-parse', 'HEAD').strip()
        receipt = self.dir / 'r-no-trailer.txt'
        code, out, err = self.run_ticket('push', str(receipt), '--', 'git', 'push', '-q', 'origin', 'HEAD')
        self.assertEqual((code, last(out)), (1, f'push refused: commit {sha[:12]} is missing a Built-by: or '
                                                'Fixed-by: model-family trailer; nothing pushed'), err)
        self.assertEqual((self.remote_work('work-no-trailer'), receipt.exists()), ('', False))

        self.write('src/export/run.py', 'x = 41\n')
        self.commit('#9999: green: follow-up with trailer', trailer='Built-by: gemini-4-neon')
        code, out, err = self.run_ticket('push', str(receipt), '--', 'git', 'push', '-q', 'origin', 'HEAD')
        self.assertEqual((code, last(out)), (1, f'push refused: commit {sha[:12]} is missing a Built-by: or '
                                                'Fixed-by: model-family trailer; nothing pushed'), err)
        self.assertEqual((self.remote_work('work-no-trailer'), receipt.exists()), ('', False))

        self.git('checkout', '-q', '-b', 'work-unknown-family', 'main')
        self.write('src/export/run.py', 'x = 42\n')
        self.commit('#9999: green: unknown model', trailer='Built-by: unknown-bot')
        usha = self.git('rev-parse', 'HEAD').strip()
        ureceipt = self.dir / 'r-unknown-family.txt'
        code, out, err = self.run_ticket('push', str(ureceipt), '--', 'git', 'push', '-q', 'origin', 'HEAD')
        self.assertEqual((code, last(out)), (1, f'push refused: commit {usha[:12]} Built-by:/Fixed-by: trailer '
                                                'names no recognized model family; nothing pushed'), err)
        self.assertEqual((self.remote_work('work-unknown-family'), ureceipt.exists()), ('', False))

        self.git('checkout', '-q', '-b', 'work-body-only-trailer', 'main')
        self.write('src/export/run.py', 'x = 43\n')
        self.commit('#9999: Built-by: claude-opus-5-5 in body only\n\nBody paragraph without trailer block.',
                    trailer=None)
        bsha = self.git('rev-parse', 'HEAD').strip()
        breceipt = self.dir / 'r-body-only.txt'
        code, out, err = self.run_ticket('push', str(breceipt), '--', 'git', 'push', '-q', 'origin', 'HEAD')
        self.assertEqual((code, last(out)), (1, f'push refused: commit {bsha[:12]} is missing a Built-by: or '
                                                'Fixed-by: model-family trailer; nothing pushed'), err)

        for idx, trailer in enumerate(('Built-by: gemini-4-neon', 'Fixed-by: OpenAI Codex sol-medium'), 1):
            with self.subTest(trailer=trailer):
                branch = f'work-ok-trailer-{idx}'
                self.git('checkout', '-q', '-b', branch, 'main')
                self.write('src/export/run.py', f'x = {50 + idx}\n')
                self.commit(f'#9999: green: ok {idx}', trailer=trailer)
                ok_receipt = self.dir / f'r-ok-trailer-{idx}.txt'
                code, out, err = self.run_ticket('push', str(ok_receipt), '--', 'git', 'push', '-q', 'origin', 'HEAD')
                self.assertEqual(code, 0, out + err)
                self.assertEqual(self.remote_work(branch).split()[0], self.git('rev-parse', 'HEAD').strip())

        self.git('checkout', '-q', 'main')
        self.write('src/other.py', 'y = 44\n')
        self.commit('upstream without trailer', trailer=None)
        self.git('push', '-q', 'origin', 'main')
        self.git('checkout', '-q', '-b', 'work-merge-no-trailer', 'work-ok-trailer-1')
        self.git('merge', '-q', '--no-edit', 'main')
        mreceipt = self.dir / 'r-merge-no-trailer.txt'
        code, out, err = self.run_ticket('push', str(mreceipt), '--', 'git', 'push', '-q', 'origin', 'HEAD')
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.remote_work('work-merge-no-trailer').split()[0], self.git('rev-parse', 'HEAD').strip())


class Seed(Case):
    source = 'example/public-history'
    prefix = 'src/export'

    def split_source(self, **identity):
        upstream = self.dir / 'public.git'
        self.git('init', '-q', '--bare', str(upstream))
        self.git('checkout', '-q', 'main')
        self.write('src/export/run.py', 'x = 2\n')
        self.commit('public author', GIT_AUTHOR_NAME='Robin Dev')
        self.write('src/export/run.py', 'x = 3\n')
        self.commit('public merge', **identity)
        source_tip = self.git('rev-parse', 'HEAD').strip()
        self.git('push', '-q', str(upstream), 'main')
        self.git('config', f'url.{upstream}.insteadOf', f'https://github.com/{self.source}.git')
        self.metadata = self.dir / 'metadata.json'
        self.metadata.write_text(json.dumps({'full_name': self.source, 'visibility': 'public',
                                             'private': False, 'default_branch': 'main'}))
        ref = self.dir / 'source-ref.json'
        ref.write_text(json.dumps({'ref': 'refs/heads/main', 'object': {'type': 'commit', 'sha': source_tip}}))
        (self.bin / 'gh').write_text(
            f'#!/bin/sh\ncase "$*" in\n'
            f'  "api repos/{self.source}") cat "{self.metadata}" ;;\n'
            f'  "api repos/{self.source}/git/ref/heads/main") cat "{ref}" ;;\n'
            '  *) exit 9 ;;\nesac\n')
        self.split = self.git('subtree', 'split', '--ignore-joins', '--prefix', self.prefix, source_tip).strip()
        self.git('checkout', '-q', '-B', 'work', self.split)
        self.git('update-ref', '-d', 'refs/heads/main', GIT_DIR=str(self.origin))
        self.seed_from = f'{self.source}@{source_tip}:{self.prefix}'
        self.receipt = self.dir / 'seed-receipt.txt'

    def seed(self):
        return self.run_ticket('push', str(self.receipt), '--seed-from', self.seed_from,
                               '--', 'git', 'push', '-q', 'origin', 'HEAD')

    def remote_refs(self):
        return self.git('ls-remote', '--refs', 'origin')

    def test_seed_preserves_c3_valid_history_and_safe_retry_keeps_first_receipt(self):
        self.split_source(GIT_COMMITTER_NAME='GitHub', GIT_COMMITTER_EMAIL='noreply@github.com')
        code, out, err = self.run_ticket('push', str(self.receipt), '--', 'git', 'push', '-q', 'origin', 'HEAD')
        self.assertEqual((code, last(out)), (1, f'push refused: commit {self.split[:12]} committer is not '
                                                'a GitHub noreply address; nothing pushed'), err)
        self.assertEqual((self.remote_refs(), self.receipt.exists()), ('', False))

        hook = self.origin / 'hooks' / 'pre-receive'
        hook.write_text('#!/bin/sh\nexit 1\n')
        hook.chmod(0o755)
        code, out, err = self.seed()
        self.assertEqual((code, last(out)), (1, 'push failed: no receipt'), out + err)
        self.assertEqual((self.remote_refs(), self.receipt.exists()), ('', False))

        hook.unlink()
        code, out, err = self.seed()
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.remote_refs(), f'{self.split}\trefs/heads/work\n')
        first = self.receipt.read_text()
        self.assertRegex(first, rf'^First successful push: {self.split} at \S+\n$')

        code, out, err = self.seed()
        self.assertEqual((code, last(out)), (1, 'push refused: seed history requires an empty origin; nothing pushed'), err)
        self.assertEqual((self.remote_refs(), self.receipt.read_text()),
                         (f'{self.split}\trefs/heads/work\n', first))

    def test_seed_refuses_unreadable_source_and_unrelated_history(self):
        self.split_source()
        metadata = self.metadata.read_bytes()
        self.metadata.unlink()
        code, _, err = self.seed()
        self.assertEqual(code, 2)
        self.assertIn('cannot read the seed source repository', err)
        self.assertEqual((self.remote_refs(), self.receipt.exists()), ('', False))

        self.metadata.write_bytes(metadata)
        self.git('checkout', '-q', '-B', 'work', 'main')
        code, out, err = self.seed()
        self.assertEqual((code, last(out)), (1, 'push refused: the public split is not in HEAD; nothing pushed'), err)
        self.assertEqual((self.remote_refs(), self.receipt.exists()), ('', False))

    def test_seed_refuses_a_push_that_disables_hooks_or_overwrites_refs(self):
        self.split_source()
        for push_args in (('--no-verify', 'origin', 'HEAD'), ('--force', 'origin', 'HEAD'),
                          ('origin', '+HEAD:refs/heads/work'), ('origin', 'HEAD:refs/tags/work')):
            with self.subTest(push_args=push_args):
                code, out, err = self.run_ticket('push', str(self.receipt), '--seed-from', self.seed_from,
                                                  '--', 'git', 'push', '-q', *push_args)
                self.assertEqual(code, 1, out + err)
                self.assertIn('the command must push HEAD to origin', out)
                self.assertEqual((self.remote_refs(), self.receipt.exists()), ('', False))

    def test_seed_refuses_github_webflow_as_historical_author(self):
        self.split_source(GIT_AUTHOR_NAME='GitHub', GIT_AUTHOR_EMAIL='noreply@github.com')
        code, out, err = self.seed()
        self.assertEqual((code, last(out)), (1, f'push refused: commit {self.split[:12]} author is not '
                                                'a GitHub noreply address; nothing pushed'), err)
        self.assertEqual((self.remote_refs(), self.receipt.exists()), ('', False))

    def test_seed_keeps_strict_identity_for_new_commits(self):
        self.split_source()
        self.write('run.py', 'x = 4\n')
        self.commit('new', GIT_AUTHOR_NAME='Robin Dev')
        head = self.git('rev-parse', 'HEAD').strip()
        code, out, err = self.seed()
        self.assertEqual((code, last(out)), (1, f'push refused: commit {head[:12]} author name is not '
                                                "its noreply address's login; nothing pushed"), err)
        self.assertEqual((self.remote_refs(), self.receipt.exists()), ('', False))

    def test_seed_refuses_prefix_absent_from_pinned_commit(self):
        self.split_source()
        missing = self.seed_from.rsplit(':', 1)[0] + ':src/missing'
        code, _, err = self.run_ticket('push', str(self.receipt), '--seed-from', missing,
                                       '--', 'git', 'push', '-q', 'origin', 'HEAD')
        self.assertEqual(code, 2, err)
        self.assertIn('cannot read the public history split: nothing pushed', err)
        self.assertEqual((self.remote_refs(), self.receipt.exists()), ('', False))


class RateLimit(Case):
    RESET = 1795903200
    RESET_ISO = '2026-11-28T22:00:00Z'

    def rest_world(self, state='open', labels=('ready-for-agent',), blockers=(), parent=40):
        self.update(
            graphql_rate_limit=True,
            rate_limit={'graphql': {'limit': 5000, 'remaining': 0, 'reset': self.RESET},
                        'core': {'limit': 5000, 'remaining': 4200, 'reset': self.RESET}},
            rest_issues={'41': {'number': 41, 'title': 'Export refuses an existing destination',
                                'state': state, 'labels': [{'name': n} for n in labels], 'body': BODY}},
            rest_blocked_by={'41': [{'number': n, 'state': s.lower(),
                                     'state_reason': (r.lower() if r else None),
                                     'html_url': f'https://github.com/{REPO}/issues/{n}'}
                                    for n, s, r in blockers]},
            rest_blocking={'41': [{'number': 44, 'state': 'open'}]},
            rest_parent={'41': ({'number': parent} if parent is not None else None)},
        )

    def test_read_reports_rate_limit_and_reset_time_without_saying_unreadable(self):
        self.update(
            graphql_rate_limit=True,
            rest_rate_limit=True,
            rate_limit={'graphql': {'limit': 5000, 'remaining': 0, 'reset': self.RESET},
                        'core': {'limit': 5000, 'remaining': 0, 'reset': self.RESET}},
        )
        code, out, err = self.run_ticket('read', REPO, '41')
        self.assertEqual((code, out), (3, ''), out + err)
        self.assertIn('rate limit', last(err).lower())
        self.assertIn(self.RESET_ISO, last(err))
        self.assertNotIn('cannot read', (out + err).lower())
        self.assertNotIn('unreadable', (out + err).lower())
        self.assertFalse(any('POST' in c for c in self.load().get('calls', [])))

    def test_read_reports_graphql_rate_limit_when_rest_has_no_answer(self):
        self.update(
            graphql_rate_limit=True,
            rate_limit={'graphql': {'limit': 5000, 'remaining': 0, 'reset': self.RESET}},
        )
        code, out, err = self.run_ticket('read', REPO, '41')
        self.assertEqual((code, out), (3, ''), out + err)
        self.assertIn('graphql', last(err).lower())
        self.assertIn(self.RESET_ISO, last(err))
        self.assertNotIn('cannot read', (out + err).lower())

    def test_read_falls_back_to_rest_when_graphql_is_rate_limited(self):
        self.rest_world(blockers=((39, 'CLOSED', 'COMPLETED'),))
        code, out, err = self.run_ticket('read', REPO, '41')
        self.assertEqual(code, 0, out + err)
        lines = out.splitlines()
        self.assertIn('ticket #41: Export refuses an existing destination', lines)
        self.assertIn('spec: #40', lines)
        self.assertIn('blocked by: #39 CLOSED COMPLETED', lines)
        self.assertIn('blocks: #44 OPEN', lines)
        self.assertEqual(last(out), 'ready: yes')

    def test_read_rest_fallback_preserves_dependency_and_label_gates(self):
        self.rest_world(blockers=((39, 'CLOSED', 'NOT_PLANNED'),))
        code, out, err = self.run_ticket('read', REPO, '41')
        self.assertEqual((code, last(out)), (1, 'ready: no: #39 was closed as NOT_PLANNED'), err)
        self.rest_world(labels=('ready-for-agent', 'needs-info'))
        code, out, err = self.run_ticket('read', REPO, '41')
        self.assertEqual((code, last(out)), (1, 'ready: no: needs-info is open'), err)
        self.rest_world(parent=None)
        code, out, err = self.run_ticket('read', REPO, '41')
        self.assertEqual(code, 0, out + err)
        self.assertIn('spec: none', out.splitlines())

    def test_read_rest_fallback_keeps_missing_ticket_exit_2(self):
        self.rest_world()
        code, out, err = self.run_ticket('read', REPO, '99')
        self.assertEqual((code, out), (2, ''), out + err)
        self.assertIn('cannot read', err)

    def test_blocker_reason_falls_back_to_rest_on_graphql_rate_limit(self):
        self.set_issue(41, issue(blockers=((39, 'CLOSED', 'NOT_PLANNED'),)))
        self.update(
            graphql_rate_limit=['39'],
            rate_limit={'graphql': {'limit': 5000, 'remaining': 0, 'reset': self.RESET}},
            rest_issues={'39': {'number': 39, 'state': 'closed', 'state_reason': 'not_planned'}},
        )
        code, out, err = self.run_ticket('read', REPO, '41')
        self.assertEqual((code, last(out)), (1, 'ready: no: #39 was closed as NOT_PLANNED'), err)

    def test_skill_text_routes_rate_limit_without_asking_on_ticket(self):
        text = (HERE.parent / 'SKILL.md').read_text(encoding='utf-8')
        self.assertIn('exit 3', text)
        self.assertIn('rate limit', text.lower())
        self.assertIn('never ask on the ticket', text.lower())


class SkillText(unittest.TestCase):
    def test_the_one_allowed_wait_finishes_push_and_matches_the_remote_tip(self):
        lines = (HERE.parent / 'SKILL.md').read_text(encoding='utf-8').splitlines()
        rule = [line for line in lines if '**Never wait awake:**' in line]
        step = [line for line in lines if line.startswith('3. Push every checkpoint')]
        self.assertEqual((len(rule), len(step)), (1, 1))
        duty = ('The one wait this rule allows is finishing `git push` and its pre-push hook '
                'in the same turn, then confirming the remote tip equals its local head before the turn ends.')
        self.assertIn(duty, rule[0])
        self.assertIn('no watcher, poll loop or `sleep` for CI, a review or another thread', rule[0])
        self.assertIn('In the same turn, finish that push and its pre-push hook, then confirm '
                      'the remote tip equals its local head before the turn ends.', step[0])

    def test_identity_repair_is_gated_on_refusal_and_not_after_verified_push(self):
        lines = (HERE.parent / 'SKILL.md').read_text(encoding='utf-8').splitlines()
        step = [line for line in lines if line.startswith('3. Push every checkpoint')]
        self.assertEqual(len(step), 1)
        repair = 'Only on an identity refusal, run `$T author` and redo only those commits'
        finish = ('In the same turn, finish that push and its pre-push hook, then confirm '
                  'the remote tip equals its local head before the turn ends.')
        self.assertNotIn('Then run `$T author`', step[0])
        self.assertIn(repair, step[0])
        self.assertIn(finish, step[0])
        self.assertLess(step[0].index(repair), step[0].index(finish))




class PaginatedLinks(Case):
    def test_read_paginates_truncated_blocking_links(self):
        value = issue()
        value['blocking'] = {'nodes': [{'number': 44, 'state': 'OPEN'},
                                       {'number': 45, 'state': 'OPEN'}],
                             'totalCount': 4}
        self.set_issue(41, value)
        self.update(rest_blocking={'41': [
            {'number': 44, 'state': 'open'},
            {'number': 45, 'state': 'open'},
            {'number': 46, 'state': 'open'},
            {'number': 47, 'state': 'closed'},
        ]})
        code, out, err = self.run_ticket('read', REPO, '41')
        self.assertEqual(code, 0, err)
        lines = out.splitlines()
        for expected in ('blocks: #44 OPEN', 'blocks: #45 OPEN', 'blocks: #46 OPEN', 'blocks: #47 CLOSED'):
            self.assertIn(expected, lines)
        self.assertEqual(last(out), 'ready: yes')

    def test_read_paginates_truncated_blocked_by_and_enforces_gates(self):
        value = issue(blockers=((36, 'CLOSED', 'COMPLETED'),))
        value['blockedBy']['totalCount'] = 3
        self.set_issue(41, value)
        self.set_issue(36, {'state': 'CLOSED', 'stateReason': 'COMPLETED'})
        base_deps = [
            {'number': 36, 'state': 'closed', 'state_reason': 'completed',
             'html_url': f'https://github.com/{REPO}/issues/36'},
            {'number': 37, 'state': 'closed', 'state_reason': 'completed',
             'html_url': f'https://github.com/{REPO}/issues/37'},
        ]
        self.update(rest_blocked_by={'41': base_deps + [
            {'number': 38, 'state': 'open', 'state_reason': None,
             'html_url': f'https://github.com/{REPO}/issues/38'},
        ]})
        code, out, err = self.run_ticket('read', REPO, '41')
        self.assertEqual((code, last(out)), (1, 'ready: no: #38 is open'), err)

        self.update(rest_blocked_by={'41': base_deps + [
            {'number': 38, 'state': 'closed', 'state_reason': 'not_planned',
             'html_url': f'https://github.com/{REPO}/issues/38'},
        ]})
        code, out, err = self.run_ticket('read', REPO, '41')
        self.assertEqual((code, last(out)), (1, 'ready: no: #38 was closed as NOT_PLANNED'), err)

        self.update(rest_blocked_by={'41': base_deps + [
            {'number': 38, 'state': 'closed', 'state_reason': 'completed',
             'html_url': f'https://github.com/{REPO}/issues/38'},
        ]})
        code, out, err = self.run_ticket('read', REPO, '41')
        self.assertEqual((code, last(out)), (0, 'ready: yes'), err)

    def test_read_fails_closed_when_paginated_links_stay_short_or_malformed(self):
        value = issue()
        value['blocking'] = {'nodes': [{'number': 44, 'state': 'OPEN'}], 'totalCount': 4}
        self.set_issue(41, value)
        self.update(rest_blocking={'41': [
            {'number': 44, 'state': 'open'},
            {'number': 45, 'state': 'open'},
        ]})
        code, out, err = self.run_ticket('read', REPO, '41')
        self.assertEqual((code, out), (2, ''))
        self.assertIn('incomplete blocker data in blocking', err)

        self.update(rest_blocking={'41': [
            {'number': True, 'state': 'open'},
            {'number': 45, 'state': 'open'},
            {'number': 46, 'state': 'open'},
            {'number': 47, 'state': 'open'},
        ]})
        code, out, err = self.run_ticket('read', REPO, '41')
        self.assertEqual((code, out), (2, ''))
        self.assertIn('incomplete blocker data in blocking', err)


class ChangelogMilestone(Case):
    def test_read_reports_semver_non_semver_and_missing_milestone(self):
        for ms, expected in (
            ({'title': '0.2.0'}, 'milestone: 0.2.0'),
            ({'title': '0.2.x'}, 'milestone: 0.2.x (not a version milestone)'),
            (None, 'milestone: none'),
        ):
            with self.subTest(ms=ms):
                value = issue()
                value['milestone'] = ms
                self.set_issue(41, value)
                code, out, err = self.run_ticket('read', REPO, '41')
                self.assertEqual(code, 0, err)
                self.assertIn(expected, out.splitlines())

        self.update(
            graphql_rate_limit=True,
            rest_issues={'41': {
                'number': 41, 'title': 'Export refuses an existing destination', 'state': 'open',
                'labels': [{'name': 'ready-for-agent'}], 'body': BODY, 'milestone': {'title': '0.2.x'},
            }},
            rest_blocked_by={'41': []},
            rest_blocking={'41': [{'number': 44, 'state': 'open'}]},
            rest_parent={'41': {'number': 40}},
        )
        code, out, err = self.run_ticket('read', REPO, '41')
        self.assertEqual(code, 0, err)
        self.assertIn('milestone: 0.2.x (not a version milestone)', out.splitlines())

    def test_scope_refuses_changelog_line_without_version_milestone_and_allows_semver_or_removal(self):
        self.write('src/export/run.py', 'x = 2\n')
        self.write('changes/41.md', 'kind: fixed\n\nSynthetic fix.\n')
        self.commit()

        for ms, label in ((None, 'none'), ({'title': '0.2.x'}, '0.2.x')):
            with self.subTest(ms=ms):
                value = issue()
                value['milestone'] = ms
                self.set_issue(41, value)
                code, out, err = self.run_ticket('scope', REPO, '41', '--supporting', 'changes/41.md')
                self.assertEqual(code, 1, out + err)
                self.assertIn(f'ticket #41 has no version milestone (milestone: {label})', out)
                self.assertNotIn('scope: ok', out.splitlines())

        valid = issue()
        valid['milestone'] = {'title': '0.2.0'}
        self.set_issue(41, valid)
        code, out, err = self.run_ticket('scope', REPO, '41', '--supporting', 'changes/41.md')
        self.assertEqual((code, last(out)), (0, 'scope: ok'), out + err)

        self.write('changes/42.md', 'kind: fixed\n\nSecond ticket fix.\n')
        self.commit()
        other = issue(number=42)
        other['milestone'] = None
        self.set_issue(42, other)
        code, out, err = self.run_ticket('scope', REPO, '41', '--supporting', 'changes/41.md',
                                         '--supporting', 'changes/42.md')
        self.assertEqual(code, 1, out + err)
        self.assertIn('changes/42.md: ticket #42 has no version milestone (milestone: none)', out)
        self.assertNotIn('scope: ok', out.splitlines())

        self.git('rm', '-q', 'changes/42.md')
        self.commit()
        other_unreadable = self.load()
        del other_unreadable['issues']['42']
        self.save(other_unreadable)
        code, out, err = self.run_ticket('scope', REPO, '41', '--supporting', 'changes/41.md')
        self.assertEqual((code, last(out)), (0, 'scope: ok'), out + err)

        self.write('changes/42.md', 'kind: fixed\n\nMissing ticket.\n')
        code, out, err = self.run_ticket('scope', REPO, '41', '--supporting', 'changes/41.md',
                                         '--supporting', 'changes/42.md')
        self.assertEqual(code, 2, out + err)
        self.assertNotIn('scope: ok', out.splitlines())

    def test_scope_allows_deleting_an_unversioned_changelog_line_from_base(self):
        self.git('checkout', '-q', 'main')
        self.write('changes/41.md', 'kind: fixed\n\nOld unversioned line.\n')
        self.commit('add unversioned line on main')
        self.git('push', '-q', 'origin', 'main')
        self.git('fetch', '-q', 'origin')
        self.git('checkout', '-q', '-b', 'cleanup')
        self.git('rm', '-q', 'changes/41.md')
        self.commit('remove unversioned line')
        unversioned = issue()
        unversioned['milestone'] = None
        self.set_issue(41, unversioned)
        code, out, err = self.run_ticket('scope', REPO, '41', '--supporting', 'changes/41.md')
        self.assertEqual((code, last(out)), (0, 'scope: ok'), out + err)


if __name__ == '__main__':
    unittest.main()
