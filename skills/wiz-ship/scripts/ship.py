#!/usr/bin/env python3
import argparse
import fnmatch
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


SCHEMA_DECISION = 'openwiz.wiz-ship.v1'
SCHEMA_RECORD = 'openwiz.wiz-ship-record.v1'
SCHEMA_RECEIPT = 'openwiz.receipt.v1'
SCHEMA_SETUP = 'openwiz.setup-state.v1'

DEFAULT_TIMEOUT = 15.0
DEFAULT_RECEIPT_TIMEOUT = 30.0

GATES_INIT = Path(__file__).resolve().parents[2] / 'launch-fleet' / 'scripts' / 'gates' / '__init__.py'

HOST_RE = re.compile(r'^[a-z0-9]+(?:-[a-z0-9]+)*$')
SPEC_RE = re.compile(r'^[1-9][0-9]{0,9}$')
INT_RE = re.compile(r'^(?:0|[1-9][0-9]*)$')
REPO_RE = re.compile(r'^[A-Za-z0-9-]+/[A-Za-z0-9_.-]+$')
SEP_CELL_RE = re.compile(r'^:?-{3,}:?$')
START_LINE_RE = re.compile(r'^start #([1-9][0-9]{0,8}): ')
HOLD_LINE_RE = re.compile(r'^look #([1-9][0-9]{0,8}): start held by (gate tempo: .*)$')
ANY_HOLD_RE = re.compile(r'^look #([1-9][0-9]{0,8}): start held by (.*)$')

TOKEN_GLOB = '*token*'
SECRET_GLOBS = (
    '.env*',
    '*credentials*',
    TOKEN_GLOB,
    '*.pem',
    '*.key',
    '*.p12',
    '*.pfx',
    'id_rsa',
    'id_rsa.*',
    'id_ed25519',
    'id_ed25519.*',
    '.netrc',
    '.npmrc',
    '.pypirc',
    'auth.json',
    'secrets.*',
    '.apptoken',
)

SKIP_DIRS = frozenset({'.git', '__pycache__', 'node_modules'})

PROVIDER_FAMILY = {
    'claude-code': 'claude',
    'codex': 'gpt',
    'antigravity': 'gemini',
}

OLDER_TABLES = ('builder', *(f'reviewer for {family}-built' for family in PROVIDER_FAMILY.values()))

PASSTHROUGH_ENV = (
    'PATH',
    'HOME',
    'XDG_STATE_HOME',
    'OPENWIZ_STATE_DIR',
    'LAUNCH_FLEET_STATE_DIR',
    'LAUNCH_FLEET_RUNS',
    'LAUNCH_FLEET_COSTS',
    'LAUNCH_FLEET_NOW',
    'LAUNCH_FLEET_FLEET_MD',
    'LAUNCH_FLEET_HOME',
    'LAUNCH_FLEET_TEMPO_MAX_AGE',
    'GH_REPO',
)

TEMPO_STATE_FILES = ('runs.json', 'costs.jsonl', 'tempo/costs.jsonl', 'tempo/events.jsonl')

TEMPO_PATH_ENV_KEYS = (
    'XDG_STATE_HOME',
    'OPENWIZ_STATE_DIR',
    'LAUNCH_FLEET_STATE_DIR',
    'LAUNCH_FLEET_RUNS',
    'LAUNCH_FLEET_COSTS',
    'LAUNCH_FLEET_FLEET_MD',
    'LAUNCH_FLEET_HOME',
)


def strict_json_loads(text):
    def no_dups(pairs):
        out = {}
        for key, value in pairs:
            if key in out:
                raise ValueError('duplicate key')
            out[key] = value
        return out

    try:
        return json.loads(text, object_pairs_hook=no_dups)
    except RecursionError as err:
        raise ValueError('JSON is nested too deeply') from err


def positive_float(raw):
    try:
        value = float(raw)
    except ValueError as err:
        raise argparse.ArgumentTypeError('must be a positive number') from err
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError('must be a positive number')
    return value


def non_negative_int(raw):
    if not INT_RE.fullmatch(raw):
        raise argparse.ArgumentTypeError('must be a non-negative integer')
    return int(raw)


def valid_host(name):
    return isinstance(name, str) and 1 <= len(name) <= 40 and name != 'cloudroom' and bool(HOST_RE.fullmatch(name))


def sanitize_one_line(text):
    return re.sub(r'[\x00-\x1f\x7f]+', ' ', str(text)).strip()


def matches_secret_name(name, globs=SECRET_GLOBS):
    lower = name.lower()
    return any(fnmatch.fnmatchcase(lower, pattern) for pattern in globs)


def has_secret_part(path):
    parts = path.parts
    project = Path.cwd().parts
    if '..' not in parts and parts[:len(project)] == project:
        folder_globs = [pattern for pattern in SECRET_GLOBS if pattern != TOKEN_GLOB]
        if any(matches_secret_name(part, folder_globs) for part in project):
            return True
        parts = parts[len(project):]
    return any(matches_secret_name(part) for part in parts)


