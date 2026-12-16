import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import sys


def load_width():
    path = Path(__file__).resolve().with_name('width.py')
    spec = importlib.util.spec_from_file_location('to_tickets_width', path)
    if spec is None or spec.loader is None:
        raise ValueError('width module unavailable')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def check_width(tickets, rev_hashes, drafts_path, fleet_path, override, default_repo):
    if drafts_path is None:
        raise ValueError('plan approval requires --drafts with ticket bodies matching the revision')
    width = load_width()
    raw = json.loads(drafts_path.read_text(encoding='utf-8'), object_pairs_hook=object_once)
    drafts = raw['tickets'] if isinstance(raw, dict) and 'tickets' in raw else raw
    if not isinstance(drafts, list) or not drafts:
        raise ValueError('drafts must contain a non-empty list of tickets')
    draft_by_num = {}
    for row in drafts:
        if not isinstance(row, dict) or not issue_number(row.get('number')):
            raise ValueError('invalid draft ticket entry')
        num = row['number']
        if num in draft_by_num:
            raise ValueError(f'duplicate draft ticket #{num}')
        state = str(row.get('state', 'OPEN')).upper()
        if state not in ('OPEN', 'CLOSED'):
            raise ValueError(f'invalid draft state for ticket #{num}')
        blockers = row.get('blockers', [])
        if not isinstance(blockers, list) or not all(map(issue_number, blockers)):
            raise ValueError('invalid draft blockers')
        draft_by_num[num] = row
    closed_ids = {num for num, row in draft_by_num.items() if str(row.get('state', 'OPEN')).upper() == 'CLOSED'}
    draft_map = {
        num: sorted(b for b in row.get('blockers', []) if b not in closed_ids)
        for num, row in draft_by_num.items()
        if num not in closed_ids
    }
    meta_map = {
        row['number']: sorted(b for b in row['blockers'] if b not in closed_ids)
        for row in tickets
    }
    if draft_map != meta_map:
        raise ValueError('drafts ticket graph disagrees with metadata tickets')
    verified_drafts = []
    for num, row in draft_by_num.items():
        if num in rev_hashes:
            body = row.get('body')
            if not isinstance(body, str):
                raise ValueError(f'draft ticket #{num} missing body matching revision')
            if width.APPROVE.unticked_sha256(body) != rev_hashes[num]:
                raise ValueError(f'draft ticket #{num} body does not match revision sha256')
            verified_drafts.append({
                'number': num,
                'blockers': row.get('blockers', []),
                'state': str(row.get('state', 'OPEN')).upper(),
                'body': body,
            })
        elif num in closed_ids:
            verified_drafts.append({
                'number': num,
                'blockers': row.get('blockers', []),
                'state': 'CLOSED',
                'body': row.get('body', ''),
            })
    effective_fleet = fleet_path if fleet_path is not None else Path('docs/agents/fleet.md')
    _, lines = width.gate(verified_drafts, fleet_path=effective_fleet, override=override, default_repo=default_repo)
    return lines


def object_once(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError('duplicate field')
    return result


def issue_number(value):
    return type(value) is int and value > 0


def wording(value):
    return isinstance(value, str) and bool(value.strip()) and '\r' not in value and '\n' not in value


def plan(metadata, revision):
    tickets = metadata['tickets']
    if not isinstance(tickets, list) or not tickets:
        raise ValueError('provide the complete read-back ticket table')
    ids = set()
    for row in tickets:
        if (not isinstance(row, dict) or row.keys() != {'number', 'title', 'blockers'}
                or not issue_number(row['number']) or not wording(row['title'])
                or not isinstance(row['blockers'], list) or not all(map(issue_number, row['blockers']))
                or len(row['blockers']) != len(set(row['blockers']))
                or row['number'] in row['blockers'] or row['number'] in ids):
            raise ValueError('invalid ticket table')
        ids.add(row['number'])
        row['blockers'].sort()
    tickets.sort(key=lambda row: row['number'])
    lines = revision.decode('utf-8').split('\n')
    spec = metadata['spec']
    if (len(lines) != len(tickets) + 3 or lines[0] != 'plan-graph revision v2' or lines[-1]
            or not re.fullmatch(rf'spec #{spec} body sha256 [0-9a-f]{{64}}', lines[1])):
        raise ValueError('expected the complete revision-v2 bytes for this spec')
    rev_hashes = {}
    for row, line in zip(tickets, lines[2:-1]):
        blockers = ' '.join(f'#{number}' for number in row['blockers']) or 'none'
        prefix = f'ticket #{row["number"]} blocked-by {blockers} body sha256 '
        match = re.fullmatch(re.escape(prefix) + r'([0-9a-f]{64}) title ' + re.escape(row['title']), line)
        if not match:
            raise ValueError('ticket table disagrees with the revision')
        rev_hashes[row['number']] = match.group(1)
    graph = [{'blocker': blocker, 'ticket': ticket} for blocker, ticket in sorted(
        (blocker, row['number']) for row in tickets for blocker in row['blockers'])]
    return tickets, graph, rev_hashes


def request(metadata, revision):
    required = {'id', 'risk', 'spec', 'summary', 'headline'}
    if revision is not None:
        required.add('tickets')
    if (not isinstance(metadata, dict) or metadata.keys() != required
            or not isinstance(metadata['id'], str)
            or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]*', metadata['id'])
            or metadata['risk'] not in ('ordinary', 'live', 'release', 'publish', 'unknown')
            or not issue_number(metadata['spec']) or not wording(metadata['headline'])
            or not isinstance(metadata['summary'], list) or not 1 <= len(metadata['summary']) <= 10
            or not all(map(wording, metadata['summary']))):
        raise ValueError('invalid request metadata')
    record = {**metadata, 'schema': 'openwiz.decisions.v1'}
    if revision is None:
        record.update(kind='spec_confirmation', tickets=[], graph=[])
        source = json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()
        return {**record, 'status': 'open', 'fingerprint': hashlib.sha256(source).hexdigest()}, None
    tickets, graph, rev_hashes = plan(metadata, revision)
    record.update(kind='plan_approval', tickets=tickets, graph=graph)
    source = revision
    return {**record, 'status': 'open', 'fingerprint': hashlib.sha256(source).hexdigest()}, rev_hashes


DESCRIPTION = 'Build one decision request from verified public wording and source inputs.'


def main():
    parser = argparse.ArgumentParser(description=DESCRIPTION)
    parser.add_argument('--revision', type=Path)
    parser.add_argument('--drafts', type=Path)
    parser.add_argument('--fleet', type=Path)
    parser.add_argument('--width-override', default=None)
    parser.add_argument('--default-repo', default='')
    args = parser.parse_args()
    try:
        revision = args.revision.read_bytes() if args.revision else None
        metadata = json.load(sys.stdin, object_pairs_hook=object_once)
        if revision is None:
            if any(value is not None for value in (args.drafts, args.fleet, args.width_override)) or args.default_repo:
                raise ValueError('width check requires --revision')
            record, _ = request(metadata, None)
            print('```json\n' + json.dumps(record, indent=2, ensure_ascii=False) + '\n```')
        else:
            record, rev_hashes = request(metadata, revision)
            width_lines = check_width(
                record['tickets'], rev_hashes, args.drafts, args.fleet, args.width_override, args.default_repo,
            )
            print('```json\n' + json.dumps(record, indent=2, ensure_ascii=False) + '\n```\n\n' + '\n'.join(width_lines))
    except (OSError, UnicodeDecodeError, ValueError) as error:
        reason = str(error) if type(error) is ValueError else 'invalid input or unreadable revision'
        print(f'request: {reason}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
