#!/usr/bin/env python3
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest

sys.dont_write_bytecode = True

SKILL_DIR = Path(__file__).resolve().parents[1]
SCRIPT = SKILL_DIR / 'scripts' / 'keys.py'
SYN_UTC = '2026-12-08T06:30:00Z'


def write_executable(path, source):
    path.write_text(textwrap.dedent(source).lstrip(), encoding='utf-8')
    path.chmod(0o700)
    return path


def base_settings(cloudroom_on=False):
    return {
        'schema': 'openwiz.settings.v1',
        'roles': {
            'orchestrator': 'not set',
            'builder': 'not set',
            'fixer': 'not set',
            'reviewer': 'not set',
            'small_builder': 'not set',
        },
        'accounts': {},
        'hosts': {
            'home': {
                'orchestrator': 'local',
                'builder': 'local',
                'reviewer': 'local',
            },
            'overflow': None,
            'max_agents': None,
            'projects': {},
        },
        'drivers': {
            'local': True,
            'boat': True,
            'cloudroom': cloudroom_on,
        },
        'budgets': {},
        'keys': {
            'github-app': {
                'store': 'token-service-key',
                'entry': 'service/app/private-key.pem',
                'opt_in': False,
                'on': True,
                'set_at': None,
                'last_used_at': 'never',
            },
            'eval': {
                'store': 'env-file',
                'entry': 'OPENWIZ_EVAL_KEY',
                'opt_in': True,
                'on': True,
                'set_at': None,
                'last_used_at': 'never',
            },
            'devin': {
                'store': 'linux-secret-service',
                'entry': 'openwiz-devin',
                'opt_in': True,
                'on': True,
                'set_at': None,
                'last_used_at': 'never',
            },
            'conductor': {
                'store': 'macos-keychain',
                'entry': 'openwiz-conductor',
                'opt_in': True,
                'on': True,
                'set_at': None,
                'last_used_at': 'never',
            },
            'boat-eval': {
                'store': 'boat-env',
                'entry': 'prod/OPENWIZ_BOAT_EVAL',
                'opt_in': True,
                'on': True,
                'set_at': None,
                'last_used_at': 'never',
            },
            'boat-bare': {
                'store': 'boat-env',
                'entry': 'SYN_ENTRY_B',
                'opt_in': True,
                'on': True,
                'set_at': None,
                'last_used_at': 'never',
            },
            'cr-eval': {
                'store': 'cloudroom-secret',
                'entry': 'OPENWIZ_CR_EVAL',
                'opt_in': True,
                'on': True,
                'set_at': None,
                'last_used_at': 'never',
            },
        },
        'channels': {'t3': True},
        'telemetry': False,
        'updates': 'ask',
        'version': 1,
        'changed_at': '2026-12-01T00:00:00Z',
        'changed_by': 'fill',
        'history': [],
    }


FAKE_OPENWIZ = r'''
#!/usr/bin/env python3
import json
import os
from pathlib import Path
import sys

state_path = Path(os.environ['FAKE_OPENWIZ_STATE'])
log_path = Path(os.environ['FAKE_OPENWIZ_LOG'])
mode = os.environ.get('FAKE_OPENWIZ_MODE', 'ok')

record = {
    'argv': sys.argv[1:],
    'env_keys': sorted(os.environ.keys()),
    'env_values': list(os.environ.values()),
}
with log_path.open('a', encoding='utf-8') as handle:
    handle.write(json.dumps(record) + '\n')

args = sys.argv[1:]
if len(args) >= 2 and args[0] == 'settings' and args[1] == 'show':
    if mode == 'bad-json':
        sys.stdout.write('{not valid json\n')
        sys.exit(0)
    if mode == 'dup-json':
        sys.stdout.write('{"schema":"openwiz.settings-cli.v1","kind":"show","kind":"show","settings":{}}\n')
        sys.exit(0)
    if mode == 'show-fail':
        sys.stderr.write('settings unreadable\n')
        sys.exit(1)
    settings = json.loads(state_path.read_text(encoding='utf-8'))
    sys.stdout.write(json.dumps({
        'schema': 'openwiz.settings-cli.v1',
        'kind': 'show',
        'settings': settings,
    }) + '\n')
    sys.exit(0)

if len(args) >= 4 and args[0] == 'settings' and args[1] == 'set':
    if mode == 'set-fail':
        sys.stderr.write('refused by settings\n')
        sys.exit(5)
    path = args[2]
    raw_val = args[3]
    val = None if raw_val == 'null' else raw_val
    if '--by' not in args:
        sys.stderr.write('missing --by\n')
        sys.exit(2)
    by_idx = args.index('--by') + 1
    by_val = args[by_idx] if by_idx < len(args) else ''
    if by_val not in ('Wiz chat', 'settings tab'):
        sys.stderr.write('bad --by\n')
        sys.exit(2)
    settings = json.loads(state_path.read_text(encoding='utf-8'))
    parts = path.split('.')
    if len(parts) != 3 or parts[0] != 'keys' or parts[2] != 'set_at':
        sys.stderr.write('unexpected path\n')
        sys.exit(2)
    key_name = parts[1]
    if key_name not in settings['keys']:
        sys.stderr.write('unknown key\n')
        sys.exit(5)
    old = settings['keys'][key_name]['set_at']
    settings['keys'][key_name]['set_at'] = val
    settings['version'] += 1
    state_path.write_text(json.dumps(settings), encoding='utf-8')
    sys.stdout.write(json.dumps({
        'schema': 'openwiz.settings-cli.v1',
        'kind': 'changed',
        'version': settings['version'],
        'changes': [{'path': path, 'old': old, 'new': val}],
    }) + '\n')
    sys.exit(0)

sys.stderr.write('unsupported openwiz invocation\n')
sys.exit(2)
'''