def is_secret_path(path):
    candidate = Path(path)
    if has_secret_part(candidate):
        return True
    if candidate.is_symlink():
        try:
            raw_target = os.readlink(candidate)
        except OSError:
            return True
        if has_secret_part(Path(raw_target)):
            return True
    try:
        resolved = candidate.resolve(strict=False)
    except (OSError, RuntimeError):
        return True
    return has_secret_part(resolved)


def read_regular_text(path, label):
    target = Path(path)
    if is_secret_path(target):
        raise PermissionError(f'{label}: secret path refused')
    if target.is_symlink():
        raise ValueError(f'{label}: symlink refused')
    if not target.is_file():
        raise ValueError(f'{label}: file missing or not a regular file')
    return target.read_text(encoding='utf-8')


def strip_ticks(cell):
    cell = cell.strip()
    if len(cell) >= 2 and cell[0] == '`' and cell[-1] == '`':
        return cell[1:-1].strip()
    return cell


def parse_spawn_flags(cell):
    inner = strip_ticks(cell)
    parts = inner.split()
    provider = None
    model = None
    idx = 0
    while idx < len(parts):
        token = parts[idx]
        if token == '--provider' and idx + 1 < len(parts):
            provider = parts[idx + 1]
            idx += 2
        elif token == '--model' and idx + 1 < len(parts):
            model = parts[idx + 1]
            idx += 2
        elif token == '--reasoning-level' and idx + 1 < len(parts):
            idx += 2
        else:
            idx += 1
    return provider, model


