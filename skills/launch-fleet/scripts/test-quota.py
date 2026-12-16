import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / 'quota.py'
FLEET = HERE / 'fleet.sh'
FIXTURES = HERE / 'fixtures'
BUILDERS_MD = HERE.parent / 'references' / 'builders.md'
NOW = 1795550400
WAKE_NOW = 1793534400  # 2026-11-01T12:00:00Z, matching fixtures/check.json


def run_cli(text, extra=()):
    return subprocess.run(
        [sys.executable, '-I', str(SCRIPT), 'check', '--now', str(NOW), *extra],
        input=text,
        text=True,
        capture_output=True,
        check=False,
    )


class QuotaCheckTest(unittest.TestCase):
    def test_individual_quota_reached_without_reset(self):
        r = run_cli('Error: Individual quota reached\n')
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stdout.strip(), 'launch-fleet: start not tried: quota')
        self.assertEqual(r.stderr, '')

    def test_individual_quota_reached_with_utc_reset(self):
        r = run_cli('Individual quota reached. Resets at 2026-11-24T22:00:00Z.\n')
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stdout.strip(), 'launch-fleet: start not tried: quota, resets 2026-11-24T22:00:00Z')

    def test_iso_offset_normalized_to_utc(self):
        r = run_cli('Individual quota reached; resets 2026-11-24T17:00:00-05:00\n')
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stdout.strip(), 'launch-fleet: start not tried: quota, resets 2026-11-24T22:00:00Z')

    def test_relative_reset_duration(self):
        r = run_cli('Individual quota reached. Resets in 1h 30m.\n')
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stdout.strip(), 'launch-fleet: start not tried: quota, resets 2026-11-24T21:30:00Z')

    def test_claude_usage_limit_with_reset(self):
        r = run_cli("You've hit your limit · resets 2026-11-24T23:15:00Z\n")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stdout.strip(), 'launch-fleet: start not tried: quota, resets 2026-11-24T23:15:00Z')

    def test_quota_exceeded_relative_minutes(self):
        # catches: provider-qualified model quota with relative reset fails to compute UTC reset
        r = run_cli('Gemini model quota exceeded. Try again in 45m.\n')
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stdout.strip(), 'launch-fleet: start not tried: quota, resets 2026-11-24T20:45:00Z')

    def test_provider_specific_model_usage_limits_match(self):
        # catches: tightening the quota guard drops real provider model usage-limit errors
        cases = (
            ('Claude usage limit reached. Resets at 2026-11-24T22:00:00Z.\n',
             'launch-fleet: start not tried: quota, resets 2026-11-24T22:00:00Z'),
            ('Codex usage limit reached. Try again in 45m.\n',
             'launch-fleet: start not tried: quota, resets 2026-11-24T20:45:00Z'),
            ('OpenAI API quota exceeded. Try again in 30m.\n',
             'launch-fleet: start not tried: quota, resets 2026-11-24T20:30:00Z'),
            ('Anthropic plan usage limit reached. Resets at 2026-11-25T00:00:00Z.\n',
             'launch-fleet: start not tried: quota, resets 2026-11-25T00:00:00Z'),
            ('Antigravity model quota reached. Resets in 2h.\n',
             'launch-fleet: start not tried: quota, resets 2026-11-24T22:00:00Z'),
            ('Model usage limit reached. Resets in 1h.\n',
             'launch-fleet: start not tried: quota, resets 2026-11-24T21:00:00Z'),
            ('Token quota exceeded. Try again in 15m.\n',
             'launch-fleet: start not tried: quota, resets 2026-11-24T20:15:00Z'),
            ("You've hit your usage limit. Try again in 45m.\n",
             'launch-fleet: start not tried: quota, resets 2026-11-24T20:45:00Z'),
        )
        for text, expected in cases:
            with self.subTest(text=text.strip()):
                r = run_cli(text)
                self.assertEqual(r.returncode, 1)
                self.assertEqual(r.stdout.strip(), expected)
                self.assertEqual(r.stderr, '')

    def test_non_model_resource_quotas_fail_closed(self):
        # catches: generic quota match treats provider resource and unqualified quota errors as model usage limits
        non_model = (
            'Provider error: storage quota exceeded. Try again in 24h.\n',
            'Disk quota exceeded\n',
            'Quota exceeded. Try again in 45m.\n',
            'Provider error: storage usage limit reached. Try again in 24h.\n',
            'Sandbox memory quota reached. Try again in 1h.\n',
            'CloudRoom workspace quota exceeded. Resets in 24h.\n',
            'GitHub API rate limit exceeded. Resets at 2026-11-25T00:00:00Z.\n',
            "You've hit your storage limit. Try again in 24h.\n",
            'Usage limit reached. Try again in 30m.\n',
        )
        for text in non_model:
            with self.subTest(text=text.strip()):
                r = run_cli(text)
                self.assertEqual(r.returncode, 0)
                self.assertEqual(r.stdout.strip(), 'ok')
                self.assertEqual(r.stderr, '')

    def test_malformed_reset_omits_reset_time(self):
        r = run_cli('Individual quota reached. Resets at 2026-99-99T99:99:99Z\n')
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stdout.strip(), 'launch-fleet: start not tried: quota')

    def test_normal_output_passes(self):
        r = run_cli('Running cargo test --workspace\nall 42 tests passed\n')
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout.strip(), 'ok')
        self.assertEqual(r.stderr, '')

    def test_empty_output_passes(self):
        r = run_cli('')
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout.strip(), 'ok')

    def test_private_identifiers_never_echoed(self):
        r = run_cli('thread THREADSECRET hit Individual quota reached with token TOKENSECRET\n')
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stdout.strip(), 'launch-fleet: start not tried: quota')
        self.assertNotIn('THREADSECRET', r.stdout + r.stderr)
        self.assertNotIn('TOKENSECRET', r.stdout + r.stderr)

    def test_compact_relative_duration_and_fractional_iso(self):
        r = run_cli('Individual quota reached. Resets in 1h30m.\n')
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stdout.strip(), 'launch-fleet: start not tried: quota, resets 2026-11-24T21:30:00Z')
        r = run_cli('Individual quota reached. Resets at 2026-11-24T22:00:00.000Z.\n')
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stdout.strip(), 'launch-fleet: start not tried: quota, resets 2026-11-24T22:00:00Z')

    def test_missing_file_exits_two_and_overflow_omits_reset(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = run_cli('', extra=('--file', str(Path(tmp) / 'missing.txt')))
        self.assertEqual(r.returncode, 2)
        self.assertEqual(r.stdout, '')
        r = run_cli('Individual quota reached. Resets in 9999999999999999999d.\n')
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stdout.strip(), 'launch-fleet: start not tried: quota')


