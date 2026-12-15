#!/usr/bin/env python3
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True

HERE = Path(__file__).resolve().parent
SKILL_ROOT = HERE.parent
SCRIPT = HERE / 'propose.py'
GIT_ORIGIN = runpy.run_path(str(HERE / 'fixtures/git_origin.py'))['env']
REPO = 'synthetic-owner/synthetic-repo'
FLEET_MD = (
    '# Fleet settings\n\n## GitHub identity\n\n| Setting | Value |\n| --- | --- |\n'
    '| Record authors | `openwiz[bot]`, `synthetic-owner` |\n'
)
CONTRACT_FIXTURE = (
    b'openwiz:setting-proposal v1\n'
    b'path: roles.builder.effort\n'
    b'current: medium\n'
    b'proposed: high\n'
    b'reason: Two builds stalled on medium effort and passed on high.\n'
    b'role: orchestrator\n'
)


def base_settings():
    return {
        'schema': 'openwiz.settings.v1',
        'roles': {
            'orchestrator': {
                'harness': 'claude-code',
                'model': 'syn-claude-1',
                'effort': 'medium',
                'account': 'work',
                'fallback': [],
            },
            'builder': {
                'harness': 'claude-code',
                'model': 'syn-claude-1',
                'effort': 'medium',
                'account': 'work',
                'fallback': [],
            },
            'fixer': 'follows builder',
            'reviewer': {
                'harness': 'codex',
                'model': 'syn-codex-1',
                'effort': 'high',
                'account': 'review',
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
            'review': {
                'harness': 'codex',
                'host': 'local',
                'reserved': False,
            },
        },
        'hosts': {
            'home': {'orchestrator': 'local', 'builder': 'local', 'reviewer': 'local'},
            'overflow': None,
            'max_agents': None,
            'projects': {'synthetic-owner/repo.one': ['local']},
        },
        'drivers': {'local': True},
        'budgets': {
            'local:claude-code:work': {
                'amount': 50,
                'unit': 'percent',
                'by': '2026-06-01T00:00:00Z',
            }
        },
        'keys': {
            'devin': {
                'store': 'macos-keychain',
                'entry': 'openwiz-devin',
                'opt_in': True,
                'on': False,
                'set_at': None,
            }
        },
        'channels': {'t3': True, 'slack': False},
        'telemetry': False,
        'updates': 'ask',
        'version': 1,
        'changed_at': '2026-05-01T00:00:00Z',
        'changed_by': 'fill',
        'history': [],
    }


def make_comment(cid, body, login='openwiz[bot]'):
    return {
        'id': cid,
        'body': body,
        'user': {'login': login},
        'created_at': '2026-05-01T00:00:00Z',
    }


class World:
    def __init__(self, test, settings=None, **extra):
        self.dir = Path(tempfile.mkdtemp(prefix='propose-test-'))
        test.addCleanup(shutil.rmtree, self.dir, True)
        self.bin_dir = self.dir / 'bin'
        self.bin_dir.mkdir()
        self.calls_log = self.dir / 'gh-calls.log'
        self.path = self.dir / 'world.json'
        value = {
            'repo': REPO,
            'me': 'openwiz[bot]',
            'fleet_md': FLEET_MD,
            'next_id': 5000,
            'comments': {},
            'writes': [],
            'faults': {},
        }
        value.update(extra)
        self.save(value)
        self.install_gh()
        for name in ('room-cli', 'claude', 'codex', 'boat', 'openwiz'):
            stub = self.bin_dir / name
            stub.write_text('#!/bin/sh\necho "stub: no %s in tests" >&2\nexit 1\n' % name)
            stub.chmod(0o755)
        self.settings_path = self.dir / '.openwiz' / 'settings.json'
        self.settings_path.parent.mkdir(parents=True, exist_ok=True)
        doc = base_settings() if settings is None else settings
        if doc is not None:
            self.settings_path.write_text(json.dumps(doc, indent=2) + '\n', encoding='utf-8')
        self.env = dict(
            os.environ,
            PATH='%s:%s' % (self.bin_dir, os.environ['PATH']),
            FAKE_WORLD=str(self.path),
            XDG_STATE_HOME=str(self.dir / 'state'),
        )
        self.env.update(GIT_ORIGIN(self.dir, {value['repo']: value['fleet_md']}))

    def install_gh(self, fail_get_comments=False):
        gh = self.bin_dir / 'gh'
        guard = ''
        if fail_get_comments:
            guard = (
                'case " $* " in *"/issues/"*"/comments"*)\n'
                '  case " $* " in *"POST"*);; *) echo "HTTP 502" >&2; exit 1;; esac\n'
                '  ;;\nesac\n'
            )
        gh.write_text(
            '#!/bin/sh\n'
            'printf "%%s\\n" "$*" >> "%s"\n'
            '%s'
            'exec "%s" -I "%s" "$@"\n'
            % (self.calls_log, guard, sys.executable, HERE / 'fixtures/fake_github.py'),
            encoding='utf-8',
        )
        gh.chmod(0o755)

    def load(self):
        return json.loads(self.path.read_text(encoding='utf-8'))

    def save(self, value):
        self.path.write_text(json.dumps(value), encoding='utf-8')

    def update(self, **changes):
        value = self.load()
        value.update(changes)
        self.save(value)

    def writes(self):
        return self.load()['writes']

    def gh_calls(self):
        if not self.calls_log.exists():
            return []
        return self.calls_log.read_text(encoding='utf-8').splitlines()

    def run(self, *args, cwd=None):
        result = subprocess.run(
            [sys.executable, '-I', str(SCRIPT), *map(str, args)],
            capture_output=True,
            text=True,
            env=self.env,
            cwd=cwd or self.dir,
            timeout=60,
        )
        return result.returncode, result.stdout, result.stderr


class ProposeTests(unittest.TestCase):
    def test_posts_exact_contract_fixture_bytes_and_leaves_settings_untouched(self):
        world = World(self)
        before_bytes = world.settings_path.read_bytes()
        code, stdout, stderr = world.run(
            'post', REPO, '42',
            '--path', 'roles.builder.effort',
            '--proposed', 'high',
            '--reason', 'Two builds stalled on medium effort and passed on high.',
            '--role', 'orchestrator',
            '--settings', str(world.settings_path),
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(stdout.strip(), 'posted 5001')
        writes = world.writes()
        self.assertEqual(len(writes), 1)
        self.assertEqual(writes[0]['post'], 42)
        self.assertEqual(writes[0]['body'].encode('utf-8'), CONTRACT_FIXTURE)
        self.assertEqual(world.settings_path.read_bytes(), before_bytes)

    def test_reads_nested_dotted_boolean_null_and_absent_optional_paths(self):
        cases = [
            ('telemetry', 'true', 'false', 'Enable telemetry opt-in.', 'fleet'),
            ('hosts.projects.synthetic-owner/repo.one', '["local","boat"]', '["local"]', 'Add boat host.', 'builder'),
            ('budgets.local:claude-code:work.amount', '75', '50', 'Increase budget.', 'orchestrator'),
            ('hosts.max_agents', '4', 'null', 'Cap concurrent agents.', 'reviewer'),
            ('drivers.boat', 'true', 'not set', 'Turn on boat driver.', 'fixer'),
            ('channels.slack', 'true', 'false', 'Enable slack updates.', 'small_builder'),
            ('accounts.work.profile.folder', '~/.claude-alt', '~/.claude-work', 'Use alt profile.', 'orchestrator'),
            ('keys.devin.on', 'true', 'false', 'Enable devin key.', 'orchestrator'),
        ]
        for idx, (path, proposed, expected_current, reason, role) in enumerate(cases, start=10):
            with self.subTest(path=path):
                world = World(self)
                code, stdout, stderr = world.run(
                    'post', REPO, str(idx),
                    '--path', path,
                    '--proposed', proposed,
                    '--reason', reason,
                    '--role', role,
                    '--settings', str(world.settings_path),
                )
                self.assertEqual(code, 0, stderr)
                self.assertTrue(stdout.strip().startswith('posted '))
                expected = (
                    f'openwiz:setting-proposal v1\n'
                    f'path: {path}\n'
                    f'current: {expected_current}\n'
                    f'proposed: {proposed}\n'
                    f'reason: {reason}\n'
                    f'role: {role}\n'
                )
                self.assertEqual(world.writes()[0]['body'], expected)

    def test_refuses_unknown_and_fixed_paths_without_posting(self):
        bad_paths = [
            'unknown.path',
            'roles.builder.unknown',
            'roles.admin.effort',
            'schema',
            'channels.t3',
            'updates',
            'version',
            'changed_at',
            'changed_by',
            'history',
            'hosts.overflow.serves',
            'keys.devin.opt_in',
            'keys.devin.set_at',
            'keys.devin.value',
            'hosts.projects.not-a-repo',
            'budgets.bad-lane',
            'drivers.Bad_Host',
            'accounts.bad@label.host',
        ]
        for path in bad_paths:
            with self.subTest(path=path):
                world = World(self)
                code, _, stderr = world.run(
                    'post', REPO, '42',
                    '--path', path,
                    '--proposed', 'high',
                    '--reason', 'Synthetic test.',
                    '--role', 'orchestrator',
                    '--settings', str(world.settings_path),
                )
                self.assertEqual(code, 1)
                self.assertTrue(stderr.strip())
                self.assertEqual(world.writes(), [])
                self.assertEqual(world.gh_calls(), [])

    def test_refuses_noop_invalid_role_multiline_and_overlong_without_posting(self):
        world = World(self)
        cases = [
            ('roles.builder.effort', 'medium', 'Same value.', 'orchestrator'),
            ('roles.builder.effort', 'high', 'Bad role.', 'admin'),
            ('roles.builder.effort', 'high\nextra', 'Multiline value.', 'orchestrator'),
            ('roles.builder.effort', 'high', 'Line one\nLine two', 'orchestrator'),
            ('roles.builder.effort', 'high', 'Has\x1bescape', 'orchestrator'),
            ('roles.builder.effort', 'high', '   ', 'orchestrator'),
            ('roles.builder.effort', 'x ' * 85, 'Too long value.', 'orchestrator'),
            ('roles.builder.effort', 'high', 'word ' * 45, 'orchestrator'),
        ]
        for path, proposed, reason, role in cases:
            with self.subTest(proposed=proposed, reason=reason, role=role):
                code, _, _ = world.run(
                    'post', REPO, '42',
                    '--path', path,
                    '--proposed', proposed,
                    '--reason', reason,
                    '--role', role,
                    '--settings', str(world.settings_path),
                )
                self.assertEqual(code, 1)
        self.assertEqual(world.writes(), [])
        self.assertEqual(world.gh_calls(), [])

    def test_refuses_key_shaped_and_private_values_without_posting_or_echoing(self):
        secrets = [
            'sk' + '-1234567890abcdef1234',
            'gh' + 'p_1234567890abcdef1234',
            'github' + '_pat_1234567890abcdef',
            'gl' + 'pat-1234567890abcdef',
            'xox' + 'b-1234567890',
            'AK' + 'IA1234567890ABCDEF',
            'AI' + 'za1234567890abcdefghij',
            'ey' + 'JhbGciOiJIUzI1NiJ9.payload',
            '-----' + 'BEGIN PRIVATE KEY-----',
            'A1b2C3d4E5f6G7h8I9j0' + 'K1l2M3n4O5p6Q7r8S9t0U1v2',
            'alice@' + 'company.example',
            '/Users/' + 'alice/project',
            '/home/' + 'bob/project',
            'thr' + '_12345678',
            'acct' + '_12345678',
            'loop' + '_12345678',
        ]
        for secret in secrets:
            for field in ('proposed', 'reason'):
                with self.subTest(field=field, secret=secret):
                    world = World(self)
                    proposed = secret if field == 'proposed' else 'high'
                    reason = f'Use {secret} here.' if field == 'reason' else 'Valid reason.'
                    code, stdout, stderr = world.run(
                        'post', REPO, '42',
                        '--path', 'roles.builder.effort',
                        '--proposed', proposed,
                        '--reason', reason,
                        '--role', 'orchestrator',
                        '--settings', str(world.settings_path),
                    )
                    self.assertEqual(code, 1)
                    self.assertNotIn(secret, stdout)
                    self.assertNotIn(secret, stderr)
                    self.assertEqual(world.writes(), [])
                    self.assertEqual(world.gh_calls(), [])

    def test_refuses_duplicate_open_proposal_on_same_issue_and_allows_other_path_or_issue(self):
        world = World(self)
        code, stdout, stderr = world.run(
            'post', REPO, '42',
            '--path', 'roles.builder.effort',
            '--proposed', 'high',
            '--reason', 'First proposal.',
            '--role', 'orchestrator',
            '--settings', str(world.settings_path),
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(stdout.strip(), 'posted 5001')

        code, _, stderr = world.run(
            'post', REPO, '42',
            '--path', 'roles.builder.effort',
            '--proposed', 'low',
            '--reason', 'Duplicate open proposal.',
            '--role', 'builder',
            '--settings', str(world.settings_path),
        )
        self.assertEqual(code, 1)
        self.assertIn('5001', stderr)
        self.assertEqual(len(world.writes()), 1)

        code, _, stderr = world.run(
            'post', REPO, '42',
            '--path', 'telemetry',
            '--proposed', 'true',
            '--reason', 'Different setting path.',
            '--role', 'orchestrator',
            '--settings', str(world.settings_path),
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(len(world.writes()), 2)

        code, _, stderr = world.run(
            'post', REPO, '43',
            '--path', 'roles.builder.effort',
            '--proposed', 'high',
            '--reason', 'Different issue.',
            '--role', 'orchestrator',
            '--settings', str(world.settings_path),
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(len(world.writes()), 3)

    def test_answered_proposal_allows_new_proposal_only_after_record_author_decision(self):
        proposal_body = CONTRACT_FIXTURE.decode('utf-8')
        world = World(
            self,
            next_id=5010,
            comments={
                '42': [
                    make_comment(5001, proposal_body, login='openwiz[bot]'),
                    make_comment(5002, 'openwiz:setting-decision v1 5001 declined', login='outsider'),
                    make_comment(5003, 'openwiz:setting-decision v1 9999 declined', login='synthetic-owner'),
                ]
            },
        )
        code, _, _ = world.run(
            'post', REPO, '42',
            '--path', 'roles.builder.effort',
            '--proposed', 'high',
            '--reason', 'Still open because outsider and wrong id do not close 5001.',
            '--role', 'orchestrator',
            '--settings', str(world.settings_path),
        )
        self.assertEqual(code, 1)
        self.assertEqual(world.writes(), [])

        data = world.load()
        data['comments']['42'].append(
            make_comment(5004, 'openwiz:setting-decision v1 5001 declined', login='synthetic-owner')
        )
        world.save(data)
        code, stdout, stderr = world.run(
            'post', REPO, '42',
            '--path', 'roles.builder.effort',
            '--proposed', 'high',
            '--reason', 'Re-propose after owner declined 5001.',
            '--role', 'orchestrator',
            '--settings', str(world.settings_path),
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(stdout.strip(), 'posted 5011')
        self.assertEqual(len(world.writes()), 1)

        data = world.load()
        data['comments']['42'].append(
            make_comment(5015, 'openwiz:setting-decision v1\nproposal: 5011\ndecision: approved\n', login='openwiz[bot]')
        )
        world.save(data)
        code, stdout, stderr = world.run(
            'post', REPO, '42',
            '--path', 'roles.builder.effort',
            '--proposed', 'low',
            '--reason', 'Multi-line record-author decision also closes prior proposal.',
            '--role', 'orchestrator',
            '--settings', str(world.settings_path),
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(stdout.strip(), 'posted 5012')
        self.assertEqual(len(world.writes()), 2)

    def test_fails_closed_on_unreadable_settings_or_github_and_recovers(self):
        world = World(self)
        world.settings_path.unlink()
        code, _, _ = world.run(
            'post', REPO, '42',
            '--path', 'roles.builder.effort',
            '--proposed', 'high',
            '--reason', 'Missing file.',
            '--role', 'orchestrator',
            '--settings', str(world.settings_path),
        )
        self.assertEqual(code, 1)
        self.assertEqual(world.gh_calls(), [])

        world.settings_path.write_text('{"schema":"openwiz.settings.v1","telemetry":false,"telemetry":true}\n', encoding='utf-8')
        code, _, _ = world.run(
            'post', REPO, '42',
            '--path', 'telemetry',
            '--proposed', 'true',
            '--reason', 'Duplicate key file.',
            '--role', 'orchestrator',
            '--settings', str(world.settings_path),
        )
        self.assertEqual(code, 1)
        self.assertEqual(world.gh_calls(), [])

        world = World(self)
        world.install_gh(fail_get_comments=True)
        before_bytes = world.settings_path.read_bytes()
        code, _, _ = world.run(
            'post', REPO, '42',
            '--path', 'roles.builder.effort',
            '--proposed', 'high',
            '--reason', 'Unreadable thread.',
            '--role', 'orchestrator',
            '--settings', str(world.settings_path),
        )
        self.assertEqual(code, 1)
        self.assertEqual(world.writes(), [])
        self.assertEqual(world.settings_path.read_bytes(), before_bytes)

        world.install_gh(fail_get_comments=False)
        code, stdout, stderr = world.run(
            'post', REPO, '42',
            '--path', 'roles.builder.effort',
            '--proposed', 'high',
            '--reason', 'Recovered read.',
            '--role', 'orchestrator',
            '--settings', str(world.settings_path),
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(stdout.strip(), 'posted 5001')

    def test_write_faults_fail_closed(self):
        for kind in ('fail', 'lost'):
            with self.subTest(fault=kind):
                world = World(self, faults={'post': kind})
                code, _, stderr = world.run(
                    'post', REPO, '42',
                    '--path', 'roles.builder.effort',
                    '--proposed', 'high',
                    '--reason', 'Faulty write.',
                    '--role', 'orchestrator',
                    '--settings', str(world.settings_path),
                )
                self.assertEqual(code, 1)
                self.assertTrue(stderr.strip())

    def test_dry_run_and_bad_arguments(self):
        world = World(self)
        code, stdout, stderr = world.run(
            'post', REPO, '42',
            '--path', 'roles.builder.effort',
            '--proposed', 'high',
            '--reason', 'Two builds stalled on medium effort and passed on high.',
            '--role', 'orchestrator',
            '--settings', str(world.settings_path),
            '--dry-run',
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(stdout.encode('utf-8'), CONTRACT_FIXTURE)
        self.assertEqual(world.gh_calls(), [])

        for bad in (
            ('post',),
            ('unknown-cmd',),
            ('post', 'bad-repo', '42', '--path', 'telemetry', '--proposed', 'true', '--reason', 'x', '--role', 'fleet'),
            ('post', REPO, '0', '--path', 'telemetry', '--proposed', 'true', '--reason', 'x', '--role', 'fleet'),
        ):
            with self.subTest(args=bad):
                code, _, _ = world.run(*bad)
                self.assertIn(code, (1, 2))
        self.assertEqual(world.gh_calls(), [])

    def test_no_write_check_fails_on_seeded_writes_and_passes_on_real_skill(self):
        world = World(self)
        code, stdout, stderr = world.run('check-no-writes', '--root', str(SKILL_ROOT))
        self.assertEqual(code, 0, stderr)
        self.assertIn('ok', stdout.lower())

        copy_root = world.dir / 'launch-fleet-copy'
        shutil.copytree(SKILL_ROOT, copy_root)
        code, _, stderr = world.run('check-no-writes', '--root', str(copy_root))
        self.assertEqual(code, 0, stderr)

        seeds = [
            ('scripts/seeded_write_text.py', "from pathlib import Path\nPath('.openwiz/settings.json').write_text('{}')\n"),
            ('scripts/seeded_join.py', "from pathlib import Path\np = Path('.openwiz') / 'settings.json'\np.write_bytes(b'{}')\n"),
            ('scripts/seeded_open.py', "p = '.openwiz/settings.json'\nopen(p, 'w').write('{}')\n"),
            ('scripts/seeded_replace.py', "from os import replace\nreplace('tmp.json', '.openwiz/settings.json')\n"),
            ('scripts/seeded_cli.py', "import subprocess\ncmd = ['openwiz', 'settings', 'set', 'telemetry', 'true']\nsubprocess.run(cmd)\n"),
            ('scripts/seeded_shell.sh', "#!/bin/sh\necho '{}' > .openwiz/settings.json\n"),
            ('scripts/seeded_undo.sh', "#!/bin/sh\nopenwiz settings undo\n"),
        ]
        for rel, body in seeds:
            with self.subTest(seed=rel):
                target = copy_root / rel
                target.write_text(body, encoding='utf-8')
                code, _, stderr = world.run('check-no-writes', '--root', str(copy_root))
                target.unlink()
                self.assertEqual(code, 1)
                self.assertIn(rel, stderr)

        code, stdout, stderr = world.run('check-no-writes', '--root', str(copy_root))
        self.assertEqual(code, 0, stderr)
        self.assertIn('ok', stdout.lower())


if __name__ == '__main__':
    unittest.main()
