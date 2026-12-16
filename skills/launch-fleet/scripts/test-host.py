#!/usr/bin/env python3
"""host.py (#1371): builders start, wake and stop through the chosen host's driver; a refused start or
wake is tried twice more, then reported on the ticket once, and a later success clears it (#1446).

python3 -I skills/launch-fleet/scripts/test-host.py

Each case is a synthetic project checkout with `docs/agents/host.md`, an
adapters folder of synthetic drivers (fixtures/driver.py, one per host) that
log every call, a private runs file and a synthetic GitHub (fixtures/fake_github.py on PATH as `gh`).
Nothing reaches GitHub or a host.
"""
import http.server
import importlib.util
import json
import os
from pathlib import Path
import re
import runpy
import shlex
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent
REPO = 'synthetic-owner/synthetic-repo'


def front_version(text):
    found = re.search(r'''(?m)^(?:metadata:\n  )?version: (["']?)([0-9]+\.[0-9]+\.[0-9]+)\1$''', text)
    return found and found.group(2)


# launch-fleet's own installed version, its SKILL.md front matter, which the status writer
# binds (#1663); the bundle's version can differ from it.
VERSION = front_version((HERE.parent / 'SKILL.md').read_text())
FLEET_MD = ('# Fleet settings\n\n## GitHub identity\n\n| Setting | Value |\n| --- | --- |\n'
            '| Record authors | `openwiz[bot]`, `synthetic-owner` |\n')
MARK = 'launch-fleet: driver start failed'
NEXT = 'sign in to the harness, then start again'


class Project:
    """A synthetic project: a bare origin whose default branch is `trunk`, a fleet checkout cloned from it,
    an adapters folder and a private runs file. set() changes the setting on the default branch only."""

    def __init__(self, test, setting='Host: local\n', hosts=('local', 'cloudroom'), repo=REPO):
        self.dir = Path(tempfile.mkdtemp())
        test.addCleanup(subprocess.run, ['rm', '-rf', str(self.dir)])
        test.addCleanup(subprocess.run, ['chmod', '-R', 'u+w', str(self.dir)])
        self.git_env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1',
                            GIT_AUTHOR_NAME='synthetic', GIT_AUTHOR_EMAIL='synthetic@example.invalid',
                            GIT_COMMITTER_NAME='synthetic', GIT_COMMITTER_EMAIL='synthetic@example.invalid')
        self.git('init', '-q', '--bare', '-b', 'trunk', str(self.dir / 'origin.git'))
        self.git('clone', '-q', str(self.dir / 'origin.git'), str(self.dir / 'writer'))
        (self.dir / 'writer/docs/agents').mkdir(parents=True)
        (self.dir / 'writer/README.md').write_text('synthetic\n')
        self.git('-C', str(self.dir / 'writer'), 'add', '-A')
        self.git('-C', str(self.dir / 'writer'), 'commit', '-q', '-m', 'start')
        self.git('-C', str(self.dir / 'writer'), 'push', '-q', 'origin', 'trunk')
        if setting is not None:
            self.set(setting)
        self.git('clone', '-q', str(self.dir / 'origin.git'), str(self.dir / 'repo'))
        for host in hosts:
            folder = self.dir / 'adapters' / host
            folder.mkdir(parents=True)
            (folder / 'driver').write_text('#!/bin/sh\nFAKE_DRIVER_HOST=%s exec "%s" -I "%s" "$@"\n'
                                           % (host, sys.executable, HERE / 'fixtures/driver.py'))
            (folder / 'driver').chmod(0o755)
        self.log = self.dir / 'driver.log'
        self.runs = self.dir / 'private/runs.json'
        self.runs.parent.mkdir()
        bin_dir = self.dir / 'bin'
        bin_dir.mkdir()
        (bin_dir / 'gh').write_text('#!/bin/sh\nexec "%s" -I "%s" "$@"\n' % (sys.executable, HERE / 'fixtures/fake_github.py'))
        (bin_dir / 'gh').chmod(0o755)
        (self.dir / 'stubs').mkdir()
        for name in ('room-cli', 'claude', 'codex', 'boat'):
            (self.dir / 'stubs' / name).write_text('#!/bin/sh\necho "stub: no %s in tests" >&2\nexit 1\n' % name)
            (self.dir / 'stubs' / name).chmod(0o755)
        self.world = self.dir / 'world.json'
        self.world.write_text(json.dumps({'repo': repo, 'me': 'openwiz[bot]', 'fleet_md': FLEET_MD, 'next_id': 5000,
                                          'comments': {}, 'writes': [], 'faults': {}}))
        self.env = dict(self.git_env, OPENWIZ_ADAPTERS=str(self.dir / 'adapters'), LAUNCH_FLEET_RUNS=str(self.runs),
                        FAKE_DRIVER_LOG=str(self.log), PATH='%s:%s:%s' % (bin_dir, self.dir / 'stubs', os.environ['PATH']),
                        FAKE_WORLD=str(self.world), LAUNCH_FLEET_HARNESS='Claude Code',
                        LAUNCH_FLEET_MODEL='Opus 5.5 Medium', LAUNCH_FLEET_SKILLS='launch-fleet@' + VERSION)
        self.env['XDG_STATE_HOME'] = str(self.dir / 'state')
        self.env.update(runpy.run_path(str(HERE / 'fixtures/git_origin.py'))['env'](self.dir, {REPO: FLEET_MD}))

    def git(self, *args):
        subprocess.run(['git', *args], check=True, env=self.git_env, capture_output=True, timeout=60)

    def set(self, setting):
        """Change the setting on origin's default branch; the fleet checkout keeps what it had."""
        (self.dir / 'writer/docs/agents/host.md').write_text('# Host\n\nWhere this project\'s agents run.\n\n' + setting)
        self.git('-C', str(self.dir / 'writer'), 'add', '-A')
        self.git('-C', str(self.dir / 'writer'), 'commit', '-q', '-m', 'host')
        self.git('-C', str(self.dir / 'writer'), 'push', '-q', 'origin', 'trunk')

    def fleet(self, text):
        (self.dir / 'writer/docs/agents/fleet.md').write_text(text)
        self.git('-C', str(self.dir / 'writer'), 'add', '-A')
        self.git('-C', str(self.dir / 'writer'), 'commit', '-q', '-m', 'fleet')
        self.git('-C', str(self.dir / 'writer'), 'push', '-q', 'origin', 'trunk')

    def host(self, *args, **env):
        r = subprocess.run([sys.executable, '-I', str(HERE / 'host.py'), *map(str, args)], cwd=self.dir / 'repo',
                           capture_output=True, text=True, timeout=60, env=dict(self.env, **env))
        return r.returncode, r.stdout.strip(), r.stderr.strip()

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def saved(self):
        return json.loads(self.runs.read_text()) if self.runs.exists() else None

    def labels(self):
        path = Path(str(self.runs) + '.requesters')
        return json.loads(path.read_text()) if path.exists() else None

    def github(self):
        return json.loads(self.world.read_text())

    def fault(self, **faults):
        world = self.github()
        world['faults'] = faults
        self.world.write_text(json.dumps(world))

    def ticket(self, n=7):
        """#N's comments as GitHub holds them: (first line, the rest) of each, oldest first."""
        return [tuple(c['body'].split('\n', 1)) if '\n' in c['body'] else (c['body'], '')
                for c in self.github()['comments'].get(str(n), [])]

    def fleet_notes(self, n=7):
        """The `state:` of each fleet status note on #N, oldest first."""
        return [next(line[len('state: '):] for line in body.split('\n') if line.startswith('state: '))
                for first, body in self.ticket(n) if first == '<!-- openwiz:status v1 -->' and 'agent: fleet' in body]

    def driver_log(self):
        """The owner-only driver log's entries (#1446, the decision on R3): the driver's own words live only here."""
        log = self.runs.with_name('driver-failures.log')
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def failure(self, command='start', entry=0, n=7):
        """The one failure comment #N should hold: a fixed reason, the exit category and a pointer to a log entry."""
        return (MARK, "The local driver refused to %s this ticket's builder 3 times (exit 1: refused). Its own words "
                      "are kept off this public ticket: the fleet's owner can read them in the private driver log, "
                      "`driver-failures.log` beside `LAUNCH_FLEET_RUNS`, entry %s for #%s."
                % (command, self.driver_log()[entry]['time'], n))

    def failures(self, n=7):
        """The failure comments on #N: each one's first line and text."""
        return [(first, rest.strip()) for first, rest in self.ticket(n) if first.startswith(MARK)]


class Host(unittest.TestCase):
    def test_start_goes_through_the_chosen_driver_and_saves_its_run(self):
        p = Project(self)
        self.assertEqual(p.host('which'), (0, 'host: local', ''))
        self.assertEqual(p.host('start', REPO, 7, 'claude', 'claude-opus-5-5'), (0, 'started #7 on local', ''))
        self.assertEqual(p.calls(), [{'host': 'local', 'command': 'start', 'input': {
            'repository': REPO, 'ticket': 7, 'skill': 'build-ticket', 'harness': 'claude', 'model': 'claude-opus-5-5'}}])
        self.assertEqual(p.saved(), {'repo': REPO, 'runs': {'7': {'host': 'local', 'run': 'local-run-7'}}})
        self.assertEqual(p.runs.stat().st_mode & 0o777, 0o600)
        self.assertEqual(p.host('wake', REPO, 7), (0, 'woke #7 on local', ''))
        self.assertEqual(p.host('stop', REPO, 7), (0, 'stopped #7 on local', ''))
        self.assertEqual([(c['host'], c['command'], c['input']) for c in p.calls()[1:]],
                         [('local', 'wake', {'run': 'local-run-7'}), ('local', 'stop', {'run': 'local-run-7'})])
        self.assertEqual(p.saved()['runs'], {'7': {'host': 'local', 'run': 'local-run-7', 'stopped': True}})
        self.assertEqual(p.host('start', REPO, 7, 'claude', 'claude-opus-5-5'), (0, 'started #7 on local', ''))
        self.assertEqual(p.saved()['runs'], {'7': {'host': 'local', 'run': 'local-run-7'}})

    def test_changing_the_setting_switches_the_driver_and_each_run_keeps_its_own(self):
        p = Project(self)
        self.assertEqual(p.host('start', REPO, 7, 'claude', 'claude-opus-5-5')[0], 0)
        p.set('Host: cloudroom\n')
        # R1: the default branch decides, not the fleet checkout's older copy.
        self.assertIn('Host: local', (p.dir / 'repo/docs/agents/host.md').read_text())
        self.assertEqual(p.host('which'), (0, 'host: cloudroom', ''))
        self.assertEqual(p.host('start', REPO, 8, 'codex', 'gpt-6.1-sol'), (0, 'started #8 on cloudroom', ''))
        self.assertEqual(p.host('wake', REPO, 7), (0, 'woke #7 on local', ''))
        self.assertEqual(p.host('wake', REPO, 8), (0, 'woke #8 on cloudroom', ''))
        self.assertEqual([(c['host'], c['command'], c['input'].get('run') or c['input']['ticket']) for c in p.calls()],
                         [('local', 'start', 7), ('cloudroom', 'start', 8),
                          ('local', 'wake', 'local-run-7'), ('cloudroom', 'wake', 'cloudroom-run-8')])
        self.assertEqual(p.saved()['runs'], {'7': {'host': 'local', 'run': 'local-run-7'},
                                             '8': {'host': 'cloudroom', 'run': 'cloudroom-run-8'}})

    def test_a_ticket_never_gets_a_second_run(self):
        p = Project(self)
        self.assertEqual(p.host('start', REPO, 7, 'claude', 'claude-opus-5-5')[0], 0)
        p.set('Host: cloudroom\n')
        code, out, _ = p.host('start', REPO, 7, 'claude', 'claude-opus-5-5')
        self.assertEqual((code, out), (1, 'refused: #7 already has a run on local; wake or stop it instead'))
        self.assertEqual(len(p.calls()), 1)

    def test_an_unreadable_answer_saves_no_run_and_is_never_retried(self):
        # A refusal is tested in Failures below. An unknown answer may mean a run exists: one call, no retry (#1446).
        p = Project(self)
        code, out, _ = p.host('start', REPO, 7, 'claude', 'claude-opus-5-5', FAKE_DRIVER_MODE='garbage')
        self.assertEqual((code, out), (1, 'unknown: the local driver answered no run; a run may exist, '
                                          'so reconcile before any retry'))
        self.assertIsNone(p.saved())
        self.assertEqual(len(p.calls()), 1)
        code, out, _ = p.host('start', REPO, 7, 'claude', 'claude-opus-5-5', FAKE_DRIVER_MODE='extra')
        self.assertEqual((code, out), (1, 'unknown: the local driver answered no run; a run may exist, '
                                          'so reconcile before any retry'))
        self.assertIsNone(p.saved())
        self.assertEqual(len(p.calls()), 2)
        self.assertEqual(p.github()['writes'], [])
        self.assertEqual(p.host('start', REPO, 7, 'claude', 'claude-opus-5-5')[0], 0)
        self.assertEqual(p.host('wake', REPO, 7, FAKE_DRIVER_MODE='extra')[:2],
                         (1, 'unknown: the local driver answered no run; a run may exist, so reconcile before any retry'))

    def test_starts_at_once_keep_every_run(self):
        p = Project(self)
        hold = p.dir / 'hold'
        hold.touch()
        slow = subprocess.Popen([sys.executable, '-I', str(HERE / 'host.py'), 'start', REPO, '7', 'claude', 'm'],
                                cwd=p.dir / 'repo', env=dict(p.env, FAKE_DRIVER_HOLD=str(hold)),
                                stdout=subprocess.PIPE, text=True)
        self.addCleanup(slow.kill)
        for _ in range(500):  # until #7's driver has its call (it logs before it waits)
            if p.calls():
                break
            time.sleep(0.02)
        self.assertEqual(len(p.calls()), 1)
        self.assertEqual(p.host('start', REPO, 8, 'claude', 'm'), (0, 'started #8 on local', ''))
        hold.unlink()
        self.assertEqual((slow.communicate(timeout=60)[0].strip(), slow.returncode), ('started #7 on local', 0))
        self.assertEqual(p.saved()['runs'], {'7': {'host': 'local', 'run': 'local-run-7'},
                                             '8': {'host': 'local', 'run': 'local-run-8'}})

    def test_unwritable_run_state_starts_nothing_and_a_lost_save_keeps_the_run(self):
        # R3: the private state is checked before the driver runs; a save lost after a start names the run.
        p = Project(self)
        code, out, err = p.host('start', REPO, 7, 'claude', 'm', LAUNCH_FLEET_RUNS=str(p.dir / 'missing/runs.json'))
        self.assertEqual((code, out), (2, ''))
        self.assertTrue(err.startswith('host.py: '), err)
        self.assertEqual(p.calls(), [])
        code, out, _ = p.host('start', REPO, 7, 'claude', 'm', FAKE_DRIVER_BREAK=str(p.runs.parent))
        self.assertEqual((code, out), (1, 'unknown: #7 started on local but its run was not saved; save run '
                                          'local-run-7 on host local for #7 privately before anything else'))
        self.assertEqual(len(p.calls()), 1)

    def test_start_sends_the_named_skill_to_the_driver(self):
        for skill, who in (('review-ticket', 'reviewer-7'), ('launch-fleet', 'fleet-7')):
            with self.subTest(skill):
                p = Project(self)
                self.assertEqual(p.host('start', REPO, 7, 'claude', 'claude-opus-5-5', skill),
                                 (0, 'started #7 on local', ''))
                self.assertEqual(p.calls(), [{'host': 'local', 'command': 'start', 'input': {
                    'repository': REPO, 'ticket': 7, 'skill': skill, 'harness': 'claude', 'model': 'claude-opus-5-5'}}])
                self.assertEqual(p.saved(), {'repo': REPO, 'runs': {'7': {'host': 'local', 'run': 'local-run-7'}}})
                self.assertEqual(p.labels(), {'repo': REPO, 'requesters': {'7': {
                    'host': 'local', 'requester': who, 'run': 'local-run-7'}}})

    def test_start_without_a_skill_sends_todays_exact_bytes(self):
        p = Project(self)
        raw = p.dir / 'raw-start'
        (p.dir / 'adapters/local/driver').write_text(
            '#!/bin/sh\ncat > "%s"\nprintf \'{"run": "local-run-7"}\\n\'\n' % raw)
        self.assertEqual(p.host('start', REPO, 7, 'claude', 'claude-opus-5-5'), (0, 'started #7 on local', ''))
        self.assertEqual(raw.read_bytes(), b'{"repository": "synthetic-owner/synthetic-repo", "ticket": 7, '
                                           b'"skill": "build-ticket", "harness": "claude", "model": "claude-opus-5-5"}')

    def test_a_skill_outside_the_driver_schema_starts_nothing(self):
        for skill in ('', 'Review-Ticket', 'review_ticket', '-review', 'review-', '../review-ticket', 'a' * 61):
            with self.subTest(skill):
                p = Project(self)
                code, out, err = p.host('start', REPO, 7, 'claude', 'claude-opus-5-5', skill)
                self.assertEqual((code, out), (2, ''), err)
                self.assertTrue(err.startswith('host.py: usage: '), err)
                self.assertEqual(p.calls(), [])
                self.assertIsNone(p.saved())
        p = Project(self)
        self.assertEqual(p.host('start', REPO, 7, 'claude', 'claude-opus-5-5', 'a' * 60)[0], 0)
        self.assertEqual(p.calls()[0]['input']['skill'], 'a' * 60)

    def test_wake_and_stop_take_no_skill(self):
        p = Project(self)
        self.assertEqual(p.host('start', REPO, 7, 'claude', 'claude-opus-5-5')[0], 0)
        for kind in ('wake', 'stop'):
            with self.subTest(kind):
                code, out, err = p.host(kind, REPO, 7, 'review-ticket')
                self.assertEqual((code, out), (2, ''), err)
        self.assertEqual([c['command'] for c in p.calls()], ['start'])

    def test_no_run_or_no_setting_leaves_the_room_cli_route(self):
        p = Project(self, setting=None)
        self.assertEqual(p.host('which'), (0, 'host: none', ''))
        self.assertEqual(p.host('start', REPO, 7, 'claude', 'claude-opus-5-5')[:2],
                         (1, 'refused: no host is chosen in docs/agents/host.md'))
        self.assertEqual(p.host('wake', REPO, 9)[:2], (1, 'no run: #9 was not started through a driver'))
        self.assertEqual(p.calls(), [])

    def test_a_broken_setting_or_driver_starts_nothing(self):
        cases = {'two lines': 'Host: local\nHost: cloudroom\n', 'bad name': 'Host: ../local\n',
                 'no driver': 'Host: boat\n', 'no line': 'Somewhere: local\n'}
        for name, setting in cases.items():
            with self.subTest(name):
                p = Project(self, setting=setting)
                code, out, err = p.host('start', REPO, 7, 'claude', 'claude-opus-5-5')
                self.assertEqual((code, out), (2, ''), err)
                self.assertTrue(err.startswith('host.py: '), err)
                self.assertEqual(p.calls(), [])
                self.assertIsNone(p.saved())
        p = Project(self)
        code, _, err = p.host('start', REPO, 7, 'claude', 'claude-opus-5-5', OPENWIZ_ADAPTERS='')
        self.assertEqual(code, 2)
        self.assertIn('OPENWIZ_ADAPTERS', err)
        self.assertEqual(p.calls(), [])