class QuotaRetirementTest(unittest.TestCase):
    def retire(self, error, state, *flags):
        with tempfile.TemporaryDirectory() as tmp:
            room = Path(tmp) / 'room-cli'
            calls = Path(tmp) / 'calls'
            room.write_text(
                '#!/bin/sh\n'
                'printf "%s\\n" "$*" >> "$CALLS"\n'
                '[ "$ARCHIVE_STATE" != refused ] || exit 1\n'
                'if [ "$ARCHIVE_STATE" = local ]; then\n'
                '  printf \'{"ok":true,"threadId":"thr_syn-70","archivedThreadIds":["thr_syn-70"]}\\n\'\n'
                '  exit 0\n'
                'fi\n'
                'printf \'{"id":"thr_syn-70","state":"%s"}\\n\' "$ARCHIVE_STATE"\n',
                encoding='utf-8',
            )
            room.chmod(0o700)
            result = subprocess.run(
                [sys.executable, '-I', str(SCRIPT), 'retire', 'thr_syn-70', *flags],
                input=error, text=True, capture_output=True,
                env={**os.environ, 'PATH': f'{tmp}:{os.environ["PATH"]}', 'CALLS': str(calls),
                     'ARCHIVE_STATE': state, 'LAUNCH_FLEET_NOW': str(NOW + 1800)},
                check=False,
            )
            return result, calls.read_text(encoding='utf-8').splitlines() if calls.exists() else []

    def test_quota_record_requires_confirmed_archive(self):
        for state in ('refused', 'queued', 'archived', 'local'):
            with self.subTest(state=state):
                result, calls = self.retire('Individual quota reached.', state)
                self.assertEqual(calls, ['thread archive thr_syn-70 --json'])
                if state in ('archived', 'local'):
                    self.assertEqual(result.returncode, 1)
                    self.assertEqual(result.stdout.strip(), 'launch-fleet: start not tried: quota')
                else:
                    self.assertEqual(result.returncode, 2)
                    self.assertEqual(result.stdout, '')
                self.assertNotIn('thr_syn-70', result.stdout + result.stderr)

    def test_relative_reset_uses_the_error_time_or_is_omitted(self):
        error = 'Individual quota reached. Try again in 45m.'
        result, _ = self.retire(error, 'archived', '--now', str(NOW))
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout.strip(), 'launch-fleet: start not tried: quota, resets 2026-11-24T20:45:00Z')
        result, _ = self.retire(error, 'archived')
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout.strip(), 'launch-fleet: start not tried: quota')

    def test_non_quota_failure_is_not_archived(self):
        result, calls = self.retire('Disk quota exceeded', 'archived')
        self.assertEqual(result.returncode, 0)
        self.assertEqual(calls, [])

    def test_storage_quota_error_is_not_archived_or_recorded(self):
        # catches: generic quota match archives the builder and emits a quota reset record on storage quota errors
        for text in (
            'Provider error: storage quota exceeded. Try again in 24h.',
            'Quota exceeded. Try again in 45m.',
            'Provider error: storage usage limit reached. Try again in 24h.',
            'CloudRoom workspace quota exceeded. Resets in 24h.',
            "You've hit your storage limit. Try again in 24h.",
        ):
            with self.subTest(text=text):
                result, calls = self.retire(text, 'archived', '--now', str(NOW))
                self.assertEqual(result.returncode, 0)
                self.assertEqual(result.stdout.strip(), 'ok')
                self.assertEqual(result.stderr, '')
                self.assertEqual(calls, [])