FAKE_STORE = r'''
#!/usr/bin/env python3
import json
import os
from pathlib import Path
import sys
import time

kind = os.environ['FAKE_STORE_KIND']
mode = os.environ.get('FAKE_STORE_MODE', 'stdin')
log_path = Path(os.environ['FAKE_STORE_LOG'])
db_path = Path(os.environ['FAKE_STORE_DB'])


def snapshot_proc():
    entries = []
    proc = Path('/proc')
    if proc.is_dir():
        for entry in proc.iterdir():
            if not entry.name.isdigit():
                continue
            try:
                raw = (entry / 'cmdline').read_bytes()
            except OSError:
                continue
            if raw:
                entries.append(raw.replace(b'\x00', b' ').decode('utf-8', 'replace'))
    return entries


def log_call(payload):
    with log_path.open('a', encoding='utf-8') as handle:
        handle.write(json.dumps(payload) + '\n')


def load_db():
    if db_path.exists():
        return json.loads(db_path.read_text(encoding='utf-8'))
    return {}


def save_db(data):
    db_path.write_text(json.dumps(data), encoding='utf-8')


args = sys.argv[1:]

if '--help' in args or '-h' in args:
    if mode == 'help-fail':
        sys.stderr.write('help unavailable\n')
        sys.exit(1)
    if kind == 'linux-secret-service':
        if mode == 'argv-only':
            sys.stdout.write('usage: secret-tool store --label=LABEL --value PASSWORD attribute value\n')
        else:
            sys.stdout.write('usage: secret-tool store --label="label" attribute value ... (reads secret from stdin)\n')
        sys.exit(0)
    if kind == 'macos-keychain':
        if mode == 'argv-only':
            sys.stdout.write('Usage: security [-h] [-q] [command]\n  add-generic-password -s service -a account -w password\n')
        else:
            sys.stdout.write('Usage: security [-h] [-i] [-l] [-p prompt] [-q] [-v] [command]\n  -i    Run in interactive mode.\n')
        sys.exit(0)
    if kind == 'boat-env':
        if mode == 'argv-only':
            sys.stdout.write('Usage: boat env set-var <environment> <KEY> <VALUE>\nPass the value on the command line.\n')
        elif mode == 'file':
            sys.stdout.write('Usage: boat env set-var <environment> <KEY> --from-file <path>\nRead value from a file.\n')
        else:
            sys.stdout.write('Usage: boat env set-var <environment> <KEY>\nReads the variable value from standard input (stdin).\n')
        sys.exit(0)
    if kind == 'cloudroom-secret':
        if args[:2] == ['secret', '--help']:
            sys.stdout.write('Usage: room-cli secret <set|rm>\n')
            sys.exit(0)
        if mode == 'argv-only':
            sys.stdout.write('Usage: room-cli secret set <NAME> <VALUE>\nValue is passed as an argument.\n')
        elif mode == 'file':
            sys.stdout.write('Usage: room-cli secret set <NAME> --from-file <path>\nRead secret from a file.\n')
        else:
            sys.stdout.write('Usage: room-cli secret set <NAME> --stdin\nRead secret from standard input.\n')
        sys.exit(0)

if mode == 'timeout':
    time.sleep(5)
    sys.exit(0)

stdin_data = ''
if not sys.stdin.isatty():
    stdin_data = sys.stdin.read()

file_data = None
file_mode = None
for flag in ('--from-file', '--value-file', '--from', '--file'):
    if flag in args:
        idx = args.index(flag) + 1
        if idx < len(args):
            target = Path(args[idx])
            file_mode = target.stat().st_mode & 0o777
            file_data = target.read_text(encoding='utf-8')

log_call({
    'argv': args,
    'env': dict(os.environ),
    'stdin': stdin_data,
    'file_data': file_data,
    'file_mode': file_mode,
    'proc_snapshot': snapshot_proc(),
})

if mode == 'write-fail':
    sys.stderr.write('store backend failed with sensitive detail: ' + (stdin_data or file_data or '') + '\n')
    sys.exit(1)

if mode == 'security-line-error' and kind == 'macos-keychain':
    sys.stderr.write('security: SecKeychainItemCreateFromContent: error\n')
    sys.exit(0)

db = load_db()

if kind == 'linux-secret-service':
    if args[:1] == ['store'] and 'service' in args:
        entry = args[args.index('service') + 1]
        db[entry] = stdin_data
        save_db(db)
        sys.exit(0)
    if args[:1] == ['clear'] and 'service' in args:
        entry = args[args.index('service') + 1]
        if entry not in db:
            sys.exit(1)
        del db[entry]
        save_db(db)
        sys.exit(0)

if kind == 'macos-keychain':
    if args == ['-i']:
        db['interactive_stdin'] = stdin_data
        save_db(db)
        sys.exit(0)
    if args[:1] == ['delete-generic-password'] and '-s' in args:
        entry = args[args.index('-s') + 1]
        db['deleted'] = entry
        save_db(db)
        sys.exit(0)

if kind == 'boat-env':
    if args[:2] == ['env', 'set-var']:
        key = f'{args[2]}/{args[3]}'
        db[key] = file_data if file_data is not None else stdin_data
        save_db(db)
        sys.exit(0)
    if args[:2] == ['env', 'rm-var']:
        key = f'{args[2]}/{args[3]}'
        db.pop(key, None)
        db['removed'] = key
        save_db(db)
        sys.exit(0)

if kind == 'cloudroom-secret':
    if args[:2] == ['secret', 'set']:
        db[args[2]] = file_data if file_data is not None else stdin_data
        save_db(db)
        sys.exit(0)
    if args[:2] == ['secret', 'rm']:
        db.pop(args[2], None)
        db['removed'] = args[2]
        save_db(db)
        sys.exit(0)

sys.stderr.write('unexpected store invocation\n')
sys.exit(2)
'''


class KeysScriptTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='wizskills-keys-test-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.tmp.chmod(0o700)
        self.bin_dir = self.tmp / 'bin'
        self.bin_dir.mkdir(mode=0o700)
        self.state_dir = self.tmp / 'state'
        self.state_dir.mkdir(mode=0o700)
        self.card_dir = self.tmp / 'cards'
        self.card_dir.mkdir(mode=0o700)
        self.scratch_tmp = self.tmp / 'tmpdir'
        self.scratch_tmp.mkdir(mode=0o700)
        self.openwiz_state = self.tmp / 'settings.json'
        self.openwiz_log = self.tmp / 'openwiz.log'
        self.openwiz_bin = write_executable(self.bin_dir / 'openwiz', FAKE_OPENWIZ)
        self.write_settings(base_settings(cloudroom_on=False))

    def write_settings(self, data):
        self.openwiz_state.write_text(json.dumps(data), encoding='utf-8')

    def read_settings(self):
        return json.loads(self.openwiz_state.read_text(encoding='utf-8'))

    def make_card(self, content, name='card-secret.txt', mode=0o600):
        path = self.card_dir / name
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding='utf-8')
        path.chmod(mode)
        return path

    def make_store_bin(self, name, kind):
        return write_executable(self.bin_dir / name, FAKE_STORE), kind

    def run_keys(self, args, extra_env=None):
        env = {
            'PATH': '/usr/bin:/bin',
            'HOME': str(self.tmp),
            'TMPDIR': str(self.scratch_tmp),
            'OPENWIZ_STATE_DIR': str(self.state_dir),
            'FAKE_OPENWIZ_STATE': str(self.openwiz_state),
            'FAKE_OPENWIZ_LOG': str(self.openwiz_log),
        }
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            [sys.executable, '-I', str(SCRIPT), *args],
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
        )

    def read_jsonl(self, path):
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines() if line.strip()]

    def assert_no_secret_leak(self, secret, result, store_log=None):
        self.assertNotIn(secret, result.stdout)
        self.assertNotIn(secret, result.stderr)
        for entry in self.read_jsonl(self.openwiz_log):
            self.assertNotIn(secret, ' '.join(entry['argv']))
            for val in entry['env_values']:
                self.assertNotIn(secret, val)
        if store_log is not None:
            for call in self.read_jsonl(store_log):
                self.assertNotIn(secret, ' '.join(call['argv']))
                for k, v in call['env'].items():
                    self.assertNotIn(secret, f'{k}={v}')
                for cmdline in call['proc_snapshot']:
                    self.assertNotIn(secret, cmdline)
        for folder in (self.scratch_tmp, self.card_dir):
            for leftover in folder.rglob('*'):
                if leftover.is_file() and not leftover.is_symlink():
                    self.assertNotIn(secret, leftover.read_text(encoding='utf-8', errors='replace'))

    def test_token_service_key_store_permissions_and_remove(self):
        secret = 'syn-pem-body-not-a-real-key-0001\nline-two-of-syn-pem\n'
        card = self.make_card(secret)
        result = self.run_keys([
            'store', '--key', 'github-app',
            '--secret-file', str(card),
            '--openwiz', str(self.openwiz_bin),
            '--state-dir', str(self.state_dir),
            '--now', SYN_UTC,
        ])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(card.exists())
        target = self.state_dir / 'service' / 'app' / 'private-key.pem'
        self.assertTrue(target.is_file())
        self.assertEqual(target.read_text(encoding='utf-8'), secret)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE((self.state_dir / 'service').stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((self.state_dir / 'service' / 'app').stat().st_mode), 0o700)
        self.assertEqual(self.read_settings()['keys']['github-app']['set_at'], SYN_UTC)
        self.assertEqual(len(result.stdout.strip().splitlines()), 1)
        self.assertIn('github-app', result.stdout)
        self.assertIn('token-service-key', result.stdout)
        self.assert_no_secret_leak(secret, result)

        removed = self.run_keys([
            'remove', '--key', 'github-app',
            '--openwiz', str(self.openwiz_bin),
            '--state-dir', str(self.state_dir),
        ])
        self.assertEqual(removed.returncode, 0, removed.stderr)
        self.assertFalse(target.exists())
        self.assertIsNone(self.read_settings()['keys']['github-app']['set_at'])
        self.assert_no_secret_leak(secret, removed)

    def test_token_service_key_preserves_existing_file_on_failed_read_and_partial_write(self):
        app_dir = self.state_dir / 'service' / 'app'
        app_dir.mkdir(parents=True, mode=0o700)
        (self.state_dir / 'service').chmod(0o700)
        app_dir.chmod(0o700)
        target = app_dir / 'private-key.pem'
        original = 'syn-existing-valid-key-v1\n'
        target.write_text(original, encoding='utf-8')
        target.chmod(0o600)

        empty_card = self.make_card('', name='empty.txt')
        res_empty = self.run_keys([
            'store', '--key', 'github-app',
            '--secret-file', str(empty_card),
            '--openwiz', str(self.openwiz_bin),
            '--state-dir', str(self.state_dir),
            '--now', SYN_UTC,
        ])
        self.assertNotEqual(res_empty.returncode, 0)
        self.assertFalse(empty_card.exists())
        self.assertEqual(target.read_text(encoding='utf-8'), original)
        self.assertIsNone(self.read_settings()['keys']['github-app']['set_at'])

        loose_card = self.make_card('syn-replacement-secret-v2', name='loose.txt', mode=0o644)
        res_loose = self.run_keys([
            'store', '--key', 'github-app',
            '--secret-file', str(loose_card),
            '--openwiz', str(self.openwiz_bin),
            '--state-dir', str(self.state_dir),
            '--now', SYN_UTC,
        ])
        self.assertNotEqual(res_loose.returncode, 0)
        self.assertFalse(loose_card.exists())
        self.assertEqual(target.read_text(encoding='utf-8'), original)
        self.assert_no_secret_leak('syn-replacement-secret-v2', res_loose)

        app_dir.chmod(0o500)
        try:
            write_fail_card = self.make_card('syn-replacement-secret-v3', name='ro.txt')
            res_ro = self.run_keys([
                'store', '--key', 'github-app',
                '--secret-file', str(write_fail_card),
                '--openwiz', str(self.openwiz_bin),
                '--state-dir', str(self.state_dir),
                '--now', SYN_UTC,
            ])
            self.assertNotEqual(res_ro.returncode, 0)
            self.assertFalse(write_fail_card.exists())
            self.assertEqual(target.read_text(encoding='utf-8'), original)
            self.assertEqual(sorted(p.name for p in app_dir.iterdir()), ['private-key.pem'])
            self.assert_no_secret_leak('syn-replacement-secret-v3', res_ro)
        finally:
            app_dir.chmod(0o700)

    def test_env_file_store_update_preserve_remove_and_error_guards(self):
        env_path = self.state_dir / 'keys.env'
        env_path.write_text('# Synthetic keys\n\nOTHER_KEY=syn-keep-other\nOPENWIZ_EVAL_KEY=syn-old-val\n', encoding='utf-8')
        env_path.chmod(0o600)

        secret = 'syn-eval-secret-value-0002'
        card = self.make_card(secret)
        result = self.run_keys([
            'store', '--key', 'eval',
            '--secret-file', str(card),
            '--openwiz', str(self.openwiz_bin),
            '--env-file', str(env_path),
            '--now', SYN_UTC,
        ])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(card.exists())
        self.assertEqual(stat.S_IMODE(env_path.stat().st_mode), 0o600)
        text = env_path.read_text(encoding='utf-8')
        self.assertIn('# Synthetic keys\n', text)
        self.assertIn('OTHER_KEY=syn-keep-other\n', text)
        self.assertIn(f'OPENWIZ_EVAL_KEY={secret}\n', text)
        self.assertNotIn('syn-old-val', text)
        self.assertEqual(self.read_settings()['keys']['eval']['set_at'], SYN_UTC)
        self.assert_no_secret_leak(secret, result)

        multiline_card = self.make_card('syn-line-one\nsyn-line-two', name='multi.txt')
        res_multi = self.run_keys([
            'store', '--key', 'eval',
            '--secret-file', str(multiline_card),
            '--openwiz', str(self.openwiz_bin),
            '--env-file', str(env_path),
            '--now', SYN_UTC,
        ])
        self.assertNotEqual(res_multi.returncode, 0)
        self.assertFalse(multiline_card.exists())
        self.assertEqual(env_path.read_text(encoding='utf-8'), text)
        self.assert_no_secret_leak('syn-line-one', res_multi)

        dup_text = 'OTHER_KEY=syn-keep-other\nOPENWIZ_EVAL_KEY=syn-one\nOPENWIZ_EVAL_KEY=syn-two\n'
        env_path.write_text(dup_text, encoding='utf-8')
        dup_card = self.make_card('syn-third-val', name='dup.txt')
        res_dup = self.run_keys([
            'store', '--key', 'eval',
            '--secret-file', str(dup_card),
            '--openwiz', str(self.openwiz_bin),
            '--env-file', str(env_path),
            '--now', SYN_UTC,
        ])
        self.assertNotEqual(res_dup.returncode, 0)
        self.assertFalse(dup_card.exists())
        self.assertEqual(env_path.read_text(encoding='utf-8'), dup_text)
        self.assert_no_secret_leak('syn-third-val', res_dup)

        corrupt_text = 'OTHER_KEY=syn-keep-other\nCORRUPT_TRUNCATED_LINE\n'
        env_path.write_text(corrupt_text, encoding='utf-8')
        corrupt_card = self.make_card('syn-fourth-val', name='corrupt.txt')
        res_corrupt = self.run_keys([
            'store', '--key', 'eval',
            '--secret-file', str(corrupt_card),
            '--openwiz', str(self.openwiz_bin),
            '--env-file', str(env_path),
            '--now', SYN_UTC,
        ])
        self.assertNotEqual(res_corrupt.returncode, 0)
        self.assertFalse(corrupt_card.exists())
        self.assertEqual(env_path.read_text(encoding='utf-8'), corrupt_text)

        env_path.write_text(text, encoding='utf-8')
        removed = self.run_keys([
            'remove', '--key', 'eval',
            '--openwiz', str(self.openwiz_bin),
            '--env-file', str(env_path),
        ])
        self.assertEqual(removed.returncode, 0, removed.stderr)
        after_rm = env_path.read_text(encoding='utf-8')
        self.assertIn('OTHER_KEY=syn-keep-other\n', after_rm)
        self.assertNotIn('OPENWIZ_EVAL_KEY', after_rm)
        self.assertIsNone(self.read_settings()['keys']['eval']['set_at'])

    def test_linux_secret_service_stdin_and_remove(self):
        store_bin, kind = self.make_store_bin('secret-tool', 'linux-secret-service')
        store_log = self.tmp / 'secret-tool.log'
        store_db = self.tmp / 'secret-tool.db.json'
        secret = 'syn-devin-key-value-0003'
        card = self.make_card(secret)
        env = {
            'FAKE_STORE_KIND': kind,
            'FAKE_STORE_MODE': 'stdin',
            'FAKE_STORE_LOG': str(store_log),
            'FAKE_STORE_DB': str(store_db),
        }
        result = self.run_keys([
            'store', '--key', 'devin',
            '--secret-file', str(card),
            '--openwiz', str(self.openwiz_bin),
            '--store-bin', str(store_bin),
            '--now', SYN_UTC,
        ], extra_env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(card.exists())
        db = json.loads(store_db.read_text(encoding='utf-8'))
        self.assertEqual(db['openwiz-devin'], secret)
        calls = self.read_jsonl(store_log)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]['argv'], ['store', '--label=OpenWiz devin', 'service', 'openwiz-devin'])
        self.assertEqual(calls[0]['stdin'], secret)
        self.assertEqual(self.read_settings()['keys']['devin']['set_at'], SYN_UTC)
        self.assert_no_secret_leak(secret, result, store_log=store_log)

        removed = self.run_keys([
            'remove', '--key', 'devin',
            '--openwiz', str(self.openwiz_bin),
            '--store-bin', str(store_bin),
        ], extra_env=env)
        self.assertEqual(removed.returncode, 0, removed.stderr)
        self.assertNotIn('openwiz-devin', json.loads(store_db.read_text(encoding='utf-8')))
        self.assertIsNone(self.read_settings()['keys']['devin']['set_at'])

    def test_macos_keychain_stdin_interactive_escaping_and_remove(self):
        store_bin, kind = self.make_store_bin('security', 'macos-keychain')
        store_log = self.tmp / 'security.log'
        store_db = self.tmp / 'security.db.json'
        secret = 'syn-conductor-"quoted"\\val-0004'
        card = self.make_card(secret)
        env = {
            'FAKE_STORE_KIND': kind,
            'FAKE_STORE_MODE': 'stdin',
            'FAKE_STORE_LOG': str(store_log),
            'FAKE_STORE_DB': str(store_db),
        }
        result = self.run_keys([
            'store', '--key', 'conductor',
            '--secret-file', str(card),
            '--openwiz', str(self.openwiz_bin),
            '--store-bin', str(store_bin),
            '--now', SYN_UTC,
        ], extra_env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(card.exists())
        calls = self.read_jsonl(store_log)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]['argv'], ['-i'])
        self.assertIn('add-generic-password -U -a openwiz -s openwiz-conductor -w ', calls[0]['stdin'])
        self.assertIn('\\"quoted\\"\\\\val-0004', calls[0]['stdin'])
        self.assertEqual(self.read_settings()['keys']['conductor']['set_at'], SYN_UTC)
        self.assert_no_secret_leak(secret, result, store_log=store_log)

        inject_card = self.make_card('syn-part1\ndelete-generic-password -s victim', name='inject.txt')
        res_inj = self.run_keys([
            'store', '--key', 'conductor',
            '--secret-file', str(inject_card),
            '--openwiz', str(self.openwiz_bin),
            '--store-bin', str(store_bin),
            '--now', SYN_UTC,
        ], extra_env=env)
        self.assertNotEqual(res_inj.returncode, 0)
        self.assertFalse(inject_card.exists())
        self.assertEqual(len(self.read_jsonl(store_log)), 1)

        removed = self.run_keys([
            'remove', '--key', 'conductor',
            '--openwiz', str(self.openwiz_bin),
            '--store-bin', str(store_bin),
        ], extra_env=env)
        self.assertEqual(removed.returncode, 0, removed.stderr)
        self.assertEqual(json.loads(store_db.read_text(encoding='utf-8'))['deleted'], 'openwiz-conductor')
        self.assertIsNone(self.read_settings()['keys']['conductor']['set_at'])

    def test_boat_env_stdin_file_delivery_and_remove(self):
        store_bin, kind = self.make_store_bin('boat', 'boat-env')
        store_log = self.tmp / 'boat.log'
        store_db = self.tmp / 'boat.db.json'
        secret = 'syn-boat-secret-value-0005'
        card = self.make_card(secret)
        env = {
            'FAKE_STORE_KIND': kind,
            'FAKE_STORE_MODE': 'stdin',
            'FAKE_STORE_LOG': str(store_log),
            'FAKE_STORE_DB': str(store_db),
        }
        result = self.run_keys([
            'store', '--key', 'boat-eval',
            '--secret-file', str(card),
            '--openwiz', str(self.openwiz_bin),
            '--store-bin', str(store_bin),
            '--now', SYN_UTC,
        ], extra_env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(card.exists())
        self.assertEqual(json.loads(store_db.read_text(encoding='utf-8'))['prod/OPENWIZ_BOAT_EVAL'], secret)
        calls = self.read_jsonl(store_log)
        self.assertEqual(calls[0]['argv'], ['env', 'set-var', 'prod', 'OPENWIZ_BOAT_EVAL'])
        self.assertEqual(calls[0]['stdin'], secret)
        self.assert_no_secret_leak(secret, result, store_log=store_log)

        secret2 = 'syn-boat-file-secret-0006'
        card2 = self.make_card(secret2, name='boat-file.txt')
        env_file_mode = dict(env, FAKE_STORE_MODE='file')
        result2 = self.run_keys([
            'store', '--key', 'boat-bare',
            '--secret-file', str(card2),
            '--openwiz', str(self.openwiz_bin),
            '--store-bin', str(store_bin),
            '--now', SYN_UTC,
        ], extra_env=env_file_mode)
        self.assertEqual(result2.returncode, 0, result2.stderr)
        self.assertFalse(card2.exists())
        self.assertEqual(json.loads(store_db.read_text(encoding='utf-8'))['base/SYN_ENTRY_B'], secret2)
        calls2 = self.read_jsonl(store_log)
        self.assertEqual(calls2[-1]['file_data'], secret2)
        self.assertEqual(calls2[-1]['file_mode'], 0o600)
        self.assert_no_secret_leak(secret2, result2, store_log=store_log)

        removed = self.run_keys([
            'remove', '--key', 'boat-eval',
            '--openwiz', str(self.openwiz_bin),
            '--store-bin', str(store_bin),
        ], extra_env=env)
        self.assertEqual(removed.returncode, 0, removed.stderr)
        self.assertEqual(json.loads(store_db.read_text(encoding='utf-8'))['removed'], 'prod/OPENWIZ_BOAT_EVAL')
        self.assertIsNone(self.read_settings()['keys']['boat-eval']['set_at'])

    def test_cloudroom_secret_driver_gate_stdin_file_and_remove(self):
        store_bin, kind = self.make_store_bin('room-cli', 'cloudroom-secret')
        store_log = self.tmp / 'room-cli.log'
        store_db = self.tmp / 'room-cli.db.json'
        secret = 'syn-cloudroom-secret-0007'
        env = {
            'FAKE_STORE_KIND': kind,
            'FAKE_STORE_MODE': 'stdin',
            'FAKE_STORE_LOG': str(store_log),
            'FAKE_STORE_DB': str(store_db),
        }

        card_off = self.make_card(secret, name='cr-off.txt')
        res_off = self.run_keys([
            'store', '--key', 'cr-eval',
            '--secret-file', str(card_off),
            '--openwiz', str(self.openwiz_bin),
            '--store-bin', str(store_bin),
            '--now', SYN_UTC,
        ], extra_env=env)
        self.assertEqual(res_off.returncode, 5)
        self.assertFalse(card_off.exists())
        self.assertIn('CloudRoom driver is off', res_off.stderr)
        self.assertEqual(self.read_jsonl(store_log), [])
        self.assertFalse(store_db.exists())
        self.assertIsNone(self.read_settings()['keys']['cr-eval']['set_at'])
        self.assert_no_secret_leak(secret, res_off, store_log=store_log)

        res_rm_off = self.run_keys([
            'remove', '--key', 'cr-eval',
            '--openwiz', str(self.openwiz_bin),
            '--store-bin', str(store_bin),
        ], extra_env=env)
        self.assertEqual(res_rm_off.returncode, 5)
        self.assertEqual(self.read_jsonl(store_log), [])

        self.write_settings(base_settings(cloudroom_on=True))
        card_on = self.make_card(secret, name='cr-on.txt')
        res_on = self.run_keys([
            'store', '--key', 'cr-eval',
            '--secret-file', str(card_on),
            '--openwiz', str(self.openwiz_bin),
            '--store-bin', str(store_bin),
            '--now', SYN_UTC,
        ], extra_env=env)
        self.assertEqual(res_on.returncode, 0, res_on.stderr)
        self.assertFalse(card_on.exists())
        self.assertEqual(json.loads(store_db.read_text(encoding='utf-8'))['OPENWIZ_CR_EVAL'], secret)
        self.assertEqual(self.read_settings()['keys']['cr-eval']['set_at'], SYN_UTC)
        self.assert_no_secret_leak(secret, res_on, store_log=store_log)

        secret_file_mode = 'syn-cloudroom-file-secret-0008'
        card_file = self.make_card(secret_file_mode, name='cr-file.txt')
        res_file = self.run_keys([
            'store', '--key', 'cr-eval',
            '--secret-file', str(card_file),
            '--openwiz', str(self.openwiz_bin),
            '--store-bin', str(store_bin),
            '--now', SYN_UTC,
        ], extra_env=dict(env, FAKE_STORE_MODE='file'))
        self.assertEqual(res_file.returncode, 0, res_file.stderr)
        self.assertFalse(card_file.exists())
        self.assertEqual(json.loads(store_db.read_text(encoding='utf-8'))['OPENWIZ_CR_EVAL'], secret_file_mode)
        self.assert_no_secret_leak(secret_file_mode, res_file, store_log=store_log)

        res_rm = self.run_keys([
            'remove', '--key', 'cr-eval',
            '--openwiz', str(self.openwiz_bin),
            '--store-bin', str(store_bin),
        ], extra_env=env)
        self.assertEqual(res_rm.returncode, 0, res_rm.stderr)
        self.assertEqual(json.loads(store_db.read_text(encoding='utf-8'))['removed'], 'OPENWIZ_CR_EVAL')
        self.assertIsNone(self.read_settings()['keys']['cr-eval']['set_at'])

    def test_argv_only_stores_are_refused_and_write_nothing(self):
        self.write_settings(base_settings(cloudroom_on=True))
        cases = [
            ('devin', 'secret-tool', 'linux-secret-service'),
            ('conductor', 'security', 'macos-keychain'),
            ('boat-eval', 'boat', 'boat-env'),
            ('cr-eval', 'room-cli', 'cloudroom-secret'),
        ]
        for key_name, bin_name, kind in cases:
            with self.subTest(store=kind):
                store_bin, _ = self.make_store_bin(bin_name, kind)
                store_log = self.tmp / f'{kind}-argv.log'
                store_db = self.tmp / f'{kind}-argv.db.json'
                secret = f'syn-argv-only-{kind}-0009'
                card = self.make_card(secret, name=f'{kind}.txt')
                res = self.run_keys([
                    'store', '--key', key_name,
                    '--secret-file', str(card),
                    '--openwiz', str(self.openwiz_bin),
                    '--store-bin', str(store_bin),
                    '--now', SYN_UTC,
                ], extra_env={
                    'FAKE_STORE_KIND': kind,
                    'FAKE_STORE_MODE': 'argv-only',
                    'FAKE_STORE_LOG': str(store_log),
                    'FAKE_STORE_DB': str(store_db),
                })
                self.assertEqual(res.returncode, 5, res.stderr)
                self.assertEqual(len(res.stderr.strip().splitlines()), 1)
                self.assertIn('command line', res.stderr.lower())
                self.assertFalse(card.exists())
                self.assertEqual(self.read_jsonl(store_log), [])
                self.assertFalse(store_db.exists())
                self.assertIsNone(self.read_settings()['keys'][key_name]['set_at'])
                self.assert_no_secret_leak(secret, res, store_log=store_log)

    def test_secret_card_deleted_on_failures_and_symlinks_refused(self):
        store_bin, kind = self.make_store_bin('secret-tool', 'linux-secret-service')
        store_log = self.tmp / 'fail.log'
        store_db = self.tmp / 'fail.db.json'
        secret = 'syn-must-never-echo-on-error-0010'
        card = self.make_card(secret, name='backend-fail.txt')
        res = self.run_keys([
            'store', '--key', 'devin',
            '--secret-file', str(card),
            '--openwiz', str(self.openwiz_bin),
            '--store-bin', str(store_bin),
            '--now', SYN_UTC,
        ], extra_env={
            'FAKE_STORE_KIND': kind,
            'FAKE_STORE_MODE': 'write-fail',
            'FAKE_STORE_LOG': str(store_log),
            'FAKE_STORE_DB': str(store_db),
        })
        self.assertNotEqual(res.returncode, 0)
        self.assertFalse(card.exists())
        self.assertEqual(len(res.stderr.strip().splitlines()), 1)
        self.assert_no_secret_leak(secret, res, store_log=store_log)

        timeout_card = self.make_card('syn-timeout-secret-0011', name='timeout.txt')
        res_to = self.run_keys([
            'store', '--key', 'devin',
            '--secret-file', str(timeout_card),
            '--openwiz', str(self.openwiz_bin),
            '--store-bin', str(store_bin),
            '--timeout', '1',
            '--now', SYN_UTC,
        ], extra_env={
            'FAKE_STORE_KIND': kind,
            'FAKE_STORE_MODE': 'timeout',
            'FAKE_STORE_LOG': str(store_log),
            'FAKE_STORE_DB': str(store_db),
        })
        self.assertNotEqual(res_to.returncode, 0)
        self.assertFalse(timeout_card.exists())
        self.assert_no_secret_leak('syn-timeout-secret-0011', res_to)

        unknown_card = self.make_card('syn-unknown-key-0012', name='unknown.txt')
        res_unk = self.run_keys([
            'store', '--key', 'nonexistent',
            '--secret-file', str(unknown_card),
            '--openwiz', str(self.openwiz_bin),
            '--now', SYN_UTC,
        ])
        self.assertEqual(res_unk.returncode, 3)
        self.assertFalse(unknown_card.exists())
        self.assert_no_secret_leak('syn-unknown-key-0012', res_unk)

        for bad_mode in ('bad-json', 'dup-json', 'show-fail'):
            bad_card = self.make_card(f'syn-{bad_mode}-0013', name=f'{bad_mode}.txt')
            res_bad = self.run_keys([
                'store', '--key', 'github-app',
                '--secret-file', str(bad_card),
                '--openwiz', str(self.openwiz_bin),
                '--now', SYN_UTC,
            ], extra_env={'FAKE_OPENWIZ_MODE': bad_mode})
            self.assertNotEqual(res_bad.returncode, 0)
            self.assertFalse(bad_card.exists())

        real_target = self.tmp / 'untouched-target.txt'
        real_target.write_text('syn-do-not-read-or-delete', encoding='utf-8')
        real_target.chmod(0o600)
        link_card = self.card_dir / 'symlink-card.txt'
        link_card.symlink_to(real_target)
        res_sym = self.run_keys([
            'store', '--key', 'github-app',
            '--secret-file', str(link_card),
            '--openwiz', str(self.openwiz_bin),
            '--state-dir', str(self.state_dir),
            '--now', SYN_UTC,
        ])
        self.assertNotEqual(res_sym.returncode, 0)
        self.assertTrue(real_target.exists())
        self.assertEqual(real_target.read_text(encoding='utf-8'), 'syn-do-not-read-or-delete')
        self.assert_no_secret_leak('syn-do-not-read-or-delete', res_sym)

    def test_path_traversal_and_invalid_inputs_fail_closed(self):
        for bad_entry in ('/etc/passwd', '../escape.pem', 'service/../escape.pem', './key.pem', '-leading-dash'):
            with self.subTest(entry=bad_entry):
                settings = base_settings()
                settings['keys']['github-app']['entry'] = bad_entry
                self.write_settings(settings)
                card = self.make_card('syn-bad-entry-0014', name='bad-entry.txt')
                res = self.run_keys([
                    'store', '--key', 'github-app',
                    '--secret-file', str(card),
                    '--openwiz', str(self.openwiz_bin),
                    '--state-dir', str(self.state_dir),
                    '--now', SYN_UTC,
                ])
                self.assertNotEqual(res.returncode, 0)
                self.assertFalse(card.exists())

        self.write_settings(base_settings())
        bad_actor_card = self.make_card('syn-bad-actor-0015', name='bad-actor.txt')
        res_actor = self.run_keys([
            'store', '--key', 'github-app',
            '--secret-file', str(bad_actor_card),
            '--openwiz', str(self.openwiz_bin),
            '--state-dir', str(self.state_dir),
            '--by', 'github comment',
            '--now', SYN_UTC,
        ])
        self.assertEqual(res_actor.returncode, 2)
        self.assertFalse(bad_actor_card.exists())

        bad_key_card = self.make_card('syn-bad-key-0016', name='bad-key.txt')
        res_key = self.run_keys([
            'store', '--key', 'bad@key',
            '--secret-file', str(bad_key_card),
            '--openwiz', str(self.openwiz_bin),
            '--state-dir', str(self.state_dir),
            '--now', SYN_UTC,
        ])
        self.assertEqual(res_key.returncode, 2)
        self.assertFalse(bad_key_card.exists())

    def test_check_subcommand_read_only_never_reads_stores(self):
        settings = base_settings()
        settings['keys']['devin']['set_at'] = SYN_UTC
        settings['keys']['devin']['last_used_at'] = SYN_UTC
        self.write_settings(settings)
        res = self.run_keys([
            'check', '--key', 'devin',
            '--openwiz', str(self.openwiz_bin),
        ])
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(len(res.stdout.strip().splitlines()), 1)
        self.assertIn('devin', res.stdout)
        self.assertIn('linux-secret-service', res.stdout)
        self.assertIn('openwiz-devin', res.stdout)
        self.assertIn(SYN_UTC, res.stdout)

        res_all = self.run_keys([
            'check', '--openwiz', str(self.openwiz_bin), '--json',
        ])
        self.assertEqual(res_all.returncode, 0, res_all.stderr)
        payload = json.loads(res_all.stdout)
        self.assertEqual(payload['action'], 'check')
        self.assertTrue(any(row['key'] == 'devin' for row in payload['keys']))

    def test_atomic_partial_write_mid_stream_preserves_existing_file(self):
        import importlib.util
        from unittest import mock

        spec = importlib.util.spec_from_file_location('keys_mod', SCRIPT)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        app_dir = self.state_dir / 'service' / 'app'
        app_dir.mkdir(parents=True, mode=0o700)
        (self.state_dir / 'service').chmod(0o700)
        app_dir.chmod(0o700)
        target = app_dir / 'private-key.pem'
        original = b'syn-existing-key-before-partial-write\n'
        target.write_bytes(original)
        target.chmod(0o600)

        real_write = os.write
        calls = {'n': 0}

        def failing_write(fd, data):
            calls['n'] += 1
            if calls['n'] == 1:
                return real_write(fd, bytes(data)[:4])
            raise OSError('simulated mid-write disk full')

        with mock.patch.object(mod.os, 'write', side_effect=failing_write):
            with self.assertRaises(mod.KeysError) as ctx:
                mod.store_token_service_key(self.state_dir, 'service/app/private-key.pem', b'syn-new-key-bytes-0020')
        self.assertEqual(ctx.exception.code, 1)
        self.assertEqual(target.read_bytes(), original)
        self.assertEqual(sorted(p.name for p in app_dir.iterdir()), ['private-key.pem'])

    def test_env_file_quoting_and_permissions_guard(self):
        env_path = self.state_dir / 'keys.env'
        secret = 'syn val "quoted" $VAR'
        card = self.make_card(secret, name='quoted-env.txt')
        res = self.run_keys([
            'store', '--key', 'eval',
            '--secret-file', str(card),
            '--openwiz', str(self.openwiz_bin),
            '--env-file', str(env_path),
            '--now', SYN_UTC,
        ])
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertFalse(card.exists())
        self.assertEqual(env_path.read_text(encoding='utf-8'), f"OPENWIZ_EVAL_KEY='{secret}'\n")
        self.assert_no_secret_leak(secret, res)

        env_path.chmod(0o644)
        card2 = self.make_card('syn-wont-write-loose-env', name='loose-env.txt')
        res2 = self.run_keys([
            'store', '--key', 'eval',
            '--secret-file', str(card2),
            '--openwiz', str(self.openwiz_bin),
            '--env-file', str(env_path),
            '--now', SYN_UTC,
        ])
        self.assertEqual(res2.returncode, 5)
        self.assertFalse(card2.exists())
        self.assertEqual(env_path.read_text(encoding='utf-8'), f"OPENWIZ_EVAL_KEY='{secret}'\n")

    def test_macos_keychain_line_error_and_settings_set_and_git_dir_guards(self):
        store_bin, kind = self.make_store_bin('security', 'macos-keychain')
        store_log = self.tmp / 'sec-err.log'
        store_db = self.tmp / 'sec-err.db.json'
        card = self.make_card('syn-sec-line-err-0021', name='sec-err.txt')
        res = self.run_keys([
            'store', '--key', 'conductor',
            '--secret-file', str(card),
            '--openwiz', str(self.openwiz_bin),
            '--store-bin', str(store_bin),
            '--now', SYN_UTC,
        ], extra_env={
            'FAKE_STORE_KIND': kind,
            'FAKE_STORE_MODE': 'security-line-error',
            'FAKE_STORE_LOG': str(store_log),
            'FAKE_STORE_DB': str(store_db),
        })
        self.assertEqual(res.returncode, 1)
        self.assertFalse(card.exists())
        self.assertIsNone(self.read_settings()['keys']['conductor']['set_at'])
        self.assert_no_secret_leak('syn-sec-line-err-0021', res, store_log=store_log)

        set_fail_card = self.make_card('syn-set-fail-0022', name='set-fail.txt')
        res_sf = self.run_keys([
            'store', '--key', 'github-app',
            '--secret-file', str(set_fail_card),
            '--openwiz', str(self.openwiz_bin),
            '--state-dir', str(self.state_dir),
            '--now', SYN_UTC,
        ], extra_env={'FAKE_OPENWIZ_MODE': 'set-fail'})
        self.assertEqual(res_sf.returncode, 1)
        self.assertFalse(set_fail_card.exists())
        self.assert_no_secret_leak('syn-set-fail-0022', res_sf)

        git_state = self.tmp / 'repo-state'
        git_state.mkdir(mode=0o700)
        (git_state / '.git').mkdir(mode=0o700)
        git_card = self.make_card('syn-git-dir-0023', name='git-dir.txt')
        res_git = self.run_keys([
            'store', '--key', 'github-app',
            '--secret-file', str(git_card),
            '--openwiz', str(self.openwiz_bin),
            '--state-dir', str(git_state),
            '--now', SYN_UTC,
        ])
        self.assertEqual(res_git.returncode, 5)
        self.assertFalse(git_card.exists())


if __name__ == '__main__':
    unittest.main()