STOPPED = 'stopped (driver start failed)'


TOKEN = 'synthetic-ga4-token-0123456789'
WRITE = {'metadata': 'read', 'contents': 'write', 'issues': 'write', 'pull_requests': 'write', 'checks': 'read',
         'actions': 'read'}
NOTE = "openwiz: no openwiz[bot] token (unavailable); using the owner's GitHub account"


class Token(unittest.TestCase):

    def service(self, p):
        private = p.dir / 'token-private'
        private.mkdir(mode=0o700)
        p.service_log = p.dir / 'service.log'
        return dict(OPENWIZ_TOKEN_SERVICE=str(HERE / 'fixtures/token_service.py'), OPENWIZ_TOKEN_SERVICE_ROUTE='local',
                    OPENWIZ_AGENT_TOKEN_DIR=str(private), FAKE_SERVICE_LOG=str(p.service_log),
                    OPENWIZ_GITHUB_API_BASE='http://127.0.0.1:1')

    def loopback_github_api(self, statuses):
        seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_DELETE(self):
                seen.append((self.command, self.path, self.headers.get('Authorization') == 'Bearer ' + TOKEN))
                self.send_response(statuses.pop(0))
                self.send_header('Content-Length', '0')
                self.end_headers()

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return 'http://127.0.0.1:%s' % server.server_port, seen

    def requests(self, p):
        return [json.loads(line) for line in p.service_log.read_text().splitlines()] if p.service_log.exists() else []

    def exposed(self, p, *outputs):
        texts = [*outputs, p.log.read_text() if p.log.exists() else '', p.runs.read_text() if p.runs.exists() else '',
                 p.world.read_text(), *(json.dumps(r['argv']) for r in self.requests(p))]
        return [t for t in texts if TOKEN in t]

    def test_a_driver_start_and_a_wake_each_get_the_builders_token_from_the_helper(self):
        p = Project(self)
        env = self.service(p)
        started = p.host('start', REPO, 7, 'claude', 'claude-opus-5-5', **env)
        self.assertEqual(started, (0, 'started #7 on local', ''))
        self.assertEqual([r['request'] for r in self.requests(p)], [{
            'schema': 'openwiz.token-service.v1', 'kind': 'request', 'requester': 'builder-7',
            'repositories': [REPO], 'permissions': WRITE}])
        held = [f for f in (p.dir / 'token-private').iterdir()]
        self.assertEqual(len(held), 1)
        self.assertEqual(held[0].stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(held[0].read_text())['token'], TOKEN)
        self.assertEqual(p.calls()[0]['input'], {'repository': REPO, 'ticket': 7, 'skill': 'build-ticket',
                                                 'harness': 'claude', 'model': 'claude-opus-5-5'})
        held[0].unlink()
        woke = p.host('wake', REPO, 7, **env)
        self.assertEqual(woke, (0, 'woke #7 on local', ''))
        self.assertEqual([r['request']['requester'] for r in self.requests(p)], ['builder-7', 'builder-7'])
        self.assertEqual(self.exposed(p, *started[1:], *woke[1:]), [])

    def builder(self, p):
        (p.dir / 'bin/gh').write_text(
            '#!/bin/sh\nif [ -n "${FAKE_GH_PROBE:-}" ]; then\n'
            '  { [ "${GH_TOKEN:-}" = %s ] && printf app || printf owner\n'
            '    [ -n "${OPENWIZ_GITHUB_APP_KEY+set}" ] && printf " key\\n" || printf " no-key\\n"; } >> "$FAKE_GH_PROBE"\n'
            'fi\nexec "%s" -I "%s" "$@"\n' % (TOKEN, sys.executable, HERE / 'fixtures/fake_github.py'))
        p.first = p.dir / 'builder.log'
        return dict(FAKE_DRIVER_BUILDER=str(p.first), OPENWIZ_GITHUB_APP_KEY='synthetic-legacy-sentinel')

    def seen(self, p):
        first = [json.loads(line) for line in p.first.read_text().splitlines()] if p.first.exists() else []
        gh = p.first.with_name(p.first.name + '.gh')
        return first, gh.read_text().splitlines() if gh.exists() else []

    def test_the_drivers_builder_does_its_first_github_operation_as_the_app_without_the_legacy_key(self):
        p = Project(self)
        env = dict(self.service(p), **self.builder(p))
        started = p.host('start', REPO, 7, 'claude', 'claude-opus-5-5', **env)
        self.assertEqual(started, (0, 'started #7 on local', ''))
        woke = p.host('wake', REPO, 7, **env)
        self.assertEqual(woke, (0, 'woke #7 on local', ''))
        self.assertEqual(self.seen(p), (
            [{'command': 'start', 'git_helper_is_the_apps': True, 'legacy_key': False},
             {'command': 'wake', 'git_helper_is_the_apps': True, 'legacy_key': False}],
            ['app no-key', 'app no-key']))
        self.assertEqual({r['request']['requester'] for r in self.requests(p)}, {'builder-7'})
        self.assertEqual([r['legacy_key'] for r in self.requests(p)], [False] * len(self.requests(p)))
        self.assertEqual(self.exposed(p, *started[1:], *woke[1:]), [])

    def git_probe(self, p):
        p.git_log = p.dir / 'git-probe.log'
        real = subprocess.run(['sh', '-c', 'command -v git'], capture_output=True, text=True).stdout.strip()
        (p.dir / 'bin/git').write_text(
            '#!/bin/sh\n{ [ -n "${OPENWIZ_GITHUB_APP_KEY+set}" ] && printf key || printf no-key\n'
            '  [ "${GH_TOKEN:-}" = %s ] && printf " token\\n" || printf " no-token\\n"; } >> "%s"\n'
            'exec "%s" "$@"\n' % (TOKEN, p.git_log, real))
        (p.dir / 'bin/git').chmod(0o755)

    def probed(self, p):
        return set(p.git_log.read_text().splitlines()) if p.git_log.exists() else set()

    def test_with_a_service_no_git_child_gets_the_legacy_key_or_the_app_token(self):
        p = Project(self)
        env = dict(self.service(p), **self.builder(p))
        self.git_probe(p)
        self.assertEqual(p.host('start', REPO, 7, 'claude', 'claude-opus-5-5', **env), (0, 'started #7 on local', ''))
        self.assertEqual(p.host('wake', REPO, 7, **env), (0, 'woke #7 on local', ''))
        self.assertEqual(self.probed(p), {'no-key no-token'})
        self.assertEqual(self.seen(p), (
            [{'command': 'start', 'git_helper_is_the_apps': True, 'legacy_key': False},
             {'command': 'wake', 'git_helper_is_the_apps': True, 'legacy_key': False}],
            ['app no-key', 'app no-key']))

    def test_with_no_service_git_children_keep_the_environment_as_today(self):
        p = Project(self)
        env = dict(self.service(p), **self.builder(p))
        env['OPENWIZ_TOKEN_SERVICE'] = ''
        self.git_probe(p)
        self.assertEqual(p.host('start', REPO, 7, 'claude', 'claude-opus-5-5', **env), (0, 'started #7 on local', ''))
        self.assertEqual(self.probed(p), {'key no-token'})

    def test_a_refused_token_falls_back_with_one_note_and_the_start_goes_on(self):
        p = Project(self)
        env = dict(self.service(p), FAKE_SERVICE_REFUSE='1')
        self.assertEqual(p.host('start', REPO, 7, 'claude', 'claude-opus-5-5', **env), (0, 'started #7 on local', NOTE))
        self.assertEqual(p.host('wake', REPO, 7, **env), (0, 'woke #7 on local', NOTE))
        self.assertEqual(len(self.requests(p)), 2)
        self.assertEqual(list((p.dir / 'token-private').iterdir()), [])

    def test_a_fallback_revokes_the_builders_held_token_and_keeps_it_while_github_refuses(self):
        p = Project(self)
        base, seen = self.loopback_github_api([401, 204])
        env = dict(self.service(p), OPENWIZ_GITHUB_API_BASE=base)
        private = p.dir / 'token-private'
        revoke = ('DELETE', '/installation/token', True)
        started = p.host('start', REPO, 7, 'claude', 'claude-opus-5-5', **env)
        self.assertEqual(started, (0, 'started #7 on local', ''))
        self.assertEqual(seen, [])
        held, = private.iterdir()
        held.write_text(json.dumps(dict(json.loads(held.read_text()), expires_at=int(time.time()) + 200)))
        refused = p.host('wake', REPO, 7, **env, FAKE_SERVICE_REFUSE='1')
        self.assertEqual(refused, (0, 'woke #7 on local', NOTE))
        self.assertEqual(seen, [revoke])
        kept = list(private.iterdir())
        self.assertEqual([re.sub('[0-9a-f]{32}', 'N', f.name) for f in kept], ['kept-N-N.json'])
        self.assertEqual(kept[0].stat().st_mode & 0o777, 0o600)
        self.assertTrue(json.loads(kept[0].read_text())['token'] == TOKEN)
        revoked = p.host('wake', REPO, 7, **env, FAKE_SERVICE_REFUSE='1')
        self.assertEqual(revoked, (0, 'woke #7 on local', NOTE))
        self.assertEqual(seen, [revoke, revoke])
        self.assertEqual(list(private.iterdir()), [])
        self.assertFalse(self.exposed(p, *started[1:], *refused[1:], *revoked[1:]))

    def test_with_no_service_no_helper_runs_and_starts_are_as_today(self):
        p = Project(self)
        env = self.service(p)
        (p.dir / 'token-private').rmdir()
        env.update(self.builder(p), OPENWIZ_TOKEN_SERVICE='')
        self.assertEqual(p.host('start', REPO, 7, 'claude', 'claude-opus-5-5', **env), (0, 'started #7 on local', ''))
        self.assertEqual(p.host('wake', REPO, 7, **env), (0, 'woke #7 on local', ''))
        self.assertEqual(self.seen(p), (
            [{'command': 'start', 'git_helper_is_the_apps': False, 'legacy_key': True},
             {'command': 'wake', 'git_helper_is_the_apps': False, 'legacy_key': True}],
            ['owner key', 'owner key']))
        self.assertEqual(self.requests(p), [])
        self.assertFalse((p.dir / 'token-private').exists())


    def test_each_skill_started_without_a_roster_asks_for_its_own_role_at_the_same_scope(self):
        p = Project(self)
        env = self.service(p)
        for n, skill in ((7, 'build-ticket'), (8, 'review-ticket'), (9, 'launch-fleet'), (10, 'grill')):
            self.assertEqual(p.host('start', REPO, n, 'claude', 'claude-opus-5-5', skill, **env),
                             (0, 'started #%s on local' % n, ''))
        for held in (p.dir / 'token-private').iterdir():
            held.unlink()
        for n in (7, 8, 9, 10):
            self.assertEqual(p.host('wake', REPO, n, **env), (0, 'woke #%s on local' % n, ''))
        wanted = ['builder-7', 'reviewer-8', 'fleet-9', 'builder-10']
        self.assertEqual([r['request'] for r in self.requests(p)],
                         [{'schema': 'openwiz.token-service.v1', 'kind': 'request', 'requester': who,
                           'repositories': [REPO], 'permissions': WRITE} for who in wanted * 2])
        folder = p.runs.parent / 'agent-token-bin'
        expected = {}
        for who in wanted:
            role, ticket = who.rsplit('-', 1)
            for name in ('gh', 'git'):
                expected[f'{role}/{REPO}-{ticket}/{name}'] = [who]
        self.assertEqual({path.relative_to(folder).as_posix(): re.findall(r'--requester (\S+)', path.read_text())
                          for path in folder.rglob('*') if path.is_file()}, expected)


    def test_the_run_map_keeps_the_shape_an_older_host_reads_beside_a_reviewer_and_a_fleet(self):
        p = Project(self)
        env = self.service(p)
        for n, skill in ((7, 'build-ticket'), (8, 'review-ticket'), (9, 'launch-fleet')):
            self.assertEqual(p.host('start', REPO, n, 'claude', 'claude-opus-5-5', skill, **env),
                             (0, 'started #%s on local' % n, ''))
        runs = p.saved()['runs']
        self.assertEqual(runs, {n: {'host': 'local', 'run': 'local-run-%s' % n} for n in ('7', '8', '9')})
        older = {'host', 'run'}, {'host', 'run', 'stopped'}
        self.assertTrue(all(set(v) in older for v in runs.values()))
        self.assertEqual(p.host('stop', REPO, 7, **env), (0, 'stopped #7 on local', ''))
        self.assertEqual(p.saved()['runs']['7'], {'host': 'local', 'run': 'local-run-7', 'stopped': True})
        self.assertEqual(sorted(p.labels()['requesters']), ['8', '9'])

    def test_a_label_for_another_run_is_ignored_and_a_restart_as_a_builder_drops_it(self):
        p = Project(self)
        env = self.service(p)
        self.assertEqual(p.host('start', REPO, 8, 'claude', 'claude-opus-5-5', 'review-ticket', **env),
                         (0, 'started #8 on local', ''))
        p.runs.write_text(json.dumps({'repo': REPO, 'runs': {'8': {'host': 'local', 'run': 'older-host-run'}}}))
        self.assertEqual(p.host('wake', REPO, 8, **env), (0, 'woke #8 on local', ''))
        self.assertEqual(self.requests(p)[-1]['request']['requester'], 'builder-8')
        self.assertEqual(p.host('stop', REPO, 8, **env), (0, 'stopped #8 on local', ''))
        self.assertEqual(p.host('start', REPO, 8, 'claude', 'claude-opus-5-5', **env), (0, 'started #8 on local', ''))
        self.assertEqual(p.labels(), {'repo': REPO, 'requesters': {}})

    def test_a_label_for_another_ticket_or_role_is_an_unreadable_requesters_file(self):
        for label in ({'requester': 'fleet-8'}, {'requester': 'builder-7'}, {'requester': 'reviewer-7', 'role': 'x'}):
            with self.subTest(label):
                p = Project(self)
                p.runs.write_text(json.dumps({'repo': REPO, 'runs': {'7': {'host': 'local', 'run': 'local-run-7'}}}))
                Path(str(p.runs) + '.requesters').write_text(json.dumps({'repo': REPO, 'requesters': {
                    '7': dict({'host': 'local', 'run': 'local-run-7'}, **label)}}))
                code, out, err = p.host('wake', REPO, 7, **self.service(p))
                self.assertEqual((code, out, p.calls(), self.requests(p)), (2, '', [], []))
                self.assertIn('is not a requesters file for %s' % REPO, err)


