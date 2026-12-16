import argparse
from fractions import Fraction
import importlib.util
import json
import math
from pathlib import Path
import re
import sys

DEFAULT_FLOOR = 0.6
FLOOR_TABLE = re.compile(r'^\|\s*buildable\s+floor\s*\|\s*`?([^`|]+?)`?\s*\|', re.I)
FLOOR_LINE = re.compile(r'^(?:[-*]\s+)?(?:\*\*)?buildable\s+floor(?:\*\*)?\s*:\s*`?([^`\s]+)`?\s*$', re.I)


def load_approve():
    path = Path(__file__).resolve().with_name('approve.py')
    spec = importlib.util.spec_from_file_location('to_tickets_approve', path)
    if spec is None or spec.loader is None:
        raise ValueError('approve module unavailable')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


APPROVE = load_approve()


def object_once(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError('duplicate field')
    return result


def issue_number(value):
    return type(value) is int and value > 0


def single_line(value):
    return isinstance(value, str) and bool(value.strip()) and '\r' not in value and '\n' not in value


def parse_owned(ticket, default_repo):
    if 'owned_paths' in ticket and ticket['owned_paths'] is not None:
        raw = ticket['owned_paths']
        if not isinstance(raw, list):
            raise ValueError('owned_paths must be a list')
        out = []
        for entry in raw:
            if isinstance(entry, str):
                out.extend(APPROVE.owned({'body': '## Owned paths\n\n- ' + entry.lstrip('- ') + '\n'}, default_repo))
            elif isinstance(entry, dict):
                path = entry.get('path')
                repo = entry.get('repo', default_repo)
                shared = entry.get('shared', False)
                if type(shared) is not bool or not isinstance(path, str) or not path.strip():
                    raise ValueError('invalid owned_paths entry')
                bullet = f'`{path}`' + (f' in `{repo}`' if repo else '') + (' (shared)' if shared else '')
                out.extend(APPROVE.owned({'body': f'## Owned paths\n\n- {bullet}\n'}, default_repo))
            else:
                raise ValueError('invalid owned_paths entry')
        return out
    body = ticket.get('body')
    if body is None:
        raise ValueError('ticket requires body or owned_paths')
    if not isinstance(body, str):
        raise ValueError('ticket body must be a string')
    if APPROVE.human(ticket) and APPROVE.section(body, 'Owned paths') is None:
        return []
    return APPROVE.owned(ticket, default_repo)


def validate_floor(value):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0.0 or value > 1.0:
        raise ValueError(f'Buildable floor must be between 0 and 1, got {value!r}')
    return float(value)


def read_buildable_floor(fleet_path=None):
    if fleet_path is None:
        return DEFAULT_FLOOR
    path = Path(fleet_path)
    if not path.exists():
        return DEFAULT_FLOOR
    try:
        text = path.read_text(encoding='utf-8')
    except (OSError, UnicodeDecodeError) as error:
        raise ValueError(f'cannot read {path}: {error}') from None
    found = []
    for line in APPROVE.visible_lines(text):
        m = FLOOR_TABLE.match(line.strip()) or FLOOR_LINE.match(line.strip())
        if m:
            try:
                val = float(m.group(1).strip())
            except ValueError:
                raise ValueError(f'invalid Buildable floor value {m.group(1)!r}') from None
            found.append(validate_floor(val))
    if len(found) > 1:
        raise ValueError(f'duplicate Buildable floor entries in {path}')
    return found[0] if found else DEFAULT_FLOOR


def normalize_tickets(tickets, default_repo):
    if not isinstance(tickets, list) or not tickets:
        raise ValueError('provide a non-empty list of drafted tickets')
    seen, rows = set(), []
    for row in tickets:
        if not isinstance(row, dict) or not issue_number(row.get('number')):
            raise ValueError('each ticket requires a positive integer number')
        num = row['number']
        if num in seen:
            raise ValueError(f'duplicate ticket #{num}')
        seen.add(num)
        blockers = row.get('blockers', [])
        if (not isinstance(blockers, list) or not all(map(issue_number, blockers))
                or len(blockers) != len(set(blockers)) or num in blockers):
            raise ValueError(f'invalid blockers for ticket #{num}')
        state = str(row.get('state', 'OPEN')).upper()
        if state not in ('OPEN', 'CLOSED'):
            raise ValueError(f'invalid state {state!r} for ticket #{num}')
        rows.append({
            'number': num,
            'blockers': sorted(blockers),
            'state': state,
            'owned': parse_owned(row, default_repo) if state == 'OPEN' else [],
        })
    rows.sort(key=lambda item: item['number'])
    return rows


def is_glob(path):
    return any(ch in path for ch in '*?[')


def is_folder(path):
    return path.endswith('/')


def is_prefix(parent, child):
    p = parent.rstrip('/').split('/')
    c = child.rstrip('/').split('/')
    return len(p) < len(c) and c[:len(p)] == p


def is_concrete_file(path, other):
    return not is_glob(path) and not is_folder(path) and not is_prefix(path, other)


def collision_target(path_a, path_b):
    if path_a == path_b:
        return path_a
    a_file = is_concrete_file(path_a, path_b)
    b_file = is_concrete_file(path_b, path_a)
    if a_file and not b_file:
        return path_a
    if b_file and not a_file:
        return path_b
    return max((path_a, path_b), key=lambda p: (len(p.rstrip('/').split('/')), not is_folder(p), len(p), p))


def analyze(tickets, *, default_repo='', floor=DEFAULT_FLOOR):
    floor_val = validate_floor(floor)
    rows = normalize_tickets(tickets, default_repo)
    closed = {r['number'] for r in rows if r['state'] == 'CLOSED'}
    open_rows = [r for r in rows if r['state'] == 'OPEN']
    if not open_rows:
        raise ValueError('no open drafted tickets')
    startable = sum(1 for r in open_rows if not any(b not in closed for b in r['blockers']))
    total = len(open_rows)
    share_exact = Fraction(startable, total)
    collisions, seen_col, col_pairs, col_tickets = [], set(), {}, {}
    for i, left in enumerate(open_rows):
        for right in open_rows[i + 1:]:
            for repo_a, path_a, shared_a in left['owned']:
                for repo_b, path_b, shared_b in right['owned']:
                    if repo_a != repo_b or not APPROVE.overlap(path_a, path_b) or (shared_a and shared_b):
                        continue
                    key = (left['number'], right['number'], repo_a, path_a, path_b, shared_a, shared_b)
                    if key in seen_col:
                        continue
                    seen_col.add(key)
                    collisions.append({'tickets': [left['number'], right['number']], 'repo': repo_a,
                                       'paths': [path_a, path_b], 'shared': [shared_a, shared_b]})
                    hot_key = (repo_a, collision_target(path_a, path_b))
                    col_pairs.setdefault(hot_key, set()).add((left['number'], right['number']))
                    col_tickets.setdefault(hot_key, set()).update((left['number'], right['number']))
    collisions.sort(key=lambda c: (c['tickets'], c['repo'], c['paths']))
    candidates = [(-len(pairs), is_glob(k[1]) or is_folder(k[1]), -len(col_tickets[k]), k[0], k[1],
                   sorted(col_tickets[k])) for k, pairs in col_pairs.items()]
    hottest_file, seam_proposal = None, None
    if candidates:
        neg_cols, _, _, repo, path, nums = min(candidates)
        count = -neg_cols
        hottest_file = {'repo': repo, 'path': path, 'tickets': nums, 'collisions': count}
        refs = ', '.join(f'#{n}' for n in nums)
        seam_proposal = {'title': f'Extract seam for {path}', 'repo': repo, 'file': path, 'unblocks': nums,
                         'collisions_removed': count,
                         'summary': f"Extract seam for `{path}` before {refs} ({count} {'overlap' if count == 1 else 'overlaps'})"}
    return {'startable': startable, 'total': total, 'share': round(float(share_exact), 4), 'floor': floor_val,
            'below_floor': share_exact < Fraction(str(floor_val)), 'collisions': collisions,
            'hottest_file': hottest_file, 'seam_proposal': seam_proposal}


def format_card_lines(report, override=None):
    line = (f"Plan width: {report['startable']}/{report['total']} buildable "
            f"({report['share']:.2f}, floor {report['floor']:.2f}); overlaps: {len(report['collisions'])}")
    if report['hottest_file'] and report['seam_proposal']:
        line += f"; hottest: `{report['hottest_file']['path']}` -> seam: {report['seam_proposal']['summary']}"
    return [line, f'Width override: {override.strip()}'] if override is not None else [line]


def gate(tickets, *, fleet_path=None, override=None, default_repo=''):
    if override is not None and (not single_line(override) or '```' in override or 'openwiz.decisions.' in override):
        raise ValueError('width override must be a single non-empty line without code fences or record markers')
    report = analyze(tickets, default_repo=default_repo, floor=read_buildable_floor(fleet_path))
    if report['below_floor'] and override is None:
        detail = (f"plan below buildable floor: {report['startable']}/{report['total']} "
                  f"({report['share']:.2f} < {report['floor']:.2f}); overlaps: {len(report['collisions'])}")
        if report['seam_proposal']:
            detail += f"; seam: {report['seam_proposal']['summary']}"
        raise ValueError(detail + '; widen the plan or pass --width-override "<one-line reason>"')
    return report, format_card_lines(report, override=override)


def main(argv=None):
    parser = argparse.ArgumentParser(description='Compute plan-graph buildable share, owned-path overlaps and seam proposal.')
    parser.add_argument('drafts', type=Path)
    parser.add_argument('--fleet', type=Path, default=None)
    parser.add_argument('--default-repo', default='')
    parser.add_argument('--gate', action='store_true')
    parser.add_argument('--override', default=None)
    args = parser.parse_args(argv)
    try:
        raw = json.loads(args.drafts.read_text(encoding='utf-8'), object_pairs_hook=object_once)
        tickets = raw['tickets'] if isinstance(raw, dict) and 'tickets' in raw else raw
        if args.gate:
            report, _ = gate(tickets, fleet_path=args.fleet, override=args.override, default_repo=args.default_repo)
        else:
            if args.override is not None and not single_line(args.override):
                raise ValueError('width override must be a single non-empty line')
            report = analyze(tickets, default_repo=args.default_repo, floor=read_buildable_floor(args.fleet))
        print(json.dumps(report, indent=2, ensure_ascii=False))
    except (OSError, UnicodeDecodeError, ValueError) as error:
        print(f'width: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
