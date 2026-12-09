#!/usr/bin/env python3
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest

sys.dont_write_bytecode = True

SKILL_DIR = Path(__file__).resolve().parents[1]
APPLY_SCRIPT = SKILL_DIR / 'scripts' / 'apply.py'

DEFAULT_STATE = {
    'version': 1,
    'settings': {
        'schema': 'openwiz.settings.v1',
        'roles': {
            'orchestrator': {
                'harness': 'claude-code',
                'model': 'claude-opus-5-5',
                'effort': 'high',
                'account': 'claude-work',
                'fallback': [],
            },
            'builder': {
                'harness': 'claude-code',
                'model': 'claude-opus-5-5',
                'effort': 'medium',
                'account': 'claude-work',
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
            'claude-work': {'harness': 'claude-code', 'host': 'local', 'reserved': False},
            'codex-work': {'harness': 'codex', 'host': 'local', 'reserved': False},
            'claude-family': {'harness': 'claude-code', 'host': 'local', 'reserved': True},
        },
        'keys': {
            'SYN_OPTIONAL_A': {
                'store': 'env-file',
                'entry': 'SYN_OPTIONAL_A',
                'opt_in': True,
                'on': True,
                'set_at': '2001-01-02T03:04:05Z',
                'last_used_at': 'never',
            },
        },
    },
    'history': [],
}

FAKE_OPENWIZ = textwrap.dedent('''\
    #!/usr/bin/env python3
    import copy
    import json
    import os
    from pathlib import Path
    import sys
    import time

    STATE_FILE = Path(os.environ['FAKE_SETTINGS_STATE'])
    LOG_FILE = Path(os.environ['FAKE_SETTINGS_LOG'])

    def log_call(argv):
        with LOG_FILE.open('a', encoding='utf-8') as f:
            f.write(json.dumps(argv) + '\\n')

    def split_path(path):
        parts, buf, esc = [], [], False
        for ch in path:
            if esc:
                buf.append(ch)
                esc = False
            elif ch == '\\\\':
                esc = True
            elif ch == '.':
                parts.append(''.join(buf))
                buf = []
            else:
                buf.append(ch)
        if esc:
            raise ValueError('trailing escape')
        parts.append(''.join(buf))
        return parts

    def get_at(obj, parts):
        cur = obj
        for p in parts:
            if not isinstance(cur, dict) or p not in cur:
                return False, None
            cur = cur[p]
        return True, cur

    def set_at(obj, parts, val):
        cur = obj
        for p in parts[:-1]:
            if not isinstance(cur, dict) or p not in cur:
                return False, None
            cur = cur[p]
        if not isinstance(cur, dict):
            return False, None
        old = cur.get(parts[-1], None)
        cur[parts[-1]] = val
        return True, old

    def parse_val(raw):
        try:
            return json.loads(raw)
        except ValueError:
            return raw

    def emit(doc, code):
        sys.stdout.write(json.dumps(doc) + '\\n')
        sys.exit(code)

    argv = sys.argv[1:]
    log_call(argv)

    sleep_s = float(os.environ.get('FAKE_SLEEP_SECONDS', '0'))
    if sleep_s > 0:
        time.sleep(sleep_s)

    if len(argv) < 2 or argv[0] != 'settings':
        emit({'schema': 'openwiz.cli-error.v1', 'command': 'settings', 'exit_code': 2,
              'error': {'kind': 'usage', 'message': 'expected settings subcommand'}}, 2)

    sub = argv[1]
    if os.environ.get('FAKE_FAIL_SHOW') == '1' and sub == 'show':
        emit({'schema': 'openwiz.cli-error.v1', 'command': 'settings.show', 'exit_code': 1,
              'error': {'kind': 'read_failed', 'message': 'simulated settings read failure'}}, 1)

    if not STATE_FILE.is_file():
        emit({'schema': 'openwiz.settings-cli.v1', 'kind': 'missing'}, 3)

    state = json.loads(STATE_FILE.read_text(encoding='utf-8'))

    if sub == 'show':
        args = [a for a in argv[2:] if a != '--json']
        if not args:
            emit({'schema': 'openwiz.settings-cli.v1', 'kind': 'show', 'settings': state['settings']}, 0)
        ok, val = get_at(state['settings'], split_path(args[0]))
        if not ok:
            emit({'schema': 'openwiz.cli-error.v1', 'command': 'settings.show', 'exit_code': 2,
                  'error': {'kind': 'usage', 'message': 'unknown path'}}, 2)
        emit({'schema': 'openwiz.settings-cli.v1', 'kind': 'show_path', 'path': args[0], 'value': val}, 0)

    if sub == 'set':
        if len(argv) < 6 or argv[4] != '--by' or argv[5] not in ('Wiz chat', 'settings tab'):
            emit({'schema': 'openwiz.cli-error.v1', 'command': 'settings.set', 'exit_code': 2,
                  'error': {'kind': 'usage', 'message': 'invalid set arguments'}}, 2)
        path, raw_val = argv[2], argv[3]
        fail_on = os.environ.get('FAKE_FAIL_ON_PATH', '')
        if fail_on and path == fail_on:
            emit({'schema': 'openwiz.settings-cli.v1', 'kind': 'refused',
                  'reason': f'Simulated refusal on {path}.'}, 5)
        val = parse_val(raw_val)
        parts = split_path(path)
        proposed = copy.deepcopy(state['settings'])
        ok, old = set_at(proposed, parts, val)
        if not ok:
            emit({'schema': 'openwiz.settings-cli.v1', 'kind': 'refused',
                  'reason': f'Path {path} cannot be written.'}, 5)
        # Validate cross-family reviewer rule and reserved account rule.
        roles = proposed.get('roles', {})
        accounts = proposed.get('accounts', {})
        b_model = roles.get('builder', {}).get('model', '') if isinstance(roles.get('builder'), dict) else ''
        r_model = roles.get('reviewer', {}).get('model', '') if isinstance(roles.get('reviewer'), dict) else ''
        if 'claude' in str(b_model) and 'claude' in str(r_model):
            emit({'schema': 'openwiz.settings-cli.v1', 'kind': 'refused',
                  'reason': "The Reviewer can't be a Claude model while the Builder is one: reviews must be cross-family (ADR 0008)."}, 5)
        for role_name, role_cfg in roles.items():
            if isinstance(role_cfg, dict):
                acc = role_cfg.get('account')
                if acc and accounts.get(acc, {}).get('reserved') is True:
                    emit({'schema': 'openwiz.settings-cli.v1', 'kind': 'refused',
                          'reason': 'The selected account is reserved.'}, 5)
        state['history'].append(copy.deepcopy(state['settings']))
        state['settings'] = proposed
        state['version'] = int(state['version']) + 1
        if 'version' in state['settings']:
            state['settings']['version'] = state['version']
        STATE_FILE.write_text(json.dumps(state), encoding='utf-8')
        emit({'schema': 'openwiz.settings-cli.v1', 'kind': 'changed',
              'version': state['version'],
              'changes': [{'path': path, 'old': old, 'new': val}]}, 0)

    if sub == 'undo':
        args = [a for a in argv[2:] if a != '--json']
        if '--by' not in args:
            emit({'schema': 'openwiz.cli-error.v1', 'command': 'settings.undo', 'exit_code': 2,
                  'error': {'kind': 'usage', 'message': 'missing --by'}}, 2)
        by_idx = args.index('--by')
        if by_idx + 1 >= len(args) or args[by_idx + 1] not in ('Wiz chat', 'settings tab'):
            emit({'schema': 'openwiz.cli-error.v1', 'command': 'settings.undo', 'exit_code': 2,
                  'error': {'kind': 'usage', 'message': 'invalid --by'}}, 2)
        steps = 1
        rest = [a for i, a in enumerate(args) if i not in (by_idx, by_idx + 1)]
        if rest:
            try:
                steps = int(rest[0])
            except ValueError:
                emit({'schema': 'openwiz.cli-error.v1', 'command': 'settings.undo', 'exit_code': 2,
                      'error': {'kind': 'usage', 'message': 'steps must be an integer'}}, 2)
        if steps < 1 or steps > len(state['history']):
            emit({'schema': 'openwiz.settings-cli.v1', 'kind': 'refused',
                  'reason': 'Requested undo version is outside retained history.'}, 5)
        target = state['history'][-steps]
        prev = state['settings']
        changes = []
        def diff(a, b, prefix=''):
            if isinstance(a, dict) and isinstance(b, dict):
                for k in sorted(set(a) | set(b)):
                    p = f'{prefix}.{k}' if prefix else k
                    diff(a.get(k), b.get(k), p)
            elif a != b:
                changes.append({'path': prefix, 'old': a, 'new': b})
        diff(prev, target)
        state['history'].append(copy.deepcopy(prev))
        state['settings'] = copy.deepcopy(target)
        state['version'] = int(state['version']) + 1
        if 'version' in state['settings']:
            state['settings']['version'] = state['version']
        STATE_FILE.write_text(json.dumps(state), encoding='utf-8')
        emit({'schema': 'openwiz.settings-cli.v1', 'kind': 'changed',
              'version': state['version'], 'changes': changes}, 0)

    emit({'schema': 'openwiz.cli-error.v1', 'command': 'settings', 'exit_code': 2,
          'error': {'kind': 'usage', 'message': f'unknown subcommand {sub}'}}, 2)
''')


def make_env(tmp: Path, state=None, extra_env=None):
    fake_bin = tmp / 'fake-openwiz'
    fake_bin.write_text(FAKE_OPENWIZ, encoding='utf-8')
    fake_bin.chmod(stat.S_IRWXU)
    state_file = tmp / 'state.json'
    if state is not None:
        state_file.write_text(json.dumps(state), encoding='utf-8')
    log_file = tmp / 'calls.jsonl'
    log_file.write_text('', encoding='utf-8')
    env = os.environ.copy()
    env['FAKE_SETTINGS_STATE'] = str(state_file)
    env['FAKE_SETTINGS_LOG'] = str(log_file)
    env['OPENWIZ_BIN'] = str(fake_bin)
    if extra_env:
        env.update(extra_env)
    return fake_bin, state_file, log_file, env


def read_calls(log_file: Path):
    text = log_file.read_text(encoding='utf-8').strip()
    if not text:
        return []
    return [json.loads(line) for line in text.splitlines()]


def run_apply(args, env):
    return subprocess.run(
        ['python3', '-I', str(APPLY_SCRIPT), *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
    )


class ApplyScriptTest(unittest.TestCase):
    def test_single_set_runs_exact_cli_and_prints_changed_and_undo(self):
        self.assertTrue(APPLY_SCRIPT.is_file(), f'missing {APPLY_SCRIPT}')
        with tempfile.TemporaryDirectory(prefix='wizskills-settings-') as raw:
            tmp = Path(raw)
            _, state_file, log_file, env = make_env(tmp, DEFAULT_STATE)
            changes = json.dumps([{'path': 'roles.reviewer.effort', 'value': 'high'}])
            res = run_apply(['set', '--changes-json', changes], env)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(res.stderr, '')
            self.assertIn('changed roles.reviewer.effort: "medium" -> "high"', res.stdout)
            self.assertIn('version 2', res.stdout)
            self.assertIn("say 'undo' to put it back", res.stdout.lower())
            calls = read_calls(log_file)
            self.assertEqual(calls, [
                ['settings', 'set', 'roles.reviewer.effort', 'high', '--by', 'Wiz chat', '--json'],
            ])
            saved = json.loads(state_file.read_text(encoding='utf-8'))
            self.assertEqual(saved['settings']['roles']['reviewer']['effort'], 'high')

    def test_multi_set_applies_all_changes_and_encodes_json_types(self):
        self.assertTrue(APPLY_SCRIPT.is_file(), f'missing {APPLY_SCRIPT}')
        with tempfile.TemporaryDirectory(prefix='wizskills-settings-') as raw:
            tmp = Path(raw)
            state = json.loads(json.dumps(DEFAULT_STATE))
            state['settings']['roles']['builder']['fallback'] = [
                {'harness': 'codex', 'model': 'gpt-6.2-sol', 'effort': 'medium', 'account': 'codex-work'},
            ]
            state['settings']['roles']['reviewer'] = {
                'harness': 'antigravity',
                'model': 'gemini-4-neon',
                'effort': 'medium',
                'account': 'gemini-work',
                'fallback': [
                    {'harness': 'codex', 'model': 'gpt-6.2-sol', 'effort': 'medium', 'account': 'codex-work'},
                ],
            }
            state['settings']['accounts']['gemini-work'] = {
                'harness': 'antigravity', 'host': 'local', 'reserved': False,
            }
            _, _, log_file, env = make_env(tmp, state)
            changes = json.dumps([
                {'path': 'roles.builder.fallback', 'value': []},
                {'path': 'roles.reviewer.fallback', 'value': []},
                {'path': 'accounts.codex-work.reserved', 'value': True},
            ])
            res = run_apply(['set', '--changes-json', changes], env)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn('changed roles.builder.fallback:', res.stdout)
            self.assertIn('changed roles.reviewer.fallback:', res.stdout)
            self.assertIn('changed accounts.codex-work.reserved: false -> true', res.stdout)
            self.assertIn("say 'undo' to put it back", res.stdout.lower())
            calls = read_calls(log_file)
            self.assertEqual(calls, [
                ['settings', 'set', 'roles.builder.fallback', '[]', '--by', 'Wiz chat', '--json'],
                ['settings', 'set', 'roles.reviewer.fallback', '[]', '--by', 'Wiz chat', '--json'],
                ['settings', 'set', 'accounts.codex-work.reserved', 'true', '--by', 'Wiz chat', '--json'],
            ])

    def test_refusal_reports_plain_reason_and_keeps_file_unchanged(self):
        self.assertTrue(APPLY_SCRIPT.is_file(), f'missing {APPLY_SCRIPT}')
        with tempfile.TemporaryDirectory(prefix='wizskills-settings-') as raw:
            tmp = Path(raw)
            _, state_file, _, env = make_env(tmp, DEFAULT_STATE)
            before = state_file.read_text(encoding='utf-8')
            changes = json.dumps([{'path': 'roles.builder.account', 'value': 'claude-family'}])
            res = run_apply(['set', '--changes-json', changes], env)
            self.assertEqual(res.returncode, 5)
            self.assertIn('reserved', res.stdout.lower())
            self.assertNotIn('changed ', res.stdout.lower())
            self.assertNotIn("say 'undo'", res.stdout.lower())
            self.assertEqual(state_file.read_text(encoding='utf-8'), before)

    def test_partial_batch_refusal_rolls_back_prior_changes_and_allows_safe_retry(self):
        self.assertTrue(APPLY_SCRIPT.is_file(), f'missing {APPLY_SCRIPT}')
        with tempfile.TemporaryDirectory(prefix='wizskills-settings-') as raw:
            tmp = Path(raw)
            _, state_file, log_file, env = make_env(
                tmp, DEFAULT_STATE, extra_env={'FAKE_FAIL_ON_PATH': 'accounts.codex-work.reserved'},
            )
            changes = json.dumps([
                {'path': 'roles.reviewer.effort', 'value': 'high'},
                {'path': 'accounts.codex-work.reserved', 'value': True},
            ])
            res = run_apply(['set', '--changes-json', changes], env)
            self.assertEqual(res.returncode, 5)
            saved = json.loads(state_file.read_text(encoding='utf-8'))
            self.assertEqual(saved['settings']['roles']['reviewer']['effort'], 'medium')
            calls = read_calls(log_file)
            self.assertEqual(calls[-1], ['settings', 'undo', '1', '--by', 'Wiz chat', '--json'])
            env.pop('FAKE_FAIL_ON_PATH')
            res2 = run_apply(['set', '--changes-json', json.dumps([{'path': 'roles.reviewer.effort', 'value': 'high'}])], env)
            self.assertEqual(res2.returncode, 0, res2.stderr)
            saved2 = json.loads(state_file.read_text(encoding='utf-8'))
            self.assertEqual(saved2['settings']['roles']['reviewer']['effort'], 'high')

    def test_undo_and_show_follow_contract_without_key_values(self):
        self.assertTrue(APPLY_SCRIPT.is_file(), f'missing {APPLY_SCRIPT}')
        with tempfile.TemporaryDirectory(prefix='wizskills-settings-') as raw:
            tmp = Path(raw)
            _, _, log_file, env = make_env(tmp, DEFAULT_STATE)
            show_res = run_apply(['show'], env)
            self.assertEqual(show_res.returncode, 0, show_res.stderr)
            self.assertIn('builder', show_res.stdout)
            self.assertIn('reviewer', show_res.stdout)
            self.assertIn('claude-work', show_res.stdout)
            self.assertIn('reserved', show_res.stdout)
            self.assertNotIn('changed ', show_res.stdout.lower())
            self.assertNotIn("say 'undo'", show_res.stdout.lower())

            set_res = run_apply(['set', '--changes-json', json.dumps([{'path': 'roles.reviewer.effort', 'value': 'high'}])], env)
            self.assertEqual(set_res.returncode, 0, set_res.stderr)
            undo_res = run_apply(['undo'], env)
            self.assertEqual(undo_res.returncode, 0, undo_res.stderr)
            self.assertIn('changed roles.reviewer.effort: "high" -> "medium"', undo_res.stdout)
            self.assertIn('undo', undo_res.stdout.lower())
            calls = read_calls(log_file)
            self.assertEqual(calls[-1], ['settings', 'undo', '--by', 'Wiz chat', '--json'])

    def test_proposal_requires_yes_and_verifies_current_value_and_handles_failed_read(self):
        self.assertTrue(APPLY_SCRIPT.is_file(), f'missing {APPLY_SCRIPT}')
        proposal = json.dumps({
            'target_path': 'roles.builder.effort',
            'current_value': 'medium',
            'proposed_value': 'high',
            'reason': 'Two builds stalled on medium effort and passed on high.',
            'proposed_by': 'orchestrator',
        })
        with tempfile.TemporaryDirectory(prefix='wizskills-settings-') as raw:
            tmp = Path(raw)
            _, state_file, log_file, env = make_env(tmp, DEFAULT_STATE)
            no_res = run_apply(['proposal', '--proposal-json', proposal, '--approved', 'no'], env)
            self.assertEqual(no_res.returncode, 0, no_res.stderr)
            self.assertIn('unchanged', no_res.stdout.lower())
            self.assertNotIn("say 'undo'", no_res.stdout.lower())
            self.assertEqual(read_calls(log_file), [])

            bad_env = dict(env, FAKE_FAIL_SHOW='1')
            fail_res = run_apply(['proposal', '--proposal-json', proposal, '--approved', 'yes'], bad_env)
            self.assertEqual(fail_res.returncode, 1)
            self.assertEqual(
                json.loads(state_file.read_text(encoding='utf-8'))['settings']['roles']['builder']['effort'],
                'medium',
            )

            yes_res = run_apply(['proposal', '--proposal-json', proposal, '--approved', 'yes'], env)
            self.assertEqual(yes_res.returncode, 0, yes_res.stderr)
            self.assertIn('changed roles.builder.effort: "medium" -> "high"', yes_res.stdout)
            self.assertIn('undo', yes_res.stdout.lower())
            self.assertEqual(
                json.loads(state_file.read_text(encoding='utf-8'))['settings']['roles']['builder']['effort'],
                'high',
            )

            stale_res = run_apply(['proposal', '--proposal-json', proposal, '--approved', 'yes'], env)
            self.assertEqual(stale_res.returncode, 5)
            self.assertNotIn('changed ', stale_res.stdout.lower())

    def test_timeout_and_control_bytes_refuse_safely(self):
        self.assertTrue(APPLY_SCRIPT.is_file(), f'missing {APPLY_SCRIPT}')
        with tempfile.TemporaryDirectory(prefix='wizskills-settings-') as raw:
            tmp = Path(raw)
            _, _, log_file, env = make_env(tmp, DEFAULT_STATE)
            bad = run_apply(['set', '--changes-json', json.dumps([{'path': 'roles.builder.effort', 'value': 'high\x00'}])], env)
            self.assertEqual(bad.returncode, 2)
            self.assertEqual(read_calls(log_file), [])

            slow_env = dict(env, FAKE_SLEEP_SECONDS='2')
            timed = run_apply(['--timeout', '0.2', 'show'], slow_env)
            self.assertEqual(timed.returncode, 1)
            self.assertIn('timed out', timed.stderr.lower())

    def test_multi_change_batch_undo_reverts_entire_batch_and_can_itself_be_undone(self):
        self.assertTrue(APPLY_SCRIPT.is_file(), f'missing {APPLY_SCRIPT}')
        pause_codex = json.dumps([
            {'path': 'roles.builder.fallback', 'value': []},
            {'path': 'roles.reviewer.fallback', 'value': []},
            {'path': 'accounts.codex-work.reserved', 'value': True},
        ])
        with tempfile.TemporaryDirectory(prefix='wizskills-settings-') as raw:
            tmp = Path(raw)
            state = json.loads(json.dumps(DEFAULT_STATE))
            codex_fb = {'harness': 'codex', 'model': 'gpt-6.2-sol', 'effort': 'medium', 'account': 'codex-work'}
            state['settings']['roles']['builder']['fallback'] = [codex_fb]
            state['settings']['roles']['reviewer'] = {
                'harness': 'antigravity',
                'model': 'gemini-4-neon',
                'effort': 'medium',
                'account': 'gemini-work',
                'fallback': [codex_fb],
            }
            state['settings']['accounts']['gemini-work'] = {
                'harness': 'antigravity', 'host': 'local', 'reserved': False,
            }
            _, state_file, log_file, env = make_env(tmp, state)
            res = run_apply(['set', '--changes-json', pause_codex], env)
            self.assertEqual(res.returncode, 0, res.stderr)

            undo_res = run_apply(['undo'], env)
            self.assertEqual(undo_res.returncode, 0, undo_res.stderr)
            self.assertIn('changed roles.builder.fallback:', undo_res.stdout)
            self.assertIn('changed roles.reviewer.fallback:', undo_res.stdout)
            self.assertIn('changed accounts.codex-work.reserved: true -> false', undo_res.stdout)
            after_undo = json.loads(state_file.read_text(encoding='utf-8'))['settings']
            self.assertEqual(after_undo['roles']['builder']['fallback'], [codex_fb])
            self.assertEqual(after_undo['roles']['reviewer']['fallback'], [codex_fb])
            self.assertIs(after_undo['accounts']['codex-work']['reserved'], False)
            self.assertEqual(read_calls(log_file)[-1], ['settings', 'undo', '3', '--by', 'Wiz chat', '--json'])

            redo_res = run_apply(['undo'], env)
            self.assertEqual(redo_res.returncode, 0, redo_res.stderr)
            after_redo = json.loads(state_file.read_text(encoding='utf-8'))['settings']
            self.assertEqual(after_redo['roles']['builder']['fallback'], [])
            self.assertEqual(after_redo['roles']['reviewer']['fallback'], [])
            self.assertIs(after_redo['accounts']['codex-work']['reserved'], True)
            self.assertEqual(read_calls(log_file)[-1], ['settings', 'undo', '--by', 'Wiz chat', '--json'])

            explicit = run_apply(['set', '--changes-json', json.dumps([
                {'path': 'roles.builder.effort', 'value': 'high'},
                {'path': 'roles.reviewer.effort', 'value': 'low'},
            ])], env)
            self.assertEqual(explicit.returncode, 0, explicit.stderr)
            one_step = run_apply(['undo', '--steps', '1'], env)
            self.assertEqual(one_step.returncode, 0, one_step.stderr)
            after_one = json.loads(state_file.read_text(encoding='utf-8'))['settings']
            self.assertEqual(after_one['roles']['builder']['effort'], 'high')
            self.assertEqual(after_one['roles']['reviewer']['effort'], 'medium')
            self.assertEqual(read_calls(log_file)[-1], ['settings', 'undo', '--by', 'Wiz chat', '--json'])

    def test_stale_batch_undo_state_is_cleared_or_ignored_on_intervening_changes(self):
        self.assertTrue(APPLY_SCRIPT.is_file(), f'missing {APPLY_SCRIPT}')
        two_step = json.dumps([
            {'path': 'roles.builder.effort', 'value': 'high'},
            {'path': 'roles.reviewer.effort', 'value': 'low'},
        ])

        with tempfile.TemporaryDirectory(prefix='wizskills-settings-') as raw:
            tmp = Path(raw)
            _, state_file, log_file, env = make_env(tmp, DEFAULT_STATE)
            self.assertEqual(run_apply(['set', '--changes-json', two_step], env).returncode, 0)
            self.assertEqual(
                run_apply(['set', '--changes-json', json.dumps([{'path': 'roles.orchestrator.effort', 'value': 'low'}])], env).returncode,
                0,
            )
            undo_res = run_apply(['undo'], env)
            self.assertEqual(undo_res.returncode, 0, undo_res.stderr)
            saved = json.loads(state_file.read_text(encoding='utf-8'))['settings']
            self.assertEqual(saved['roles']['orchestrator']['effort'], 'high')
            self.assertEqual(saved['roles']['builder']['effort'], 'high')
            self.assertEqual(saved['roles']['reviewer']['effort'], 'low')
            self.assertEqual(read_calls(log_file)[-1], ['settings', 'undo', '--by', 'Wiz chat', '--json'])

        with tempfile.TemporaryDirectory(prefix='wizskills-settings-') as raw:
            tmp = Path(raw)
            versioned = json.loads(json.dumps(DEFAULT_STATE))
            versioned['settings']['version'] = 1
            fake_bin, state_file, log_file, env = make_env(tmp, versioned)
            self.assertEqual(run_apply(['set', '--changes-json', two_step], env).returncode, 0)
            ext = subprocess.run(
                [str(fake_bin), 'settings', 'set', 'roles.orchestrator.effort', 'low', '--by', 'settings tab', '--json'],
                capture_output=True, text=True, env=env, check=False,
            )
            self.assertEqual(ext.returncode, 0, ext.stderr)
            undo_res = run_apply(['undo'], env)
            self.assertEqual(undo_res.returncode, 0, undo_res.stderr)
            saved = json.loads(state_file.read_text(encoding='utf-8'))['settings']
            self.assertEqual(saved['roles']['orchestrator']['effort'], 'high')
            self.assertEqual(saved['roles']['builder']['effort'], 'high')
            self.assertEqual(saved['roles']['reviewer']['effort'], 'low')
            self.assertEqual(read_calls(log_file)[-1], ['settings', 'undo', '--by', 'Wiz chat', '--json'])

        with tempfile.TemporaryDirectory(prefix='wizskills-settings-') as raw:
            tmp = Path(raw)
            fake_bin, state_file, log_file, env = make_env(tmp, DEFAULT_STATE)
            self.assertEqual(run_apply(['set', '--changes-json', two_step], env).returncode, 0)
            ext = subprocess.run(
                [str(fake_bin), 'settings', 'set', 'roles.reviewer.effort', 'high', '--by', 'settings tab', '--json'],
                capture_output=True, text=True, env=env, check=False,
            )
            self.assertEqual(ext.returncode, 0, ext.stderr)
            undo_res = run_apply(['undo'], env)
            self.assertEqual(undo_res.returncode, 0, undo_res.stderr)
            saved = json.loads(state_file.read_text(encoding='utf-8'))['settings']
            self.assertEqual(saved['roles']['builder']['effort'], 'high')
            self.assertEqual(saved['roles']['reviewer']['effort'], 'low')
            self.assertEqual(read_calls(log_file)[-1], ['settings', 'undo', '--by', 'Wiz chat', '--json'])

        with tempfile.TemporaryDirectory(prefix='wizskills-settings-') as raw:
            tmp = Path(raw)
            _, state_file, log_file, env = make_env(tmp, DEFAULT_STATE)
            self.assertEqual(run_apply(['set', '--changes-json', two_step], env).returncode, 0)
            refused_zero = run_apply(
                ['set', '--changes-json', json.dumps([{'path': 'roles.builder.account', 'value': 'claude-family'}])],
                env,
            )
            self.assertEqual(refused_zero.returncode, 5)
            undo_after_zero = run_apply(['undo'], env)
            self.assertEqual(undo_after_zero.returncode, 0, undo_after_zero.stderr)
            saved = json.loads(state_file.read_text(encoding='utf-8'))['settings']
            self.assertEqual(saved['roles']['builder']['effort'], 'medium')
            self.assertEqual(saved['roles']['reviewer']['effort'], 'medium')
            self.assertEqual(read_calls(log_file)[-1], ['settings', 'undo', '2', '--by', 'Wiz chat', '--json'])

        with tempfile.TemporaryDirectory(prefix='wizskills-settings-') as raw:
            tmp = Path(raw)
            _, state_file, log_file, env = make_env(
                tmp, DEFAULT_STATE, extra_env={'FAKE_FAIL_ON_PATH': 'accounts.codex-work.reserved'},
            )
            self.assertEqual(run_apply(['set', '--changes-json', two_step], env).returncode, 0)
            rollback_res = run_apply(['set', '--changes-json', json.dumps([
                {'path': 'roles.orchestrator.effort', 'value': 'low'},
                {'path': 'accounts.codex-work.reserved', 'value': True},
            ])], env)
            self.assertEqual(rollback_res.returncode, 5)
            undo_after_rb = run_apply(['undo'], env)
            self.assertEqual(undo_after_rb.returncode, 0, undo_after_rb.stderr)
            self.assertEqual(read_calls(log_file)[-1], ['settings', 'undo', '--by', 'Wiz chat', '--json'])


if __name__ == '__main__':
    unittest.main()
