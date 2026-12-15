#!/usr/bin/env python3
import argparse
from datetime import datetime, timezone
import errno
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import subprocess
import sys

sys.dont_write_bytecode = True

STORES = frozenset((
    'token-service-key', 'boat-env', 'macos-keychain',
    'linux-secret-service', 'env-file', 'cloudroom-secret',
))
ACTORS = frozenset(('Wiz chat', 'settings tab'))
LABEL_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$')
ENTRY_RE = re.compile(r'^[A-Za-z0-9._:/-]{1,128}$')
ENV_VAR_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*$')
BOAT_ENV_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$')
ACCOUNT_RE = re.compile(r'^[A-Za-z0-9._-]{1,64}$')
UTC_RE = re.compile(r'^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$')
ENV_ASSIGN_RE = re.compile(r'^(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=(.*)$')
SAFE_ENV_VAL_RE = re.compile(r'^[A-Za-z0-9_./:@+-]+$')
ARGV_VALUE_RE = re.compile(r'(--value\b|--password\b|--secret\b|<password>|<secret>|<value>)', re.IGNORECASE)
STDIN_HINT_RE = re.compile(r'(\bstdin\b|standard input)', re.IGNORECASE)
SECURITY_INTERACTIVE_RE = re.compile(r'(?:^|\s|\[)-i(?:\s|\]|,|$)|\binteractive\b', re.IGNORECASE)
FILE_FLAGS = ('--from-file', '--value-file', '--from', '--file')
MAX_SECRET_BYTES = 65536
MAX_ENV_FILE_BYTES = 1048576
DEFAULT_TIMEOUT = 30
STRIPPED_ENV_KEYS = frozenset(('OPENWIZ_GITHUB_APP_KEY', 'OPENWIZ_TOKEN_SERVICE'))


