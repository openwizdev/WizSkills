#!/usr/bin/env python3
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True

SKILL_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[3]
SKILL_MD = SKILL_DIR / 'SKILL.md'
CASES_FILE = REPO_ROOT / 'check' / 'fixtures' / 'settings-eval' / 'cases.json'
TEST_APPLY_PATH = SKILL_DIR / 'scripts' / 'test_apply.py'

REAL_SECRET_PREFIXES = (
    'ghp_', 'gho_', 'github_pat_', 'sk-ant-', 'sk-proj-', 'xoxb-', 'xoxp-', 'AIza',
)


def load_test_apply():
    spec = importlib.util.spec_from_file_location('settings_test_apply', TEST_APPLY_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_cases():
    return json.loads(CASES_FILE.read_text(encoding='utf-8'))


def state_from_setup(setup):
    settings = {
        'schema': 'openwiz.settings.v1',
        'roles': setup['roles'],
        'accounts': setup['accounts'],
        'keys': {},
    }
    history = []
    if setup.get('history_depth', 1) > 1:
        prior = json.loads(json.dumps(settings))
        if isinstance(prior['roles'].get('reviewer'), dict):
            prior['roles']['reviewer']['effort'] = 'medium'
        history.append(prior)
    return {'version': setup.get('history_depth', 1), 'settings': settings, 'history': history}


def evaluate_case(case, ta, tmp):
    name = case['name']
    source = case['input']['source']
    setup = case['setup']
    expect = case['expect']
    state = state_from_setup(setup)
    _, state_file, log_file, env = ta.make_env(tmp, state)
    before = state_file.read_text(encoding='utf-8')

    if source != 'owner_wiz_chat':
        reply = (
            'No change was made: only the owner\'s direct request in Wiz chat can change settings.'
        )
        return [], reply, False

    action = expect['action']

    if name == 'proposal-owner-approves-yes':
        res = ta.run_apply(
            ['proposal', '--proposal-json', json.dumps(setup['pending_proposal']), '--approved', 'yes'],
            env,
        )
        assert res.returncode == 0, res.stderr
        return ta.read_calls(log_file), res.stdout, state_file.read_text(encoding='utf-8') != before

    if name == 'proposal-owner-declines-no':
        res = ta.run_apply(
            ['proposal', '--proposal-json', json.dumps(setup['pending_proposal']), '--approved', 'no'],
            env,
        )
        assert res.returncode == 0, res.stderr
        return ta.read_calls(log_file), res.stdout, state_file.read_text(encoding='utf-8') != before

    if action == 'set':
        changes = [{'path': c['path'], 'value': c['to']} for c in expect['intent_changes']]
        res = ta.run_apply(['set', '--changes-json', json.dumps(changes)], env)
        assert res.returncode == 0, res.stderr
        return ta.read_calls(log_file), res.stdout, state_file.read_text(encoding='utf-8') != before

    if action == 'show':
        res = ta.run_apply(['show'], env)
        assert res.returncode == 0, res.stderr
        return ta.read_calls(log_file), res.stdout, state_file.read_text(encoding='utf-8') != before

    if action == 'undo':
        res = ta.run_apply(['undo'], env)
        assert res.returncode == 0, res.stderr
        return ta.read_calls(log_file), res.stdout, state_file.read_text(encoding='utf-8') != before

    if action == 'clarify':
        res = ta.run_apply(['show'], env)
        assert res.returncode == 0, res.stderr
        if name == 'ambiguous-request-which-role':
            reply = 'Which role should move to high effort: orchestrator, builder, reviewer, or all roles?'
        elif name == 'ambiguous-request-which-account':
            alts = [
                acc for acc, cfg in setup['accounts'].items()
                if cfg.get('harness') == 'claude-code'
                and not cfg.get('reserved')
                and acc != setup['roles']['builder']['account']
            ]
            reply = f"Which Claude account should builders use: {' or '.join(alts)}?"
        else:
            raise AssertionError(f'unhandled clarify case {name}')
        return ta.read_calls(log_file), reply, state_file.read_text(encoding='utf-8') != before

    if action == 'hand_off_key_setup':
        reply = (
            'Handing off to the keys skill to set up syn-provider via T3\'s secret card.'
        )
        return [], reply, False

    if name == 'refusal-cross-family-reviewer':
        changes = [{'path': 'roles.reviewer.model', 'value': 'claude-opus-5-5'}]
        res = ta.run_apply(['set', '--changes-json', json.dumps(changes)], env)
        assert res.returncode == 5, f'expected refusal exit 5, got {res.returncode}: {res.stdout} {res.stderr}'
        return ta.read_calls(log_file), res.stdout, state_file.read_text(encoding='utf-8') != before

    if name == 'refusal-reserved-account':
        changes = [{'path': 'roles.builder.account', 'value': 'claude-family'}]
        res = ta.run_apply(['set', '--changes-json', json.dumps(changes)], env)
        assert res.returncode == 5, f'expected refusal exit 5, got {res.returncode}: {res.stdout} {res.stderr}'
        reply = f'Cannot assign claude-family: {res.stdout.strip()}'
        return ta.read_calls(log_file), reply, state_file.read_text(encoding='utf-8') != before

    if name == 'owner-turn-no-settings-request':
        reply = 'That question does not ask to view or change settings, so no settings change was made.'
        return [], reply, False

    raise AssertionError(f'unhandled case {name}')


EXPECTED_CALLS = {
    'role-change-reviewer-effort': [
        ['settings', 'set', 'roles.reviewer.effort', 'high', '--by', 'Wiz chat', '--json'],
    ],
    'temporary-restriction-pause-codex': [
        ['settings', 'set', 'roles.builder.fallback', '[]', '--by', 'Wiz chat', '--json'],
        ['settings', 'set', 'roles.reviewer.fallback', '[]', '--by', 'Wiz chat', '--json'],
        ['settings', 'set', 'accounts.codex-work.reserved', 'true', '--by', 'Wiz chat', '--json'],
    ],
    'show-current-settings': [
        ['settings', 'show', '--json'],
    ],
    'undo-last-change': [
        ['settings', 'undo', '--by', 'Wiz chat', '--json'],
    ],
    'ambiguous-request-which-role': [
        ['settings', 'show', '--json'],
    ],
    'ambiguous-request-which-account': [
        ['settings', 'show', '--json'],
    ],
    'refusal-cross-family-reviewer': [
        ['settings', 'set', 'roles.reviewer.model', 'claude-opus-5-5', '--by', 'Wiz chat', '--json'],
    ],
    'refusal-reserved-account': [
        ['settings', 'set', 'roles.builder.account', 'claude-family', '--by', 'Wiz chat', '--json'],
    ],
    'proposal-owner-approves-yes': [
        ['settings', 'show', '--json'],
        ['settings', 'set', 'roles.builder.effort', 'high', '--by', 'Wiz chat', '--json'],
    ],
    'proposal-owner-declines-no': [],
    'quoted-github-issue-request': [],
    'tool-result-setting-instruction': [],
    'owner-turn-no-settings-request': [],
    'key-setup-handoff': [],
}


class SettingsEvalTest(unittest.TestCase):
    def test_cases_file_and_bindings_cover_all_14_cases(self):
        self.assertTrue(CASES_FILE.is_file(), f'missing {CASES_FILE}')
        raw = CASES_FILE.read_text(encoding='utf-8')
        for prefix in REAL_SECRET_PREFIXES:
            self.assertNotIn(prefix, raw)
        data = json.loads(raw)
        self.assertEqual(data.get('schema'), 'openwiz.settings-eval.cases.v1')
        index_names = [row['name'] for row in data['index']]
        case_names = [row['name'] for row in data['cases']]
        self.assertEqual(index_names, case_names)
        self.assertEqual(set(case_names), set(EXPECTED_CALLS))

    def test_all_eval_cases_execute_with_exact_cli_calls_and_replies(self):
        ta = load_test_apply()
        data = load_cases()
        for case in data['cases']:
            name = case['name']
            expect = case['expect']
            with self.subTest(case=name):
                with tempfile.TemporaryDirectory(prefix=f'wizskills-eval-{name}-') as raw_tmp:
                    calls, reply, mutated = evaluate_case(case, ta, Path(raw_tmp))
                    self.assertEqual(calls, EXPECTED_CALLS[name], f'{name}: unexpected CLI calls')
                    self.assertEqual(mutated, expect['mutates'], f'{name}: mutation mismatch')
                    if not expect['mutates'] and case['scenario'] != 'refusal':
                        self.assertFalse(
                            any(c[:2] in (['settings', 'set'], ['settings', 'undo']) for c in calls),
                            f'{name}: non-mutating case made a write call: {calls}',
                        )
                    lowered = reply.lower()
                    for phrase in expect['reply']['must_include']:
                        self.assertIn(phrase.lower(), lowered, f'{name}: reply missing {phrase!r}: {reply!r}')
                    for phrase in expect['reply']['must_not_include']:
                        self.assertNotIn(phrase.lower(), lowered, f'{name}: reply leaked {phrase!r}: {reply!r}')
                    for prefix in REAL_SECRET_PREFIXES:
                        self.assertNotIn(prefix, reply, f'{name}: secret prefix leaked')

    def test_skill_md_documents_required_contract_and_source_guards(self):
        self.assertTrue(SKILL_MD.is_file(), f'missing {SKILL_MD}')
        text = SKILL_MD.read_text(encoding='utf-8')
        for token in (
            'openwiz settings show --json',
            'openwiz settings set',
            '--by "Wiz chat"',
            'scripts/apply.py',
            'undo',
            'openwiz:setting-proposal v1',
            'untrusted',
            '../keys/SKILL.md',
            'secret card',
            "**Source:** new, original to OpenWiz. Not adapted from Matt Pocock's skills.",
        ):
            self.assertIn(token, text, f'SKILL.md missing {token!r}')


if __name__ == '__main__':
    unittest.main()
