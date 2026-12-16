from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
import time

REPO_RE = re.compile(r'^[A-Za-z0-9-]+/[A-Za-z0-9_.-]+$')
INT_RE = re.compile(r'^(?:0|[1-9][0-9]*)$')
SPEND_RE = re.compile(r'^((?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?)(?:\s+credits?)?$', re.I)
ISO_UTC_RE = re.compile(r'^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.\d+)?(Z|[+-]\d{2}:\d{2})$')
PR_RE = r'\(PR (?:[A-Za-z0-9-]+/[A-Za-z0-9_.-]+)?#[1-9][0-9]*\)'
AMOUNT_RE = r'[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]+)?|[0-9]+(?:\.[0-9]+)?'
KNOWN_COST_RE = re.compile(
    r'^launch-fleet: cost: Ticket #[1-9][0-9]* cost ' + PR_RE + r': .*; total (?:(' + AMOUNT_RE + r') credits|unknown)\b'
)
UNKNOWN_COST_RE = re.compile(r'^launch-fleet: cost unknown ' + PR_RE + r'(?::|$)')
SEP_CELL_RE = re.compile(r'^:?-{3,}:?$')
CENT = Decimal('0.01')
HOUR_SECONDS = 3600
DEFAULT_MAX_AGE = 900

_WAKE_KEY = None
_WAKE_ADMITTED = {}


class PolicyError(Exception):
    pass


class UnknownReading(Exception):
    pass


def _gates_api():
    mod = sys.modules.get('gates')
    if mod is not None and callable(getattr(mod, 'ok', None)) and callable(getattr(mod, 'hold', None)):
        return mod.ok, mod.hold
    init = Path(__file__).resolve().parent / '__init__.py'
    spec = importlib.util.spec_from_file_location('gates', init)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    sys.modules['gates'] = mod
    return mod.ok, mod.hold


def _strict_json(text):
    def unique(pairs):
        out = {}
        for k, v in pairs:
            if k in out:
                raise ValueError('duplicate key')
            out[k] = v
        return out
    return json.loads(text, object_pairs_hook=unique)


def _fmt_credits(amount):
    return str(amount.quantize(CENT, rounding=ROUND_HALF_UP))


def _fmt_limit(amount):
    q = amount.normalize()
    text = format(q, 'f')
    if '.' in text:
        text = text.rstrip('0').rstrip('.')
    return text or '0'