def parse_fleet_md(text):
    lines = text.splitlines()
    in_fence = False
    current = None
    models_rows = {}
    older_rows = {}
    has_tempo = False
    max_agents = None

    for line in lines:
        if re.match(r'^\s*(```|~~~)', line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if line.startswith('## '):
            heading = line[3:].strip().lower()
            current = heading
            if heading == 'tempo':
                has_tempo = True
            continue
        stripped = line.strip()
        if not stripped.startswith('|') or not stripped.endswith('|'):
            continue
        cells = [c.strip() for c in stripped[1:-1].split('|')]
        if all(SEP_CELL_RE.fullmatch(c) for c in cells):
            continue
        if current == 'models' and len(cells) == 5:
            role = cells[0].lower()
            if role == 'role':
                continue
            provider, model = parse_spawn_flags(cells[4])
            models_rows[role] = {
                'harness': cells[1],
                'model_name': cells[2],
                'provider': provider,
                'model': model or cells[2],
            }
        elif current in OLDER_TABLES and len(cells) == 3 and cells[0].lower() in ('harness', 'model'):
            provider, model = parse_spawn_flags(cells[2])
            row = older_rows.setdefault(current, {'provider': None, 'model': None})
            row['provider'] = provider or row['provider']
            row['model'] = model or row['model']
        elif current == 'tempo' and len(cells) == 2:
            key = strip_ticks(cells[0]).lower()
            val = strip_ticks(cells[1])
            if key == 'max agents' and INT_RE.fullmatch(val):
                max_agents = int(val)

    builder = models_rows.get('builder')
    reviewer = models_rows.get('reviewer')
    if not models_rows:
        builder = older_rows.get('builder')
    builder_family = PROVIDER_FAMILY.get(builder['provider']) if builder else None
    if not models_rows:
        reviewer = older_rows.get(f'reviewer for {builder_family}-built')
    reviewer_family = PROVIDER_FAMILY.get(reviewer['provider']) if reviewer else None

    if builder_family is None or reviewer_family is None:
        review_family = 'waits (unknown family)'
    elif reviewer_family == builder_family:
        review_family = 'waits (same family)'
    else:
        review_family = reviewer_family

    models = []
    for role_row in (builder, reviewer):
        if role_row and role_row.get('provider') and role_row.get('model'):
            label = f"{role_row['provider']}/{role_row['model']}"
            if label not in models:
                models.append(label)

    return {
        'builder': builder,
        'reviewer': reviewer,
        'review_family': review_family,
        'has_tempo': has_tempo,
        'max_agents': max_agents,
        'models': models,
    }


def parse_blocker_item(item):
    if type(item) is int and item >= 1:
        return {'number': item, 'state': None}
    if isinstance(item, dict):
        number = item.get('number')
        if type(number) is not int or number < 1:
            raise ValueError('tickets: blocker object requires positive integer number')
        state = item.get('state')
        if state is not None and (not isinstance(state, str) or not state.strip()):
            raise ValueError('tickets: blocker object state must be a non-empty string')
        return {'number': number, 'state': state.upper() if state is not None else None}
    raise ValueError('tickets: blocked_by entries must be positive integers or blocker objects')


def extract_spec_number(data):
    top_spec = None
    if 'spec' in data and data['spec'] is not None:
        if type(data['spec']) is not int or data['spec'] < 1:
            raise ValueError('tickets: invalid spec number')
        top_spec = data['spec']
    source_spec = None
    source = data.get('source')
    if source is not None:
        if not isinstance(source, dict):
            raise ValueError('tickets: source must be a JSON object')
        if 'spec' in source and source['spec'] is not None:
            if type(source['spec']) is not int or source['spec'] < 1:
                raise ValueError('tickets: invalid source.spec number')
            source_spec = source['spec']
    if top_spec is not None and source_spec is not None and top_spec != source_spec:
        raise ValueError('tickets: spec disagrees with source.spec')
    return source_spec if source_spec is not None else top_spec


def tickets_in_or_behind_a_cycle(tickets):
    numbers = {t['number'] for t in tickets}
    waits = {t['number']: {b['number'] for b in t['blocked_by']} & numbers for t in tickets}
    while True:
        free = {number for number, on in waits.items() if not on}
        if not free:
            return sorted(waits)
        waits = {number: on - free for number, on in waits.items() if number not in free}


def why_nothing_can_start(tickets, ready, agent_limit):
    if not ready:
        planned = {t['number'] for t in tickets}
        outside = sorted({
            b['number'] for t in tickets if t['state'] != 'CLOSED'
            for b in t['blocked_by'] if b['number'] not in planned and b['state'] != 'CLOSED'
        })
        if outside:
            return 'waiting on ' + ', '.join(f'#{number}' for number in outside)
        if all(t['state'] == 'CLOSED' for t in tickets):
            return 'every ticket is closed'
        return 'no ticket is ready'
    if agent_limit == 0:
        return 'the agent limit is 0'
    return 'the tempo gate admitted no ticket'


def load_tickets(path_arg):
    if path_arg == '-':
        raw = sys.stdin.read()
    else:
        raw = read_regular_text(path_arg, 'tickets')
    data = strict_json_loads(raw)
    spec_num = None
    plan_meta = {}
    if isinstance(data, dict):
        spec_num = extract_spec_number(data)
        plan_meta = {k: v for k, v in data.items() if k != 'tickets'}
        rows = data.get('tickets')
    elif isinstance(data, list):
        rows = data
    else:
        raise ValueError('tickets: expected JSON object or array')

    if not isinstance(rows, list) or len(rows) == 0:
        raise ValueError('tickets: expected non-empty tickets list')

    seen = set()
    tickets = []
    for entry in rows:
        if not isinstance(entry, dict):
            raise ValueError('tickets: each ticket must be a JSON object')
        number = entry.get('number')
        if type(number) is not int or number < 1:
            raise ValueError('tickets: each ticket requires positive integer number')
        if number in seen:
            raise ValueError(f'tickets: duplicate ticket #{number}')
        seen.add(number)
        state = entry.get('state', 'OPEN')
        if not isinstance(state, str) or not state.strip():
            raise ValueError('tickets: invalid ticket state')
        raw_blockers = entry.get('blocked_by', [])
        if not isinstance(raw_blockers, list):
            raise ValueError('tickets: blocked_by must be a list')
        blockers = [parse_blocker_item(b) for b in raw_blockers]
        title = sanitize_one_line(entry.get('title', f'ticket #{number}')) or f'ticket #{number}'
        tickets.append({
            'number': number,
            'title': title,
            'state': state.upper(),
            'blocked_by': blockers,
            'raw': entry,
        })

    stuck = tickets_in_or_behind_a_cycle(tickets)
    if stuck:
        names = ' '.join(f'#{number}' for number in stuck)
        raise ValueError(f'tickets: a cycle: {names} can never start')

    by_number = {t['number']: t['state'] for t in tickets}

    def blocker_is_open(blocker):
        if blocker['state'] is not None:
            return blocker['state'] != 'CLOSED'
        if blocker['number'] in by_number:
            return by_number[blocker['number']] != 'CLOSED'
        return True

    ready = [
        t for t in tickets
        if t['state'] != 'CLOSED' and not any(blocker_is_open(b) for b in t['blocked_by'])
    ]
    return spec_num, tickets, ready, plan_meta


def resolve_host(host_arg, state_file_arg):
    if host_arg is not None:
        if not valid_host(host_arg):
            raise ValueError('invalid host name')
        return host_arg
    if state_file_arg is not None:
        raw = read_regular_text(state_file_arg, 'state-file')
        data = strict_json_loads(raw)
        if not isinstance(data, dict) or data.get('schema') != SCHEMA_SETUP:
            raise ValueError('state-file: invalid setup state schema')
        project = data.get('project')
        if not isinstance(project, dict):
            raise ValueError('state-file: missing project object')
        host = project.get('host')
        if not valid_host(host):
            raise ValueError('state-file: missing or invalid project.host')
        return host
    raise ValueError('host required: pass --host or --state-file')


def find_fleet_settings(fleet_arg):
    raw = os.environ.get('LAUNCH_FLEET_FLEET_MD', '')
    explicit = Path(raw) if raw else None
    if explicit is not None and is_secret_path(explicit):
        raise PermissionError('fleet: secret path refused (LAUNCH_FLEET_FLEET_MD)')
    if fleet_arg is not None:
        chosen = Path(fleet_arg)
        if explicit is not None and not is_secret_path(chosen) and explicit.resolve() != chosen.resolve():
            raise ValueError('fleet: --fleet and LAUNCH_FLEET_FLEET_MD name different settings files')
        return chosen
    if explicit is not None:
        return explicit
    folders = [Path.cwd()]
    repo = os.environ.get('GH_REPO', '')
    if REPO_RE.fullmatch(repo) and '..' not in repo.split('/'):
        folders.append(Path(os.environ.get('LAUNCH_FLEET_HOME') or Path.home() / 'launch-fleet') / repo)
    for folder in folders:
        settings = folder / 'docs' / 'agents' / 'fleet.md'
        if is_secret_path(settings):
            raise PermissionError('fleet: secret path refused')
        if settings.is_symlink():
            raise ValueError('fleet: the settings file is a link; pass --fleet with the real file')
        if settings.is_file():
            return settings
    return None


def load_fleet_info(fleet_arg):
    path = find_fleet_settings(fleet_arg)
    if path is not None:
        return parse_fleet_md(read_regular_text(path, 'fleet')), path
    return parse_fleet_md(''), None


def real_tempo_state_dir(env):
    for key in ('LAUNCH_FLEET_STATE_DIR', 'OPENWIZ_STATE_DIR'):
        raw = env.get(key, '')
        if raw:
            return Path(raw)
    runs_raw = env.get('LAUNCH_FLEET_RUNS', '')
    if runs_raw:
        return Path(runs_raw).parent
    xdg = env.get('XDG_STATE_HOME', '')
    if xdg:
        return Path(xdg) / 'launch-fleet'
    return Path.home() / '.local' / 'state' / 'launch-fleet'


def validate_tempo_env_paths(base_env, gate_script):
    if is_secret_path(gate_script):
        raise PermissionError('tempo: secret path refused')
    for key in TEMPO_PATH_ENV_KEYS:
        raw = base_env.get(key, '')
        if not raw:
            continue
        target = Path(raw)
        if is_secret_path(target):
            raise PermissionError(f'tempo: secret path refused ({key})')
        if target.is_symlink():
            raise PermissionError(f'tempo: symlink path refused ({key})')
    src_state = real_tempo_state_dir(base_env)
    if is_secret_path(src_state) or src_state.is_symlink():
        raise PermissionError('tempo: secret path refused')
    if src_state.is_dir():
        candidates = [src_state / 'tempo', *(src_state / name for name in TEMPO_STATE_FILES)]
        candidates.extend(sorted(src_state.glob('runs-*.json')))
        for candidate in candidates:
            if candidate.is_symlink() or is_secret_path(candidate):
                raise PermissionError('tempo: secret path refused')


def stage_isolated_tempo_env(base_env, tmp_dir):
    isolated = dict(base_env)
    src_state = real_tempo_state_dir(base_env)
    dst_state = Path(tmp_dir) / 'state'
    dst_state.mkdir(parents=True, exist_ok=True)
    if src_state.is_dir() and not src_state.is_symlink() and not is_secret_path(src_state):
        found = [src_state / name for name in TEMPO_STATE_FILES] + sorted(src_state.glob('runs-*.json'))
        for src in found:
            if src.is_file() and not src.is_symlink() and not is_secret_path(src):
                dst = dst_state / src.relative_to(src_state)
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
    isolated['LAUNCH_FLEET_STATE_DIR'] = str(dst_state)
    if 'LAUNCH_FLEET_RUNS' in base_env:
        src_runs = Path(base_env['LAUNCH_FLEET_RUNS'])
        dst_runs = dst_state / 'explicit-runs.json'
        if src_runs.is_file() and not src_runs.is_symlink() and not is_secret_path(src_runs):
            shutil.copy2(src_runs, dst_runs)
            isolated['LAUNCH_FLEET_RUNS'] = str(dst_runs)
    if 'LAUNCH_FLEET_COSTS' in base_env:
        src_costs = Path(base_env['LAUNCH_FLEET_COSTS'])
        dst_costs = dst_state / 'explicit-costs.jsonl'
        if src_costs.is_file() and not src_costs.is_symlink() and not is_secret_path(src_costs):
            shutil.copy2(src_costs, dst_costs)
            isolated['LAUNCH_FLEET_COSTS'] = str(dst_costs)
    return isolated


def run_tempo_gate(candidate_tickets, spec_num, fleet_path, gate_script, timeout, mutate_state=False):
    base_env = {k: os.environ[k] for k in PASSTHROUGH_ENV if k in os.environ}
    if fleet_path is not None:
        base_env['LAUNCH_FLEET_FLEET_MD'] = str(fleet_path.resolve())
    validate_tempo_env_paths(base_env, gate_script)

    if not candidate_tickets:
        return [], []
    lines = []
    suffix = f' (spec #{spec_num})' if spec_num is not None else ''
    for ticket in candidate_tickets:
        lines.append(f"start #{ticket['number']}: {ticket['title']}{suffix}\n")
    stdin_payload = ''.join(lines)

    def invoke(run_env):
        try:
            proc = subprocess.run(
                [sys.executable, '-I', str(gate_script)],
                input=stdin_payload,
                cwd=str(Path.cwd()),
                env=run_env,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            return [], ['gate tempo: timed out']
        except OSError:
            return [], ['gate tempo: could not start']

        if proc.returncode != 0:
            return [], [f'gate tempo: failed with exit {proc.returncode}']

        expected = [t['number'] for t in candidate_tickets]
        admitted = []
        holds = []
        seen = []
        for raw_line in proc.stdout.splitlines():
            m_start = START_LINE_RE.match(raw_line)
            if m_start:
                num = int(m_start.group(1))
                admitted.append(num)
                seen.append(num)
                continue
            m_tempo = HOLD_LINE_RE.match(raw_line)
            if m_tempo:
                num = int(m_tempo.group(1))
                holds.append(sanitize_one_line(m_tempo.group(2)))
                seen.append(num)
                continue
            m_any = ANY_HOLD_RE.match(raw_line)
            if m_any:
                num = int(m_any.group(1))
                holds.append(sanitize_one_line(m_any.group(2)))
                seen.append(num)
                continue
            return [], ['gate tempo: unexpected output']

        if seen != expected:
            return [], ['gate tempo: output did not match ready tickets']
        return admitted, holds

    if mutate_state:
        return invoke(base_env)
    with tempfile.TemporaryDirectory(prefix='wiz-ship-tempo-preview-') as tmp_dir:
        return invoke(stage_isolated_tempo_env(base_env, tmp_dir))


def format_one_line_receipt(what, counts, models):
    models_text = ', '.join(models) if models else 'unknown'
    return f'wiz-ship: {what} · {counts} · {models_text}'


def compute_plan_digest(spec_num, plan_meta, tickets, ready_numbers, admitted_tickets, host, review_family, models, agent_limit, tempo_held, tempo_holds):
    canonical = {
        'spec': spec_num,
        'meta': plan_meta,
        'tickets': [t['raw'] for t in sorted(tickets, key=lambda x: x['number'])],
        'ready_tickets': ready_numbers,
        'admitted_tickets': admitted_tickets,
        'host': host,
        'review_family': review_family,
        'models': models,
        'agent_limit': agent_limit,
        'tempo_held': tempo_held,
        'tempo_holds': tempo_holds,
    }
    encoded = json.dumps(canonical, sort_keys=True, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()


def build_plan(args, mutate_state=False):
    spec_num, tickets, ready, plan_meta = load_tickets(args.tickets)
    if args.spec is not None:
        if not SPEC_RE.fullmatch(args.spec):
            raise argparse.ArgumentTypeError('spec must be a positive integer')
        parsed_spec = int(args.spec)
        if spec_num is not None and spec_num != parsed_spec:
            raise ValueError('spec argument disagrees with tickets file spec')
        spec_num = parsed_spec
    host = resolve_host(args.host, args.state_file)
    fleet_info, fleet_path = load_fleet_info(args.fleet)

    ticket_count = len(tickets)
    agent_limit = len(ready)
    if args.agents is not None:
        agent_limit = min(agent_limit, args.agents)
    if fleet_info['max_agents'] is not None:
        agent_limit = min(agent_limit, fleet_info['max_agents'])

    candidate_ready = ready[:agent_limit] if agent_limit > 0 else []

    gate_script = Path(args.gate_script) if args.gate_script else GATES_INIT
    should_check_tempo = fleet_info['has_tempo'] or args.gate_script is not None
    if should_check_tempo:
        gate_input = candidate_ready if candidate_ready else ready[:1]
        admitted_tickets, tempo_holds = run_tempo_gate(
            gate_input, spec_num, fleet_path, gate_script, args.timeout, mutate_state=mutate_state
        )
        admitted_tickets = admitted_tickets[:agent_limit]
    else:
        admitted_tickets = [t['number'] for t in candidate_ready]
        tempo_holds = []

    agent_count = len(admitted_tickets)
    tempo_held = len(tempo_holds) > 0
    review_family = fleet_info['review_family']
    ready_numbers = [t['number'] for t in ready]
    card = f'{ticket_count} tickets, {agent_count} agents, on {host}, review by {review_family}: yes/no'
    what = f'spec #{spec_num}' if spec_num is not None else 'plan'
    counts = f'{ticket_count} tickets, {agent_count} agents'
    receipt = format_one_line_receipt(what, counts, fleet_info['models'])
    plan_digest = compute_plan_digest(
        spec_num, plan_meta, tickets, ready_numbers, admitted_tickets, host,
        review_family, fleet_info['models'], agent_limit, tempo_held, tempo_holds,
    )

    return {
        'schema': SCHEMA_DECISION,
        'spec': spec_num,
        'ticket_count': ticket_count,
        'agent_count': agent_count,
        'host': host,
        'review_family': review_family,
        'card': card,
        'plan_digest': plan_digest,
        'ready_tickets': ready_numbers,
        'admitted_tickets': admitted_tickets,
        'tempo_held': tempo_held,
        'tempo_holds': tempo_holds,
        'nothing_to_start': None if admitted_tickets else why_nothing_can_start(tickets, ready, agent_limit),
        'loop': 'fleet-check',
        'creates_loop': False,
        'models': fleet_info['models'],
        'receipt': receipt,
    }


def write_record_safely(record_path, plan):
    target = Path(record_path)
    if is_secret_path(target):
        raise PermissionError('record: secret path refused')
    if target.is_symlink():
        raise ValueError('record: symlink refused')

    if type(plan['spec']) is not int or plan['spec'] < 1:
        raise ValueError('record: positive integer spec required to write or replace a record')

    prior_ticket_count = None
    if target.exists():
        if not target.is_file():
            raise ValueError('record: target is not a regular file')
        existing_raw = target.read_text(encoding='utf-8')
        existing = strict_json_loads(existing_raw)
        if not isinstance(existing, dict) or existing.get('schema') != SCHEMA_RECORD:
            raise ValueError('record: existing file has invalid schema')
        existing_spec = existing.get('spec')
        if type(existing_spec) is not int or existing_spec < 1:
            raise ValueError('record: existing record has missing or invalid spec')
        if existing_spec != plan['spec']:
            raise ValueError('record: existing record belongs to a different spec')
        prior_ticket_count = existing.get('ticket_count')

    payload = {
        'schema': SCHEMA_RECORD,
        'spec': plan['spec'],
        'ticket_count': plan['ticket_count'],
        'agent_count': plan['agent_count'],
        'host': plan['host'],
        'review_family': plan['review_family'],
        'plan_digest': plan['plan_digest'],
        'admitted_tickets': plan['admitted_tickets'],
        'loop': plan['loop'],
    }
    if prior_ticket_count is not None:
        payload['prior_ticket_count'] = prior_ticket_count

    parent = target.parent
    if not parent.is_dir():
        raise ValueError('record: parent directory missing')
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode='w',
            encoding='utf-8',
            dir=str(parent),
            prefix='.wiz-ship-record-',
            suffix='.tmp',
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(json.dumps(payload, indent=2) + '\n')
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
        tmp_path = None
    finally:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def cmd_card(args):
    try:
        plan = build_plan(args, mutate_state=False)
    except PermissionError as err:
        print(f'wiz-ship: {err}', file=sys.stderr)
        return 2
    except argparse.ArgumentTypeError as err:
        print(f'wiz-ship: {err}', file=sys.stderr)
        return 2
    except ValueError as err:
        code = 2 if str(err) == 'invalid host name' else 1
        print(f'wiz-ship: {err}', file=sys.stderr)
        return code
    except OSError:
        print('wiz-ship: could not read inputs', file=sys.stderr)
        return 1

    out = {**plan, 'outcome': 'preview', 'admitted': False, 'read_only': True}
    if args.json:
        print(json.dumps(out))
    else:
        print(out['card'])
        print(f"Plan digest: {out['plan_digest']}")
        for hold in out['tempo_holds']:
            print(f'Tempo hold: {hold}')
        if out['nothing_to_start']:
            print(f"Nothing can start: {out['nothing_to_start']}.")
        print(out['receipt'])
    return 0


def read_answer(args):
    if args.answer is not None and args.answer_file is not None:
        raise argparse.ArgumentTypeError('pass either --answer or --answer-file, not both')
    if args.answer_file is not None:
        return read_regular_text(args.answer_file, 'answer-file')
    return args.answer if args.answer is not None else ''


def cmd_consent(args):
    try:
        answer = read_answer(args)
        preview = build_plan(args, mutate_state=False)
    except PermissionError as err:
        print(f'wiz-ship: {err}', file=sys.stderr)
        return 2
    except argparse.ArgumentTypeError as err:
        print(f'wiz-ship: {err}', file=sys.stderr)
        return 2
    except ValueError as err:
        code = 2 if str(err) == 'invalid host name' else 1
        print(f'wiz-ship: {err}', file=sys.stderr)
        return code
    except OSError:
        print('wiz-ship: could not read inputs', file=sys.stderr)
        return 1

    if answer != 'yes':
        out = {
            **preview,
            'outcome': 'declined',
            'admitted': False,
            'admitted_tickets': [],
            'read_only': True,
        }
        if args.json:
            print(json.dumps(out))
        else:
            print(out['card'])
            print('Declined: exact yes required; nothing started.')
            print(out['receipt'])
        return 3

    if not args.plan_digest or args.plan_digest != preview['plan_digest']:
        out = {
            **preview,
            'outcome': 'reconfirm',
            'admitted': False,
            'admitted_tickets': [],
            'read_only': True,
        }
        if args.json:
            print(json.dumps(out))
        else:
            print(out['card'])
            print(f"Plan digest: {out['plan_digest']}")
            print('Reconfirm: plan digest required and must match preview; nothing started.')
            print(out['receipt'])
        return 3

    try:
        plan = build_plan(args, mutate_state=True)
    except PermissionError as err:
        print(f'wiz-ship: {err}', file=sys.stderr)
        return 2
    except (ValueError, OSError) as err:
        print(f'wiz-ship: {err}', file=sys.stderr)
        return 1

    if args.plan_digest != plan['plan_digest']:
        out = {
            **plan,
            'outcome': 'reconfirm',
            'admitted': False,
            'admitted_tickets': [],
            'read_only': True,
        }
        if args.json:
            print(json.dumps(out))
        else:
            print(out['card'])
            print(f"Plan digest: {out['plan_digest']}")
            print('Reconfirm: plan changed at live tempo check; nothing started.')
            print(out['receipt'])
        return 3

    if plan['tempo_held'] and not plan['admitted_tickets']:
        out = {
            **plan,
            'outcome': 'held',
            'admitted': False,
            'read_only': True,
        }
        if args.json:
            print(json.dumps(out))
        else:
            print(out['card'])
            for hold in out['tempo_holds']:
                print(f'Tempo hold: {hold}')
            print('Held: tempo gate blocked start; nothing started.')
            print(out['receipt'])
        return 3

    if not plan['admitted_tickets']:
        out = {
            **plan,
            'outcome': 'nothing-to-start',
            'admitted': False,
            'read_only': True,
        }
        if args.json:
            print(json.dumps(out))
        else:
            print(out['card'])
            print(f"Nothing can start: {out['nothing_to_start']}. Create no tickets.")
            print(out['receipt'])
        return 3

    if args.record is not None:
        try:
            write_record_safely(args.record, plan)
        except PermissionError as err:
            print(f'wiz-ship: {err}', file=sys.stderr)
            return 2
        except (ValueError, OSError) as err:
            print(f'wiz-ship: {err}', file=sys.stderr)
            return 1

    out = {
        **plan,
        'outcome': 'admitted',
        'admitted': True,
        'read_only': args.record is None,
    }
    if args.json:
        print(json.dumps(out))
    else:
        print(out['card'])
        for hold in out['tempo_holds']:
            print(f'Tempo hold: {hold}')
        print(f"Admitted: {len(out['admitted_tickets'])} ready ticket(s); wake loop: fleet-check.")
        print(out['receipt'])
    return 0


def cmd_scan(args):
    target = Path(args.path)
    if is_secret_path(target):
        print('wiz-ship: secret file path refused', file=sys.stderr)
        return 2
    if not target.exists():
        print('wiz-ship: path does not exist', file=sys.stderr)
        return 1
    if target.is_symlink() and not target.resolve().is_relative_to(Path.cwd()):
        print('wiz-ship: link leaves the project; refused', file=sys.stderr)
        return 2
    if target.is_file():
        out = {
            'schema': SCHEMA_DECISION,
            'outcome': 'scanned',
            'readable': [target.name],
            'excluded': [],
            'read_only': True,
        }
        if args.json:
            print(json.dumps(out))
        else:
            print(target.name)
        return 0
    if not target.is_dir():
        print('wiz-ship: unsupported path type', file=sys.stderr)
        return 1

    readable = []
    excluded = []
    root = target.resolve()
    for folder, dirs, files in os.walk(target, followlinks=False):
        here = Path(folder)
        kept_dirs = []
        for dname in sorted(dirs):
            if dname in SKIP_DIRS:
                continue
            dpath = here / dname
            rel = dpath.relative_to(target).as_posix()
            if is_secret_path(dpath):
                excluded.append(rel)
                continue
            kept_dirs.append(dname)
        dirs[:] = kept_dirs
        for fname in sorted(files):
            fpath = here / fname
            rel = fpath.relative_to(target).as_posix()
            if is_secret_path(fpath):
                excluded.append(rel)
                continue
            if fpath.is_symlink():
                try:
                    resolved = fpath.resolve(strict=True)
                except OSError:
                    excluded.append(rel)
                    continue
                if not resolved.is_relative_to(root) or is_secret_path(resolved):
                    excluded.append(rel)
                    continue
            readable.append(rel)

    out = {
        'schema': SCHEMA_DECISION,
        'outcome': 'scanned',
        'readable': sorted(readable),
        'excluded': sorted(excluded),
        'read_only': True,
    }
    if args.json:
        print(json.dumps(out))
    else:
        for item in out['readable']:
            print(item)
    return 0


def cmd_receipt(args):
    if not SPEC_RE.fullmatch(args.spec):
        print('wiz-ship: spec must be a positive decimal integer (1-10 digits)', file=sys.stderr)
        return 2
    spec_num = int(args.spec)
    exe = args.openwiz if args.openwiz is not None else shutil.which('openwiz')
    if not exe:
        print('wiz-ship: openwiz binary not found', file=sys.stderr)
        return 1
    try:
        proc = subprocess.run(
            [exe, 'receipt', str(spec_num), '--json'],
            cwd=str(Path.cwd()),
            capture_output=True,
            text=True,
            timeout=args.timeout,
        )
    except subprocess.TimeoutExpired:
        print('wiz-ship: openwiz receipt timed out', file=sys.stderr)
        return 1
    except OSError:
        print('wiz-ship: could not run openwiz receipt', file=sys.stderr)
        return 1

    if proc.returncode != 0:
        print(f'wiz-ship: openwiz receipt failed with exit {proc.returncode}', file=sys.stderr)
        return 1

    try:
        doc = strict_json_loads(proc.stdout)
    except ValueError:
        print('wiz-ship: openwiz receipt returned invalid JSON', file=sys.stderr)
        return 1

    if (
        not isinstance(doc, dict)
        or doc.get('schema') != SCHEMA_RECEIPT
        or doc.get('kind') != 'receipt'
        or doc.get('spec') != spec_num
    ):
        print('wiz-ship: openwiz receipt returned unexpected schema or spec', file=sys.stderr)
        return 1

    coverage = doc.get('coverage')
    tickets = doc.get('tickets')
    agents = doc.get('agents')
    if (
        not isinstance(coverage, dict)
        or coverage.get('state') not in ('complete', 'partial')
        or not isinstance(tickets, list)
        or not isinstance(agents, list)
    ):
        print('wiz-ship: openwiz receipt missing coverage, tickets or agents', file=sys.stderr)
        return 1

    models = []
    for row in agents:
        if not isinstance(row, dict):
            continue
        harness = row.get('harness')
        model = row.get('model')
        if isinstance(harness, str) and harness and isinstance(model, str) and model:
            pair = f'{harness}/{model}'
            if pair not in models:
                models.append(pair)

    cov_state = coverage['state']
    merged = sum(1 for row in tickets if isinstance(row, dict) and row.get('outcome') == 'merged')
    counts = f'{merged} of {len(tickets)} tickets merged, {len(agents)} agents (records {cov_state})'
    receipt_line = format_one_line_receipt(f'spec #{spec_num}', counts, models)

    if args.json:
        print(json.dumps({
            'schema': SCHEMA_DECISION,
            'outcome': 'receipt',
            'spec': spec_num,
            'ticket_count': len(tickets),
            'merged_count': merged,
            'agent_count': len(agents),
            'coverage': cov_state,
            'models': models,
            'receipt': receipt_line,
            'read_only': True,
        }))
    else:
        print(receipt_line)
    return 0


def add_plan_args(parser):
    parser.add_argument('--tickets', required=True)
    parser.add_argument('--host', default=None)
    parser.add_argument('--state-file', default=None)
    parser.add_argument('--fleet', default=None)
    parser.add_argument('--spec', default=None)
    parser.add_argument('--agents', type=non_negative_int, default=None)
    parser.add_argument('--gate-script', default=None)
    parser.add_argument('--timeout', type=positive_float, default=DEFAULT_TIMEOUT)
    parser.add_argument('--json', action='store_true')


def main(argv=None):
    parser = argparse.ArgumentParser(prog='ship.py')
    sub = parser.add_subparsers(dest='command', required=True)

    p_card = sub.add_parser('card')
    add_plan_args(p_card)
    p_card.set_defaults(func=cmd_card)

    p_consent = sub.add_parser('consent')
    add_plan_args(p_consent)
    p_consent.add_argument('--plan-digest', default=None)
    p_consent.add_argument('--answer', default=None)
    p_consent.add_argument('--answer-file', default=None)
    p_consent.add_argument('--record', default=None)
    p_consent.set_defaults(func=cmd_consent)

    p_scan = sub.add_parser('scan')
    p_scan.add_argument('--path', required=True)
    p_scan.add_argument('--json', action='store_true')
    p_scan.set_defaults(func=cmd_scan)

    p_receipt = sub.add_parser('receipt')
    p_receipt.add_argument('--spec', required=True)
    p_receipt.add_argument('--openwiz', default=None)
    p_receipt.add_argument('--timeout', type=positive_float, default=DEFAULT_RECEIPT_TIMEOUT)
    p_receipt.add_argument('--json', action='store_true')
    p_receipt.set_defaults(func=cmd_receipt)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == '__main__':
    sys.exit(main())