SYNTHETIC_ROOM_CLI = """#!{python}
import json
import os
from pathlib import Path
import sys

state_path = Path(os.environ['HOST_STATE'])
calls_path = Path(os.environ['HOST_CALLS'])
with calls_path.open('a', encoding='utf-8') as f:
    f.write(' '.join(sys.argv[1:]) + '\\n')

data = json.loads(state_path.read_text(encoding='utf-8'))
argv = sys.argv[1:]

if argv[:2] == ['thread', 'spawn']:
    is_top = '--top-level' in argv
    is_child = '--parent-self' in argv
    title = argv[argv.index('--title') + 1]
    tid = 'thr_syn-70'
    data['threads'][tid] = {{
        'id': tid,
        'title': title,
        'parent': None if is_top else 'thr_syn-parent',
        'state': 'errored',
        'archivedAt': None,
        'output': data['next_error'],
        'reportSentToParent': bool(is_child and not is_top),
    }}
    state_path.write_text(json.dumps(data), encoding='utf-8')
    print(json.dumps({{'id': tid, 'parent': data['threads'][tid]['parent']}}))
    sys.exit(0)

if argv[:2] == ['thread', 'list']:
    if '--include-hidden' in argv:
        sys.exit(2)
    print(json.dumps({{'children': list(data['threads'].values())}}))
    sys.exit(0)

if argv[:2] == ['thread', 'show']:
    tid = argv[2]
    row = data['threads'].get(tid)
    if not row:
        sys.exit(1)
    print(json.dumps({{'id': row['id'], 'parent': row['parent'], 'state': row['state']}}))
    sys.exit(0)

if argv[:2] == ['thread', 'output']:
    tid = argv[2]
    row = data['threads'].get(tid)
    if not row:
        sys.exit(1)
    print(row['output'])
    sys.exit(0)

if argv[:2] == ['thread', 'archive']:
    tid = argv[2]
    mode = os.environ.get('ARCHIVE_STATE', 'archived')
    if mode == 'refused':
        sys.exit(1)
    row = data['threads'][tid]
    if mode == 'archived':
        row['state'] = 'archived'
        row['archivedAt'] = '2026-11-01T12:00:00Z'
    state_path.write_text(json.dumps(data), encoding='utf-8')
    print(json.dumps({{'id': tid, 'state': mode}}))
    sys.exit(0)

sys.exit(1)
"""


