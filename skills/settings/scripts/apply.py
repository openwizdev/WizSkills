#!/usr/bin/env python3
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True

BY_LABEL = 'Wiz chat'
SETTINGS_SCHEMA = 'openwiz.settings-cli.v1'
CLI_ERROR_SCHEMA = 'openwiz.cli-error.v1'
UNDO_HINT = "Say 'undo' to put it back."


def compact_json(value):
    return json.dumps(value, separators=(',', ':'), ensure_ascii=False)


def has_control_bytes(value):
    if isinstance(value, str):
        return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)
    if isinstance(value, list):
        return any(has_control_bytes(item) for item in value)
    if isinstance(value, dict):
        return any(has_control_bytes(k) or has_control_bytes(v) for k, v in value.items())
    return False


def split_path(path):
    if not isinstance(path, str) or not path or has_control_bytes(path):
        raise ValueError('invalid settings path')
    parts, buf, escaped = [], [], False
    for ch in path:
        if escaped:
            buf.append(ch)
            escaped = False
        elif ch == '\\':
            escaped = True
        elif ch == '.':
            part = ''.join(buf)
            if not part:
                raise ValueError('empty segment in settings path')
            parts.append(part)
            buf = []
        else:
            buf.append(ch)
    if escaped:
        raise ValueError('trailing escape in settings path')
    part = ''.join(buf)
    if not part:
        raise ValueError('empty segment in settings path')
    parts.append(part)
    return parts


def get_path(obj, path):
    cur = obj
    for part in split_path(path):
        if not isinstance(cur, dict) or part not in cur:
            return False, None
        cur = cur[part]
    return True, cur


def encode_cli_value(value):
    if has_control_bytes(value):
        raise ValueError('settings value contains control bytes')
    if isinstance(value, str):
        if value == '':
            return json.dumps(value)
        try:
            json.loads(value)
        except ValueError:
            return value
        return json.dumps(value)
    return compact_json(value)


def sanitize_line(text):
    cleaned = ''.join(ch if ord(ch) >= 0x20 and ord(ch) != 0x7F else ' ' for ch in str(text))
    return ' '.join(cleaned.split())


