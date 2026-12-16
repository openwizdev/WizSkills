from datetime import timedelta
from pathlib import Path
import re
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import post
import record_kinds
import status

WITHDRAWN = 'launch-fleet: start withdrawn'
CHECKED = 'launch-fleet: start checked, branch '


class Refusal(ValueError):
    pass


def require(ok, message):
    if not ok:
        raise Refusal(message)


def endpoint(repo, number):
    require(post.REPO.fullmatch(repo) and repo.split('/')[1] not in ('.', '..')
            and type(number) is int and number > 0, 'invalid repository or number')
    return f'repos/{repo}'


def active_lines(raw):
    fence = None
    comment = False
    for line in raw.splitlines():
        if fence:
            if len(line.strip()) >= len(fence) and set(line.strip()) == {fence[0]}:
                fence = None
        elif comment or '<!--' in line:
            comment = line.rfind('<!--') > line.rfind('-->') if '<!--' in line else '-->' not in line
        elif marker := re.match(r' *(~{3,}|`{3,})', line):
            fence = marker[1]
        else:
            yield line


def policy(repo):
    raw = post.gh('api', '-H', 'Accept: application/vnd.github.raw+json',
                  f'repos/{repo}/contents/docs/agents/fleet.md')
    require(raw is not None, 'cannot read fleet settings')
    visible = list(active_lines(raw))
    lines = [line for line in visible if line.startswith(('Reap:', 'Reap missed beats:'))]
    modes = [x for x in lines if x.startswith('Reap:')]
    if not modes or modes == ['Reap: off']:
        return None
    require(modes == ['Reap: on'], 'expected one Reap: on or Reap: off')
    counts = [x for x in lines if x.startswith('Reap missed beats:')]
    require(not counts or len(counts) == 1 and re.fullmatch('Reap missed beats: [1-9][0-9]*', counts[0]),
            'expected one positive missed beat count')
    return post.grants.record_authors('\n'.join(visible)), int(counts[0].split()[-1]) if counts else 3


def comments(repo, number, item, authors):
    rows = post.thread(repo, number)
    require(rows is not None and type(item['comments']) is int and len(rows) == item['comments'],
            'incomplete comment read')
    seen = set()
    for row in rows:
        key = row['id']
        require(type(key) is int and key > 0 and key not in seen and isinstance(row['body'], str)
                and isinstance(row['user']['login'], str), 'invalid comment')
        seen.add(key)
    return sorted((c for c in rows if post.ours(c, authors)), key=lambda c: c['id'])


def claim(repo, ticket, settings, withdrawn=None):
    authors, missed = settings
    issue = post.read_json('api', f'repos/{repo}/issues/{ticket}')
    require(issue and issue['number'] == ticket and issue['state'] == 'open' and 'pull_request' not in issue,
            'expected an open ticket')
    labels = {x['name'] for x in issue['labels']}
    require('ready-for-agent' in labels and not labels.intersection({'needs-info', 'ready-for-human', 'held'}),
            'ticket is not ready')
    rows = comments(repo, ticket, issue, authors)
    starts = []
    for c in rows:
        first = c['body'].partition('\n')[0]
        require(not first.startswith('launch-fleet: starting'), 'another start is pending')
        if first.startswith('launch-fleet: started') and first != 'launch-fleet: started':
            raise Refusal('unrecognized builder start')
        if first == 'launch-fleet: started' or first.startswith(CHECKED) or (
                c['id'] == withdrawn and first == WITHDRAWN):
            starts.append(c)
    require(len(starts) == 1, 'expected one builder start')
    start = starts[0]
    login = start['user']['login']
    last = status.when(start['created_at'])
    leases, builders = [], []
    for c in rows:
        body = c['body']
        if c['id'] <= start['id']:
            if body.startswith(status.MARKER) and status.when(c['updated_at']) > last:
                require((status.parse(body) or {}).get('agent') in ('reviewer', 'fleet'), 'older builder updated')
            continue
        if body.startswith(status.MARKER):
            note = status.parse(body)
            require(note, 'invalid status')
            if note['agent'] == 'builder':
                require(note['state'] == 'working', 'builder is not working')
                builders.append(c)
        if body.startswith('launch-fleet: lease'):
            record_kinds.parse(body)
            leases.append(c)
    require(len(builders) <= 1 and len(leases) <= 1, 'ambiguous builder or lease')
    if builders:
        login = builders[0]['user']['login']
        last = max(last, status.when(builders[0]['updated_at']))
    until = last + timedelta(seconds=missed * status.EVERY)
    line = record_kinds.format_record('lease', login, until.strftime('%Y-%m-%dT%H:%M:%SZ'))
    return start, leases[0] if leases else None, line, until


def renew(repo, ticket):
    endpoint(repo, ticket)
    settings = policy(repo)
    if not settings:
        return 'dry run'
    snapshot = claim(repo, ticket, settings)
    _, current, line, _ = snapshot
    if current and current['body'] == line:
        return line
    require(policy(repo) == settings and claim(repo, ticket, settings) == snapshot, 'claim changed')
    if current:
        require(status.when(record_kinds.parse(current['body'])[2]) <= snapshot[3], 'would shorten lease')
        post.edit(repo, current['id'], line)
    else:
        post.comment(repo, ticket, line)
    return line


def main(run, usage):
    args = sys.argv[1:]
    if len(args) != len(usage.split()):
        sys.exit(f'usage: {usage}')
    try:
        require(all(re.fullmatch('[1-9][0-9]*', x) for x in args[1::2]), 'expected positive issue numbers')
        print(run(*(int(x) if i % 2 else x for i, x in enumerate(args))))
    except (ValueError, TypeError, KeyError, OverflowError, AttributeError, post.Stop) as error:
        reason = str(error) if isinstance(error, Refusal) else 'incomplete operation, read back before retry'
        print(f'fleet: {reason}', file=sys.stderr)
        sys.exit(1)


if __name__ == '__main__':
    main(renew, 'OWNER/REPO TICKET')