class QuotaLifecycleSyntheticHostTest(unittest.TestCase):
    def _setup_world(self, tmp, next_error):
        root = Path(tmp)
        bindir = root / 'bin'
        bindir.mkdir()
        gh = bindir / 'gh'
        gh.write_text(f'#!/bin/sh\nexec "{sys.executable}" -I "{FIXTURES / "gh.py"}" "$@"\n', encoding='utf-8')
        gh.chmod(0o700)
        room = bindir / 'room-cli'
        room.write_text(SYNTHETIC_ROOM_CLI.format(python=sys.executable), encoding='utf-8')
        room.chmod(0o700)

        world = json.loads((FIXTURES / 'check.json').read_text(encoding='utf-8'))
        world['private'] = False
        world['issues'] = [i for i in world['issues'] if i['number'] != 70]
        world['issues'].append({
            'number': 70,
            'title': 'Fix the broken link in the widget docs',
            'state': 'OPEN',
            'parent': None,
            'labels': ['ready-for-agent'],
            'blockedBy': [],
            'updatedAt': '2026-11-01T10:00:00Z',
            'body': 'Size: S\n\n## Owned paths\n\n- `docs/widget.md`\n\n**Relies on:** nothing\n',
            'comments': [
                {'id': 7001, 'at': '2026-11-01T10:00:00Z',
                 'body': '**Approved on its own by synthetic-owner, 2026-11-01:** go'},
                {'id': 7003, 'at': '2026-11-01T11:11:00Z',
                 'body': 'launch-fleet: starting'},
            ],
        })
        world_path = root / 'world.json'
        world_path.write_text(json.dumps(world), encoding='utf-8')
        host_state = root / 'host.json'
        host_state.write_text(json.dumps({'threads': {}, 'next_error': next_error}), encoding='utf-8')
        host_calls = root / 'host.calls'
        routes_path = root / 'routes.json'
        routes_path.write_text(json.dumps({'repo': 'synthetic-owner/synthetic-repo', 'threads': {}}), encoding='utf-8')
        return root, bindir, world_path, host_state, host_calls, routes_path

    def _env(self, root, bindir, world_path, host_state, host_calls, routes_path, now, tag, archive_state='archived'):
        return {
            'PATH': f'{bindir}:/usr/local/bin:/usr/bin:/bin',
            'HOME': str(root),
            'GH_REPO': 'synthetic-owner/synthetic-repo',
            'OPENWIZ_STATE_DIR': str(root / 'no-inst'),
            'FAKE_GH_WORLD': str(world_path),
            'FAKE_GH_LOG': str(root / f'gh-{tag}.log'),
            'LAUNCH_FLEET_STATE': str(routes_path),
            'LAUNCH_FLEET_NOW': str(now),
            'LAUNCH_FLEET_CACHE': str(root / f'cache-{tag}'),
            'LAUNCH_FLEET_REVISION': str(FIXTURES / 'revision.sh'),
            'HOST_STATE': str(host_state),
            'HOST_CALLS': str(host_calls),
            'ARCHIVE_STATE': archive_state,
        }

    def _edit_claim(self, world_path, comment_id, body, edited_at):
        world = json.loads(world_path.read_text(encoding='utf-8'))
        for issue in world['issues']:
            if issue['number'] == 70:
                for comment in issue['comments']:
                    if comment['id'] == comment_id:
                        comment['body'] = body
                        comment['edited'] = edited_at
        world_path.write_text(json.dumps(world), encoding='utf-8')

    def _run_lifecycle(self, spawn_flags, error_text, archive_state='archived'):
        with tempfile.TemporaryDirectory() as tmp:
            root, bindir, world_path, host_state, host_calls, routes_path = self._setup_world(tmp, error_text)
            start_at = WAKE_NOW - 2940  # 11:11:00Z
            error_at = WAKE_NOW - 1800  # 11:30:00Z

            # 1. Claim admission via fleet.sh
            claim = subprocess.run(
                ['/bin/sh', str(FLEET), 'claim', '70', '7003'],
                env=self._env(root, bindir, world_path, host_state, host_calls, routes_path, start_at, 'claim'),
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(claim.returncode, 0, claim.stderr)
            self.assertEqual(claim.stdout.strip(), 'go #70')

            # 2. Spawn builder on synthetic CloudRoom host and save private routes before editing claim to started
            env_start = self._env(root, bindir, world_path, host_state, host_calls, routes_path, start_at, 'spawn')
            spawned = subprocess.run(
                [str(bindir / 'room-cli'), 'thread', 'spawn', *spawn_flags,
                 '--provider', 'gemini', '--model', 'synthetic-model', '--reasoning-level', 'high',
                 '--title', '#70: Fix the broken link in the widget docs', '--prompt', 'synthetic brief'],
                env=env_start, capture_output=True, text=True, check=True,
            )
            tid = json.loads(spawned.stdout)['id']
            routes = json.loads(routes_path.read_text(encoding='utf-8'))
            routes['threads']['builder:70'] = tid
            routes['threads']['comment:7003'] = tid if '--top-level' in spawn_flags else 'thr_syn-parent'
            routes_path.write_text(json.dumps(routes), encoding='utf-8')
            self._edit_claim(world_path, 7003, 'launch-fleet: started', '2026-11-01T11:11:00Z')

            # 3. 30m branchless check-start wake (always exercised for top-level; also verified for child)
            wake_check = subprocess.run(
                ['/bin/sh', str(FLEET), 'wake', '70'],
                env=self._env(root, bindir, world_path, host_state, host_calls, routes_path, WAKE_NOW, 'check'),
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(wake_check.returncode, 0, wake_check.stderr)

            # 4. Inspect builder via thread show + thread output, then run quota.py retire
            env_retire = self._env(
                root, bindir, world_path, host_state, host_calls, routes_path,
                WAKE_NOW, 'retire', archive_state=archive_state,
            )
            shown_before = json.loads(subprocess.run(
                [str(bindir / 'room-cli'), 'thread', 'show', tid, '--json'],
                env=env_retire, capture_output=True, text=True, check=True,
            ).stdout)
            output = subprocess.run(
                [str(bindir / 'room-cli'), 'thread', 'output', tid, '--all'],
                env=env_retire, capture_output=True, text=True, check=True,
            ).stdout
            retire = subprocess.run(
                [sys.executable, '-I', str(SCRIPT), 'retire', tid, '--now', str(error_at)],
                input=output, env=env_retire, capture_output=True, text=True, check=False,
            )
            shown_after = json.loads(subprocess.run(
                [str(bindir / 'room-cli'), 'thread', 'show', tid, '--json'],
                env=env_retire, capture_output=True, text=True, check=True,
            ).stdout)

            # 5. If retired, edit claim and test quiet-before-reset + retry-at-reset wakes
            wake_before = wake_at = None
            if retire.returncode == 1:
                self._edit_claim(world_path, 7003, retire.stdout.strip(), '2026-11-01T12:00:00Z')
                wake_before = subprocess.run(
                    ['/bin/sh', str(FLEET), 'wake', '70'],
                    env=self._env(root, bindir, world_path, host_state, host_calls, routes_path, WAKE_NOW + 899, 'before'),
                    capture_output=True, text=True, check=False,
                )
                wake_at = subprocess.run(
                    ['/bin/sh', str(FLEET), 'wake', '70'],
                    env=self._env(root, bindir, world_path, host_state, host_calls, routes_path, WAKE_NOW + 900, 'reset'),
                    capture_output=True, text=True, check=False,
                )
            else:
                wake_before = subprocess.run(
                    ['/bin/sh', str(FLEET), 'wake', '70'],
                    env=self._env(root, bindir, world_path, host_state, host_calls, routes_path, WAKE_NOW + 900, 'still-started'),
                    capture_output=True, text=True, check=False,
                )

            host = json.loads(host_state.read_text(encoding='utf-8'))
            calls = host_calls.read_text(encoding='utf-8').splitlines()
            return {
                'wake_check': wake_check.stdout.strip(),
                'shown_before': shown_before,
                'retire': retire,
                'shown_after': shown_after,
                'wake_before': wake_before.stdout.strip(),
                'wake_at': wake_at.stdout.strip() if wake_at else None,
                'host_thread': host['threads'][tid],
                'calls': calls,
            }

    def test_top_level_cloudroom_start_recovers_quota_failure_and_retries_at_reset(self):
        # catches: top-level CloudRoom start has no parent report and stays stuck on started after first-turn quota failure
        res = self._run_lifecycle(['--top-level'], 'Individual quota reached. Try again in 45m.')
        self.assertIsNone(res['shown_before']['parent'])
        self.assertFalse(res['host_thread']['reportSentToParent'])
        self.assertEqual(
            res['wake_check'],
            'check start #70: thread thr_syn-70, no branch 30 minutes after the start; verify the first-turn outcome',
        )
        self.assertEqual(res['retire'].returncode, 1)
        self.assertEqual(res['retire'].stdout.strip(), 'launch-fleet: start not tried: quota, resets 2026-11-01T12:15:00Z')
        self.assertEqual(res['shown_after']['state'], 'archived')
        self.assertEqual(res['wake_before'], '')
        self.assertEqual(
            res['wake_at'],
            'start #70: Fix the broken link in the widget docs (approved on its own; retry after "start not tried: quota, resets 2026-11-01T12:15:00Z")',
        )
        # Verify builders.md documents persistent starter spawn and direct top-level recovery
        text = BUILDERS_MD.read_text(encoding='utf-8')
        spawn_block = re.search(r'```sh\n(.*?)```', text, re.S)
        self.assertIsNotNone(spawn_block)
        self.assertIn('--parent-self --project "$ROOM_PROJECT_ID"', spawn_block.group(1))
        self.assertNotIn('--top-level', spawn_block.group(1))
        outcomes = text.split('### First-turn outcomes', 1)[1].split('**Claude plan-limit restart', 1)[0]
        self.assertIn('--top-level', outcomes)
        checking = text.split('**Checking**', 1)[1].split('\n\n', 1)[0]
        self.assertIn('top-level', checking)

    def test_child_cloudroom_start_recovers_quota_failure_and_retries_at_reset(self):
        # catches: child CloudRoom start fails to retire and retry after a provider model usage limit
        res = self._run_lifecycle(
            ['--parent-self', '--project', 'proj_syn'],
            'Claude usage limit reached. Try again in 45m.',
        )
        self.assertEqual(res['shown_before']['parent'], 'thr_syn-parent')
        self.assertTrue(res['host_thread']['reportSentToParent'])
        self.assertEqual(
            res['wake_check'],
            'check start #70: thread thr_syn-70, no branch 30 minutes after the start; verify the first-turn outcome',
        )
        self.assertEqual(res['retire'].returncode, 1)
        self.assertEqual(res['retire'].stdout.strip(), 'launch-fleet: start not tried: quota, resets 2026-11-01T12:15:00Z')
        self.assertEqual(res['shown_after']['state'], 'archived')
        self.assertEqual(res['wake_before'], '')
        self.assertEqual(
            res['wake_at'],
            'start #70: Fix the broken link in the widget docs (approved on its own; retry after "start not tried: quota, resets 2026-11-01T12:15:00Z")',
        )

    def test_top_level_non_model_storage_quota_is_not_retired_or_retried(self):
        # catches: top-level start with provider storage quota error is misclassified as model quota and archived
        res = self._run_lifecycle(['--top-level'], 'Provider error: storage quota exceeded. Try again in 24h.')
        self.assertEqual(res['retire'].returncode, 0)
        self.assertEqual(res['retire'].stdout.strip(), 'ok')
        self.assertEqual(res['shown_after']['state'], 'errored')
        self.assertFalse(any(c.startswith('thread archive ') for c in res['calls']))
        self.assertEqual(
            res['wake_before'],
            'check start #70: thread thr_syn-70, no branch 30 minutes after the start; verify the first-turn outcome',
        )

    def test_top_level_unconfirmed_archive_keeps_claim_started(self):
        # catches: unconfirmed archive on top-level quota failure edits the claim and causes premature retry
        res = self._run_lifecycle(
            ['--top-level'],
            'Individual quota reached. Try again in 45m.',
            archive_state='queued',
        )
        self.assertEqual(res['retire'].returncode, 2)
        self.assertEqual(res['retire'].stdout, '')
        self.assertEqual(res['shown_after']['state'], 'errored')
        self.assertEqual(
            res['wake_before'],
            'check start #70: thread thr_syn-70, no branch 30 minutes after the start; verify the first-turn outcome',
        )


if __name__ == '__main__':
    unittest.main()
