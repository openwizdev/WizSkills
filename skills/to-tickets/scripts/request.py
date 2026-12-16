import argparse
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import sys

GRAPH_KEYS = {'schema', 'kind', 'repo', 'read_at', 'source', 'tickets'}
GRAPH_TICKET_KEYS = {
    'number', 'title', 'state', 'labels', 'milestone', 'parent',
    'blocked_by', 'body', 'start_recorded', 'pull_requests',
}
REPO_RE = re.compile(r'^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$')
UTC_RE = re.compile(r'^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$')
MAX_GRAPH_AGE_SECONDS = 900
MAX_GRAPH_FUTURE_SECONDS = 60


def load_width():
    path = Path(__file__).resolve().with_name('width.py')
    spec = importlib.util.spec_from_file_location('to_tickets_width', path)
    if spec is None or spec.loader is None:
        raise ValueError('width module unavailable')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def parse_utc(value):
    if not isinstance(value, str) or not UTC_RE.fullmatch(value):
        return None
    try:
        return datetime.strptime(value, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def valid_state(value):
    return isinstance(value, str) and value in ('OPEN', 'CLOSED')


def valid_graph_ticket(row, spec):
    if not isinstance(row, dict) or row.keys() != GRAPH_TICKET_KEYS:
        return False
    num, labels, milestone, parent, prs, blocked_by = (
        row['number'], row['labels'], row['milestone'], row['parent'], row['pull_requests'], row['blocked_by'],
    )
    if (not issue_number(num) or not isinstance(row['title'], str) or not row['title']
            or not valid_state(row['state']) or not isinstance(row['body'], str)
            or type(row['start_recorded']) is not bool):
        return False
    if (not isinstance(labels, list) or any(not isinstance(x, str) or not x for x in labels)
            or len(labels) != len(set(labels))):
        return False
    if milestone is not None and (not isinstance(milestone, str) or not milestone):
        return False
    if parent is not None and (not issue_number(parent) or parent != spec):
        return False
    if not isinstance(prs, list) or not all(map(issue_number, prs)) or len(prs) != len(set(prs)):
        return False
    if not isinstance(blocked_by, list):
        return False
    seen = set()
    for entry in blocked_by:
        if (not isinstance(entry, dict) or entry.keys() != {'number', 'state'}
                or not issue_number(entry['number']) or entry['number'] == num
                or entry['number'] in seen or not valid_state(entry['state'])):
            return False
        seen.add(entry['number'])
    return True


def load_live_graph(graph_path, spec, tickets, rev_hashes, width):
    raw = json.loads(graph_path.read_text(encoding='utf-8'), object_pairs_hook=object_once)
    read_at = parse_utc(raw.get('read_at')) if isinstance(raw, dict) else None
    if (not isinstance(raw, dict) or raw.keys() != GRAPH_KEYS
            or raw['schema'] != 'openwiz.plan-links.v1' or raw['kind'] != 'graph'
            or not isinstance(raw['repo'], str) or not REPO_RE.fullmatch(raw['repo'])
            or read_at is None):
        raise ValueError('graph must be a valid openwiz.plan-links.v1 graph record')
    age = (datetime.now(timezone.utc) - read_at).total_seconds()
    if age > MAX_GRAPH_AGE_SECONDS:
        raise ValueError(
            f'graph read_at is stale ({int(age)}s old; max {MAX_GRAPH_AGE_SECONDS}s); rerun check-links.sh --read'
        )
    if age < -MAX_GRAPH_FUTURE_SECONDS:
        raise ValueError(
            f'graph read_at is in the future ({int(-age)}s ahead; max {MAX_GRAPH_FUTURE_SECONDS}s)'
        )
    source = raw['source']
    if (not isinstance(source, dict) or source.keys() != {'kind', 'spec'}
            or source['kind'] != 'spec' or not issue_number(source['spec'])
            or source['spec'] != spec):
        raise ValueError(f'graph source must match spec #{spec}')
    raw_tickets = raw['tickets']
    if not isinstance(raw_tickets, list) or not raw_tickets:
        raise ValueError('graph must contain a non-empty list of tickets')
    graph_by_num = {}
    for row in raw_tickets:
        if not valid_graph_ticket(row, spec):
            raise ValueError('invalid graph ticket entry')
        num = row['number']
        if num in graph_by_num:
            raise ValueError(f'duplicate graph ticket #{num}')
        graph_by_num[num] = row
    if set(graph_by_num) != set(rev_hashes):
        raise ValueError('graph tickets disagree with revision tickets')
    meta_by_num = {row['number']: row for row in tickets}
    blocker_states = {}
    for num in sorted(rev_hashes):
        row, meta = graph_by_num[num], meta_by_num[num]
        if row['title'] != meta['title']:
            raise ValueError(f'graph ticket #{num} title disagrees with revision')
        if sorted(entry['number'] for entry in row['blocked_by']) != meta['blockers']:
            raise ValueError(f'graph ticket #{num} blockers disagree with revision')
        if width.APPROVE.unticked_sha256(row['body']) != rev_hashes[num]:
            raise ValueError(f'graph ticket #{num} body does not match revision sha256')
        for entry in row['blocked_by']:
            b_num, b_state = entry['number'], entry['state']
            if b_num in blocker_states and blocker_states[b_num] != b_state:
                raise ValueError(f'inconsistent blocker state for #{b_num}')
            blocker_states[b_num] = b_state
            if b_num in graph_by_num and graph_by_num[b_num]['state'] != b_state:
                raise ValueError(f'blocker #{b_num} state disagrees with ticket state')
    verified = [{'number': n, 'blockers': meta_by_num[n]['blockers'],
                 'state': graph_by_num[n]['state'], 'body': graph_by_num[n]['body']} for n in sorted(rev_hashes)]
    for b_num in sorted(num for num in blocker_states if num not in rev_hashes):
        if blocker_states[b_num] == 'CLOSED':
            verified.append({'number': b_num, 'blockers': [], 'state': 'CLOSED', 'body': ''})
    return verified, raw['repo']


def load_drafts_only(drafts_path, tickets, rev_hashes, width):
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
        if num not in rev_hashes:
            raise ValueError(f'drafts contain ticket #{num} not in revision')
        raw_state = row.get('state', 'OPEN')
        if not isinstance(raw_state, str) or raw_state.upper() not in ('OPEN', 'CLOSED'):
            raise ValueError(f'invalid draft state for ticket #{num}')
        if raw_state.upper() == 'CLOSED':
            raise ValueError(f'drafts cannot mark ticket #{num} closed; pass --graph with a live graph')
        blockers = row.get('blockers', [])
        if (not isinstance(blockers, list) or not all(map(issue_number, blockers))
                or len(blockers) != len(set(blockers)) or num in blockers):
            raise ValueError('invalid draft blockers')
        draft_by_num[num] = row
    meta_map = {row['number']: row['blockers'] for row in tickets}
    if {num: sorted(row.get('blockers', [])) for num, row in draft_by_num.items()} != meta_map:
        raise ValueError('drafts ticket graph disagrees with metadata tickets')
    external = sorted({b for row in tickets for b in row['blockers'] if b not in rev_hashes})
    if external:
        raise ValueError(f'cannot verify state of external blocker #{external[0]} from drafts; pass --graph with a live graph')
    verified = []
    for num in sorted(rev_hashes):
        body = draft_by_num[num].get('body')
        if not isinstance(body, str) or width.APPROVE.unticked_sha256(body) != rev_hashes[num]:
            raise ValueError(f'draft ticket #{num} body does not match revision sha256')
        verified.append({'number': num, 'blockers': meta_map[num], 'state': 'OPEN', 'body': body})
    return verified, ''


def check_width(spec, tickets, rev_hashes, graph_path, drafts_path, fleet_path, override, default_repo):
    if graph_path is not None and drafts_path is not None:
        raise ValueError('cannot combine --graph and --drafts')
    if graph_path is None and drafts_path is None:
        raise ValueError('plan approval requires --graph with a live graph')
    width = load_width()
    verified, graph_repo = (
        load_live_graph(graph_path, spec, tickets, rev_hashes, width)
        if graph_path is not None else load_drafts_only(drafts_path, tickets, rev_hashes, width)
    )
    _, lines = width.gate(verified, fleet_path=fleet_path or Path('docs/agents/fleet.md'),
                          override=override, default_repo=default_repo or graph_repo)
    if graph_path is None and override is None and any(row['blockers'] for row in tickets):
        raise ValueError('cannot verify ticket states from drafts when blockers exist; pass --graph with a live graph')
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
    parser.add_argument('--graph', type=Path)
    parser.add_argument('--drafts', type=Path)
    parser.add_argument('--fleet', type=Path)
    parser.add_argument('--width-override', default=None)
    parser.add_argument('--default-repo', default='')
    args = parser.parse_args()
    try:
        revision = args.revision.read_bytes() if args.revision else None
        metadata = json.load(sys.stdin, object_pairs_hook=object_once)
        if revision is None:
            if any(value is not None for value in (args.graph, args.drafts, args.fleet, args.width_override)) or args.default_repo:
                raise ValueError('width check requires --revision')
            record, _ = request(metadata, None)
            print('```json\n' + json.dumps(record, indent=2, ensure_ascii=False) + '\n```')
        else:
            record, rev_hashes = request(metadata, revision)
            width_lines = check_width(
                record['spec'], record['tickets'], rev_hashes, args.graph, args.drafts,
                args.fleet, args.width_override, args.default_repo,
            )
            print('```json\n' + json.dumps(record, indent=2, ensure_ascii=False) + '\n```\n\n' + '\n'.join(width_lines))
    except (OSError, UnicodeDecodeError, ValueError) as error:
        reason = str(error) if type(error) is ValueError else 'invalid input or unreadable revision'
        print(f'request: {reason}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