def _utc_iso(unix_seconds):
    return datetime.fromtimestamp(unix_seconds, tz=timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _parse_time(value):
    if type(value) is int and value >= 0:
        return value
    if not isinstance(value, str):
        return None
    m = ISO_UTC_RE.fullmatch(value.strip())
    if not m:
        return None
    tz = '+00:00' if m.group(2) == 'Z' else m.group(2)
    try:
        dt = datetime.fromisoformat(m.group(1) + tz)
    except ValueError:
        return None
    return int(dt.timestamp())


def _read_now():
    raw = os.environ.get('LAUNCH_FLEET_NOW')
    if raw is None or raw == '':
        return int(time.time())
    if not INT_RE.fullmatch(raw):
        raise PolicyError('invalid LAUNCH_FLEET_NOW')
    return int(raw)


def _max_age():
    raw = os.environ.get('LAUNCH_FLEET_TEMPO_MAX_AGE', '')
    if INT_RE.fullmatch(raw) and int(raw) > 0:
        return min(int(raw), HOUR_SECONDS)
    return DEFAULT_MAX_AGE


def _state_dir():
    for key in ('LAUNCH_FLEET_STATE_DIR', 'OPENWIZ_STATE_DIR'):
        raw = os.environ.get(key, '')
        if raw:
            return Path(raw)
    runs_raw = os.environ.get('LAUNCH_FLEET_RUNS', '')
    if runs_raw:
        return Path(runs_raw).parent
    xdg = os.environ.get('XDG_STATE_HOME', '')
    if xdg:
        return Path(xdg) / 'launch-fleet'
    return Path.home() / '.local' / 'state' / 'launch-fleet'


def _fleet_md_path():
    explicit = os.environ.get('LAUNCH_FLEET_FLEET_MD', '')
    if explicit:
        path = Path(explicit)
        if not path.is_file():
            raise PolicyError('configured fleet.md could not be read')
        return path
    local = Path.cwd() / 'docs' / 'agents' / 'fleet.md'
    if local.is_file():
        return local
    repo = os.environ.get('GH_REPO', '')
    if REPO_RE.fullmatch(repo) and '..' not in repo.split('/'):
        home_base = Path(os.environ.get('LAUNCH_FLEET_HOME') or Path.home() / 'launch-fleet')
        candidate = home_base / repo / 'docs' / 'agents' / 'fleet.md'
        if candidate.is_file():
            return candidate
    return None


def _strip_ticks(text):
    text = text.strip()
    if len(text) >= 2 and text[0] == '`' and text[-1] == '`':
        return text[1:-1].strip()
    return text


def _parse_policy(text):
    lines = text.splitlines()
    in_fence = False
    tempo_starts = []
    for idx, line in enumerate(lines):
        if re.match(r'^\s*(```|~~~)', line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if line.startswith('## ') and line[3:].strip().lower() == 'tempo':
            tempo_starts.append(idx)
    if not tempo_starts:
        return None
    if len(tempo_starts) > 1:
        raise PolicyError('duplicate Tempo sections')
    section = []
    in_fence = False
    for line in lines[tempo_starts[0] + 1:]:
        if re.match(r'^\s*(```|~~~)', line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if line.startswith('## '):
            break
        section.append(line)
    max_agents = None
    max_spend = None
    seen = set()
    for line in section:
        stripped = line.strip()
        if not stripped.startswith('|'):
            continue
        if not stripped.endswith('|'):
            raise PolicyError('malformed Tempo table row')
        cells = [c.strip() for c in stripped[1:-1].split('|')]
        if len(cells) != 2:
            raise PolicyError('Tempo table rows must have two columns')
        if all(SEP_CELL_RE.fullmatch(c) for c in cells):
            continue
        raw_key, raw_val = _strip_ticks(cells[0]), _strip_ticks(cells[1])
        key = raw_key.lower()
        if key == 'setting' and raw_val.lower() == 'value':
            continue
        if key in seen:
            raise PolicyError('duplicate %s row' % raw_key)
        seen.add(key)
        if key == 'max agents':
            if not INT_RE.fullmatch(raw_val):
                raise PolicyError('Max agents must be a non-negative integer')
            max_agents = int(raw_val)
        elif key == 'max spend per hour':
            m = SPEND_RE.fullmatch(raw_val)
            if not m:
                raise PolicyError('Max spend per hour must be a non-negative credit amount')
            try:
                amount = Decimal(m.group(1).replace(',', ''))
            except InvalidOperation:
                raise PolicyError('invalid Max spend per hour')
            if not amount.is_finite() or amount < 0:
                raise PolicyError('invalid Max spend per hour')
            max_spend = amount
        else:
            raise PolicyError('unknown Tempo setting: %s' % raw_key)
    if max_agents is None and max_spend is None:
        raise PolicyError('Tempo table sets no limit')
    return {'max_agents': max_agents, 'max_spend_per_hour': max_spend}


def _read_policy():
    path = _fleet_md_path()
    if path is None:
        return None
    try:
        text = path.read_text(encoding='utf-8')
    except (OSError, UnicodeDecodeError):
        raise PolicyError('fleet.md could not be read')
    return _parse_policy(text)


def _runs_files(sdir):
    explicit = os.environ.get('LAUNCH_FLEET_RUNS', '')
    if explicit:
        return [Path(explicit)]
    found = []
    if sdir.is_dir():
        main_runs = sdir / 'runs.json'
        if main_runs.exists():
            found.append(main_runs)
        for p in sorted(sdir.glob('runs-*.json')):
            if p not in found:
                found.append(p)
    return found


def _norm_repo(value):
    return value.strip().lower() if isinstance(value, str) and value.strip() else None


def _current_repo(start, seen_repos):
    repo = _norm_repo(start.get('repo')) if isinstance(start, dict) else None
    return repo or _norm_repo(os.environ.get('GH_REPO', '')) or (next(iter(seen_repos)) if len(seen_repos) == 1 else None)


def _read_running_agents(sdir):
    files = _runs_files(sdir)
    live_tickets = set()
    ticket_entries = {}
    seen_repos = set()
    live_count = 0
    for path in files:
        if not path.exists():
            continue
        try:
            data = _strict_json(path.read_text(encoding='utf-8'))
        except (OSError, UnicodeDecodeError, ValueError):
            raise UnknownReading('runs file unreadable')
        if not isinstance(data, dict) or not isinstance(data.get('runs'), dict):
            raise UnknownReading('runs file malformed')
        raw_repo = data.get('repo')
        file_repo = None if raw_repo is None else _norm_repo(raw_repo)
        if raw_repo is not None and file_repo is None:
            raise UnknownReading('runs file repo invalid')
        seen_repos.add(file_repo)
        for ticket, entry in data['runs'].items():
            if not isinstance(ticket, str) or not isinstance(entry, dict):
                raise UnknownReading('runs entry malformed')
            if not isinstance(entry.get('host'), str) or not entry['host']:
                raise UnknownReading('runs entry missing host')
            if not isinstance(entry.get('run'), str) or not entry['run']:
                raise UnknownReading('runs entry missing run')
            stopped = entry.get('stopped', False)
            if type(stopped) is not bool:
                raise UnknownReading('runs entry stopped flag invalid')
            if ticket.isdigit():
                key = (file_repo, int(ticket))
                ticket_entries.setdefault(key, set()).add((str(path), entry['host'], entry['run'], stopped))
            if not stopped:
                live_count += 1
                if ticket.isdigit():
                    live_tickets.add((file_repo, int(ticket)))
    snapshots = {key: frozenset(entries) for key, entries in ticket_entries.items()}
    wake_key = (str(sdir), os.environ.get('LAUNCH_FLEET_RUNS', ''))
    return live_count, live_tickets, snapshots, seen_repos, wake_key


def _decimal_amount(value):
    if type(value) is bool or value is None:
        return None
    if isinstance(value, (int, float)):
        try:
            d = Decimal(str(value))
        except InvalidOperation:
            return None
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            d = Decimal(text.replace(',', ''))
        except InvalidOperation:
            return None
    else:
        return None
    if not d.is_finite() or d < 0:
        return None
    return d


def _window_resets(row):
    resets = {}
    windows = row.get('windows')
    if windows is not None:
        if not isinstance(windows, list):
            raise UnknownReading('usage history windows malformed')
        for win in windows:
            if not isinstance(win, dict) or not isinstance(win.get('label'), str):
                raise UnknownReading('usage history window malformed')
            raw_reset = win.get('resets_at')
            if raw_reset is None:
                resets[win['label']] = None
            else:
                rts = _parse_time(raw_reset)
                if rts is None:
                    raise UnknownReading('usage history reset timestamp invalid')
                resets[win['label']] = rts
    target = row.get('target')
    if isinstance(target, dict) and 'by' in target:
        by_ts = _parse_time(target['by'])
        if by_ts is None:
            raise UnknownReading('usage history target timestamp invalid')
        resets['__target__'] = by_ts
    return resets


def _same_plan_period(span, base_ts, cur_ts):
    base_resets = _window_resets(span[0][2])
    cur_resets = _window_resets(span[-1][2])
    for label in set(base_resets) & set(cur_resets):
        if base_resets[label] != cur_resets[label]:
            return False
    prev_amt = None
    for _, _, row in span:
        if row.get('status') == 'unavailable':
            return False
        resets = _window_resets(row)
        for rts in resets.values():
            if rts is not None and base_ts < rts <= cur_ts:
                return False
        left = row.get('left')
        if isinstance(left, dict) and left.get('unit') == 'credits':
            amt = _decimal_amount(left.get('amount'))
            if amt is None:
                return False
            if prev_amt is not None and amt > prev_amt:
                return False
            prev_amt = amt
    return prev_amt is not None


def _read_usage_credit_spend(now):
    raw_hist = os.environ.get('LAUNCH_FLEET_USAGE_HISTORY', '')
    hist_path = Path(raw_hist) if raw_hist else Path.cwd() / '.openwiz' / 'usage' / 'history.v1.jsonl'
    if raw_hist and not hist_path.is_file():
        raise UnknownReading('usage history missing')
    if not hist_path.is_file():
        return None
    try:
        lines = hist_path.read_text(encoding='utf-8').splitlines()
    except (OSError, UnicodeDecodeError):
        raise UnknownReading('usage history unreadable')
    samples_by_lane = {}
    for idx, line in enumerate(lines):
        if not line.strip():
            continue
        try:
            row = _strict_json(line)
        except ValueError:
            raise UnknownReading('usage history corrupt')
        if (not isinstance(row, dict) or not isinstance(row.get('lane'), str)
                or row.get('status') not in ('signed-in', 'signed-out', 'unavailable')):
            raise UnknownReading('usage history entry malformed')
        ts = _parse_time(row.get('checked_at'))
        if ts is None:
            raise UnknownReading('usage history timestamp invalid')
        samples_by_lane.setdefault(row['lane'], []).append((ts, idx, row))
    if not samples_by_lane:
        return None
    max_age = _max_age()
    slack = min(max_age, DEFAULT_MAX_AGE)
    window_start = now - HOUR_SECONDS
    total_decrease = Decimal(0)
    matched = False
    for samples in samples_by_lane.values():
        samples.sort(key=lambda item: (item[0], item[1]))
        cur_ts, _, cur_row = samples[-1]
        if cur_row['status'] == 'unavailable':
            raise UnknownReading('usage lane unavailable')
        left = cur_row.get('left')
        if cur_row['status'] != 'signed-in' or not isinstance(left, dict) or left.get('unit') != 'credits':
            continue
        cur_amt = _decimal_amount(left.get('amount'))
        if cur_amt is None:
            raise UnknownReading('current credit balance invalid')
        if cur_ts > now or now - cur_ts > max_age:
            raise UnknownReading('usage snapshot stale')
        candidates = []
        for pos, (ts, _, row) in enumerate(samples[:-1]):
            if ts >= cur_ts:
                continue
            if not (window_start - slack <= ts <= window_start + slack):
                continue
            b_left = row.get('left')
            if row.get('status') != 'signed-in' or not isinstance(b_left, dict) or b_left.get('unit') != 'credits':
                continue
            b_amt = _decimal_amount(b_left.get('amount'))
            if b_amt is None:
                continue
            candidates.append((pos, ts, b_amt))
        if not candidates:
            raise UnknownReading('insufficient hourly usage coverage')
        base_pos, base_ts, base_amt = min(candidates, key=lambda c: (abs(c[1] - window_start), -c[1]))
        span = samples[base_pos:]
        if not _same_plan_period(span, base_ts, cur_ts):
            raise UnknownReading('usage baseline crossed plan period or reset')
        total_decrease += base_amt - cur_amt
        matched = True
    return total_decrease if matched else None


def _cost_records_path(sdir):
    explicit = os.environ.get('LAUNCH_FLEET_COSTS', '')
    if explicit:
        path = Path(explicit)
        if not path.is_file():
            raise UnknownReading('cost records file missing')
        return path
    for candidate in (sdir / 'costs.jsonl', sdir / 'tempo' / 'costs.jsonl'):
        if candidate.is_file():
            return candidate
    return None


def _parse_cost_row_credits(row):
    if 'record' in row or 'body' in row:
        text = row.get('record') if 'record' in row else row.get('body')
        if not isinstance(text, str):
            raise UnknownReading('cost record body invalid')
        first = text.split('\n', 1)[0].strip()
        m_known = KNOWN_COST_RE.match(first)
        if m_known:
            if not m_known.group(1):
                raise UnknownReading('cost record total unknown')
            amt = _decimal_amount(m_known.group(1))
            if amt is None:
                raise UnknownReading('cost record amount invalid')
            return amt
        if UNKNOWN_COST_RE.match(first):
            raise UnknownReading('cost record unknown')
        raise UnknownReading('cost record unrecognized')
    if 'credits' in row:
        amt = _decimal_amount(row['credits'])
        if amt is None:
            raise UnknownReading('cost credits unknown')
        return amt
    raise UnknownReading('cost record missing credits')


def _read_cost_records_spend(sdir, now):
    path = _cost_records_path(sdir)
    if path is None:
        return None
    try:
        lines = path.read_text(encoding='utf-8').splitlines()
    except (OSError, UnicodeDecodeError):
        raise UnknownReading('cost records unreadable')
    total = Decimal(0)
    window_start = now - HOUR_SECONDS
    for line in lines:
        if not line.strip():
            continue
        try:
            row = _strict_json(line)
        except ValueError:
            raise UnknownReading('cost record corrupt JSON')
        if not isinstance(row, dict):
            raise UnknownReading('cost record malformed')
        ts = None
        for key in ('time', 'at', 'created_at', 'timestamp'):
            if key in row:
                ts = _parse_time(row[key])
                break
        if ts is None:
            raise UnknownReading('cost record timestamp invalid')
        if window_start <= ts <= now:
            total += _parse_cost_row_credits(row)
    return total


def _read_hourly_spend(sdir, now):
    usage_spend = _read_usage_credit_spend(now)
    cost_spend = _read_cost_records_spend(sdir, now)
    candidates = [v for v in (cost_spend, usage_spend) if v is not None]
    if not candidates:
        raise UnknownReading('no readable spend source')
    return max(candidates)


def _read_last_event(path):
    if path.is_symlink() or not path.exists():
        return None, False
    try:
        raw = path.read_bytes()
    except OSError:
        return None, False
    needs_newline = bool(raw) and not raw.endswith(b'\n')
    for raw_line in reversed(raw.splitlines()):
        text = raw_line.decode('utf-8', errors='replace').strip()
        if not text:
            continue
        try:
            ev = json.loads(text)
        except ValueError:
            continue
        if isinstance(ev, dict) and ev.get('action') in ('raise', 'lower'):
            return ev, needs_newline
    return None, needs_newline


def _append_event(sdir, event):
    tempo_dir = sdir / 'tempo'
    events_path = tempo_dir / 'events.jsonl'
    try:
        if events_path.is_symlink():
            return False
        tempo_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        flags = os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0)
        fd = os.open(str(events_path), flags, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            last_ev, needs_nl = _read_last_event(events_path)
            if event['action'] == 'lower':
                if not last_ev or last_ev.get('action') != 'raise':
                    return True
            elif (last_ev and last_ev.get('action') == 'raise'
                  and last_ev.get('time') == event['time']
                  and last_ev.get('reading') == event['reading']
                  and last_ev.get('limit') == event['limit']):
                return True
            payload = (('\n' if needs_nl else '')
                       + json.dumps(event, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
                       + '\n').encode('utf-8')
            os.lseek(fd, 0, os.SEEK_END)
            view = memoryview(payload)
            while view:
                written = os.write(fd, view)
                view = view[written:]
            os.fsync(fd)
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
            os.close(fd)
        return True
    except OSError:
        return False


def _policy_limit_dict(policy):
    limit = {}
    if policy['max_agents'] is not None:
        limit['max_agents'] = policy['max_agents']
    if policy['max_spend_per_hour'] is not None:
        limit['max_spend_per_hour'] = _fmt_limit(policy['max_spend_per_hour'])
        limit['unit'] = 'credits'
    return limit


def check(start):
    global _WAKE_KEY, _WAKE_ADMITTED
    ok, hold = _gates_api()
    sdir = _state_dir()
    now = None
    try:
        now = _read_now()
        policy = _read_policy()
    except PolicyError as err:
        now_iso = _utc_iso(now if now is not None else int(time.time()))
        reason = 'tempo policy invalid: %s' % err
        _append_event(sdir, {'time': now_iso, 'reading': 'unknown', 'limit': 'unknown', 'action': 'raise', 'reason': reason})
        return hold(reason)

    if policy is None:
        return ok()

    now_iso = _utc_iso(now)
    reading = {}
    limit_all = _policy_limit_dict(policy)
    ticket_num = start.get('number') if isinstance(start, dict) else None
    live_tickets = set()
    ticket_entries = {}
    target_repo = None

    if policy['max_agents'] is not None:
        cap = policy['max_agents']
        try:
            live_count, live_tickets, ticket_entries, seen_repos, wake_key = _read_running_agents(sdir)
        except UnknownReading:
            reason = 'agent count unknown (limit: %d agents)' % cap
            _append_event(sdir, {'time': now_iso, 'reading': {'agents': 'unknown'}, 'limit': {'max_agents': cap},
                                 'action': 'raise', 'reason': reason})
            return hold(reason)
        if _WAKE_KEY != wake_key:
            _WAKE_KEY = wake_key
            _WAKE_ADMITTED = {}
        target_repo = _current_repo(start, seen_repos)
        for pending_key, admitted_entries in list(_WAKE_ADMITTED.items()):
            pending_repo, pending_ticket = pending_key
            if pending_repo is None:
                if len(seen_repos) > 1:
                    continue
                lookup_key = (next(iter(seen_repos)) if seen_repos else None, pending_ticket)
            else:
                lookup_key = pending_key
            current_entries = ticket_entries.get(lookup_key, frozenset())
            if lookup_key in live_tickets or (current_entries - admitted_entries):
                del _WAKE_ADMITTED[pending_key]
            elif lookup_key != pending_key:
                del _WAKE_ADMITTED[pending_key]
                _WAKE_ADMITTED.setdefault(lookup_key, admitted_entries)
        effective = live_count + len(_WAKE_ADMITTED)
        reading['agents'] = effective
        if effective >= cap:
            reason = 'agent cap reached: %d of %d agents running' % (effective, cap)
            _append_event(sdir, {'time': now_iso, 'reading': {'agents': effective}, 'limit': {'max_agents': cap},
                                 'action': 'raise', 'reason': reason})
            return hold(reason)

    if policy['max_spend_per_hour'] is not None:
        max_spend = policy['max_spend_per_hour']
        lim_text = _fmt_limit(max_spend)
        spend_limit = {'max_spend_per_hour': lim_text, 'unit': 'credits'}
        try:
            spend = _read_hourly_spend(sdir, now)
        except UnknownReading:
            reason = 'spend per hour unknown (limit: %s credits/hr)' % lim_text
            _append_event(sdir, {'time': now_iso, 'reading': {'spend_per_hour': 'unknown', 'unit': 'credits'},
                                 'limit': spend_limit, 'action': 'raise', 'reason': reason})
            return hold(reason)
        spend_text = _fmt_credits(spend)
        reading['spend_per_hour'] = spend_text
        reading['unit'] = 'credits'
        if spend > max_spend:
            reason = 'spend limit reached: %s of %s credits/hr' % (spend_text, lim_text)
            _append_event(sdir, {'time': now_iso, 'reading': {'spend_per_hour': spend_text, 'unit': 'credits'},
                                 'limit': spend_limit, 'action': 'raise', 'reason': reason})
            return hold(reason)

    _append_event(sdir, {'time': now_iso, 'reading': reading, 'limit': limit_all, 'action': 'lower'})
    if policy['max_agents'] is not None and type(ticket_num) is int:
        admit_key = (target_repo, ticket_num)
        if admit_key not in live_tickets:
            _WAKE_ADMITTED.setdefault(admit_key, ticket_entries.get(admit_key, frozenset()))
    return ok()
