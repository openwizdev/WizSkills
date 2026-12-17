import json
from datetime import datetime, timezone
from pathlib import Path
import re
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from lease import (CHECKED, WITHDRAWN, active_lines, claim, comments, endpoint, main, policy, post,
                   record_kinds, require, status)


def reap(repo, ticket, target, number):
    endpoint(repo, ticket)
    path = f'{endpoint(target, number)}/pulls/{number}'
    require(repo.partition('/')[0].lower() == target.partition('/')[0].lower(), 'different repository owner')
    settings = policy(repo)
    if not settings:
        return 'dry run'
    authors, _ = settings

    def read():
        pr = post.read_json('api', path)
        require(pr and pr['number'] == number and pr['merged'] is False and pr['state'] in ('open', 'closed'),
                'expected an unmerged pull request')
        return pr

    pr = read()
    login = pr['user']['login'].lower()
    if pr['user']['type'] != 'Bot' or not login.endswith('[bot]') or login not in authors:
        return 'ineligible'
    require(not pr['head']['ref'].startswith('release-') and not pr['base']['ref'].startswith('release-'),
            'release branch')
    closes = [f'Closes {repo}#{ticket}']
    if repo == target:
        closes.append(f'Closes #{ticket}')
    body = pr['body']
    require(body is None or isinstance(body, str), 'wrong ticket link')
    links = [x for x in active_lines(body or '') if x.startswith('Closes ')]
    require(len(links) == 1 and links[0] in closes, 'wrong ticket link')
    head = pr['head']['sha']
    require(re.fullmatch('[0-9a-f]{40}', head), 'bad head')
    prefix = f'Claim for #{ticket} '
    rows = comments(target, number, pr, authors)
    previous = [c for c in rows if any(line.startswith(prefix) for line in c['body'].splitlines())]
    require(len(previous) <= 1, 'duplicate reap comments')
    prior = previous[0] if previous else None
    closed = pr['state'] == 'closed'
    require(not closed or prior, 'already closed without a reap')
    old_id = None
    if closed:
        match = re.fullmatch(re.escape(prefix) + r'([1-9][0-9]*) at ' + head, prior['body'].splitlines()[-1])
        require(match, 'different closed head')
        old_id = int(match[1])

    start, current, line, until = claim(repo, ticket, settings, old_id)
    _, builder, expiry = record_kinds.parse(line)
    if builder.lower() != login:
        return 'ineligible'
    if until > datetime.now(timezone.utc):
        return 'fresh'
    require(current and current['body'] == line, 'missing or stale lease, renew first')
    require(status.when(pr['created_at']) >= status.when(start['created_at']), 'older pull request')
    first = start['body'].partition('\n')[0]
    if first.startswith(CHECKED):
        require(first == CHECKED + pr['head']['ref'], 'wrong branch')
    message = f'lease expired at {expiry}; closing so #{ticket} can start; reopen to resume'
    marker = f"{prefix}{start['id']} at {head}"
    warning = f'{message}\n\n{marker}'
    done = record_kinds.format_record('reap', message) + '\n\n' + marker
    if prior and prior['body'] == done:
        return 'already reaped'
    require(not prior or prior['body'] == warning, 'different reap in progress')
    require(old_id is None or old_id == start['id'], 'changed claim')

    def verify(state):
        now = read()
        require(now['state'] == state and now['head']['sha'] == head and now['head']['ref'] == pr['head']['ref']
                and now['base']['ref'] == pr['base']['ref'] and now['user'] == pr['user'] and now['body'] == pr['body'],
                'pull request changed')
        receipts = comments(target, number, now, authors)
        require([c['id'] for c in receipts if c['body'] == warning] == [receipt], 'warning not confirmed')
        require(policy(repo) == settings and claim(repo, ticket, settings, old_id) ==
                (start, current, line, until), 'claim or heartbeat changed')

    if prior:
        receipt = prior['id']
    else:
        require(policy(repo) == settings and claim(repo, ticket, settings) == (start, current, line, until),
                'claim or heartbeat changed')
        post.check(done)
        destination = f'repos/{target}/issues/{number}/comments'
        raw = post.write(path, '--method', 'POST', destination, '-f', f'body={warning}')
        receipt = json.loads(raw or '{}')['id']
        require(type(receipt) is int and receipt > 0, 'missing comment receipt')
    if not closed:
        verify('open')
        require(post.write(path, '--method', 'PATCH', path, '-f', 'state=closed'), 'close uncertain, read back')
    verify('closed')
    if first != WITHDRAWN:
        post.edit(repo, start['id'], WITHDRAWN)
    post.edit(target, receipt, done, repo)
    return 'requeued'


if __name__ == '__main__':
    main(reap, 'OWNER/REPO TICKET PR_OWNER/PR_REPO PR')