class KeysError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def unique_object(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise KeysError(1, 'Refused malformed JSON with duplicate keys from openwiz settings.')
        out[key] = value
    return out


def child_env():
    return {k: v for k, v in os.environ.items() if k not in STRIPPED_ENV_KEYS}


def run_cmd(argv, *, stdin_bytes=None, timeout=DEFAULT_TIMEOUT):
    try:
        return subprocess.run(
            argv, input=stdin_bytes, env=child_env(),
            capture_output=True, timeout=timeout, check=False,
        )
    except FileNotFoundError:
        raise KeysError(1, f'Required executable is not available: {Path(argv[0]).name}.')
    except subprocess.TimeoutExpired:
        raise KeysError(1, f'Command timed out after {timeout}s: {Path(argv[0]).name}.')
    except OSError:
        raise KeysError(1, f'Failed to run command: {Path(argv[0]).name}.')


def resolve_openwiz(explicit):
    candidate = explicit or os.environ.get('OPENWIZ_BIN') or shutil.which('openwiz')
    if not candidate:
        raise KeysError(1, 'Could not find the openwiz executable.')
    return candidate


def is_git_dir(folder):
    return (folder / '.git').exists() or (
        (folder / 'HEAD').exists() and ((folder / 'objects').exists() or (folder / 'config').exists())
    )


def validate_safe_root(path, label):
    if not path.is_absolute() or '..' in path.parts:
        raise KeysError(2, f'The {label} must be an absolute path without parent traversal segments.')
    for ancestor in (path, *path.parents):
        if ancestor.is_symlink():
            raise KeysError(5, f'Refused symlink in {label} path.')
        if ancestor.exists() and is_git_dir(ancestor):
            raise KeysError(5, f'Refused {label} inside a Git repository.')


def resolve_state_dir(explicit):
    if explicit:
        path = Path(explicit)
    elif os.environ.get('OPENWIZ_STATE_DIR'):
        path = Path(os.environ['OPENWIZ_STATE_DIR'])
    else:
        xdg = Path(os.environ.get('XDG_STATE_HOME', ''))
        path = (xdg if xdg.is_absolute() else Path.home() / '.local' / 'state') / 'openwiz'
    validate_safe_root(path, 'state directory')
    return path


def resolve_env_file(explicit, state_dir):
    if explicit:
        path = Path(explicit)
    elif os.environ.get('OPENWIZ_KEYS_ENV_FILE'):
        path = Path(os.environ['OPENWIZ_KEYS_ENV_FILE'])
    else:
        path = state_dir / 'keys.env'
    if not path.is_absolute() or path.name in ('', '.', '..'):
        raise KeysError(2, 'Environment file path must be an absolute file path.')
    validate_safe_root(path.parent, 'env-file directory')
    if path.exists() and path.is_symlink():
        raise KeysError(5, 'Refused symlink as env-file target.')
    return path


def validate_key_name(name):
    if not isinstance(name, str) or not LABEL_RE.fullmatch(name):
        raise KeysError(2, 'Key name must be 1 to 32 letters, digits, hyphens or underscores.')


def validate_entry(entry):
    if not isinstance(entry, str) or not ENTRY_RE.fullmatch(entry):
        raise KeysError(2, 'Key entry name is invalid.')
    if entry.startswith('/') or entry.endswith('/') or '//' in entry:
        raise KeysError(2, 'Key entry must stay inside its store without leading or empty slashes.')
    if any(part in ('.', '..') for part in entry.split('/')):
        raise KeysError(2, 'Key entry must not contain dot path segments.')


def validate_key_row(row):
    if not isinstance(row, dict):
        raise KeysError(1, 'Malformed key row in openwiz settings.')
    if 'value' in row:
        raise KeysError(5, 'Refused settings key row containing a value field.')
    store, entry = row.get('store'), row.get('entry')
    if store not in STORES:
        raise KeysError(5, 'Unsupported key store kind in openwiz settings.')
    validate_entry(entry)
    return store, entry


def read_json_doc(raw, source):
    try:
        doc = json.loads(raw.decode('utf-8'), object_pairs_hook=unique_object)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise KeysError(1, f'Invalid JSON returned by {source}.')
    if not isinstance(doc, dict) or doc.get('schema') != 'openwiz.settings-cli.v1':
        raise KeysError(1, f'Unexpected answer shape from {source}.')
    return doc


def read_settings(openwiz_bin, timeout):
    proc = run_cmd([openwiz_bin, 'settings', 'show', '--json'], timeout=timeout)
    if proc.returncode != 0:
        raise KeysError(1, 'Failed to read settings via openwiz settings show --json.')
    doc = read_json_doc(proc.stdout, 'openwiz settings show --json')
    settings = doc.get('settings')
    if doc.get('kind') != 'show' or not isinstance(settings, dict) or not isinstance(settings.get('keys'), dict):
        raise KeysError(1, 'Settings payload is missing the keys section.')
    return settings


def update_set_at(openwiz_bin, key_name, value_str, actor, timeout):
    proc = run_cmd(
        [openwiz_bin, 'settings', 'set', f'keys.{key_name}.set_at', value_str, '--by', actor, '--json'],
        timeout=timeout,
    )
    if proc.returncode != 0:
        raise KeysError(1, f'Failed to update keys.{key_name}.set_at in openwiz settings.')
    doc = read_json_doc(proc.stdout, 'openwiz settings set')
    if doc.get('kind') != 'changed':
        raise KeysError(1, 'Unexpected answer shape from openwiz settings set.')


def read_bounded_fd(fd, limit, label):
    chunks, total = [], 0
    while True:
        chunk = os.read(fd, 8192)
        if not chunk:
            return b''.join(chunks)
        total += len(chunk)
        if total > limit:
            raise KeysError(2, f'{label} exceeds maximum allowed size.')
        chunks.append(chunk)


def inspect_secret_card(card_path):
    # SECURITY: Any regular file owned by the current user is marked for immediate
    # unlinking even on validation failure; symlinks and foreign files are never followed.
    try:
        fd = os.open(Path(card_path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            return None, None, KeysError(5, 'Refused symlink as secret card file.')
        if exc.errno == errno.ENOENT:
            return None, None, KeysError(3, 'Secret card file was not found.')
        return None, None, KeysError(1, 'Secret card file could not be opened.')
    unlink_id = None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return None, None, KeysError(5, 'Secret card path must be a regular file.')
        if info.st_uid != os.getuid():
            return None, None, KeysError(5, 'Secret card file must be owned by the current user.')
        unlink_id = (info.st_dev, info.st_ino)
        if info.st_nlink != 1:
            return None, unlink_id, KeysError(5, 'Refused hard-linked secret card file.')
        if info.st_mode & 0o077 != 0:
            return None, unlink_id, KeysError(5, 'Secret card file must be owner-only (mode 0600).')
        if info.st_size == 0:
            return None, unlink_id, KeysError(2, 'Secret card file is empty.')
        if info.st_size > MAX_SECRET_BYTES:
            return None, unlink_id, KeysError(2, 'Secret card file exceeds maximum allowed size.')
        data = read_bounded_fd(fd, MAX_SECRET_BYTES, 'Secret card file')
        if not data:
            return None, unlink_id, KeysError(2, 'Secret card file is empty.')
        return data, unlink_id, None
    except KeysError as err:
        return None, unlink_id, err
    except OSError:
        return None, unlink_id, KeysError(1, 'Secret card file could not be read.')
    finally:
        os.close(fd)


def unlink_secret_card(card_path, expected_id):
    if expected_id is None:
        return
    path = Path(card_path)
    try:
        info = os.lstat(path)
        if stat.S_ISREG(info.st_mode) and (info.st_dev, info.st_ino) == expected_id:
            os.unlink(path)
    except OSError:
        pass


def check_dir_fd(fd):
    info = os.fstat(fd)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077 != 0:
        raise KeysError(5, 'Directory permissions must be owner-only (0700).')


def open_private_dir(root_path, subparts, create):
    if create:
        missing, cursor = [], root_path
        while not cursor.exists():
            missing.append(cursor)
            cursor = cursor.parent
        for folder in reversed(missing):
            try:
                os.mkdir(folder, 0o700)
                os.chmod(folder, 0o700)
            except FileExistsError:
                pass
            except OSError:
                raise KeysError(1, 'Could not create private key directory.')
    try:
        fd = os.open(root_path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        raise KeysError(1, 'Could not open private key directory.')
    try:
        check_dir_fd(fd)
        for part in subparts:
            if create:
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
                except OSError:
                    raise KeysError(1, 'Could not create private key subdirectory.')
            try:
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            except FileNotFoundError:
                raise KeysError(3, 'Key store directory was not found.')
            except OSError:
                raise KeysError(1, 'Could not open private key subdirectory.')
            try:
                check_dir_fd(child)
            except Exception:
                os.close(child)
                raise
            os.close(fd)
            fd = child
        return fd
    except Exception:
        os.close(fd)
        raise


def atomic_write_private(dir_fd, leaf, content_bytes):
    try:
        existing = os.stat(leaf, dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        existing = None
    except OSError:
        raise KeysError(1, 'Could not inspect destination file.')
    if existing is not None and (not stat.S_ISREG(existing.st_mode) or existing.st_uid != os.getuid()):
        raise KeysError(5, 'Refused non-regular or foreign destination file.')

    tmp_name = f'.{leaf}.{secrets.token_hex(8)}.tmp'
    try:
        tmp_fd = os.open(tmp_name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dir_fd)
    except OSError:
        raise KeysError(1, 'Could not create temporary file for atomic write.')

    closed = False
    try:
        os.fchmod(tmp_fd, 0o600)
        view, written = memoryview(content_bytes), 0
        while written < len(view):
            step = os.write(tmp_fd, view[written:])
            if step <= 0:
                raise OSError('short write')
            written += step
        os.fsync(tmp_fd)
        os.close(tmp_fd)
        closed = True
        os.replace(tmp_name, leaf, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        os.fsync(dir_fd)
    except OSError:
        if not closed:
            try:
                os.close(tmp_fd)
            except OSError:
                pass
        try:
            os.unlink(tmp_name, dir_fd=dir_fd)
        except OSError:
            pass
        raise KeysError(1, 'Atomic write to key store failed; existing file was preserved.')


def store_token_service_key(state_dir, entry, secret_bytes):
    parts = entry.split('/')
    if any(p.startswith('-') for p in parts):
        raise KeysError(2, 'Key entry segments must not start with a hyphen.')
    dir_fd = open_private_dir(state_dir, parts[:-1], create=True)
    try:
        atomic_write_private(dir_fd, parts[-1], secret_bytes)
    finally:
        os.close(dir_fd)


def remove_token_service_key(state_dir, entry):
    parts = entry.split('/')
    dir_fd = open_private_dir(state_dir, parts[:-1], create=False)
    try:
        try:
            info = os.stat(parts[-1], dir_fd=dir_fd, follow_symlinks=False)
        except FileNotFoundError:
            raise KeysError(3, 'Key file was not found in token-service-key store.')
        except OSError:
            raise KeysError(1, 'Could not inspect key file.')
        if not stat.S_ISREG(info.st_mode):
            raise KeysError(5, 'Refused removing non-regular key file.')
        try:
            os.unlink(parts[-1], dir_fd=dir_fd)
            os.fsync(dir_fd)
        except OSError:
            raise KeysError(1, 'Could not remove key file.')
    finally:
        os.close(dir_fd)


def read_existing_env_lines(dir_fd, leaf):
    try:
        fd = os.open(leaf, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise KeysError(5, 'Refused symlink as env-file.') if exc.errno == errno.ELOOP else KeysError(1, 'Could not open existing env-file.')
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid() or info.st_mode & 0o077 != 0:
            raise KeysError(5, 'Existing env-file must be a regular owner-only (0600) file.')
        if info.st_size > MAX_ENV_FILE_BYTES:
            raise KeysError(1, 'Existing env-file exceeds size limit.')
        raw = read_bounded_fd(fd, MAX_ENV_FILE_BYTES, 'Existing env-file')
    except OSError:
        raise KeysError(1, 'Could not read existing env-file.')
    finally:
        os.close(fd)
    try:
        return raw.decode('utf-8').splitlines()
    except UnicodeDecodeError:
        raise KeysError(1, 'Existing env-file is not valid UTF-8.')


def format_env_assignment(var_name, value):
    if SAFE_ENV_VAL_RE.fullmatch(value):
        return f'{var_name}={value}'
    escaped = value.replace("'", "'\"'\"'")
    return f"{var_name}='{escaped}'"


def parse_env_lines(lines, target_var):
    matches = []
    for index, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or stripped.startswith('#'):
            continue
        match = ENV_ASSIGN_RE.fullmatch(line)
        if not match:
            raise KeysError(5, 'Refused env-file with a malformed line; existing file was preserved.')
        if match.group(1) == target_var:
            matches.append(index)
    if len(matches) > 1:
        raise KeysError(5, 'Refused env-file with duplicate entries for the key; existing file was preserved.')
    return matches[0] if matches else None


def decode_single_line(secret_bytes, store_name):
    try:
        value = secret_bytes.decode('utf-8')
    except UnicodeDecodeError:
        raise KeysError(2, f'{store_name} secret must be valid UTF-8.')
    if '\n' in value or '\r' in value or '\x00' in value:
        raise KeysError(2, f'{store_name} secret must be a single line without null bytes.')
    return value


def store_env_file(env_path, entry, secret_bytes):
    if not ENV_VAR_RE.fullmatch(entry):
        raise KeysError(2, 'env-file entry must be a valid environment variable name.')
    value = decode_single_line(secret_bytes, 'env-file')
    dir_fd = open_private_dir(env_path.parent, [], create=True)
    try:
        lines = read_existing_env_lines(dir_fd, env_path.name)
        formatted = format_env_assignment(entry, value)
        if lines is None:
            new_lines = [formatted]
        else:
            existing_idx = parse_env_lines(lines, entry)
            new_lines = list(lines)
            if existing_idx is not None:
                new_lines[existing_idx] = formatted
            else:
                new_lines.append(formatted)
        atomic_write_private(dir_fd, env_path.name, ('\n'.join(new_lines) + '\n').encode('utf-8'))
    finally:
        os.close(dir_fd)


def remove_env_file(env_path, entry):
    if not ENV_VAR_RE.fullmatch(entry):
        raise KeysError(2, 'env-file entry must be a valid environment variable name.')
    dir_fd = open_private_dir(env_path.parent, [], create=False)
    try:
        lines = read_existing_env_lines(dir_fd, env_path.name)
        if lines is None:
            raise KeysError(3, 'env-file was not found.')
        existing_idx = parse_env_lines(lines, entry)
        if existing_idx is None:
            raise KeysError(3, 'Key entry was not found in env-file.')
        kept = [line for idx, line in enumerate(lines) if idx != existing_idx]
        payload = ('\n'.join(kept) + '\n').encode('utf-8') if kept else b''
        atomic_write_private(dir_fd, env_path.name, payload)
    finally:
        os.close(dir_fd)


def resolve_store_bin(explicit, default_names):
    if explicit:
        return explicit
    for candidate in default_names:
        if os.path.isabs(candidate) and os.access(candidate, os.X_OK):
            return candidate
        if not os.path.isabs(candidate):
            found = shutil.which(candidate)
            if found:
                return found
    raise KeysError(1, f'Could not find store executable ({default_names[-1]}).')


def probe_help(argv, timeout):
    proc = run_cmd(argv, timeout=timeout)
    return proc.returncode, (proc.stdout + b'\n' + proc.stderr).decode('utf-8', 'replace')


def detect_file_flag(help_text):
    for flag in FILE_FLAGS:
        if re.search(rf'(?:^|\s){re.escape(flag)}(?:\s|=|$)', help_text):
            return flag
    return None


def split_boat_entry(entry, default_env):
    if '/' in entry:
        env_name, var_name = entry.split('/', 1)
    elif ':' in entry:
        env_name, var_name = entry.split(':', 1)
    else:
        env_name, var_name = default_env, entry
    if not BOAT_ENV_RE.fullmatch(env_name) or not ENV_VAR_RE.fullmatch(var_name):
        raise KeysError(2, 'Invalid boat-env environment or variable entry name.')
    return env_name, var_name


def require_cloudroom_driver_on(settings):
    drivers = settings.get('drivers')
    if not isinstance(drivers, dict) or drivers.get('cloudroom') is not True:
        raise KeysError(5, 'Refused: cloudroom-secret cannot be used while the CloudRoom driver is off.')


def store_cli_secret(store, store_bin, args, entry, secret_bytes):
    if entry.startswith('-'):
        raise KeysError(2, 'Key entry must not start with a hyphen.')
    if store == 'linux-secret-service':
        rc, help_text = probe_help([store_bin, 'store', '--help'], args.timeout)
        if rc != 0 and 'secret-tool' not in help_text.lower() and 'usage' not in help_text.lower():
            raise KeysError(1, 'Could not read linux-secret-service store --help.')
        if ARGV_VALUE_RE.search(help_text) and not STDIN_HINT_RE.search(help_text):
            raise KeysError(5, 'Refused: linux-secret-service store command accepts values only on the command line.')
        proc = run_cmd([store_bin, 'store', f'--label=OpenWiz {args.key}', 'service', entry],
                       stdin_bytes=secret_bytes, timeout=args.timeout)
        if proc.returncode != 0:
            raise KeysError(1, 'linux-secret-service store command failed.')
        return

    if store == 'macos-keychain':
        if not ACCOUNT_RE.fullmatch(args.account):
            raise KeysError(2, 'Invalid macOS keychain account attribute.')
        value = decode_single_line(secret_bytes, 'macos-keychain')
        _, help_text = probe_help([store_bin, '-h'], args.timeout)
        if not SECURITY_INTERACTIVE_RE.search(help_text):
            raise KeysError(5, 'Refused: macos-keychain store command accepts values only on the command line (no -i stdin mode).')
        escaped = value.replace('\\', '\\\\').replace('"', '\\"')
        line = f'add-generic-password -U -a {args.account} -s {entry} -w "{escaped}"\n'.encode('utf-8')
        proc = run_cmd([store_bin, '-i'], stdin_bytes=line, timeout=args.timeout)
        combined = (proc.stdout + b'\n' + proc.stderr).decode('utf-8', 'replace')
        if proc.returncode != 0 or 'security:' in combined.lower():
            raise KeysError(1, 'macos-keychain store command failed.')
        return

    if store == 'boat-env':
        boat_env = args.boat_env or os.environ.get('OPENWIZ_BOAT_ENV') or 'base'
        env_name, var_name = split_boat_entry(entry, boat_env)
        rc, help_text = probe_help([store_bin, 'env', 'set-var', '--help'], args.timeout)
        if rc != 0:
            raise KeysError(1, 'Could not read boat env set-var --help.')
        if STDIN_HINT_RE.search(help_text):
            proc = run_cmd([store_bin, 'env', 'set-var', env_name, var_name],
                           stdin_bytes=secret_bytes, timeout=args.timeout)
        else:
            flag = detect_file_flag(help_text)
            if not flag:
                raise KeysError(5, 'Refused: boat-env store command accepts values only on the command line.')
            proc = run_cmd([store_bin, 'env', 'set-var', env_name, var_name, flag, str(args.secret_file)],
                           timeout=args.timeout)
        if proc.returncode != 0:
            raise KeysError(1, 'boat-env store command failed.')
        return

    rc, help_text = probe_help([store_bin, 'secret', 'set', '--help'], args.timeout)
    if rc != 0:
        raise KeysError(1, 'Could not read cloudroom-secret set --help.')
    if re.search(r'(?:^|\s)--stdin(?:\s|$)', help_text):
        proc = run_cmd([store_bin, 'secret', 'set', entry, '--stdin'],
                       stdin_bytes=secret_bytes, timeout=args.timeout)
    elif STDIN_HINT_RE.search(help_text):
        proc = run_cmd([store_bin, 'secret', 'set', entry], stdin_bytes=secret_bytes, timeout=args.timeout)
    else:
        flag = detect_file_flag(help_text)
        if not flag:
            raise KeysError(5, 'Refused: cloudroom-secret store command accepts values only on the command line.')
        proc = run_cmd([store_bin, 'secret', 'set', entry, flag, str(args.secret_file)], timeout=args.timeout)
    if proc.returncode != 0:
        raise KeysError(1, 'cloudroom-secret store command failed.')


def remove_cli_secret(store, store_bin, args, entry):
    if entry.startswith('-'):
        raise KeysError(2, 'Key entry must not start with a hyphen.')
    if store == 'linux-secret-service':
        argv = [store_bin, 'clear', 'service', entry]
    elif store == 'macos-keychain':
        if not ACCOUNT_RE.fullmatch(args.account):
            raise KeysError(2, 'Invalid macOS keychain account attribute.')
        argv = [store_bin, 'delete-generic-password', '-a', args.account, '-s', entry]
    elif store == 'boat-env':
        boat_env = args.boat_env or os.environ.get('OPENWIZ_BOAT_ENV') or 'base'
        env_name, var_name = split_boat_entry(entry, boat_env)
        argv = [store_bin, 'env', 'rm-var', env_name, var_name]
    else:
        _, help_text = probe_help([store_bin, 'secret', '--help'], args.timeout)
        subcmd = next((c for c in ('rm', 'remove', 'delete') if re.search(rf'(?:^|[\s|<]){c}(?:[\s|>]|$)', help_text)), 'rm')
        argv = [store_bin, 'secret', subcmd, entry]
    if run_cmd(argv, timeout=args.timeout).returncode != 0:
        raise KeysError(1, f'{store} remove command failed.')


STORE_BINS = {
    'linux-secret-service': ('/usr/bin/secret-tool', 'secret-tool'),
    'macos-keychain': ('/usr/bin/security', 'security'),
    'boat-env': ('boat',),
    'cloudroom-secret': ('room-cli',),
}


def cmd_store(args):
    secret_bytes, unlink_id, card_err = inspect_secret_card(args.secret_file)
    try:
        if card_err is not None:
            raise card_err
        validate_key_name(args.key)
        if args.by not in ACTORS:
            raise KeysError(2, '--by must be "Wiz chat" or "settings tab".')
        now = args.now or datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        if not UTC_RE.fullmatch(now):
            raise KeysError(2, '--now must be a UTC timestamp (YYYY-MM-DDTHH:MM:SSZ).')
        if not (1 <= args.timeout <= 300):
            raise KeysError(2, '--timeout must be between 1 and 300 seconds.')

        openwiz_bin = resolve_openwiz(args.openwiz)
        settings = read_settings(openwiz_bin, args.timeout)
        row = settings['keys'].get(args.key)
        if row is None:
            raise KeysError(3, f'Key "{args.key}" is not listed in openwiz settings.')
        store, entry = validate_key_row(row)

        if store == 'token-service-key':
            store_token_service_key(resolve_state_dir(args.state_dir), entry, secret_bytes)
        elif store == 'env-file':
            state_dir = None if args.env_file else resolve_state_dir(args.state_dir)
            store_env_file(resolve_env_file(args.env_file, state_dir), entry, secret_bytes)
        else:
            if store == 'cloudroom-secret':
                require_cloudroom_driver_on(settings)
            store_bin = resolve_store_bin(args.store_bin, STORE_BINS[store])
            store_cli_secret(store, store_bin, args, entry, secret_bytes)

        update_set_at(openwiz_bin, args.key, now, args.by, args.timeout)
        if args.json:
            print(json.dumps({'action': 'store', 'key': args.key, 'store': store, 'entry': entry, 'set_at': now}))
        else:
            print(f'Stored {args.key} in {store} ({entry}).')
        return 0
    finally:
        unlink_secret_card(args.secret_file, unlink_id)


def cmd_remove(args):
    validate_key_name(args.key)
    if args.by not in ACTORS:
        raise KeysError(2, '--by must be "Wiz chat" or "settings tab".')
    if not (1 <= args.timeout <= 300):
        raise KeysError(2, '--timeout must be between 1 and 300 seconds.')

    openwiz_bin = resolve_openwiz(args.openwiz)
    settings = read_settings(openwiz_bin, args.timeout)
    row = settings['keys'].get(args.key)
    if row is None:
        raise KeysError(3, f'Key "{args.key}" is not listed in openwiz settings.')
    store, entry = validate_key_row(row)

    if store == 'token-service-key':
        remove_token_service_key(resolve_state_dir(args.state_dir), entry)
    elif store == 'env-file':
        state_dir = None if args.env_file else resolve_state_dir(args.state_dir)
        remove_env_file(resolve_env_file(args.env_file, state_dir), entry)
    else:
        if store == 'cloudroom-secret':
            require_cloudroom_driver_on(settings)
        store_bin = resolve_store_bin(args.store_bin, STORE_BINS[store])
        remove_cli_secret(store, store_bin, args, entry)

    update_set_at(openwiz_bin, args.key, 'null', args.by, args.timeout)
    if args.json:
        print(json.dumps({'action': 'remove', 'key': args.key, 'store': store, 'entry': entry, 'set_at': None}))
    else:
        print(f'Removed {args.key} from {store} ({entry}).')
    return 0


def cmd_check(args):
    if not (1 <= args.timeout <= 300):
        raise KeysError(2, '--timeout must be between 1 and 300 seconds.')
    openwiz_bin = resolve_openwiz(args.openwiz)
    keys = read_settings(openwiz_bin, args.timeout)['keys']
    names = [args.key] if args.key is not None else sorted(keys)
    rows = []
    for name in names:
        validate_key_name(name)
        row = keys.get(name)
        if row is None:
            raise KeysError(3, f'Key "{name}" is not listed in openwiz settings.')
        store, entry = validate_key_row(row)
        rows.append({
            'key': name, 'store': store, 'entry': entry, 'on': bool(row.get('on')),
            'set_at': row.get('set_at'), 'last_used_at': row.get('last_used_at') or 'never',
        })
    if args.json:
        print(json.dumps({'action': 'check', **rows[0]} if args.key is not None else {'action': 'check', 'keys': rows}))
    else:
        for item in rows:
            status = 'on' if item['on'] else 'off'
            set_at = item['set_at'] or 'not set'
            print(f"{item['key']}: {item['store']} ({item['entry']}), {status}, set_at={set_at}, last_used_at={item['last_used_at']}.")
    return 0


def build_parser():
    parser = argparse.ArgumentParser(prog='keys.py', description='Store, remove and check OpenWiz keys safely.')
    sub = parser.add_subparsers(dest='command', required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument('--openwiz')
    common.add_argument('--state-dir')
    common.add_argument('--env-file')
    common.add_argument('--store-bin')
    common.add_argument('--boat-env')
    common.add_argument('--account', default='openwiz')
    common.add_argument('--by', default='Wiz chat')
    common.add_argument('--timeout', type=int, default=DEFAULT_TIMEOUT)
    common.add_argument('--json', action='store_true')

    p_store = sub.add_parser('store', parents=[common])
    p_store.add_argument('--key', required=True)
    p_store.add_argument('--secret-file', required=True)
    p_store.add_argument('--now')
    p_store.set_defaults(func=cmd_store)

    p_remove = sub.add_parser('remove', parents=[common])
    p_remove.add_argument('--key', required=True)
    p_remove.set_defaults(func=cmd_remove)

    p_check = sub.add_parser('check')
    p_check.add_argument('--key')
    p_check.add_argument('--openwiz')
    p_check.add_argument('--timeout', type=int, default=DEFAULT_TIMEOUT)
    p_check.add_argument('--json', action='store_true')
    p_check.set_defaults(func=cmd_check)
    return parser


def main(argv=None):
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
        return args.func(args)
    except KeysError as err:
        sys.stderr.write(err.message.splitlines()[0] + '\n')
        return err.code
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2
    except Exception:
        sys.stderr.write('Unexpected error while handling key operation.\n')
        return 1


if __name__ == '__main__':
    sys.exit(main())