FULL = 'this host is full: start on the next host, or wait for a free place'
WAITS = 'waits: every host is full (local, boat); the start is tried again on the next wake'


def answers(p, **modes):
    for host, mode in modes.items():
        env = {'FAKE_DRIVER_HOST': host}
        if mode == 'full':
            env.update(FAKE_DRIVER_MODE='refuse', FAKE_DRIVER_NEXT=FULL)
        elif mode:
            env['FAKE_DRIVER_MODE'] = mode
        (p.dir / 'adapters' / host / 'driver').write_text('#!/bin/sh\n%s exec "%s" -I "%s" "$@"\n' % (
            ' '.join('%s=%s' % (k, shlex.quote(v)) for k, v in env.items()), sys.executable,
            HERE / 'fixtures/driver.py'))


def sequence_driver(p, host, steps, script=None, effort=False):
    state = p.dir / ('seq-%s.txt' % host)
    state.write_text('0')
    runner = p.dir / ('seq-%s.py' % host)
    target = script or (HERE / 'fixtures/driver.py')
    runner.write_text(
        'import json, os, runpy, sys\n'
        'steps = %r\n'
        'if len(sys.argv) > 1 and sys.argv[1] == "start":\n'
        '    n = int(open(%r).read())\n'
        '    open(%r, "w").write(str(n + 1))\n'
        '    step = steps[min(n, len(steps) - 1)]\n'
        '    if step == "full":\n'
        '        os.environ["FAKE_DRIVER_MODE"] = "refuse"\n'
        '        os.environ["FAKE_DRIVER_NEXT"] = %r\n'
        '    elif step:\n'
        '        os.environ["FAKE_DRIVER_MODE"] = step\n'
        '        os.environ.pop("FAKE_DRIVER_NEXT", None)\n'
        '    else:\n'
        '        os.environ.pop("FAKE_DRIVER_MODE", None)\n'
        '        os.environ.pop("FAKE_DRIVER_NEXT", None)\n'
        'runpy.run_path(%r, run_name="__main__")\n'
        % (list(steps), str(state), str(state), FULL, str(target))
    )
    prefix = 'FAKE_DRIVER_HOST=%s' % host + (' FAKE_EFFORT_MODE=takes' if effort else '')
    driver = p.dir / 'adapters' / host / 'driver'
    driver.parent.mkdir(parents=True, exist_ok=True)
    driver.write_text('#!/bin/sh\n%s exec "%s" -I "%s" "$@"\n' % (prefix, sys.executable, runner))
    driver.chmod(0o755)


class Overflow(unittest.TestCase):

    def test_a_full_first_host_passes_the_start_to_the_next_and_the_run_is_saved_there(self):
        p = Project(self, setting='Host: local, boat\n', hosts=('local', 'boat'))
        self.assertEqual(p.host('which'), (0, 'host: local, boat', ''))
        answers(p, local='full')
        self.assertEqual(p.host('start', REPO, 7, 'claude', 'claude-opus-5-5'), (0, 'started #7 on boat', ''))
        given = {'repository': REPO, 'ticket': 7, 'skill': 'build-ticket', 'harness': 'claude',
                 'model': 'claude-opus-5-5'}
        self.assertEqual([(c['host'], c['command'], c['input']) for c in p.calls()],
                         [('local', 'start', given), ('boat', 'start', given)])
        self.assertEqual(p.saved(), {'repo': REPO, 'runs': {'7': {'host': 'boat', 'run': 'boat-run-7'}}})
        self.assertEqual(p.github()['writes'], [])
        self.assertEqual([(e['host'], e['command'], e['next']) for e in p.driver_log()], [('local', 'start', FULL)])
        self.assertEqual(p.runs.with_name('driver-failures.log').stat().st_mode & 0o777, 0o600)
        answers(p, local='')
        p.set('Host: local\n')
        self.assertEqual(p.host('wake', REPO, 7), (0, 'woke #7 on boat', ''))
        self.assertEqual(p.host('stop', REPO, 7), (0, 'stopped #7 on boat', ''))
        self.assertEqual([(c['host'], c['command']) for c in p.calls()[2:]], [('boat', 'wake'), ('boat', 'stop')])

    def test_every_host_full_waits_with_no_note_no_comment_no_save_and_no_retry(self):
        p = Project(self, setting='Host: local, boat\n', hosts=('local', 'boat'))
        self.assertEqual(p.host('start', REPO, 8, 'claude', 'm'), (0, 'started #8 on local', ''))
        before = p.runs.read_bytes()
        answers(p, local='full', boat='full')
        self.assertEqual(p.host('start', REPO, 7, 'claude', 'm'), (1, WAITS, ''))
        self.assertEqual([(c['host'], c['input'].get('ticket')) for c in p.calls()[1:]], [('local', 7), ('boat', 7)])
        self.assertEqual(p.runs.read_bytes(), before, 'a wait saves nothing and keeps every saved run')
        self.assertEqual((p.github()['writes'], p.ticket(7)), ([], []))
        self.assertEqual([e['host'] for e in p.driver_log()], ['local', 'boat'])
        answers(p, local='', boat='full')
        self.assertEqual(p.host('start', REPO, 7, 'claude', 'm'), (0, 'started #7 on local', ''))
        self.assertEqual(p.saved()['runs'], {'7': {'host': 'local', 'run': 'local-run-7'},
                                             '8': {'host': 'local', 'run': 'local-run-8'}})
        self.assertEqual(p.github()['writes'], [])

    def test_a_one_host_line_that_answers_full_waits_too(self):
        p = Project(self)
        answers(p, local='full')
        self.assertEqual(p.host('start', REPO, 7, 'claude', 'm'),
                         (1, 'waits: every host is full (local); the start is tried again on the next wake', ''))
        self.assertEqual((len(p.calls()), p.saved(), p.github()['writes']), (1, None, []))

    def test_any_other_refusal_on_the_first_host_is_retried_and_reported_and_never_moves_on(self):
        p = Project(self, setting='Host: local, boat\n', hosts=('local', 'boat'))
        answers(p, local='refuse')
        code, out, _ = p.host('start', REPO, 7, 'claude', 'm')
        self.assertEqual((code, out), (1, "%s: the local driver refused #7's start 3 times; next: %s" % (STOPPED, NEXT)))
        self.assertEqual([(c['host'], c['command']) for c in p.calls()], [('local', 'start')] * 3)
        self.assertIsNone(p.saved())
        self.assertEqual((p.fleet_notes(), p.failures()), ([STOPPED], [p.failure()]))

    def test_an_unknown_answer_on_the_first_host_never_moves_on(self):
        p = Project(self, setting='Host: local, boat\n', hosts=('local', 'boat'))
        answers(p, local='garbage')
        code, out, _ = p.host('start', REPO, 7, 'claude', 'm')
        self.assertEqual((code, out), (1, 'unknown: the local driver answered no run; a run may exist, so reconcile '
                                          'before any retry'))
        self.assertEqual([c['host'] for c in p.calls()], ['local'])
        self.assertIsNone(p.saved())

    def test_a_refusal_after_a_full_answer_is_retried_and_reported_on_that_host(self):
        p = Project(self, setting='Host: local, boat\n', hosts=('local', 'boat'))
        answers(p, local='full', boat='refuse')
        code, out, _ = p.host('start', REPO, 7, 'claude', 'm')
        self.assertEqual((code, out), (1, "%s: the boat driver refused #7's start 3 times; next: %s" % (STOPPED, NEXT)))
        self.assertEqual([c['host'] for c in p.calls()], ['local', 'boat', 'boat', 'boat'])
        self.assertIsNone(p.saved())
        self.assertEqual(p.fleet_notes(), [STOPPED])
        self.assertEqual([first for first, _ in p.failures()], [MARK])
        self.assertIn('The boat driver refused to start', p.failures()[0][1])

    def test_a_full_answer_to_a_wake_is_an_ordinary_refusal(self):
        p = Project(self, setting='Host: local, boat\n', hosts=('local', 'boat'))
        self.assertEqual(p.host('start', REPO, 7, 'claude', 'm')[0], 0)
        answers(p, local='full')
        code, out, _ = p.host('wake', REPO, 7)
        self.assertEqual((code, out), (1, "%s: the local driver refused #7's wake 3 times; next: %s" % (STOPPED, FULL)))
        self.assertEqual([(c['host'], c['command']) for c in p.calls()], [('local', 'start')] + [('local', 'wake')] * 3)
        self.assertEqual(p.fleet_notes(), [STOPPED])

    def test_spaces_around_names_are_ignored_and_eight_names_are_read(self):
        eight = ['h%d' % i for i in range(1, 9)]
        for setting, printed in (('Host: local ,boat\n', 'local, boat'), ('Host:\tlocal,\tboat \n', 'local, boat'),
                                 ('Host: ' + ', '.join(eight) + '\n', ', '.join(eight))):
            with self.subTest(setting):
                self.assertEqual(Project(self, setting=setting, hosts=()).host('which'), (0, 'host: ' + printed, ''))

    def test_a_malformed_list_or_a_missing_driver_starts_nothing(self):
        nine = ', '.join(['local', 'boat'] + ['h%d' % i for i in range(1, 8)])
        cases = {'repeat': 'Host: local, boat, local\n', 'nine names': 'Host: %s\n' % nine,
                 'bad name': 'Host: local, ../boat\n', 'upper case': 'Host: local, Boat\n',
                 'empty entry': 'Host: local,, boat\n', 'trailing comma': 'Host: local, boat,\n',
                 'leading comma': 'Host: , local\n', 'no name': 'Host:\n', 'space not comma': 'Host: local boat\n',
                 'long name': 'Host: local, %s\n' % ('b' * 41), 'two lines': 'Host: local, boat\nHost: boat\n',
                 'no boat driver': 'Host: local, boat\n'}
        for name, setting in cases.items():
            with self.subTest(name):
                p = Project(self, setting=setting, hosts=('local',) if name == 'no boat driver' else ('local', 'boat'))
                code, out, err = p.host('start', REPO, 7, 'claude', 'm')
                self.assertEqual((code, out), (2, ''), err)
                self.assertTrue(err.startswith('host.py: '), err)
                self.assertEqual((p.calls(), p.saved()), ([], None))
                if name != 'no boat driver':
                    code, out, err = p.host('which')
                    self.assertEqual((code, out), (2, ''))
                    self.assertIn('needs exactly one `Host: <name>` line', err)

    def budgeted(self, p, budget, *args):
        wrapper = p.dir / 'budgeted.py'
        wrapper.write_text(
            'import importlib.util, sys\n'
            'spec = importlib.util.spec_from_file_location("launch_fleet_host_budget", sys.argv[1])\n'
            'host = importlib.util.module_from_spec(spec)\n'
            'spec.loader.exec_module(host)\n'
            'host.BUDGET = int(sys.argv[2])\n'
            'try:\n'
            '    sys.exit(host.main(sys.argv[3:]))\n'
            'except host.Outcome as e:\n'
            '    print(e)\n'
            '    sys.exit(1)\n'
            'except host.Unreadable as e:\n'
            '    print("host.py: %s" % e, file=sys.stderr)\n'
            '    sys.exit(2)\n')
        r = subprocess.run([sys.executable, '-I', str(wrapper), str(HERE / 'host.py'), str(budget), *map(str, args)],
                           cwd=p.dir / 'repo', capture_output=True, text=True, timeout=60, env=p.env)
        return r.returncode, r.stdout.strip(), r.stderr.strip()

    def test_a_start_past_its_first_host_never_outlasts_one_hosts_budget(self):
        self.assertEqual(runpy.run_path(str(HERE / 'host.py'))['BUDGET'], 903)
        p = Project(self, setting='Host: local, boat\n', hosts=('local', 'boat'))
        answers(p, local='full')
        self.assertEqual(self.budgeted(p, 0, 'start', REPO, 7, 'claude', 'm'), (1, (
            "refused: local answered full and the start's 0 seconds ran out before boat was tried; nothing was "
            "started, and it is tried again on the next wake"), ''))
        self.assertEqual(([c['host'] for c in p.calls()], p.saved(), p.github()['writes']), (['local'], None, []))
        hold = p.dir / 'hold'
        hold.write_text('')
        (p.dir / 'adapters/boat/driver').write_text('#!/bin/sh\nFAKE_DRIVER_HOST=boat FAKE_DRIVER_HOLD=%s exec "%s" -I '
                                                    '"%s" "$@"\n' % (shlex.quote(str(hold)), sys.executable,
                                                                     HERE / 'fixtures/driver.py'))
        self.assertEqual(self.budgeted(p, 2, 'start', REPO, 7, 'claude', 'm'), (1, (
            'unknown: the boat driver did not answer start (TimeoutExpired); a run may exist, so reconcile before '
            'any retry'), ''))
        self.assertEqual(([c['host'] for c in p.calls()], p.saved()), (['local', 'local', 'boat'], None))
        hold.unlink()
        self.assertEqual(self.budgeted(p, 60, 'start', REPO, 7, 'claude', 'm'), (0, 'started #7 on boat', ''))

    def test_a_near_miss_full_text_is_an_ordinary_refusal(self):
        for near in (FULL + '.', FULL.capitalize(), FULL.replace(': ', ' - ')):
            with self.subTest(near):
                p = Project(self, setting='Host: local, boat\n', hosts=('local', 'boat'))
                answers(p, local='refuse')
                text = (p.dir / 'adapters/local/driver').read_text()
                (p.dir / 'adapters/local/driver').write_text(
                    text.replace('FAKE_DRIVER_MODE=refuse', 'FAKE_DRIVER_MODE=refuse FAKE_DRIVER_NEXT=%s' % shlex.quote(near)))
                code, out, _ = p.host('start', REPO, 7, 'claude', 'm')
                self.assertEqual((code, out), (1, "%s: the local driver refused #7's start 3 times; next: %s"
                                               % (STOPPED, near)))
                self.assertEqual([c['host'] for c in p.calls()], ['local'] * 3)
                self.assertEqual(p.fleet_notes(), [STOPPED])

    def test_an_unreadable_runs_file_calls_no_host(self):
        p = Project(self, setting='Host: local, boat\n', hosts=('local', 'boat'))
        answers(p, local='full')
        p.runs.write_text('{"repo": "%s", "runs": {"7": {"host": "local"}}}' % REPO)
        before = p.runs.read_bytes()
        code, out, err = p.host('start', REPO, 8, 'claude', 'm')
        self.assertEqual((code, out, p.calls()), (2, '', []))
        self.assertIn('is not a runs file', err)
        self.assertEqual(p.runs.read_bytes(), before)

    def test_overflow_rewrites_antigravity_only_for_local_and_wake_never_spills(self):
        p = Project(self, setting='Host: local, boat\n', hosts=('local', 'boat'))
        answers(p, local='full')
        self.assertEqual(p.host('start', REPO, 7, 'antigravity', 'gemini-4-neon'), (0, 'started #7 on boat', ''))
        self.assertEqual([(c['host'], c['input']['harness']) for c in p.calls()],
                         [('local', 'agy'), ('boat', 'antigravity')])
        answers(p, local='', boat='full')
        code, out, _ = p.host('wake', REPO, 7)
        self.assertEqual((code, out), (1, "%s: the boat driver refused #7's wake 3 times; next: %s" % (STOPPED, FULL)))
        self.assertEqual([(c['host'], c['command']) for c in p.calls()[2:]], [('boat', 'wake')] * 3)
        self.assertEqual(p.fleet_notes(7), [STOPPED])

    def test_failed_runs_save_after_overflow_keeps_existing_runs_and_reports_unknown(self):
        p = Project(self, setting='Host: local, boat\n', hosts=('local', 'boat'))
        self.assertEqual(p.host('start', REPO, 6, 'claude', 'm'), (0, 'started #6 on local', ''))
        before = p.runs.read_bytes()
        answers(p, local='full')
        text = (p.dir / 'adapters/boat/driver').read_text()
        (p.dir / 'adapters/boat/driver').write_text(
            text.replace('FAKE_DRIVER_HOST=boat ', 'FAKE_DRIVER_HOST=boat FAKE_DRIVER_BREAK=%s '
                         % shlex.quote(str(p.runs.parent))))
        code, out, _ = p.host('start', REPO, 7, 'claude', 'm')
        self.assertEqual(code, 1)
        self.assertIn('unknown: #7 started on boat but its run was not saved', out)
        self.assertEqual(p.runs.read_bytes(), before)

    def test_a_full_answer_on_retry_after_an_ordinary_refusal_never_spills(self):
        for name, steps in (('second try full', ('refuse', 'full', 'full')),
                            ('third try full', ('refuse', 'refuse', 'full'))):
            with self.subTest(name):
                p = Project(self, setting='Host: local, boat\n', hosts=('local', 'boat'))
                sequence_driver(p, 'local', steps)
                code, out, _ = p.host('start', REPO, 7, 'claude', 'm')
                self.assertEqual((code, out), (1, "%s: the local driver refused #7's start 3 times; next: %s"
                                               % (STOPPED, FULL)))
                self.assertEqual([(c['host'], c['command']) for c in p.calls()], [('local', 'start')] * 3)
                self.assertIsNone(p.saved())
                self.assertEqual(p.fleet_notes(), [STOPPED])
                self.assertEqual([first for first, _ in p.failures()], [MARK])


