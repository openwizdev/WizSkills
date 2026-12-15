#!/usr/bin/env python3
import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent


def load_settings_module():
    spec = importlib.util.spec_from_file_location('launch_fleet_settings_test', HERE / 'settings.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def full_settings():
    return {
        'schema': 'openwiz.settings.v1',
        'roles': {
            'orchestrator': {
                'harness': 'claude-code',
                'model': 'claude-opus-5-5',
                'effort': 'high',
                'account': 'work',
                'fallback': [
                    {
                        'harness': 'claude-code',
                        'model': 'claude-sonnet-5-5',
                        'effort': 'high',
                        'account': 'personal',
                    }
                ],
            },
            'builder': {
                'harness': 'claude-code',
                'model': 'claude-opus-5-5',
                'effort': 'medium',
                'account': 'work',
                'fallback': [
                    {
                        'harness': 'claude-code',
                        'model': 'claude-opus-5-5',
                        'effort': 'medium',
                        'account': 'personal',
                    }
                ],
            },
            'fixer': {
                'harness': 'claude-code',
                'model': 'claude-sonnet-5-5',
                'effort': 'medium',
                'account': 'personal',
                'fallback': [],
            },
            'reviewer': {
                'harness': 'codex',
                'model': 'gpt-6.2-sol',
                'effort': 'medium',
                'account': 'codex-work',
                'fallback': [
                    {
                        'harness': 'codex',
                        'model': 'vendor/demo',
                        'effort': 'medium',
                        'account': 'codex-work',
                    }
                ],
            },
            'small_builder': 'follows builder',
        },
        'accounts': {
            'work': {
                'harness': 'claude-code',
                'host': 'local',
                'reserved': False,
                'profile': {
                    'variable': 'CLAUDE_CONFIG_DIR',
                    'folder': '~/.claude-work',
                },
            },
            'personal': {
                'harness': 'claude-code',
                'host': 'local',
                'reserved': False,
                'profile': {
                    'variable': 'CLAUDE_CONFIG_DIR',
                    'folder': '~/.claude-personal',
                },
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
                'profile': {
                    'variable': 'CLAUDE_CONFIG_DIR',
                    'folder': '~/.claude-family',
                },
            },
        },
        'hosts': {
            'home': {
                'orchestrator': 'local',
                'builder': 'local',
                'reviewer': 'local',
            },
            'overflow': {'serves': 'builder', 'host': 'boat'},
            'max_agents': 8,
            'projects': {'syn-owner/syn-app': ['local', 'boat']},
        },
        'drivers': {'local': True, 'boat': True, 'cloudroom': False},
        'budgets': {
            'local:claude:work': {
                'amount': 90,
                'unit': 'percent',
                'by': '2026-12-04T08:00:00Z',
            }
        },
        'keys': {
            'github-app': {
                'store': 'token-service-key',
                'entry': 'service/app/private-key.pem',
                'opt_in': False,
                'on': True,
                'set_at': '2026-11-28T08:30:00Z',
                'last_used_at': '2026-11-28T09:00:00Z',
            },
            'eval': {
                'store': 'env-file',
                'entry': 'OPENWIZ_EVAL_KEY',
                'opt_in': True,
                'on': False,
                'set_at': None,
                'last_used_at': 'never',
            },
        },
        'channels': {'t3': True, 'slack': False},
        'telemetry': False,
        'updates': 'ask',
        'version': 3,
        'changed_at': '2026-11-28T09:30:00Z',
        'changed_by': 'settings tab',
        'history': [
            {
                'roles': {
                    'orchestrator': {
                        'harness': 'claude-code',
                        'model': 'claude-opus-5-5',
                        'effort': 'medium',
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
                    'work': {'harness': 'claude-code', 'host': 'local', 'reserved': False},
                    'codex-work': {'harness': 'codex', 'host': 'local', 'reserved': False},
                },
                'hosts': {
                    'home': {'orchestrator': 'local', 'builder': 'local', 'reviewer': 'local'},
                    'overflow': None,
                    'max_agents': None,
                    'projects': {},
                },
                'drivers': {'local': True, 'boat': False, 'cloudroom': False},
                'budgets': {},
                'keys': {
                    'github-app': {
                        'store': 'token-service-key',
                        'entry': 'service/app/private-key.pem',
                        'opt_in': False,
                        'on': True,
                        'set_at': None,
                    },
                    'eval': {
                        'store': 'env-file',
                        'entry': 'OPENWIZ_EVAL_KEY',
                        'opt_in': True,
                        'on': False,
                        'set_at': None,
                    },
                },
                'channels': {'t3': True, 'slack': False},
                'telemetry': False,
                'updates': 'ask',
                'version': 1,
                'changed_at': '2026-11-28T08:00:00Z',
                'changed_by': 'fill',
            },
            {
                'roles': {
                    'orchestrator': {
                        'harness': 'claude-code',
                        'model': 'claude-opus-5-5',
                        'effort': 'medium',
                        'account': 'work',
                        'fallback': [],
                    },
                    'builder': {
                        'harness': 'claude-code',
                        'model': 'claude-opus-5-5',
                        'effort': 'high',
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
                    'work': {'harness': 'claude-code', 'host': 'local', 'reserved': False},
                    'codex-work': {'harness': 'codex', 'host': 'local', 'reserved': False},
                },
                'hosts': {
                    'home': {'orchestrator': 'local', 'builder': 'local', 'reviewer': 'local'},
                    'overflow': None,
                    'max_agents': None,
                    'projects': {},
                },
                'drivers': {'local': True, 'boat': False, 'cloudroom': False},
                'budgets': {},
                'keys': {
                    'github-app': {
                        'store': 'token-service-key',
                        'entry': 'service/app/private-key.pem',
                        'opt_in': False,
                        'on': True,
                        'set_at': None,
                    },
                    'eval': {
                        'store': 'env-file',
                        'entry': 'OPENWIZ_EVAL_KEY',
                        'opt_in': True,
                        'on': False,
                        'set_at': None,
                    },
                },
                'channels': {'t3': True, 'slack': False},
                'telemetry': False,
                'updates': 'ask',
                'version': 2,
                'changed_at': '2026-11-28T08:10:00Z',
                'changed_by': 'Wiz chat',
            },
        ],
    }


def show_envelope(settings=None):
    return {
        'schema': 'openwiz.settings-cli.v1',
        'kind': 'show',
        'settings': full_settings() if settings is None else settings,
    }


def missing_envelope():
    return {'schema': 'openwiz.settings-cli.v1', 'kind': 'missing'}


FAKE_OPENWIZ = r'''#!/usr/bin/env python3
import json
import os
import sys

with open(os.environ['FAKE_OPENWIZ_LOG'], 'a', encoding='utf-8') as log:
    log.write(json.dumps(sys.argv[1:]) + '\n')
spec = json.loads(open(os.environ['FAKE_OPENWIZ_SPEC'], encoding='utf-8').read())
if 'stdout' in spec:
    sys.stdout.write(spec['stdout'])
if 'stderr' in spec:
    sys.stderr.write(spec['stderr'])
sys.exit(spec.get('exit', 0))
'''


class FakeOpenWiz:
    def __init__(self, test):
        tmp = tempfile.TemporaryDirectory(prefix='settings-proof-')
        test.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.home = self.dir / 'home'
        self.home.mkdir()
        self.bin = self.dir / 'bin'
        self.bin.mkdir()
        self.log = self.dir / 'openwiz.log'
        self.spec = self.dir / 'spec.json'
        self.exe = self.bin / 'openwiz'
        self.exe.write_text('#!/bin/sh\nexec "%s" -I "%s" "$@"\n' % (sys.executable, self.dir / 'openwiz.py'),
                            encoding='utf-8')
        self.exe.chmod(0o755)
        (self.dir / 'openwiz.py').write_text(FAKE_OPENWIZ, encoding='utf-8')
        path_parts = [p for p in os.environ.get('PATH', '').split(os.pathsep)
                      if not (Path(p) / 'openwiz').exists()]
        self.base_path = os.pathsep.join(path_parts)
        self.env = dict(
            os.environ,
            HOME=str(self.home),
            PATH=os.pathsep.join([str(self.bin), self.base_path]),
            FAKE_OPENWIZ_LOG=str(self.log),
            FAKE_OPENWIZ_SPEC=str(self.spec),
        )

    def reply(self, payload=None, *, raw=None, code=0, stderr=''):
        stdout = raw if raw is not None else (json.dumps(payload) + '\n' if payload is not None else '')
        self.spec.write_text(json.dumps({'stdout': stdout, 'stderr': stderr, 'exit': code}), encoding='utf-8')

    def calls(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text(encoding='utf-8').splitlines()]

    def cli(self, *args, with_openwiz=True, extra_env=None):
        env = dict(self.env)
        if not with_openwiz:
            env['PATH'] = self.base_path
        if extra_env:
            env.update(extra_env)
        r = subprocess.run([sys.executable, '-I', str(HERE / 'settings.py'), *args],
                           cwd=self.home, env=env, capture_output=True, text=True, timeout=30)
        return r.returncode, r.stdout.strip(), r.stderr.strip()


class SettingsReader(unittest.TestCase):
    def test_reads_openwiz_settings_show_once_and_never_reads_file_directly(self):
        fake = FakeOpenWiz(self)
        fake.reply(show_envelope())
        direct = fake.home / '.openwiz'
        direct.mkdir()
        (direct / 'settings.json').write_text('{"not": "valid"}', encoding='utf-8')

        code, out, err = fake.cli('role', 'builder')
        self.assertEqual((code, err), (0, ''))
        self.assertEqual(fake.calls(), [['settings', 'show', '--json']])
        got = json.loads(out)
        self.assertEqual(got, {
            'role': 'builder',
            'version': 3,
            'harness': 'claude-code',
            'driver_harness': 'claude',
            'model': 'claude-opus-5-5',
            'effort': 'medium',
            'account': 'work',
            'profile': {'variable': 'CLAUDE_CONFIG_DIR', 'folder': '~/.claude-work'},
            'fallback': [
                {
                    'harness': 'claude-code',
                    'model': 'claude-opus-5-5',
                    'effort': 'medium',
                    'account': 'personal',
                }
            ],
        })

    def test_resolves_every_role_including_follows_builder_and_no_profile_account(self):
        fake = FakeOpenWiz(self)
        fake.reply(show_envelope())

        cases = [
            ('orchestrator', 'claude-code', 'claude', 'claude-opus-5-5', 'high', 'work',
             {'variable': 'CLAUDE_CONFIG_DIR', 'folder': '~/.claude-work'}),
            ('small_builder', 'claude-code', 'claude', 'claude-opus-5-5', 'medium', 'work',
             {'variable': 'CLAUDE_CONFIG_DIR', 'folder': '~/.claude-work'}),
            ('fixer', 'claude-code', 'claude', 'claude-sonnet-5-5', 'medium', 'personal',
             {'variable': 'CLAUDE_CONFIG_DIR', 'folder': '~/.claude-personal'}),
            ('reviewer', 'codex', 'codex', 'gpt-6.2-sol', 'medium', 'codex-work', None),
        ]
        for role, harness, driver_harness, model, effort, account, profile in cases:
            with self.subTest(role=role):
                code, out, err = fake.cli('role', role)
                self.assertEqual((code, err), (0, ''))
                got = json.loads(out)
                self.assertEqual(
                    (got['role'], got['version'], got['harness'], got['driver_harness'],
                     got['model'], got['effort'], got['account'], got['profile']),
                    (role, 3, harness, driver_harness, model, effort, account, profile),
                )
        self.assertEqual(len(fake.calls()), len(cases))

    def test_missing_settings_returns_nothing_for_exit_3_or_absent_openwiz(self):
        fake = FakeOpenWiz(self)
        fake.reply(missing_envelope(), code=3)
        self.assertEqual(fake.cli('role', 'builder'), (3, '', ''))
        self.assertEqual(fake.calls(), [['settings', 'show', '--json']])

        self.assertEqual(fake.cli('role', 'builder', with_openwiz=False), (3, '', ''))
        self.assertEqual(fake.calls(), [['settings', 'show', '--json']])

    def test_reserved_account_is_refused_with_a_plain_line_naming_the_setting(self):
        fake = FakeOpenWiz(self)

        doc = full_settings()
        doc['roles']['builder']['account'] = 'family'
        fake.reply(show_envelope(doc))
        code, out, err = fake.cli('role', 'builder')
        self.assertEqual((code, err), (1, ''))
        self.assertIn('roles.builder.account', out)
        self.assertIn('accounts.family.reserved', out)
        self.assertNotIn('\n', out)

        code, out, err = fake.cli('role', 'small_builder')
        self.assertEqual((code, err), (1, ''))
        self.assertIn('roles.small_builder', out)
        self.assertIn('accounts.family.reserved', out)

        doc2 = full_settings()
        doc2['roles']['builder']['fallback'][0]['account'] = 'family'
        fake.reply(show_envelope(doc2))
        code, out, err = fake.cli('role', 'builder')
        self.assertEqual((code, err), (1, ''))
        self.assertIn('roles.builder.fallback[0].account', out)
        self.assertIn('accounts.family.reserved', out)

    def test_not_set_and_waits_roles_refuse_naming_the_setting(self):
        fake = FakeOpenWiz(self)
        doc = full_settings()
        doc['roles']['builder'] = 'not set'
        doc['roles']['reviewer'] = 'waits'
        doc['roles']['fixer'] = 'follows builder'
        doc['roles']['small_builder'] = 'follows builder'
        fake.reply(show_envelope(doc))

        for role, expected in (
            ('builder', 'roles.builder'),
            ('reviewer', 'roles.reviewer'),
            ('fixer', 'roles.fixer'),
            ('small_builder', 'roles.small_builder'),
        ):
            with self.subTest(role=role):
                code, out, err = fake.cli('role', role)
                self.assertEqual((code, err), (1, ''))
                self.assertIn(expected, out)
                self.assertNotIn('\n', out)

    def test_failed_malformed_or_ambiguous_cli_answers_fail_closed_without_leaking_raw_output(self):
        fake = FakeOpenWiz(self)
        token = 'sk-' + 'synsecret' + '0123456789abcdef'
        cases = [
            ('exit 1 error', {'raw': json.dumps({'schema': 'openwiz.cli-error.v1', 'code': 'read_failed', 'message': token}), 'code': 1}),
            ('exit 2 usage', {'raw': json.dumps({'schema': 'openwiz.cli-error.v1', 'code': 'usage', 'message': token}), 'code': 2}),
            ('exit 5 refused', {'payload': {'schema': 'openwiz.settings-cli.v1', 'kind': 'refused', 'reason': token}, 'code': 5}),
            ('exit 3 wrong envelope', {'payload': {'schema': 'openwiz.settings-cli.v1', 'kind': 'missing', 'extra': True}, 'code': 3}),
            ('exit 3 empty', {'raw': '', 'code': 3}),
            ('exit 0 missing envelope', {'payload': missing_envelope(), 'code': 0}),
            ('exit 0 extra key', {'payload': {**show_envelope(), 'extra': 1}, 'code': 0}),
            ('exit 0 duplicate key', {'raw': '{"schema":"openwiz.settings-cli.v1","schema":"openwiz.settings-cli.v1","kind":"show","settings":{}}\n', 'code': 0}),
            ('exit 0 truncated', {'raw': '{"schema":"openwiz.settings-cli.v1"', 'code': 0}),
            ('exit 0 non-json', {'raw': 'not json ' + token + '\n', 'code': 0}),
        ]
        for name, spec in cases:
            with self.subTest(name=name):
                fake.reply(**spec)
                code, out, err = fake.cli('role', 'builder')
                self.assertEqual(code, 2, (out, err))
                self.assertEqual(out, '')
                self.assertNotIn(token, err)

    def test_contract_schema_and_cross_section_invalid_settings_fail_closed(self):
        fake = FakeOpenWiz(self)

        def broken(edit):
            doc = full_settings()
            edit(doc)
            return show_envelope(doc)

        cases = [
            ('missing last_used_at on key', broken(lambda d: d['keys']['eval'].pop('last_used_at'))),
            ('bad last_used_at on key', broken(lambda d: d['keys']['eval'].__setitem__('last_used_at', 'yesterday'))),
            ('cross-family reviewer', broken(lambda d: d['roles'].__setitem__('reviewer', {
                'harness': 'claude-code', 'model': 'claude-sonnet-5-5', 'effort': 'medium', 'account': 'work', 'fallback': []
            }))),
            ('reviewer follows builder', broken(lambda d: d['roles'].__setitem__('reviewer', 'follows builder'))),
            ('key-shaped model', broken(lambda d: d['roles']['builder'].__setitem__('model', 'sk-' + '0' * 24))),
            ('at in account label', broken(lambda d: d['accounts'].__setitem__('a@b', {
                'harness': 'codex', 'host': 'local', 'reserved': False
            }))),
            ('history gap', broken(lambda d: d['history'].pop(0))),
            ('unknown field', broken(lambda d: d.__setitem__('extra', True))),
            ('overflow for reviewer', broken(lambda d: d['hosts']['overflow'].__setitem__('serves', 'reviewer'))),
            ('host driver off', broken(lambda d: d['drivers'].__setitem__('boat', False))),
            ('folder traversal', broken(lambda d: d['accounts']['work']['profile'].__setitem__('folder', '~/../outside'))),
            ('folder absolute', broken(lambda d: d['accounts']['work']['profile'].__setitem__('folder', '/etc/claude'))),
            ('account harness mismatch', broken(lambda d: d['roles']['builder'].__setitem__('account', 'codex-work'))),
            ('missing account', broken(lambda d: d['roles']['builder'].__setitem__('account', 'ghost'))),
            ('other role reserved account', broken(lambda d: d['roles']['orchestrator'].__setitem__('account', 'family'))),
        ]
        for name, payload in cases:
            with self.subTest(name=name):
                fake.reply(payload)
                code, out, err = fake.cli('role', 'builder')
                self.assertEqual(code, 2, (name, out, err))
                self.assertEqual(out, '')

    def test_failed_read_leaves_no_state_and_retry_succeeds(self):
        fake = FakeOpenWiz(self)
        fake.reply(raw='broken\n', code=1)
        self.assertEqual(fake.cli('role', 'builder')[0], 2)
        self.assertEqual(list(fake.home.iterdir()), [])

        fake.reply(show_envelope())
        code, out, err = fake.cli('role', 'builder')
        self.assertEqual((code, err), (0, ''))
        self.assertEqual(json.loads(out)['version'], 3)
        self.assertEqual(len(fake.calls()), 2)

    def test_expand_profile_never_reads_folder_and_rejects_bad_home_or_traversal(self):
        mod = load_settings_module()
        with tempfile.TemporaryDirectory(prefix='settings-profile-') as tmp:
            home = Path(tmp) / 'home'
            home.mkdir()
            locked = home / '.claude-work'
            locked.mkdir()
            locked.chmod(0o000)
            try:
                got = mod.expand_profile({'variable': 'CLAUDE_CONFIG_DIR', 'folder': '~/.claude-work'},
                                         {'HOME': str(home)})
                self.assertEqual(got, ('CLAUDE_CONFIG_DIR', str(locked)))
                missing = mod.expand_profile({'variable': 'CLAUDE_CONFIG_DIR', 'folder': '~/.never-created'},
                                             {'HOME': str(home)})
                self.assertEqual(missing, ('CLAUDE_CONFIG_DIR', str(home / '.never-created')))
            finally:
                locked.chmod(stat.S_IRWXU)

            for bad_env in ({}, {'HOME': 'relative/path'}):
                with self.assertRaises(mod.Unreadable):
                    mod.expand_profile({'variable': 'CLAUDE_CONFIG_DIR', 'folder': '~/.claude-work'}, bad_env)
            for bad_profile in (
                {'variable': 'bad_lower', 'folder': '~/.claude-work'},
                {'variable': 'CLAUDE_CONFIG_DIR', 'folder': '~/../escape'},
                {'variable': 'CLAUDE_CONFIG_DIR', 'folder': '/abs/path'},
                {'variable': 'CLAUDE_CONFIG_DIR', 'folder': '~/.claude-work', 'extra': '1'},
            ):
                with self.assertRaises(mod.Unreadable):
                    mod.expand_profile(bad_profile, {'HOME': str(home)})


if __name__ == '__main__':
    unittest.main()