def run_openwiz(openwiz_bin, argv, timeout):
    try:
        proc = subprocess.run(
            [openwiz_bin, *argv],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return 1, None, 'openwiz settings timed out'
    except OSError as exc:
        return 1, None, f'could not run openwiz settings: {sanitize_line(exc)}'

    raw = proc.stdout.strip()
    doc = None
    if raw:
        try:
            doc = json.loads(raw)
        except ValueError:
            doc = None

    if proc.returncode in (0, 3, 5):
        if not isinstance(doc, dict) or doc.get('schema') != SETTINGS_SCHEMA:
            return 1, None, 'unexpected response from openwiz settings'
        return proc.returncode, doc, ''

    if isinstance(doc, dict) and doc.get('schema') == CLI_ERROR_SCHEMA:
        err = doc.get('error') or {}
        msg = sanitize_line(err.get('message') or 'openwiz settings failed')
        return proc.returncode or 1, doc, msg

    msg = sanitize_line(proc.stderr or raw or f'openwiz settings exited {proc.returncode}')
    return proc.returncode or 1, doc, msg


def emit_result(as_json, code, reply='', stderr_msg='', payload=None):
    if stderr_msg:
        sys.stderr.write(f'{sanitize_line(stderr_msg)}\n')
    if as_json:
        out = dict(payload or {})
        out.setdefault('ok', code == 0)
        out.setdefault('exit_code', code)
        if reply:
            out['reply'] = reply
        if stderr_msg:
            out['error'] = sanitize_line(stderr_msg)
        sys.stdout.write(compact_json(out) + '\n')
    elif reply:
        sys.stdout.write(reply.rstrip('\n') + '\n')
    return code


def format_changed_lines(changes, version, note=UNDO_HINT):
    lines = [
        f"changed {item['path']}: {compact_json(item.get('old'))} -> {compact_json(item.get('new'))}"
        for item in changes
    ]
    lines.append(f'version {version}')
    lines.append(note)
    return '\n'.join(lines)


def batch_state_path(openwiz_bin):
    explicit = os.environ.get('OPENWIZ_SETTINGS_BATCH_STATE')
    if explicit:
        return Path(explicit)
    resolved = shutil.which(openwiz_bin) or openwiz_bin
    key_src = f"{os.path.realpath(resolved)}\0{os.environ.get('FAKE_SETTINGS_STATE', '')}"
    digest = hashlib.sha256(key_src.encode('utf-8')).hexdigest()[:24]
    return Path(tempfile.gettempdir()) / f'openwiz-settings-batch-{os.getuid()}' / f'{digest}.json'


def value_digest(value):
    return hashlib.sha256(compact_json(value).encode('utf-8')).hexdigest()


def clear_batch_state(openwiz_bin):
    path = batch_state_path(openwiz_bin)
    try:
        if path.is_symlink() or path.is_file():
            path.unlink()
    except OSError:
        pass


def save_batch_state(openwiz_bin, version, steps, changes):
    if steps <= 1:
        clear_batch_state(openwiz_bin)
        return
    path = batch_state_path(openwiz_bin)
    parent = path.parent
    try:
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        pstat = os.lstat(parent)
        if not stat.S_ISDIR(pstat.st_mode) or pstat.st_uid != os.getuid() or path.is_symlink():
            return
        hashes = {
            item['path']: value_digest(item.get('new'))
            for item in changes
            if isinstance(item, dict) and 'path' in item
        }
        record = {'version': version, 'steps': steps, 'hashes': hashes}
        fd, tmp_name = tempfile.mkstemp(dir=parent, prefix='.batch-', suffix='.tmp')
        try:
            os.chmod(fd, 0o600)
            with os.fdopen(fd, 'w', encoding='utf-8') as handle:
                handle.write(compact_json(record) + '\n')
            os.replace(tmp_name, path)
        except OSError:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
    except OSError:
        pass


def load_batch_state(openwiz_bin):
    path = batch_state_path(openwiz_bin)
    try:
        pstat = os.lstat(path.parent)
        if not stat.S_ISDIR(pstat.st_mode) or pstat.st_uid != os.getuid():
            return None
        flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
        fd = os.open(path, flags)
        with os.fdopen(fd, 'r', encoding='utf-8') as handle:
            data = json.loads(handle.read())
    except (OSError, ValueError):
        return None
    if (not isinstance(data, dict)
            or not isinstance(data.get('steps'), int) or isinstance(data.get('steps'), bool) or data['steps'] <= 1
            or not isinstance(data.get('hashes'), dict)
            or not all(isinstance(k, str) and isinstance(v, str) for k, v in data['hashes'].items())):
        return None
    version = data.get('version')
    if version is not None and (not isinstance(version, int) or isinstance(version, bool)):
        return None
    return data


def resolve_undo_steps(openwiz_bin, explicit_steps, timeout):
    if explicit_steps is not None:
        return explicit_steps
    recorded = load_batch_state(openwiz_bin)
    if recorded is None:
        return 1
    code, doc, _ = run_openwiz(openwiz_bin, ['settings', 'show', '--json'], timeout)
    if code != 0 or not isinstance(doc, dict) or doc.get('kind') != 'show':
        return 1
    settings = doc.get('settings') or {}
    if not isinstance(settings, dict):
        return 1
    live_version = settings.get('version')
    rec_version = recorded.get('version')
    if isinstance(live_version, int) and not isinstance(live_version, bool) and rec_version is not None:
        if live_version != rec_version:
            clear_batch_state(openwiz_bin)
            return 1
    for path, expected_hash in recorded['hashes'].items():
        try:
            found, live_val = get_path(settings, path)
        except ValueError:
            clear_batch_state(openwiz_bin)
            return 1
        if not found or value_digest(live_val) != expected_hash:
            clear_batch_state(openwiz_bin)
            return 1
    return recorded['steps']


def parse_changes_list(raw_text):
    try:
        data = json.loads(raw_text)
    except ValueError as exc:
        raise ValueError(f'invalid changes JSON: {exc}') from exc
    if not isinstance(data, list) or not data:
        raise ValueError('changes must be a non-empty JSON list')
    pairs = []
    for item in data:
        if isinstance(item, dict) and 'path' in item and 'value' in item:
            path, value = item['path'], item['value']
        elif isinstance(item, list) and len(item) == 2:
            path, value = item[0], item[1]
        else:
            raise ValueError('each change must be {"path": ..., "value": ...} or [path, value]')
        parts = split_path(path)
        if parts[0] == 'keys' and len(parts) >= 3 and parts[2] not in ('opt_in', 'on', 'set_at'):
            raise ValueError('key values must be managed through the keys skill, never settings set')
        encode_cli_value(value)
        pairs.append((path, value))
    return pairs


def apply_changes(openwiz_bin, pairs, timeout):
    all_changes = []
    version = None
    applied = 0
    for path, value in pairs:
        encoded = encode_cli_value(value)
        argv = ['settings', 'set', path, encoded, '--by', BY_LABEL, '--json']
        code, doc, err = run_openwiz(openwiz_bin, argv, timeout)
        if code == 0 and doc.get('kind') == 'changed':
            applied += 1
            version = doc.get('version')
            all_changes.extend(doc.get('changes') or [])
            continue

        if applied > 0:
            undo_argv = ['settings', 'undo', str(applied), '--by', BY_LABEL, '--json']
            run_openwiz(openwiz_bin, undo_argv, timeout)
            clear_batch_state(openwiz_bin)

        if code == 5 and isinstance(doc, dict) and doc.get('kind') == 'refused':
            reason = sanitize_line(doc.get('reason') or 'Change refused.')
            return 5, f'No change was made: {reason}', '', {'kind': 'refused', 'reason': reason}
        if code == 3 and isinstance(doc, dict) and doc.get('kind') == 'missing':
            return 3, '', 'No settings file found.', {'kind': 'missing'}
        return code or 1, '', err or 'openwiz settings set failed', {'kind': 'error'}

    save_batch_state(openwiz_bin, version, applied, all_changes)
    reply = format_changed_lines(all_changes, version, UNDO_HINT)
    return 0, reply, '', {'kind': 'changed', 'version': version, 'steps': applied, 'changes': all_changes}


def format_show_summary(settings):
    lines = ['Current factory settings:']
    roles = settings.get('roles') or {}
    if isinstance(roles, dict) and roles:
        lines.append('Roles:')
        for name, cfg in roles.items():
            if isinstance(cfg, dict):
                fb = cfg.get('fallback') or []
                fb_text = f', fallback={len(fb)}' if fb else ''
                lines.append(
                    f"  - {name}: {cfg.get('harness')} / {cfg.get('model')} "
                    f"({cfg.get('effort')}, account={cfg.get('account')}{fb_text})"
                )
            else:
                lines.append(f'  - {name}: {cfg}')
    accounts = settings.get('accounts') or {}
    if isinstance(accounts, dict) and accounts:
        lines.append('Accounts:')
        for name, cfg in accounts.items():
            if isinstance(cfg, dict):
                status = 'reserved' if cfg.get('reserved') else 'active'
                lines.append(f"  - {name}: {cfg.get('harness')} ({cfg.get('host')}, {status})")
    keys = settings.get('keys') or {}
    if isinstance(keys, dict) and keys:
        lines.append('Keys (metadata only):')
        for name, cfg in keys.items():
            if isinstance(cfg, dict):
                state = 'on' if cfg.get('on') else 'off'
                lines.append(
                    f"  - {name}: store={cfg.get('store')}, {state}, last_used_at={cfg.get('last_used_at', 'never')}"
                )
    return '\n'.join(lines)


def parse_proposal_text(raw):
    stripped = raw.strip()
    if stripped.startswith('{'):
        data = json.loads(stripped)
        if not isinstance(data, dict):
            raise ValueError('proposal JSON must be an object')
        path = data.get('target_path') or data.get('path')
        current = data['current_value'] if 'current_value' in data else data.get('current')
        proposed = data['proposed_value'] if 'proposed_value' in data else data.get('proposed')
        reason = data.get('reason', '')
        role = data.get('proposed_by') or data.get('role', '')
        if not path or 'proposed_value' not in data and 'proposed' not in data:
            raise ValueError('proposal missing path or proposed value')
        return {'path': path, 'current': current, 'proposed': proposed, 'reason': reason, 'role': role}

    lines = [line.strip() for line in stripped.splitlines() if line.strip()]
    if not lines or lines[0] != 'openwiz:setting-proposal v1':
        raise ValueError('expected openwiz:setting-proposal v1 header')
    fields = {}
    for line in lines[1:]:
        key, sep, val = line.partition(':')
        if not sep:
            raise ValueError(f'malformed proposal line: {line}')
        fields[key.strip()] = val.strip()
    if 'path' not in fields or 'proposed' not in fields:
        raise ValueError('proposal missing path or proposed field')

    def decode_field(text):
        try:
            return json.loads(text)
        except ValueError:
            return text

    return {
        'path': fields['path'],
        'current': decode_field(fields['current']) if 'current' in fields else None,
        'proposed': decode_field(fields['proposed']),
        'reason': fields.get('reason', ''),
        'role': fields.get('role', ''),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description='Apply Wiz chat settings actions via openwiz settings.')
    parser.add_argument('--openwiz', default=os.environ.get('OPENWIZ_BIN', 'openwiz'))
    parser.add_argument('--timeout', type=float, default=30.0)
    parser.add_argument('--json', action='store_true', dest='as_json')
    sub = parser.add_subparsers(dest='command', required=True)

    p_show = sub.add_parser('show')
    p_show.add_argument('path', nargs='?')

    p_set = sub.add_parser('set')
    p_set.add_argument('--changes-json')
    p_set.add_argument('--changes-file')

    p_undo = sub.add_parser('undo')
    p_undo.add_argument('--steps', type=int, default=None)

    p_prop = sub.add_parser('proposal')
    p_prop.add_argument('--proposal-json')
    p_prop.add_argument('--proposal-file')
    p_prop.add_argument('--approved', required=True, choices=('yes', 'no'))

    args = parser.parse_args(argv)
    if args.timeout <= 0:
        return emit_result(args.as_json, 2, stderr_msg='--timeout must be positive')

    if args.command == 'show':
        cmd = ['settings', 'show']
        if args.path is not None:
            try:
                split_path(args.path)
            except ValueError as exc:
                return emit_result(args.as_json, 2, stderr_msg=str(exc))
            cmd.append(args.path)
        cmd.append('--json')
        code, doc, err = run_openwiz(args.openwiz, cmd, args.timeout)
        if code == 0 and doc.get('kind') == 'show':
            reply = format_show_summary(doc.get('settings') or {})
            return emit_result(args.as_json, 0, reply=reply, payload=doc)
        if code == 0 and doc.get('kind') == 'show_path':
            reply = f"{doc['path']}: {compact_json(doc.get('value'))}"
            return emit_result(args.as_json, 0, reply=reply, payload=doc)
        if code == 3 and isinstance(doc, dict) and doc.get('kind') == 'missing':
            return emit_result(args.as_json, 3, stderr_msg='No settings file found.', payload=doc)
        return emit_result(args.as_json, code or 1, stderr_msg=err or 'openwiz settings show failed')

    if args.command == 'set':
        if bool(args.changes_json) == bool(args.changes_file):
            return emit_result(args.as_json, 2, stderr_msg='provide exactly one of --changes-json or --changes-file')
        try:
            raw = (
                args.changes_json
                if args.changes_json is not None
                else (sys.stdin.read() if args.changes_file == '-' else Path(args.changes_file).read_text(encoding='utf-8'))
            )
            pairs = parse_changes_list(raw)
        except (OSError, ValueError) as exc:
            return emit_result(args.as_json, 2, stderr_msg=str(exc))
        code, reply, err, payload = apply_changes(args.openwiz, pairs, args.timeout)
        return emit_result(args.as_json, code, reply=reply, stderr_msg=err, payload=payload)

    if args.command == 'undo':
        if args.steps is not None and args.steps < 1:
            return emit_result(args.as_json, 2, stderr_msg='--steps must be a positive integer')
        steps = resolve_undo_steps(args.openwiz, args.steps, args.timeout)
        cmd = ['settings', 'undo']
        if steps > 1:
            cmd.append(str(steps))
        cmd.extend(['--by', BY_LABEL, '--json'])
        code, doc, err = run_openwiz(args.openwiz, cmd, args.timeout)
        if code == 0 and doc.get('kind') == 'changed':
            clear_batch_state(args.openwiz)
            reply = format_changed_lines(
                doc.get('changes') or [],
                doc.get('version'),
                f'Undid the last change. {UNDO_HINT}',
            )
            return emit_result(args.as_json, 0, reply=reply, payload=doc)
        if code == 5 and isinstance(doc, dict) and doc.get('kind') == 'refused':
            reason = sanitize_line(doc.get('reason') or 'Undo refused.')
            return emit_result(args.as_json, 5, reply=f'No change was made: {reason}', payload=doc)
        return emit_result(args.as_json, code or 1, stderr_msg=err or 'openwiz settings undo failed')

    if args.command == 'proposal':
        if bool(args.proposal_json) == bool(args.proposal_file):
            return emit_result(args.as_json, 2, stderr_msg='provide exactly one of --proposal-json or --proposal-file')
        try:
            raw = (
                args.proposal_json
                if args.proposal_json is not None
                else Path(args.proposal_file).read_text(encoding='utf-8')
            )
            prop = parse_proposal_text(raw)
            split_path(prop['path'])
            encode_cli_value(prop['proposed'])
        except (OSError, ValueError) as exc:
            return emit_result(args.as_json, 2, stderr_msg=str(exc))
        if args.approved != 'yes':
            cur_text = compact_json(prop['current']) if prop['current'] is not None else 'its current value'
            reply = f"Proposal declined; {prop['path']} remains unchanged at {cur_text}."
            return emit_result(args.as_json, 0, reply=reply, payload={'kind': 'declined', 'path': prop['path']})

        code, doc, err = run_openwiz(args.openwiz, ['settings', 'show', '--json'], args.timeout)
        if code != 0 or not isinstance(doc, dict) or doc.get('kind') != 'show':
            return emit_result(args.as_json, code or 1, stderr_msg=err or 'could not read current settings before applying proposal')
        found, live_val = get_path(doc.get('settings') or {}, prop['path'])
        if not found or live_val != prop['current']:
            reason = f"{prop['path']} no longer matches the proposal's current value."
            return emit_result(args.as_json, 5, reply=f'No change was made: {reason}', payload={'kind': 'refused', 'reason': reason})
        code, reply, err, payload = apply_changes(args.openwiz, [(prop['path'], prop['proposed'])], args.timeout)
        return emit_result(args.as_json, code, reply=reply, stderr_msg=err, payload=payload)

    return emit_result(args.as_json, 2, stderr_msg='unknown command')


if __name__ == '__main__':
    sys.exit(main())