class Version(unittest.TestCase):
    def test_the_installed_version_reads_plain_or_quoted(self):
        for line in ('metadata:\n  version: 0.2.0', 'version: 0.2.0', 'version: "0.2.0"', "version: '0.2.0'"):
            with self.subTest(line):
                self.assertEqual(front_version('---\nname: launch-fleet\n%s\n---\n' % line), '0.2.0')
        for line in ('version: "0.2.0\'', 'version: 0.2', 'name: launch-fleet'):
            with self.subTest(line):
                self.assertIsNone(front_version('---\n%s\n---\n' % line))


class Failures(unittest.TestCase):
    """#1446: a refused start or wake is tried three times in all, then reported on the ticket once."""

    def test_a_refused_start_is_tried_three_times_with_backoff_then_reported_once(self):
        p = Project(self)
        stamps = p.dir / 'driver-times.log'
        timed = p.dir / 'timed-driver.py'
        timed.write_text('import runpy, time\n'
                         'with open(%r, "a") as f:\n'
                         '    f.write("%%r\\n" %% time.monotonic())\n'
                         'runpy.run_path(%r, run_name="__main__")\n'
                         % (str(stamps), str(HERE / 'fixtures/driver.py')))
        (p.dir / 'adapters/local/driver').write_text(
            '#!/bin/sh\nFAKE_DRIVER_HOST=local exec "%s" -I "%s" "$@"\n' % (sys.executable, timed))
        code, out, _ = p.host('start', REPO, 7, 'claude', 'm', FAKE_DRIVER_MODE='refuse')
        times = [float(line) for line in stamps.read_text().splitlines()]
        self.assertEqual(len(times), 3)
        self.assertGreaterEqual(times[1] - times[0], 1, 'first retry waits 1 second')
        self.assertGreaterEqual(times[2] - times[1], 2, 'second retry waits 2 seconds')
        self.assertEqual((code, out), (1, '%s: the local driver refused #7\'s start 3 times; next: %s' % (STOPPED, NEXT)))
        self.assertEqual([c['command'] for c in p.calls()], ['start'] * 3)
        self.assertIsNone(p.saved())
        self.assertEqual(p.fleet_notes(), [STOPPED])
        self.assertEqual(p.failures(), [p.failure()])
        # The fleet tries again later and the driver still refuses: no second note or comment.
        writes = len(p.github()['writes'])
        self.assertEqual(p.host('start', REPO, 7, 'claude', 'm', FAKE_DRIVER_MODE='refuse')[:2], (code, out))
        self.assertEqual(len(p.calls()), 6)
        self.assertEqual(len(p.github()['writes']), writes)
        self.assertEqual((p.fleet_notes(), len(p.failures())), ([STOPPED], 1))

    def test_a_refused_reviewer_start_is_reported_as_the_reviewers(self):
        p = Project(self)
        self.assertEqual(p.host('start', REPO, 31, 'claude', 'm', 'review-ticket', FAKE_DRIVER_MODE='refuse')[0], 1)
        steps = lambda: [next(line[len('step: '):] for line in body.split('\n') if line.startswith('step: '))
                         for first, body in p.ticket(31) if first == '<!-- openwiz:status v1 -->']
        self.assertEqual(steps(), ["the local driver refused this pull request's reviewer's start 3 times; the "
                                   "reason is in a comment here"])
        self.assertEqual(p.failures(31), [(MARK, "The local driver refused to start this pull request's reviewer 3 "
                                                 "times (exit 1: refused). Its own words are kept off this public pull "
                                                 "request: the fleet's owner can read them in the private driver log, "
                                                 "`driver-failures.log` beside `LAUNCH_FLEET_RUNS`, entry %s for #31."
                                           % p.driver_log()[0]['time'])])
        self.assertEqual(p.host('start', REPO, 31, 'claude', 'm', 'review-ticket'), (0, 'started #31 on local', ''))
        self.assertEqual(steps()[1:], ["the local driver started this pull request's reviewer on a later try"])

    def test_the_drivers_own_words_stay_in_the_owners_log_never_on_the_ticket(self):
        # The orchestrator's decision on R3 at 90aed73: no free text of the driver's ever reaches the ticket.
        p = Project(self)
        words = 'reach svc:made-up-pass-44@example.invalid, then ask the synthetic operator'
        self.assertEqual(p.host('start', REPO, 7, 'claude', 'm', FAKE_DRIVER_MODE='refuse', FAKE_DRIVER_NEXT=words)[0], 1)
        world = json.dumps(p.github())
        for part in ('made-up-pass-44', 'synthetic operator', 'not signed in'):
            self.assertNotIn(part, world)
        self.assertEqual(p.failures(), [p.failure()])
        log = p.runs.with_name('driver-failures.log')
        self.assertEqual(log.stat().st_mode & 0o777, 0o600)
        entry = p.driver_log()[0]
        self.assertEqual({k: entry[k] for k in ('repo', 'ticket', 'host', 'command', 'exit', 'error', 'next')},
                         {'repo': REPO, 'ticket': 7, 'host': 'local', 'command': 'start', 'exit': 1,
                          'error': 'the synthetic harness is not signed in', 'next': words})
        # A later refusal adds its own entry; the one comment keeps pointing at the first.
        self.assertEqual(p.host('start', REPO, 7, 'claude', 'm', FAKE_DRIVER_MODE='refuse')[0], 1)
        self.assertEqual((len(p.driver_log()), p.failures()), (2, [p.failure()]))

    def test_a_start_that_succeeds_on_a_retry_reports_nothing(self):
        p = Project(self)
        self.assertEqual(p.host('start', REPO, 7, 'claude', 'm', FAKE_DRIVER_REFUSALS='2'), (0, 'started #7 on local', ''))
        self.assertEqual([c['command'] for c in p.calls()], ['start'] * 3)
        self.assertEqual(p.saved()['runs'], {'7': {'host': 'local', 'run': 'local-run-7'}})
        self.assertEqual(p.github()['writes'], [])

    def test_a_later_success_clears_the_stopped_state_once(self):
        p = Project(self)
        self.assertEqual(p.host('start', REPO, 7, 'claude', 'm', FAKE_DRIVER_MODE='refuse')[0], 1)
        self.assertEqual(p.host('start', REPO, 7, 'claude', 'm'), (0, 'started #7 on local', ''))
        self.assertEqual(p.fleet_notes(), [STOPPED, 'done'])
        self.assertEqual(p.failures(), [(MARK + ', cleared', p.failure()[1] + '\n\nCleared: the local driver started '
                                                                       'it later.')])
        writes = len(p.github()['writes'])
        self.assertEqual(p.host('wake', REPO, 7), (0, 'woke #7 on local', ''))
        self.assertEqual(len(p.github()['writes']), writes)

    def test_a_refused_wake_is_retried_reported_and_cleared(self):
        p = Project(self)
        self.assertEqual(p.host('start', REPO, 7, 'claude', 'm')[0], 0)
        code, out, _ = p.host('wake', REPO, 7, FAKE_DRIVER_MODE='refuse')
        self.assertEqual((code, out), (1, '%s: the local driver refused #7\'s wake 3 times; next: %s' % (STOPPED, NEXT)))
        self.assertEqual([c['command'] for c in p.calls()], ['start', 'wake', 'wake', 'wake'])
        self.assertEqual(p.fleet_notes(), [STOPPED])
        self.assertEqual(p.failures(), [p.failure('wake')])
        self.assertEqual(p.host('wake', REPO, 7, FAKE_DRIVER_MODE='refuse')[0], 1)
        self.assertEqual((p.fleet_notes(), len(p.failures())), ([STOPPED], 1))
        self.assertEqual(p.host('wake', REPO, 7), (0, 'woke #7 on local', ''))
        self.assertEqual(p.fleet_notes(), [STOPPED, 'done'])
        self.assertEqual([first for first, _ in p.failures()], [MARK + ', cleared'])

    def test_a_stop_is_never_retried(self):
        p = Project(self)
        self.assertEqual(p.host('start', REPO, 7, 'claude', 'm')[0], 0)
        code, out, _ = p.host('stop', REPO, 7, FAKE_DRIVER_MODE='refuse')
        self.assertEqual((code, out), (1, 'refused: the synthetic harness is not signed in; next: ' + NEXT))
        self.assertEqual([c['command'] for c in p.calls()], ['start', 'stop'])
        self.assertEqual(p.github()['writes'], [])

    def test_a_credential_or_private_id_in_the_drivers_text_never_reaches_the_ticket(self):
        secret = 'synthetic-secret-value-0123'
        token, thread = 'gh' + 'p_synthetic0123456789abcdef', 'thr' + '_synthetic1'  # no literal in the diff
        leaks = {'a token': 'export token=%s and retry' % token,
                 'a thread id': 'resume %s by hand' % thread, 'a machine path': 'edit /srv/synthetic/driver.conf',
                 'a secret value': 'use %s to sign in' % secret,
                 # R3 of the re-check at 004afb6: a URL's user info, password or not, from the driver's own config.
                 'a URL password': 'sign in at https://svc-account:made-up-pass-42@example.invalid/login',
                 'a URL user': 'open ssh://made-up-user@example.invalid to sign in',
                 # The decision on R3: a schemeless endpoint, as libcurl guesses its protocol.
                 'a schemeless URL password': 'set the endpoint to svc:made-up-pass-43@example.invalid/api'}
        for name, text in leaks.items():
            with self.subTest(name):
                p = Project(self)
                code, out, _ = p.host('start', REPO, 7, 'claude', 'm', FAKE_DRIVER_MODE='refuse', FAKE_DRIVER_NEXT=text,
                                      SYNTHETIC_API_TOKEN=secret)
                world = json.dumps(p.github())
                for part in (token, thread, '/srv/', secret, 'made-up-pass-42', 'made-up-user', 'made-up-pass-43'):
                    self.assertNotIn(part, world)  # the ticket first: the public boundary
                withheld = 'withheld, as it held a credential, a private id or a machine path; run the driver by hand'
                self.assertEqual((code, out), (1, '%s: the local driver refused #7\'s start 3 times; next: %s'
                                               % (STOPPED, withheld)))
                self.assertEqual(p.failures(), [p.failure()])
                self.assertEqual(p.driver_log()[0]['next'], text)  # the raw words, only in the owner's log

    def test_a_report_github_lost_is_written_by_the_next_failure(self):
        p = Project(self)
        p.fault(post='fail')
        code, out, _ = p.host('start', REPO, 7, 'claude', 'm', FAKE_DRIVER_MODE='refuse')
        self.assertEqual(code, 1)
        self.assertTrue(out.startswith('%s: the local driver refused #7\'s start 3 times; next: %s; unknown: the ticket\'s '
                                       'report is incomplete (' % (STOPPED, NEXT)), out)

    def test_usage_limit_error_marks_stopped_line_without_leaking_error(self):
        p = Project(self)
        code, out, _ = p.host('start', REPO, 7, 'codex', 'm', FAKE_DRIVER_MODE='refuse',
                              FAKE_DRIVER_ERROR='codex usage limit reached at /srv/synthetic/box',
                              FAKE_DRIVER_NEXT='wait for window reset')
        self.assertEqual((code, out), (1, "%s: the local driver refused #7's start 3 times (usage limit); "
                                          "next: wait for window reset" % STOPPED))
        self.assertNotIn('/srv/synthetic/box', out)
        self.assertNotIn('/srv/synthetic/box', json.dumps(p.github()))
        self.assertEqual(p.host('start', REPO, 7, 'claude', 'm', FAKE_DRIVER_MODE='refuse')[0], 1)
        self.assertEqual((p.fleet_notes(), len(p.failures())), ([STOPPED], 1))

    def test_a_lost_note_write_still_posts_the_failure_comment_in_the_same_run(self):
        # R1 of the review at 1f9c7f6: the note and the comment are written apart, so one failing never hides the other.
        p = Project(self)
        p.fault(post='fail')  # the first POST is the fleet note's
        code, out, _ = p.host('start', REPO, 7, 'claude', 'm', FAKE_DRIVER_MODE='refuse')
        self.assertEqual(p.failures(), [p.failure()])
        self.assertEqual(p.fleet_notes(), [])
        self.assertEqual(code, 1)
        self.assertTrue(out.startswith('%s: the local driver refused #7\'s start 3 times; next: %s; unknown: the ticket\'s '
                                       'report is incomplete (the fleet note was not written: ' % (STOPPED, NEXT)), out)
        self.assertEqual(p.host('start', REPO, 7, 'claude', 'm', FAKE_DRIVER_MODE='refuse')[0], 1)
        self.assertEqual((p.fleet_notes(), len(p.failures())), ([STOPPED], 1))

    def test_a_clearing_github_lost_keeps_the_saved_run_and_the_next_success_clears(self):
        p = Project(self)
        self.assertEqual(p.host('start', REPO, 7, 'claude', 'm', FAKE_DRIVER_MODE='refuse')[0], 1)
        p.fault(patch='fail')
        code, out, _ = p.host('start', REPO, 7, 'claude', 'm')
        self.assertEqual(code, 0)
        self.assertEqual(out.split('\n')[0], 'started #7 on local')
        self.assertTrue(out.split('\n')[1].startswith('unknown: the failure report on #7 was not cleared ('), out)
        self.assertEqual(p.saved()['runs'], {'7': {'host': 'local', 'run': 'local-run-7'}})
        self.assertEqual(p.fleet_notes(), [STOPPED, 'done'])  # R1's cause on the clearing route: written apart
        self.assertEqual(p.host('wake', REPO, 7), (0, 'woke #7 on local', ''))
        self.assertEqual(p.fleet_notes(), [STOPPED, 'done'])
        self.assertEqual([first for first, _ in p.failures()], [MARK + ', cleared'])

    def test_no_fleet_identity_still_starts_retries_and_comments_but_writes_no_note(self):
        # J87 planner ruling, relayed by the fleet manager: unset identity skips only the fleet note, with a warning.
        p = Project(self)
        unset = dict(LAUNCH_FLEET_HARNESS='', LAUNCH_FLEET_MODEL='', LAUNCH_FLEET_SKILLS='')
        code, out, err = p.host('start', REPO, 7, 'claude', 'm', FAKE_DRIVER_MODE='refuse', **unset)
        self.assertEqual((code, out), (1, '%s: the local driver refused #7\'s start 3 times; next: %s' % (STOPPED, NEXT)))
        self.assertEqual([c['command'] for c in p.calls()], ['start'] * 3)
        self.assertEqual(p.fleet_notes(), [])
        self.assertEqual(p.failures(), [p.failure()])
        self.assertEqual(err, 'host.py: warning: LAUNCH_FLEET_HARNESS, LAUNCH_FLEET_MODEL, LAUNCH_FLEET_SKILLS '
                              'unset, so the fleet status note was not written')
        self.assertEqual(p.host('start', REPO, 7, 'claude', 'm', **unset)[:2], (0, 'started #7 on local'))
        self.assertEqual([first for first, _ in p.failures()], [MARK + ', cleared'])
        self.assertEqual(p.fleet_notes(), [])
        self.assertEqual(p.host('wake', REPO, 7, LAUNCH_FLEET_MODEL=''), (0, 'woke #7 on local', ''))

ROSTER = HERE / 'fixtures/roster'


def host_module():
    spec = importlib.util.spec_from_file_location('launch_fleet_host_roster', HERE / 'host.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


EFFORT = ROSTER / 'effort'
EFFORT_NEXT = ("this host can't set effort: remove the effort for this harness in your Models table or Roster to run "
               "it at the host's default")
CANT = "launch-fleet: driver can't set effort"
ROWLESS = 'refused: a Roster start needs --row, naming the Models row its harness and model were picked from'


def effort_drivers(p, **modes):
    for host, mode in modes.items():
        folder = p.dir / 'adapters' / host
        folder.mkdir(parents=True, exist_ok=True)
        (folder / 'driver').write_text('#!/bin/sh\nFAKE_DRIVER_HOST=%s FAKE_EFFORT_MODE=%s exec "%s" -I "%s" "$@"\n'
                                       % (host, mode, sys.executable, EFFORT / 'driver.py'))
        (folder / 'driver').chmod(0o755)


def serve(p, text, repo=REPO):
    p.fleet(text)
    world = p.github()
    world['fleet_md'] = text
    p.world.write_text(json.dumps(world))
    origin = HERE / 'fixtures/git_origin.py'
    if origin.exists():
        p.env.update(runpy.run_path(str(origin))['env'](p.dir, dict({REPO: FLEET_MD}, **{repo: text})))


def start_inputs(p):
    return [(c['host'], c['input']) for c in p.calls() if c['command'] == 'start']


def roster_answers(p, **modes):
    for host, mode in modes.items():
        env = {'FAKE_DRIVER_HOST': host, 'FAKE_EFFORT_MODE': 'takes'}
        if mode == 'full':
            env.update(FAKE_DRIVER_MODE='refuse', FAKE_DRIVER_NEXT=FULL)
        elif mode == 'cant':
            env['FAKE_EFFORT_MODE'] = 'cant'
        elif mode:
            env['FAKE_DRIVER_MODE'] = mode
        folder = p.dir / 'adapters' / host
        folder.mkdir(parents=True, exist_ok=True)
        (folder / 'driver').write_text('#!/bin/sh\n%s exec "%s" -I "%s" "$@"\n' % (
            ' '.join('%s=%s' % (k, shlex.quote(v)) for k, v in env.items()), sys.executable, EFFORT / 'driver.py'))
        (folder / 'driver').chmod(0o755)


class Roster(unittest.TestCase):

    def project(self, case, hosts, setting='Host: local\n'):
        repo = json.loads((ROSTER / case / 'case.json').read_text()).get('repository', REPO)
        p = Project(self, setting=setting, hosts=hosts, repo=repo)
        effort_drivers(p, **{host: 'takes' for host in hosts})
        serve(p, (ROSTER / case / 'fleet.md').read_text() + FLEET_MD[len('# Fleet settings\n'):], repo)
        return p, repo

    def test_every_fixture_reads_picks_and_refuses_as_the_roster_contract_says(self):
        api = host_module()
        cases = sorted(path.parent.name for path in ROSTER.glob('*/case.json'))
        self.assertEqual(cases, ['all-full', 'full', 'full-then-failed', 'long-model', 'mixed', 'namespaced',
                                 'no-roster', 'other-user', 'role-not-allowed', 'starting'])
        for case in cases:
            with self.subTest(case):
                want = json.loads((ROSTER / case / 'case.json').read_text())
                entries = api.roster((ROSTER / case / 'fleet.md').read_text())
                self.assertEqual(entries, want['roster'])
                for p in want.get('picks', []):
                    got = (api.pick(entries, want['repository'], p['ticket'], p['role'], p['choice'], p['full'])
                           if 'full' in p else
                           api.pick(entries, want['repository'], p['ticket'], p['role'], p['choice']))
                    self.assertEqual(got, {key: p[key] for key in ('pick', 'waits', 'look')}, p['ticket'])
        refusals = json.loads((ROSTER / 'invalid/refusals.json').read_text())
        self.assertEqual(sorted(refusals), sorted(path.name for path in (ROSTER / 'invalid').glob('*.md')))
        for name, line in refusals.items():
            with self.subTest(name):
                with self.assertRaises(api.Outcome) as refused:
                    api.roster((ROSTER / 'invalid' / name).read_text())
                self.assertEqual(str(refused.exception), line)

    def test_each_role_starts_on_its_first_allowed_entry_and_never_on_one_without_that_role(self):
        p, repo = self.project('mixed', ('local', 'cloudroom', 'demo-bot'))
        self.assertEqual(p.host('which'), (0, 'host: local', ''))
        self.assertEqual(p.host('roster'), (0, "roster: each start goes to its picked entry's driver", ''))
        self.assertEqual(p.host('start', repo, 7, 'claude', 'claude-opus-5-5', '--row', 'Builder'),
                         (0, 'started #7 on cloudroom as Claude Code via syn-owner, Opus 5.5 medium effort', ''))
        self.assertEqual(p.host('start', repo, 8, 'codex', 'gpt-6.2-sol', '--row', 'Reviewer'),
                         (0, 'started #8 on local as Own computer via syn-owner, Sol 6.2 medium effort', ''))
        self.assertEqual(p.host('start', repo, 9, 'codex', 'gpt-6.2-sol', 'review-ticket', '--row', 'Reviewer'),
                         (0, 'started #9 on cloudroom as Codex via syn-owner, Sol 6.2 medium effort', ''))
        self.assertEqual(p.host('start', repo, 10, 'claude', 'claude-opus-5-5', 'launch-fleet', '--row', 'Orchestrator'),
                         (0, 'started #10 on demo-bot as Demo Bot via syn-owner, Opus 5.5 medium effort', ''))
        self.assertEqual([(host, given['ticket'], given['skill'], given['harness'], given['model'], given['effort'])
                          for host, given in start_inputs(p)],
                         [('cloudroom', 7, 'build-ticket', 'claude', 'claude-opus-5-5', 'medium'),
                          ('local', 8, 'build-ticket', 'codex', 'gpt-6.2-sol', 'medium'),
                          ('cloudroom', 9, 'review-ticket', 'codex', 'gpt-6.2-sol', 'medium'),
                          ('demo-bot', 10, 'launch-fleet', 'claude', 'claude-opus-5-5', 'medium')])
        self.assertEqual(p.saved(), {'repo': repo, 'runs': {
            '7': {'host': 'cloudroom', 'role': 'builder', 'run': 'cloudroom-run-7'},
            '8': {'host': 'local', 'role': 'builder', 'run': 'local-run-8'},
            '9': {'host': 'cloudroom', 'role': 'reviewer', 'run': 'cloudroom-run-9'},
            '10': {'host': 'demo-bot', 'role': 'orchestrator', 'run': 'demo-bot-run-10'}}})
        self.assertEqual(p.host('wake', repo, 10), (0, 'woke #10 on demo-bot', ''))
        self.assertEqual(p.host('stop', repo, 9), (0, 'stopped #9 on cloudroom', ''))
        self.assertEqual(p.saved()['runs']['9'], {'host': 'cloudroom', 'role': 'reviewer', 'run': 'cloudroom-run-9',
                                                  'stopped': True})

    def test_a_role_no_entry_may_take_waits_and_starts_nothing(self):
        p, repo = self.project('role-not-allowed', ('local', 'demo-bot'))
        self.assertEqual(p.host('start', repo, 2002, 'claude', 'claude-opus-5-5', 'review-ticket', '--row', 'Reviewer'),
                         (1, 'roster: no entry may take the reviewer role with Claude Code', ''))
        self.assertEqual(p.host('start', repo, 2001, 'codex', 'gpt-6.2-sol', '--row', 'Reviewer'),
                         (1, 'roster: no entry may take the builder role with Codex', ''))
        self.assertEqual(p.host('start', repo, 2005, 'claude', 'claude-opus-5-5', 'grill'),
                         (1, 'refused: the Roster gives no role to the grill skill', ''))
        self.assertEqual((p.calls(), p.saved()), ([], None))
        self.assertEqual(p.host('start', repo, 2004, 'claude', 'claude-opus-5-5', 'launch-fleet', '--row', 'Orchestrator'),
                         (0, 'started #2004 on demo-bot as Demo Bot via syn-owner, Opus 5.5 medium effort', ''))
        p, repo = self.project('namespaced', ('local', 'cloudroom'))
        self.assertEqual(p.host('start', repo, 4002, 'codex', 'vendor/demo', 'review-ticket', '--row', 'Reviewer'),
                         (1, "roster: driver v1 can't start codex vendor/demo; choose another model in the Models "
                             "table", ''))
        self.assertEqual((p.calls(), p.saved()), ([], None))

    def test_a_broken_roster_starts_nothing_and_never_falls_back_to_the_host_setting(self):
        refusals = json.loads((ROSTER / 'invalid/refusals.json').read_text())
        for name in ('role.md', 'heading-form.md'):
            with self.subTest(name):
                p = Project(self)
                p.fleet((ROSTER / 'invalid' / name).read_text())
                self.assertEqual(p.host('start', REPO, 7, 'claude', 'claude-opus-5-5'), (1, refusals[name], ''))
                self.assertEqual(p.host('which'), (0, 'host: local', ''))
                self.assertEqual(p.host('roster'), (1, refusals[name], ''))
                self.assertEqual((p.calls(), p.saved()), ([], None))

    def test_a_bot_entrys_start_carries_its_owners_app_token_and_its_label_on_a_project_that_isnt_ours(self):
        p, repo = self.project('other-user', ('local', 'helper-bot'))
        env = dict(Token().service(p), **Token().builder(p))
        started = p.host('start', repo, 10, 'codex', 'gpt-6.2-sol', 'launch-fleet', '--row', 'Orchestrator', **env)
        self.assertEqual(started, (0, 'started #10 on helper-bot as Helper Bot via syn-maker, Sol 6.2 medium effort',
                                   ''))
        self.assertEqual(start_inputs(p)[0], ('helper-bot', {
            'repository': 'syn-maker/garden', 'ticket': 10, 'skill': 'launch-fleet', 'harness': 'codex',
            'model': 'gpt-6.2-sol', 'effort': 'medium'}))
        self.assertEqual(Token().requests(p)[0]['request'], {
            'schema': 'openwiz.token-service.v1', 'kind': 'request', 'requester': 'orchestrator-10',
            'repositories': ['syn-maker/garden'], 'permissions': WRITE})
        woke = p.host('wake', repo, 10, **env)
        self.assertEqual(woke, (0, 'woke #10 on helper-bot', ''))
        self.assertEqual(Token().seen(p), (
            [{'command': 'start', 'git_helper_is_the_apps': True, 'legacy_key': False},
             {'command': 'wake', 'git_helper_is_the_apps': True, 'legacy_key': False}],
            ['app no-key', 'app no-key']))
        requests = Token().requests(p)
        self.assertEqual({(r['request']['requester'], tuple(r['request']['repositories'])) for r in requests},
                         {('orchestrator-10', ('syn-maker/garden',))})
        self.assertEqual([r['legacy_key'] for r in requests], [False] * len(requests))
        self.assertNotIn('synthetic-owner', json.dumps([requests, p.calls()]))
        self.assertEqual(Token().exposed(p, *started[1:], *woke[1:]), [])

    def test_with_no_roster_starts_are_as_today_but_for_the_token_role(self):
        p = Project(self)
        p.fleet((ROSTER / 'no-roster/fleet.md').read_text())
        env = Token().service(p)
        self.assertEqual(p.host('which'), (0, 'host: local', ''))
        self.assertEqual(p.host('roster'), (0, 'roster: none', ''))
        self.assertEqual(p.host('start', REPO, 7, 'claude', 'claude-opus-5-5', 'review-ticket', **env),
                         (0, 'started #7 on local', ''))
        self.assertEqual(p.host('start', REPO, 8, 'codex', 'vendor/demo', 'grill', **env),
                         (0, 'started #8 on local', ''))
        self.assertEqual(p.saved(), {'repo': REPO, 'runs': {'7': {'host': 'local', 'run': 'local-run-7'},
                                                            '8': {'host': 'local', 'run': 'local-run-8'}}})
        self.assertEqual([r['request']['requester'] for r in Token().requests(p)], ['reviewer-7', 'builder-8'])
        for held in (p.dir / 'token-private').iterdir():
            held.unlink()
        self.assertEqual(p.host('wake', REPO, 7, **env), (0, 'woke #7 on local', ''))
        self.assertEqual([r['request']['requester'] for r in Token().requests(p)][-1], 'reviewer-7')


    def shims(self, p):
        folder = p.runs.parent / 'agent-token-bin'
        found = {}
        for path in sorted(p for p in folder.rglob('*') if p.is_file()) if folder.exists() else []:
            found[path.relative_to(folder).as_posix()] = re.findall(r'--requester (\S+)', path.read_text())
        return found

    def test_a_reviewers_shims_never_share_a_folder_with_another_repositorys_builder(self):
        p, repo = self.project('mixed', ('local', 'cloudroom', 'demo-bot'))
        env = Token().service(p)
        owner = repo.split('/')[0]
        self.assertEqual(p.host('start', owner + '/site', 9, 'codex', 'gpt-6.2-sol', 'review-ticket', '--row',
                                'Reviewer', **env)[0], 0)
        folder = p.runs.parent / 'agent-token-bin'
        running = {path: path.read_text() for path in folder.rglob('*') if path.is_file()}
        self.assertEqual(len(running), 2)
        self.assertTrue(all('--requester reviewer-9 --repository %s/site ' % owner in text
                            for text in running.values()))
        other = dict(env, LAUNCH_FLEET_RUNS=str(p.runs.with_name('runs-other.json')))
        self.assertEqual(p.host('start', owner + '/site-reviewer', 9, 'claude', 'claude-opus-5-5', '--row',
                                'Builder', **other)[0], 0)
        after = {path: path.read_text() for path in folder.rglob('*') if path.is_file()}
        self.assertEqual({path: after.get(path) for path in running}, running)
        self.assertEqual(len(after), 4)

    def test_a_refused_start_never_changes_a_running_agents_shims_and_each_role_keeps_its_own(self):
        p, repo = self.project('mixed', ('local', 'cloudroom', 'demo-bot'))
        env = Token().service(p)
        self.assertEqual(p.host('start', repo, 9, 'codex', 'gpt-6.2-sol', 'review-ticket', '--row', 'Reviewer', **env)[0], 0)
        running = self.shims(p)
        self.assertEqual(sorted(set(sum(running.values(), []))), ['reviewer-9'])
        self.assertEqual(len(running), 2)
        p.fleet((ROSTER / 'no-roster/fleet.md').read_text())
        self.assertEqual(p.host('start', repo, 9, 'codex', 'gpt-6.2-sol', 'review-ticket', '--row', 'Reviewer', **env),
                         (1, 'refused: #9 already has a run on cloudroom; wake or stop it instead', ''))
        self.assertEqual(self.shims(p), running)
        self.assertEqual(p.host('stop', repo, 9, **env), (0, 'stopped #9 on cloudroom', ''))
        p.fleet((ROSTER / 'mixed/fleet.md').read_text())
        self.assertEqual(p.host('start', repo, 9, 'claude', 'claude-opus-5-5', '--row', 'Builder', **env)[0], 0)
        after = self.shims(p)
        self.assertEqual({k: v for k, v in after.items() if k in running}, running)
        self.assertEqual(sorted(set(sum((v for k, v in after.items() if k not in running), []))), ['builder-9'])

    def test_roster_full_moves_to_next_candidate_and_saves_its_driver(self):
        p, repo = self.project('full', ('local', 'boat', 'cloudroom'))
        roster_answers(p, local='full')
        self.assertEqual(p.host('start', repo, 3101, 'claude', 'claude-opus-5-5', '--row', 'Builder'),
                         (0, 'started #3101 on boat as Cloud sandbox via syn-owner, Opus 5.5 medium effort', ''))
        self.assertEqual([(c['host'], c['command']) for c in p.calls() if c['command'] == 'start'],
                         [('local', 'start'), ('boat', 'start')])
        self.assertEqual(p.saved(), {'repo': repo, 'runs': {
            '3101': {'host': 'boat', 'role': 'builder', 'run': 'boat-run-3101'}}})
        self.assertEqual(p.github()['writes'], [])
        self.assertEqual([(e['host'], e['command'], e['next']) for e in p.driver_log()], [('local', 'start', FULL)])
        self.assertEqual(p.runs.with_name('driver-failures.log').stat().st_mode & 0o777, 0o600)
        self.assertEqual(p.host('start', repo, 3104, 'codex', 'gpt-6.2-sol', 'review-ticket', '--row', 'Reviewer'),
                         (0, 'started #3104 on cloudroom as Codex via syn-owner, Sol 6.2 medium effort', ''))
        self.assertEqual(p.host('start', repo, 3101, 'claude', 'claude-opus-5-5', '--row', 'Builder'),
                         (1, 'refused: #3101 already has a run on boat; wake or stop it instead', ''))
        self.assertEqual(p.host('wake', repo, 3101), (0, 'woke #3101 on boat', ''))
        self.assertEqual(p.host('stop', repo, 3101), (0, 'stopped #3101 on boat', ''))
        self.assertEqual(p.saved()['runs']['3101'],
                         {'host': 'boat', 'role': 'builder', 'run': 'boat-run-3101', 'stopped': True})

    def test_roster_all_full_waits_with_exact_line_and_saves_nothing(self):
        p, repo = self.project('all-full', ('local', 'boat', 'cloudroom'))
        roster_answers(p, local='full', boat='full')
        self.assertEqual(p.host('start', repo, 3201, 'claude', 'claude-opus-5-5', '--row', 'Builder'),
                         (1, 'roster: every entry for the builder role is full; the start waits', ''))
        self.assertEqual([(c['host'], c['command']) for c in p.calls() if c['command'] == 'start'],
                         [('local', 'start'), ('boat', 'start')])
        self.assertEqual((p.saved(), p.github()['writes'], p.ticket(3201)), (None, [], []))
        self.assertEqual([e['host'] for e in p.driver_log()], ['local', 'boat'])
        self.assertEqual(p.host('start', repo, 3202, 'codex', 'gpt-6.2-sol', 'review-ticket', '--row', 'Reviewer'),
                         (0, 'started #3202 on cloudroom as Codex via syn-owner, Sol 6.2 medium effort', ''))

    def test_roster_full_then_failed_retries_and_reports_without_trying_later_candidate(self):
        p, repo = self.project('full-then-failed', ('local', 'boat', 'boat-spare', 'cloudroom'))
        roster_answers(p, local='full', boat='refuse')
        code, out, _ = p.host('start', repo, 3301, 'claude', 'claude-opus-5-5', '--row', 'Builder')
        self.assertEqual((code, out), (1, "%s: the boat driver refused #3301's start 3 times; next: %s"
                                       % (STOPPED, NEXT)))
        self.assertEqual([(c['host'], c['command']) for c in p.calls() if c['command'] == 'start'],
                         [('local', 'start'), ('boat', 'start'), ('boat', 'start'), ('boat', 'start')])
        self.assertEqual((p.saved(), p.fleet_notes(3301)), (None, [STOPPED]))
        self.assertEqual([first for first, _ in p.failures(3301)], [MARK])
        self.assertEqual([(e['host'], e['next']) for e in p.driver_log()], [('local', FULL), ('boat', NEXT)])

    def test_roster_overflow_checks_second_candidates_effort_capability(self):
        p, repo = self.project('full', ('local', 'boat', 'cloudroom'))
        roster_answers(p, local='full', boat='cant')
        code, out, _ = p.host('start', repo, 3105, 'claude', 'claude-opus-5-5', '--row', 'Builder')
        self.assertEqual((code, out), (1, "stopped (driver can't set effort): the boat driver can't run claude at "
                                          "medium effort"))
        self.assertEqual([(c['host'], c['command']) for c in p.calls()],
                         [('local', 'version'), ('local', 'start'), ('boat', 'version')])
        self.assertEqual(p.saved(), None)

    def test_roster_full_on_retry_after_an_ordinary_refusal_never_spills(self):
        with self.subTest('first candidate retry full'):
            p, repo = self.project('full', ('local', 'boat', 'cloudroom'))
            sequence_driver(p, 'local', ('refuse', 'full', 'full'), script=EFFORT / 'driver.py', effort=True)
            code, out, _ = p.host('start', repo, 3102, 'claude', 'claude-opus-5-5', '--row', 'Builder')
            self.assertEqual((code, out), (1, "%s: the local driver refused #3102's start 3 times; next: %s"
                                           % (STOPPED, FULL)))
            self.assertEqual([(c['host'], c['command']) for c in p.calls() if c['command'] == 'start'],
                             [('local', 'start')] * 3)
            self.assertIsNone(p.saved())
            self.assertEqual(p.fleet_notes(3102), [STOPPED])
            self.assertEqual([first for first, _ in p.failures(3102)], [MARK])

        with self.subTest('second candidate after full retry full'):
            p2, repo2 = self.project('full-then-failed', ('local', 'boat', 'boat-spare', 'cloudroom'))
            roster_answers(p2, local='full')
            sequence_driver(p2, 'boat', ('refuse', 'refuse', 'full'), script=EFFORT / 'driver.py', effort=True)
            code2, out2, _ = p2.host('start', repo2, 3302, 'claude', 'claude-opus-5-5', '--row', 'Builder')
            self.assertEqual((code2, out2), (1, "%s: the boat driver refused #3302's start 3 times; next: %s"
                                             % (STOPPED, FULL)))
            self.assertEqual([(c['host'], c['command']) for c in p2.calls() if c['command'] == 'start'],
                             [('local', 'start'), ('boat', 'start'), ('boat', 'start'), ('boat', 'start')])
            self.assertIsNone(p2.saved())
            self.assertEqual(p2.fleet_notes(3302), [STOPPED])
            self.assertEqual([first for first, _ in p2.failures(3302)], [MARK])


class Effort(unittest.TestCase):
    def project(self, fleet='fleet.md'):
        p = Project(self, hosts=())
        effort_drivers(p, **{'takes-effort': 'takes', 'no-effort': 'cant', 'refuses-effort': 'refuses'})
        p.fleet((EFFORT / fleet).read_text())
        return p

    def comments(self, p, n):
        return [(first, rest.strip()) for first, rest in p.ticket(n) if first.startswith('launch-fleet: ')]

    def test_a_roster_start_on_a_driver_that_takes_effort_sends_the_models_tables_effort(self):
        p = self.project()
        started = p.host('start', REPO, 7, 'claude', 'claude-opus-5-5', '--row', 'Builder')
        self.assertEqual(start_inputs(p), [('takes-effort', {'repository': REPO, 'ticket': 7, 'skill': 'build-ticket',
                                                       'harness': 'claude', 'model': 'claude-opus-5-5',
                                                       'effort': 'medium'})])
        self.assertEqual(started,
                         (0, 'started #7 on takes-effort as Takes Effort via syn-owner, Opus 5.5 medium effort', ''))
        self.assertEqual([c['command'] for c in p.calls()], ['version', 'start'])
        self.assertEqual(p.saved(), {'repo': REPO, 'runs': {'7': {'host': 'takes-effort', 'role': 'builder',
                                                                  'run': 'takes-effort-run-7'}}})
        self.assertEqual((p.fleet_notes(), self.comments(p, 7)), ([], []))

    def test_the_models_row_the_caller_picked_sets_the_effort_when_two_rows_share_a_model(self):
        p = self.project()
        p.fleet((EFFORT / 'fleet.md').read_text().replace(
            '| Small builder | follows Builder | | | |',
            '| Small builder | Claude Code | Opus 5.5 | Low | '
            '`--provider claude-code --model claude-opus-5-5 --reasoning-level low` |'))
        given = {'repository': REPO, 'skill': 'build-ticket', 'harness': 'claude', 'model': 'claude-opus-5-5'}
        self.assertEqual(p.host('start', REPO, 7, 'claude', 'claude-opus-5-5', '--row', 'Small builder'),
                         (0, 'started #7 on takes-effort as Takes Effort via syn-owner, Opus 5.5 low effort', ''))
        self.assertEqual(p.host('start', REPO, 8, 'claude', 'claude-opus-5-5', 'build-ticket', '--row', 'Builder'),
                         (0, 'started #8 on takes-effort as Takes Effort via syn-owner, Opus 5.5 medium effort', ''))
        self.assertEqual(p.host('start', REPO, 9, 'claude', 'claude-opus-5-5', '--row', 'Fixer'),
                         (0, 'started #9 on takes-effort as Takes Effort via syn-owner, Opus 5.5 medium effort', ''))
        self.assertEqual(start_inputs(p), [('takes-effort', dict(given, ticket=7, effort='low')),
                                           ('takes-effort', dict(given, ticket=8, effort='medium')),
                                           ('takes-effort', dict(given, ticket=9, effort='medium'))])
        refusals = {
            ('claude', 'claude-opus-5-5'): ROWLESS,
            ('claude', 'claude-opus-5-5', '--row', 'Orchestrator'): 'refused: --row Orchestrator is not one of the '
                                                                    "builder role's Models rows: Builder, Small "
                                                                    'builder, Fixer, Reviewer',
            ('claude', 'claude-opus-5-5', '--row', 'Reviewer'): "refused: the Models table's Reviewer row does not "
                                                                'start claude-code claude-opus-5-5',
            ('codex', 'gpt-6.2-sol', '--row', 'Small builder'): "refused: the Models table's Small builder row does "
                                                                'not start codex gpt-6.2-sol',
        }
        for args, line in refusals.items():
            self.assertEqual(p.host('start', REPO, 10, *args), (1, line, ''), args)
        self.assertEqual(len(start_inputs(p)), 3)

    def cant(self, host, harness, effort, item, agent, said):
        return (CANT, "The %s driver can't run %s at %s effort, so this %s's %s was not started%s Nothing starts it "
                      "without that effort: remove the Effort for this role in the Models table to run it at the "
                      "host's default, or give the role a Roster entry whose driver can set it."
                % (host, harness, effort, item, agent, said))

    def test_a_driver_whose_can_leaves_effort_out_is_never_sent_it_and_starts_nothing(self):
        p = self.project()
        env = Token().service(p)
        line = "stopped (driver can't set effort): the no-effort driver can't run codex at medium effort"
        for _ in range(2):
            self.assertEqual(p.host('start', REPO, 8, 'codex', 'gpt-6.2-sol', 'review-ticket', '--row', 'Reviewer', **env), (1, line, ''))
        self.assertEqual([c['command'] for c in p.calls()], ['version', 'version'])
        self.assertEqual((p.saved(), Token().requests(p)), (None, []))
        self.assertFalse((p.runs.parent / 'agent-token-bin').exists())
        self.assertEqual(p.fleet_notes(8), ["stopped (driver can't set effort)"])
        self.assertEqual(self.comments(p, 8), [self.cant('no-effort', 'codex', 'medium', 'pull request', 'reviewer',
                                                         ' (its version leaves effort out of what it can do).')])
        self.assertEqual(p.driver_log(), [])

    def test_a_driver_refusing_the_effort_with_driver_v1s_text_starts_nothing_and_is_never_retried_without_it(self):
        p = self.project()
        p.fleet((EFFORT / 'fleet.md').read_text()
                .replace('| takes-effort | builder |', '| takes-effort | orchestrator |')
                .replace('| refuses-effort | orchestrator |', '| refuses-effort | builder |'))
        line = "stopped (driver can't set effort): the refuses-effort driver can't run claude at medium effort"
        self.assertEqual(p.host('start', REPO, 9, 'claude', 'claude-opus-5-5', '--row', 'Builder'), (1, line, ''))
        self.assertEqual(start_inputs(p), [('refuses-effort', {'repository': REPO, 'ticket': 9, 'skill': 'build-ticket',
                                                         'harness': 'claude', 'model': 'claude-opus-5-5',
                                                         'effort': 'medium'})])
        self.assertEqual([c['command'] for c in p.calls()], ['version', 'start'])
        self.assertEqual([(e['host'], e['error'], e['next']) for e in p.driver_log()],
                         [('refuses-effort', "the synthetic host can't run claude at medium effort", EFFORT_NEXT)])
        said = (" (exit 1: refused, with driver v1's effort refusal). Its own words are kept off this public ticket: "
                "the fleet's owner can read them in the private driver log, `driver-failures.log` beside "
                "`LAUNCH_FLEET_RUNS`, entry %s for #9." % p.driver_log()[0]['time'])
        self.assertEqual(self.comments(p, 9), [self.cant('refuses-effort', 'claude', 'medium', 'ticket', 'builder',
                                                         said)])
        self.assertNotIn('synthetic host', json.dumps(p.github()['comments']))
        self.assertEqual((p.fleet_notes(9), p.saved()), (["stopped (driver can't set effort)"], None))
        self.assertEqual(p.host('start', REPO, 10, 'claude', 'claude-opus-5-5', 'launch-fleet', '--row', 'Orchestrator'),
                         (0, 'started #10 on takes-effort as Takes Effort via syn-owner, Opus 5.5 high effort', ''))
        self.assertEqual(start_inputs(p)[-1][1]['effort'], 'high')

    def test_a_stopped_fleet_note_still_reads_as_stopped_for_the_wake_repair_whatever_its_reason(self):
        host = host_module()
        for reason, mark in host.REASONS.items():
            with self.subTest(reason):
                thread = [{'id': 1, 'body': 'stopped (%s)' % reason}, {'id': 2, 'body': mark + '\n\nrefused'}]
                with mock.patch.object(host.post, 'authors', lambda repo: set()), \
                        mock.patch.object(host.post, 'ours', lambda c, authors: True), \
                        mock.patch.object(host.post, 'thread', lambda repo, n: thread), \
                        mock.patch.object(host.status, 'parse', lambda body: {'agent': 'fleet', 'state': body}
                                          if body.startswith('stopped') else None):
                    stopped, comments = host.reports(REPO, '8')
                    self.assertEqual((stopped, [c['id'] for c in comments]), (True, [2]))
                    self.assertEqual(host.stops(REPO, '8')[0], reason)

    def test_a_later_start_without_the_effort_clears_the_report(self):
        p = self.project()
        self.assertEqual(p.host('start', REPO, 8, 'codex', 'gpt-6.2-sol', 'review-ticket', '--row', 'Reviewer')[0], 1)
        p.fleet((EFFORT / 'fleet.md').read_text().replace('| Sol 6.2 | Medium |', '| Sol 6.2 |  |'))
        self.assertEqual(p.host('start', REPO, 8, 'codex', 'gpt-6.2-sol', 'review-ticket', '--row', 'Reviewer'),
                         (0, 'started #8 on no-effort as No Effort via syn-owner, Sol 6.2 default effort', ''))
        self.assertEqual(start_inputs(p), [('no-effort', {'repository': REPO, 'ticket': 8, 'skill': 'review-ticket',
                                                    'harness': 'codex', 'model': 'gpt-6.2-sol'})])
        self.assertEqual([first for first, _ in self.comments(p, 8)], [CANT + ', cleared'])
        self.assertTrue(self.comments(p, 8)[0][1].endswith('Cleared: the no-effort driver started it later.'))
        self.assertEqual(p.fleet_notes(8), ["stopped (driver can't set effort)", 'done'])

    def test_with_no_effort_column_or_a_blank_effort_cell_roster_starts_are_unchanged(self):
        for name, fleet in (('no column', (EFFORT / 'no-effort-column.md').read_text()),
                            ('blank cells', (EFFORT / 'fleet.md').read_text().replace(' | Medium |', ' |  |')
                             .replace(' | High |', ' |  |'))):
            with self.subTest(name):
                p = self.project()
                p.fleet(fleet)
                self.assertEqual(p.host('start', REPO, 7, 'claude', 'claude-opus-5-5', '--row', 'Builder'),
                                 (0, 'started #7 on takes-effort as Takes Effort via syn-owner, Opus 5.5 default '
                                     'effort', ''))
                self.assertEqual(p.host('start', REPO, 8, 'codex', 'gpt-6.2-sol', 'review-ticket', '--row', 'Reviewer'),
                                 (0, 'started #8 on no-effort as No Effort via syn-owner, Sol 6.2 default effort', ''))
                self.assertEqual(p.host('start', REPO, 9, 'claude', 'claude-opus-5-5', 'launch-fleet', '--row', 'Orchestrator'),
                                 (0, 'started #9 on refuses-effort as Refuses Effort via syn-owner, Opus 5.5 default '
                                     'effort', ''))
                self.assertEqual([c['command'] for c in p.calls()], ['start'] * 3)
                self.assertEqual([sorted(given) for _, given in start_inputs(p)],
                                 [['harness', 'model', 'repository', 'skill', 'ticket']] * 3)

    def test_an_effort_driver_v1_cant_carry_or_an_odd_version_answer_starts_nothing(self):
        p = self.project()
        p.fleet((EFFORT / 'fleet.md').read_text().replace('| Opus 5.5 | Medium |', '| Opus 5.5 | Very High |'))
        self.assertEqual(p.host('start', REPO, 7, 'claude', 'claude-opus-5-5', '--row', 'Builder'),
                         (1, "refused: the Models table's Effort for claude-code claude-opus-5-5 is not one plain word "
                             "driver v1 takes: very high", ''))
        self.assertEqual(p.calls(), [])
        p = self.project()
        effort_drivers(p, **{'takes-effort': 'odd'})
        self.assertEqual(p.host('start', REPO, 7, 'claude', 'claude-opus-5-5', '--row', 'Builder'),
                         (2, '', "host.py: the takes-effort driver's version answer is not driver v1's; nothing was "
                                 "started"))
        self.assertEqual(([c['command'] for c in p.calls()], p.saved()), (['version'], None))

    def test_only_driver_v1s_exact_version_answer_is_read(self):
        good = {'driver': 'takes-effort', 'records': ['openwiz:records v1'], 'can': ['start', 'wake', 'stop', 'effort']}
        bad = ['{"driver": "x", "driver": "takes-effort", "records": ["openwiz:records v1"], '
               '"can": ["start", "wake", "stop", "effort"]}', 'effort', '[]', '{}', '["driver", "records", "can"]']
        bad += [json.dumps(dict(good, **change)) for change in (
            {'can': 'start wake stop effort'}, {'can': ['start', 'wake', 'stop', 'effort', 'effort']},
            {'can': ['start', 'stop', 'effort']}, {'can': ['start', 'wake', 'stop', 'effort', 'fly']},
            {'can': ['start', 'wake', 'stop', {'effort': True}]}, {'records': []}, {'records': 'openwiz:records v1'},
            {'driver': 'Takes Effort'}, {'driver': None}, {'driver': 'a' * 41},
            {'records': ['openwiz:records v1', 'openwiz:records v1']}, {'records': ['records v1']},
            {'records': ['openwiz:records v0']}, {'records': ['openwiz:records v1000']},
            {'records': ['openwiz:records v1 ']})]
        bad.append(json.dumps({k: v for k, v in good.items() if k != 'can'}))
        p = self.project()
        effort_drivers(p, **{'takes-effort': 'odd'})
        for text in bad:
            with self.subTest(text):
                self.assertEqual(p.host('start', REPO, 7, 'claude', 'claude-opus-5-5', '--row', 'Builder', FAKE_VERSION=text),
                                 (2, '', "host.py: the takes-effort driver's version answer is not driver v1's; "
                                         "nothing was started"))
        self.assertEqual((start_inputs(p), p.saved()), ([], None))
        for n, answer in enumerate((good, dict(good, driver='a' * 40, records=['openwiz:records v1',
                                                                             'openwiz:records v999'])), 7):
            self.assertEqual(p.host('start', REPO, n, 'claude', 'claude-opus-5-5', '--row', 'Builder', FAKE_VERSION=json.dumps(answer))[0],
                             0, answer)
        self.assertEqual([given['effort'] for _, given in start_inputs(p)], ['medium', 'medium'])



class SelectedRow(unittest.TestCase):

    def project(self):
        p = Project(self, hosts=())
        effort_drivers(p, **{'takes-effort': 'takes'})
        serve(p, (EFFORT / 'cross-family.md').read_text() + FLEET_MD[len('# Fleet settings\n'):])
        return p

    def picked(self, p, start):
        r = subprocess.run([sys.executable, '-I', str(HERE / 'ops-starts.py'), 'host', '--repo', REPO, start],
                           cwd=p.dir / 'repo', env=p.env, capture_output=True, text=True, timeout=60)
        return r.returncode, r.stdout.strip(), r.stderr.strip()

    def test_each_start_sends_the_effort_of_the_row_its_selector_picked(self):
        p = self.project()
        cases = [('fleet_thread', 'launch-fleet', 'claude claude-opus-5-5 Orchestrator', 'high'),
                 ('builder', 'build-ticket', 'claude claude-opus-5-5 Builder', 'medium'),
                 ('small_builder', 'build-ticket', 'codex gpt-6.2-sol Small builder', 'low'),
                 ('review_of_gpt_built', 'review-ticket', 'claude claude-opus-5-5 Builder', 'medium'),
                 ('review_of_claude_built', 'review-ticket', 'codex gpt-6.2-sol Reviewer', 'medium'),
                 ('fix_round_for_gpt_builder', 'build-ticket', 'codex gpt-6.2-sol Reviewer', 'medium'),
                 ('fix_round_for_claude_builder', 'build-ticket', 'claude claude-opus-5-5 Fixer', 'medium')]
        for n, (start, skill, line, effort) in enumerate(cases, 20):
            with self.subTest(start):
                self.assertEqual(self.picked(p, start), (0, line, ''))
                harness, model, row = line.split(' ', 2)
                code, out, err = p.host('start', REPO, n, harness, model, skill, '--row', row)
                self.assertEqual((code, out.endswith(' %s effort' % effort), err), (0, True, ''), out)
                self.assertEqual(start_inputs(p)[-1][1], {'repository': REPO, 'ticket': n, 'skill': skill,
                                                          'harness': harness, 'model': model, 'effort': effort})
        self.assertEqual(len(start_inputs(p)), len(cases))

    def test_a_start_not_tied_to_one_row_starts_nothing(self):
        p = self.project()
        refusals = {
            ('claude', 'claude-opus-5-5', 'review-ticket'): ROWLESS,
            ('codex', 'gpt-6.2-sol', 'build-ticket'): ROWLESS,
            ('claude', 'claude-opus-5-5', 'launch-fleet'): ROWLESS,
            ('codex', 'gpt-6.2-sol', 'launch-fleet', '--row', 'Orchestrator'):
                "refused: the Models table's Orchestrator row does not start codex gpt-6.2-sol",
            ('claude', 'claude-opus-5-5', 'review-ticket', '--row', 'Orchestrator'):
                "refused: --row Orchestrator is not one of the reviewer role's Models rows: Builder, Small builder, "
                "Fixer, Reviewer",
            ('claude', 'claude-opus-5-5', 'launch-fleet', '--row', 'Builder'):
                "refused: --row Builder is not one of the orchestrator role's Models rows: Orchestrator",
        }
        for n, (args, line) in enumerate(refusals.items(), 30):
            with self.subTest(args):
                self.assertEqual(p.host('start', REPO, n, *args), (1, line, ''))
        self.assertEqual((p.calls(), p.saved()), ([], None))

    def antigravity_fleet(self):
        return (
            '# Fleet settings\n\n'
            '## Models\n\n'
            '| Role | Harness | Model | Effort | `room-cli thread spawn` flags |\n'
            '| --- | --- | --- | --- | --- |\n'
            '| Orchestrator | Claude Code | Opus 5.5 | High | '
            '`--provider claude-code --model claude-opus-5-5 --reasoning-level high` |\n'
            '| Builder | Claude Code | Opus 5.5 | Medium | '
            '`--provider claude-code --model claude-opus-5-5 --reasoning-level medium` |\n'
            '| Reviewer | Codex | Sol 6.2 | Medium | '
            '`--provider codex --model gpt-6.2-sol --reasoning-level medium` |\n'
            '| Small builder | follows Builder | | | |\n'
            '| Fixer | follows Builder | | | |\n'
            '| Reviewer fall-back 1 | Antigravity | Gemini 4 Neon | High | '
            '`--provider antigravity --model gemini-4-neon --reasoning-level high` |\n'
            '| Reviewer fall-back 2 | Antigravity | Gemini 4 Flash | Low | '
            '`--provider antigravity --model gemini-4-flash --reasoning-level low` |\n\n'
            '## Roster\n\n'
            '| Name | Kind | Driver | Roles | Writes as |\n'
            '| --- | --- | --- | --- | --- |\n'
            "| Claude Code | harness | takes-effort | builder | syn-owner's App |\n"
            "| Codex | harness | takes-effort | reviewer | syn-owner's App |\n"
            "| Antigravity | harness | takes-effort | reviewer | syn-owner's App |\n"
        )

    def test_antigravity_roster_entry_admits_configured_driver_review(self):
        fleet = self.antigravity_fleet()
        primary_neon = fleet.replace(
            '| Reviewer | Codex | Sol 6.2 | Medium | '
            '`--provider codex --model gpt-6.2-sol --reasoning-level medium` |',
            '| Reviewer | Antigravity | Gemini 4 Neon | High | '
            '`--provider antigravity --model gemini-4-neon --reasoning-level high` |',
            1,
        )
        p = Project(self, hosts=())
        effort_drivers(p, **{'takes-effort': 'takes'})
        serve(p, primary_neon + FLEET_MD[len('# Fleet settings\n'):])
        self.assertEqual(
            p.host('start', REPO, 43, 'antigravity', 'gemini-4-neon', 'review-ticket', '--row', 'Reviewer'),
            (0, 'started #43 on takes-effort as Antigravity via syn-owner, Gemini 4 Neon high effort', ''),
        )

        serve(p, primary_neon.replace('| Antigravity | harness |', '| antigravity | harness |', 1)
              + FLEET_MD[len('# Fleet settings\n'):])
        self.assertEqual(
            p.host('start', REPO, 44, 'antigravity', 'gemini-4-neon', 'review-ticket', '--row', 'Reviewer'),
            (0, 'started #44 on takes-effort as antigravity via syn-owner, Gemini 4 Neon high effort', ''),
        )

        no_antigravity = primary_neon.replace("| Antigravity | harness | takes-effort | reviewer | syn-owner's App |\n", '')
        serve(p, no_antigravity + FLEET_MD[len('# Fleet settings\n'):])
        self.assertEqual(
            p.host('start', REPO, 45, 'antigravity', 'gemini-4-neon', 'review-ticket', '--row', 'Reviewer'),
            (1, 'roster: no entry may take the reviewer role with Antigravity', ''),
        )

    def test_reviewer_fallback_rows_admit_driver_reviews_and_refuse_invalid_rows(self):
        fleet = self.antigravity_fleet()
        p = Project(self, hosts=())
        effort_drivers(p, **{'takes-effort': 'takes'})
        serve(p, fleet + FLEET_MD[len('# Fleet settings\n'):])

        self.assertEqual(
            p.host('start', REPO, 41, 'antigravity', 'gemini-4-neon', 'review-ticket', '--row', 'Reviewer fall-back 1'),
            (0, 'started #41 on takes-effort as Antigravity via syn-owner, Gemini 4 Neon high effort', ''),
        )
        self.assertEqual(
            p.host('start', REPO, 42, 'antigravity', 'gemini-4-flash', 'review-ticket', '--row', 'Reviewer fall-back 2'),
            (0, 'started #42 on takes-effort as Antigravity via syn-owner, Gemini 4 Flash low effort', ''),
        )
        self.assertEqual(start_inputs(p), [
            ('takes-effort', {'repository': REPO, 'ticket': 41, 'skill': 'review-ticket',
                              'harness': 'antigravity', 'model': 'gemini-4-neon', 'effort': 'high'}),
            ('takes-effort', {'repository': REPO, 'ticket': 42, 'skill': 'review-ticket',
                              'harness': 'antigravity', 'model': 'gemini-4-flash', 'effort': 'low'}),
        ])

        order = subprocess.run(
            [sys.executable, '-I', str(HERE / 'ops-starts.py'), 'reviewer-order', '--repo', REPO,
             '--host', '--built', 'claude', '--refused', 'codex'],
            cwd=p.dir / 'repo', env=p.env, capture_output=True, text=True, timeout=60,
        )
        self.assertEqual((order.returncode, order.stdout.splitlines(), order.stderr), (0, [
            'antigravity gemini-4-neon Reviewer fall-back 1',
            'antigravity gemini-4-flash Reviewer fall-back 2',
        ], ''))

        self.assertEqual(
            p.host('start', REPO, 46, 'antigravity', 'gemini-4-neon', 'build-ticket', '--row', 'Reviewer fall-back 1'),
            (1, "refused: --row Reviewer fall-back 1 is not one of the builder role's Models rows: "
                'Builder, Small builder, Fixer, Reviewer', ''),
        )
        self.assertEqual(
            p.host('start', REPO, 47, 'antigravity', 'gemini-4-neon', 'launch-fleet', '--row', 'Reviewer fall-back 1'),
            (1, "refused: --row Reviewer fall-back 1 is not one of the orchestrator role's Models rows: "
                'Orchestrator', ''),
        )
        self.assertEqual(
            p.host('start', REPO, 48, 'antigravity', 'gemini-4-neon', 'review-ticket', '--row', 'Reviewer fall-back 0')[0],
            2,
        )
        self.assertEqual(
            p.host('start', REPO, 49, 'antigravity', 'gemini-4-neon', 'review-ticket', '--row', 'Reviewer fall-back 3'),
            (1, "refused: the Models table's Reviewer fall-back 3 row does not start antigravity gemini-4-neon", ''),
        )

        broken_cases = (
            ('fallback follows builder', fleet.replace(
                '| Reviewer fall-back 1 | Antigravity | Gemini 4 Neon | High | '
                '`--provider antigravity --model gemini-4-neon --reasoning-level high` |',
                '| Reviewer fall-back 1 | follows Builder | | | |', 1), 'Reviewer fall-back 1'),
            ('skipped fallback index', fleet.replace(
                '| Reviewer fall-back 1 | Antigravity | Gemini 4 Neon | High | '
                '`--provider antigravity --model gemini-4-neon --reasoning-level high` |\n',
                '', 1), 'Reviewer fall-back 2'),
            ('duplicate fallback row', fleet.replace(
                '| Reviewer fall-back 2 | Antigravity | Gemini 4 Flash | Low | '
                '`--provider antigravity --model gemini-4-flash --reasoning-level low` |',
                '| Reviewer fall-back 1 | Antigravity | Gemini 4 Neon | High | '
                '`--provider antigravity --model gemini-4-neon --reasoning-level high` |', 1), 'Reviewer fall-back 1'),
        )
        for n, (name, broken, row_name) in enumerate(broken_cases, 50):
            with self.subTest(name):
                serve(p, broken + FLEET_MD[len('# Fleet settings\n'):])
                model = 'gemini-4-flash' if row_name == 'Reviewer fall-back 2' else 'gemini-4-neon'
                self.assertEqual(
                    p.host('start', REPO, n, 'antigravity', model, 'review-ticket', '--row', row_name),
                    (1, f"refused: the Models table's {row_name} row does not start antigravity {model}", ''),
                )
        self.assertEqual(len(start_inputs(p)), 2)


SETTINGS_DRIVER = r'''#!/usr/bin/env python3
import json
import os
import sys

host = os.environ['FAKE_DRIVER_HOST']
command = sys.argv[1] if len(sys.argv) > 1 else ''
given = sys.stdin.read() if command in ('start', 'wake', 'stop') else ''
watch = os.environ.get('FAKE_PROFILE_VARS', '').split(',')
env_seen = {k: os.environ[k] for k in watch if k and k in os.environ}
with open(os.environ['FAKE_DRIVER_LOG'], 'a', encoding='utf-8') as log:
    log.write(json.dumps({
        'host': host,
        'command': command,
        'input': json.loads(given) if given else None,
        'profile_env': env_seen,
        'account_env': {k: v for k, v in os.environ.items() if 'ACCOUNT' in k.upper()},
    }) + '\n')
if command == 'version':
    print(json.dumps({'driver': host, 'records': ['openwiz:records v1'], 'can': ['start', 'wake', 'stop', 'effort']}))
elif command == 'start':
    print(json.dumps({'run': '%s-run-%d' % (host, json.loads(given)['ticket'])}))
elif command == 'wake':
    print(json.dumps({'run': json.loads(given)['run'], 'woke': True}))
elif command == 'stop':
    print(json.dumps({'run': json.loads(given)['run'], 'stopped': True}))
else:
    print(json.dumps({'error': 'unknown command', 'next': 'run version, start, wake or stop'}))
    sys.exit(1)
'''


SETTINGS_OPENWIZ = r'''#!/usr/bin/env python3
import json
import os
import sys

with open(os.environ['FAKE_OPENWIZ_LOG'], 'a', encoding='utf-8') as log:
    log.write(json.dumps(sys.argv[1:]) + '\n')
spec = json.loads(open(os.environ['FAKE_OPENWIZ_SPEC'], encoding='utf-8').read())
sys.stdout.write(spec.get('stdout', ''))
sys.stderr.write(spec.get('stderr', ''))
sys.exit(spec.get('exit', 0))
'''


class Settings(unittest.TestCase):
    def sample_settings(self, version=3):
        return {
            'schema': 'openwiz.settings.v1',
            'roles': {
                'orchestrator': {
                    'harness': 'claude-code',
                    'model': 'claude-opus-5-5',
                    'effort': 'high',
                    'account': 'work',
                    'fallback': [],
                },
                'builder': {
                    'harness': 'claude-code',
                    'model': 'claude-opus-5-5',
                    'effort': 'medium',
                    'account': 'work',
                    'fallback': [],
                },
                'fixer': 'follows builder',
                'reviewer': {
                    'harness': 'codex',
                    'model': 'gpt-6.2-sol',
                    'effort': 'medium',
                    'account': 'codex-work',
                    'fallback': [],
                },
                'small_builder': 'follows builder',
            },
            'accounts': {
                'work': {
                    'harness': 'claude-code',
                    'host': 'local',
                    'reserved': False,
                    'profile': {'variable': 'CLAUDE_CONFIG_DIR', 'folder': '~/.claude-work'},
                },
                'personal': {
                    'harness': 'claude-code',
                    'host': 'local',
                    'reserved': False,
                    'profile': {'variable': 'CLAUDE_CONFIG_DIR', 'folder': '~/.claude-personal'},
                },
                'codex-work': {
                    'harness': 'codex',
                    'host': 'local',
                    'reserved': False,
                },
                'family': {
                    'harness': 'claude-code',
                    'host': 'local',
                    'reserved': True,
                    'profile': {'variable': 'CLAUDE_CONFIG_DIR', 'folder': '~/.claude-family'},
                },
            },
            'hosts': {
                'home': {'orchestrator': 'local', 'builder': 'local', 'reviewer': 'local'},
                'overflow': None,
                'max_agents': None,
                'projects': {},
            },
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
                    'hosts': {'home': {'orchestrator': 'local', 'builder': 'local', 'reviewer': 'local'}, 'overflow': None, 'max_agents': None, 'projects': {}},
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

    def project(self, hosts=('local', 'cloudroom')):
        p = Project(self, hosts=())
        p.home = p.dir / 'syn-home'
        p.home.mkdir()
        driver_script = p.dir / 'settings-driver.py'
        driver_script.write_text(SETTINGS_DRIVER, encoding='utf-8')
        for host in hosts:
            folder = p.dir / 'adapters' / host
            folder.mkdir(parents=True)
            (folder / 'driver').write_text('#!/bin/sh\nFAKE_DRIVER_HOST=%s exec "%s" -I "%s" "$@"\n'
                                           % (host, sys.executable, driver_script), encoding='utf-8')
            (folder / 'driver').chmod(0o755)
        p.openwiz_log = p.dir / 'openwiz.log'
        p.openwiz_spec = p.dir / 'openwiz-spec.json'
        (p.dir / 'openwiz.py').write_text(SETTINGS_OPENWIZ, encoding='utf-8')
        openwiz_bin = p.dir / 'bin' / 'openwiz'
        openwiz_bin.write_text('#!/bin/sh\nexec "%s" -I "%s" "$@"\n' % (sys.executable, p.dir / 'openwiz.py'),
                               encoding='utf-8')
        openwiz_bin.chmod(0o755)
        p.env.update(
            HOME=str(p.home),
            FAKE_OPENWIZ_LOG=str(p.openwiz_log),
            FAKE_OPENWIZ_SPEC=str(p.openwiz_spec),
            FAKE_PROFILE_VARS='CLAUDE_CONFIG_DIR,CODEX_HOME',
        )
        p.env.pop('CLAUDE_CONFIG_DIR', None)
        p.env.pop('CODEX_HOME', None)
        return p

    def set_reply(self, p, payload, code=0):
        p.openwiz_spec.write_text(json.dumps({'stdout': json.dumps(payload) + '\n', 'exit': code}), encoding='utf-8')

    def openwiz_calls(self, p):
        if not p.openwiz_log.exists():
            return []
        return [json.loads(line) for line in p.openwiz_log.read_text(encoding='utf-8').splitlines()]

    def test_start_reads_settings_once_sets_only_profile_var_and_prints_version(self):
        p = self.project()
        locked = p.home / '.claude-work'
        locked.mkdir()
        locked.chmod(0o000)
        self.addCleanup(locked.chmod, 0o700)
        self.set_reply(p, {'schema': 'openwiz.settings-cli.v1', 'kind': 'show', 'settings': self.sample_settings(3)})

        code, out, err = p.host('start', REPO, 7, 'codex', 'ignored-model')
        self.assertEqual((code, err), (0, ''))
        self.assertEqual(out.splitlines(), ['started #7 on local', 'settings: v3'])
        self.assertEqual(self.openwiz_calls(p), [['settings', 'show', '--json']])
        starts = [c for c in p.calls() if c['command'] == 'start']
        self.assertEqual(len(starts), 1)
        self.assertEqual(starts[0]['input'], {
            'repository': REPO,
            'ticket': 7,
            'skill': 'build-ticket',
            'harness': 'claude',
            'model': 'claude-opus-5-5',
            'effort': 'medium',
        })
        self.assertEqual(starts[0]['profile_env'], {'CLAUDE_CONFIG_DIR': str(locked)})
        self.assertEqual(starts[0]['account_env'], {})
        self.assertEqual(p.saved(), {
            'repo': REPO,
            'runs': {
                '7': {
                    'host': 'local',
                    'run': 'local-run-7',
                    'settings': 3,
                    'profile': {'variable': 'CLAUDE_CONFIG_DIR', 'folder': '~/.claude-work'},
                }
            },
        })

    def test_roles_without_profile_and_follows_builder_start_cleanly(self):
        p = self.project()
        self.set_reply(p, {'schema': 'openwiz.settings-cli.v1', 'kind': 'show', 'settings': self.sample_settings(3)})

        code, out, err = p.host('start', REPO, 8, 'claude', 'ignored', 'review-ticket')
        self.assertEqual((code, err), (0, ''))
        self.assertEqual(out.splitlines(), ['started #8 on local', 'settings: v3'])
        starts = [c for c in p.calls() if c['command'] == 'start']
        self.assertEqual(len(starts), 1)
        self.assertEqual(starts[0]['input'], {
            'repository': REPO,
            'ticket': 8,
            'skill': 'review-ticket',
            'harness': 'codex',
            'model': 'gpt-6.2-sol',
            'effort': 'medium',
        })
        self.assertEqual(starts[0]['profile_env'], {})

        code, out, err = p.host('start', REPO, 9, 'codex', 'ignored', 'build-ticket', '--row', 'Fixer')
        self.assertEqual((code, err), (0, ''))
        self.assertEqual(out.splitlines(), ['started #9 on local', 'settings: v3'])
        starts = [c for c in p.calls() if c['command'] == 'start']
        self.assertEqual(len(starts), 2)
        self.assertEqual(starts[1]['input']['harness'], 'claude')
        self.assertEqual(starts[1]['input']['model'], 'claude-opus-5-5')
        self.assertEqual(starts[1]['profile_env'], {'CLAUDE_CONFIG_DIR': str(p.home / '.claude-work')})

    def test_settings_change_between_start_and_wake_keeps_recorded_choice_and_never_rereads(self):
        p = self.project()
        self.set_reply(p, {'schema': 'openwiz.settings-cli.v1', 'kind': 'show', 'settings': self.sample_settings(3)})
        code, out, err = p.host('start', REPO, 7, 'codex', 'ignored')
        self.assertEqual((code, err), (0, ''))
        self.assertEqual(self.openwiz_calls(p), [['settings', 'show', '--json']])

        changed = self.sample_settings(4)
        changed['roles']['builder']['account'] = 'personal'
        changed['roles']['builder']['model'] = 'claude-sonnet-5-5'
        changed['roles']['builder']['effort'] = 'high'
        self.set_reply(p, {'schema': 'openwiz.settings-cli.v1', 'kind': 'show', 'settings': changed})

        code, out, err = p.host('wake', REPO, 7)
        self.assertEqual((code, out, err), (0, 'woke #7 on local', ''))
        self.assertEqual(self.openwiz_calls(p), [['settings', 'show', '--json']])
        wakes = [c for c in p.calls() if c['command'] == 'wake']
        self.assertEqual(len(wakes), 1)
        self.assertEqual(wakes[0]['input'], {'run': 'local-run-7'})
        self.assertEqual(wakes[0]['profile_env'], {'CLAUDE_CONFIG_DIR': str(p.home / '.claude-work')})

        self.set_reply(p, {'schema': 'openwiz.cli-error.v1', 'code': 'read_failed', 'message': 'broken'}, code=1)
        self.assertEqual(p.host('wake', REPO, 7), (0, 'woke #7 on local', ''))
        self.assertEqual(self.openwiz_calls(p), [['settings', 'show', '--json']])

    def test_reserved_account_is_refused_naming_the_setting_and_starts_nothing(self):
        p = self.project()
        doc = self.sample_settings(3)
        doc['roles']['builder']['account'] = 'family'
        self.set_reply(p, {'schema': 'openwiz.settings-cli.v1', 'kind': 'show', 'settings': doc})

        code, out, err = p.host('start', REPO, 7, 'claude', 'claude-opus-5-5')
        self.assertEqual((code, err), (1, ''))
        self.assertTrue(out.startswith('refused: '), out)
        self.assertIn('roles.builder.account', out)
        self.assertIn('accounts.family.reserved', out)
        self.assertEqual((p.calls(), p.saved()), ([], None))

    def test_missing_settings_falls_back_to_models_or_roster_and_broken_settings_fails_closed(self):
        p = self.project()
        self.set_reply(p, {'schema': 'openwiz.settings-cli.v1', 'kind': 'missing'}, code=3)
        code, out, err = p.host('start', REPO, 7, 'claude', 'claude-opus-5-5')
        self.assertEqual((code, out, err), (0, 'started #7 on local', ''))
        self.assertEqual(p.saved(), {'repo': REPO, 'runs': {'7': {'host': 'local', 'run': 'local-run-7'}}})

        self.set_reply(p, {'schema': 'openwiz.cli-error.v1', 'code': 'read_failed', 'message': 'corrupt'}, code=1)
        code, out, err = p.host('start', REPO, 8, 'claude', 'claude-opus-5-5')
        self.assertEqual((code, out), (2, ''))
        self.assertIn('host.py:', err)
        self.assertNotIn('8', p.saved()['runs'])


if __name__ == '__main__':
    unittest.main()
