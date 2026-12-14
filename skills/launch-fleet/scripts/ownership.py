#!/usr/bin/env python3
"""Private ownership evidence for F6's start-claim collision check (#5823).

A ticket may keep its owned paths private: one bullet of its `## Owned paths`
section is exactly

    - private ownership: [private record](https://github.com/<o>/<r>/issues/<i>#issuecomment-<c>)

and that comment, on a private repository issue, by a record author, unedited,
holds the complete scope:

    Private ownership: <owner>/<repo>#<n>
    Revision: <the ticket's lastEditedAt, or unedited>
    Expires: <YYYY-MM-DDTHH:MM:SSZ>
    - `<path>`[ in `<owner>/<repo>`][ (shared)]

A later comment on that issue by a record author whose first line is exactly
`Private ownership revoked: <c>` revokes it.

Reads the world fleet.sh built on stdin and prints one JSON object: for each
ticket with such a bullet, "<repo>#<n>" maps to {"entries": [...], "record":
<c>} or {"why": <reason>}. The reason is one fixed word; no private text, path
or author ever reaches stdout or stderr. Anything not read in full refuses.
"""
import calendar
import json
import re
import subprocess
import sys
import time

BULLET = re.compile(r'private ownership: \[private record\]\(https://github\.com/'
                    r'(?P<o>[A-Za-z0-9-]+)/(?P<r>[A-Za-z0-9_.-]+)/issues/(?P<i>[1-9][0-9]{0,9})'
                    r'#issuecomment-(?P<c>[1-9][0-9]{0,19})\)')
HEAD = re.compile(r'Private ownership: (?P<repo>[A-Za-z0-9-]+/[A-Za-z0-9_.-]+)#(?P<n>[1-9][0-9]{0,9})')
REVISION = re.compile(r'Revision: (?P<v>unedited|[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z)')
EXPIRES = re.compile(r'Expires: (?P<v>[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z)')
ENTRY = re.compile(r'- `(?P<p>[^`]+)`(?: in `(?P<repo>[A-Za-z0-9-]+/(?:\.[A-Za-z0-9_-]+|[A-Za-z0-9_-]+))`)?(?P<s> \(shared\))?')
REVOKE = re.compile(r'Private ownership revoked: (?P<c>[1-9][0-9]{0,19})')
CALL_SECONDS = 20     # one gh read
TOTAL_SECONDS = 90    # every read of one run together
PAGES = 10            # 1,000 comments on one private issue at most


class Refused(Exception):
    def __init__(self, why):
        super().__init__(why)
        self.why = why


def epoch(stamp):
    try:
        return calendar.timegm(time.strptime(stamp, '%Y-%m-%dT%H:%M:%SZ'))
    except (TypeError, ValueError, OverflowError):
        return None


def lines(text):
    return [line.rstrip() for line in text.replace('\r', '').split('\n')]


def owned_bullets(body):
    """The bullets of the first `## Owned paths` section, as fleet.sh reads them."""
    out, on = [], False
    for line in (body or '').split('\n'):
        line = line[:-1] if line.endswith('\r') else line
        if not on:
            on = re.fullmatch(r'## Owned paths\s*', line) is not None
        elif line.startswith('## '):
            break
        elif line.startswith('- '):
            out.append(line[2:])
    return out


def path_ok(path):
    parts = path.rstrip('/').split('/')
    return not (path.startswith('/') or ' ' in path or any(p in ('', '.', '..') for p in parts))


class Reader:
    """gh reads with a per-call and a whole-run time budget."""

    def __init__(self, enabled, now=time.monotonic):
        self.enabled, self.now = enabled, now
        self.deadline = now() + TOTAL_SECONDS

    def get(self, path):
        if not self.enabled:
            raise Refused('unread')
        left = self.deadline - self.now()
        if left <= 0:
            raise Refused('unread')
        try:
            done = subprocess.run(['gh', 'api', '-H', 'Accept: application/vnd.github+json', '--', path],
                                  stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                  timeout=min(CALL_SECONDS, left))
        except (OSError, subprocess.SubprocessError):
            raise Refused('unread')
        if done.returncode != 0:
            raise Refused('missing' if 'HTTP 404' in done.stderr else 'unread')
        try:
            return json.loads(done.stdout)
        except ValueError:
            raise Refused('unread')


def login(user):
    return user.get('login', '').lower() if isinstance(user, dict) and isinstance(user.get('login'), str) else None


def parse(body, ticket_repo, number):
    """The record's header and entries; Refused('malformed') on any other shape."""
    text = [line for line in lines(body) if line]
    if len(text) < 4:
        raise Refused('malformed')
    head, rev, exp = HEAD.fullmatch(text[0]), REVISION.fullmatch(text[1]), EXPIRES.fullmatch(text[2])
    if not (head and rev and exp) or epoch(exp['v']) is None:
        raise Refused('malformed')
    entries = []
    for line in text[3:]:
        m = ENTRY.fullmatch(line)
        if not m or not path_ok(m['p']):
            raise Refused('malformed')
        repo = (m['repo'] or ticket_repo).lower()
        path = m['p']
        if repo == ticket_repo and path in ('changes', 'changes/'):
            path = 'changes/%d.md' % number
        entries.append({'repo': repo, 'path': path, 'shared': m['s'] is not None})
    return {'repo': head['repo'].lower(), 'n': int(head['n']), 'revision': rev['v'],
            'expires': exp['v'], 'entries': entries}


def verify(reader, world, ticket, pointer):
    o, r, issue, cid = pointer['o'], pointer['r'], int(pointer['i']), int(pointer['c'])
    authors = {a.lower() for a in world.get('authors') or [] if isinstance(a, str)}
    repo = reader.get('repos/%s/%s' % (o, r))
    if not isinstance(repo, dict) or repo.get('private') is not True \
            or str(repo.get('full_name', '')).lower() != ('%s/%s' % (o, r)).lower():
        raise Refused('untrusted')
    record = reader.get('repos/%s/%s/issues/comments/%d' % (o, r, cid))
    if not isinstance(record, dict) or record.get('id') != cid or not isinstance(record.get('body'), str):
        raise Refused('unread')
    if not str(record.get('issue_url', '')).lower().endswith('/repos/%s/%s/issues/%d' % (o.lower(), r.lower(), issue)):
        raise Refused('untrusted')
    if login(record.get('user')) not in authors:
        raise Refused('untrusted')
    created, updated = epoch(record.get('created_at')), epoch(record.get('updated_at'))
    if created is None or updated is None:
        raise Refused('unread')
    if updated != created:
        raise Refused('edited')
    got = parse(record['body'], ticket['repo'], ticket['number'])
    if (got['repo'], got['n']) != (ticket['repo'], ticket['number']):
        raise Refused('stale')
    edited = ticket['lastEditedAt']
    if got['revision'] != (edited or 'unedited') or (edited and created < epoch(edited)):
        raise Refused('stale')
    if world['now'] >= epoch(got['expires']):
        raise Refused('expired')
    claim = world.get('claim')
    if isinstance(claim, dict) and claim.get('n') == ticket['number'] \
            and str(claim.get('repo') or world['repo']).lower() == ticket['repo'] and cid > claim.get('id', 0):
        # A record newer than the claim can't change the scope the claim was made against.
        raise Refused('stale')
    # Every comment on the issue, read in full, for a revocation.
    total = reader.get('repos/%s/%s/issues/%d' % (o, r, issue))
    if not isinstance(total, dict) or not isinstance(total.get('comments'), int):
        raise Refused('unread')
    seen = []
    for page in range(1, PAGES + 1):
        batch = reader.get('repos/%s/%s/issues/%d/comments?per_page=100&page=%d' % (o, r, issue, page))
        if not isinstance(batch, list):
            raise Refused('unread')
        seen += batch
        if len(batch) < 100:
            break
    else:
        raise Refused('unread')
    if len(seen) != total['comments'] or len({c.get('id') for c in seen if isinstance(c, dict)}) != len(seen) \
            or not any(isinstance(c, dict) and c.get('id') == cid for c in seen):
        raise Refused('unread')
    for c in seen:
        if not isinstance(c, dict) or not isinstance(c.get('body'), str) or login(c.get('user')) not in authors:
            continue
        first = next((line for line in lines(c['body']) if line), '')
        m = REVOKE.fullmatch(first)
        if m and int(m['c']) == cid and isinstance(c.get('id'), int) and c['id'] > cid:
            raise Refused('revoked')
    return {'entries': got['entries'], 'record': cid}


def tickets(world):
    """Every ticket the world read, once each; a ticket read twice differently can't be trusted."""
    found = {}
    for spec in world.get('specs') or []:
        for t in ((spec.get('subIssues') or {}).get('nodes') or []):
            yield_ticket(found, world, t)
    for group in ('singles', 'active'):
        for t in world.get(group) or []:
            yield_ticket(found, world, t)
    return found


def yield_ticket(found, world, t):
    if not isinstance(t, dict) or not isinstance(t.get('number'), int):
        return
    repo = ((t.get('repository') or {}).get('nameWithOwner') or world['repo']).lower()
    key = '%s#%d' % (repo, t['number'])
    view = {'repo': repo, 'number': t['number'], 'body': t.get('body') or '', 'lastEditedAt': t.get('lastEditedAt')}
    if key not in found:
        found[key] = dict(view, prs=[], conflict=False)
    elif any(found[key][k] != v for k, v in view.items()):
        # The same ticket read twice with another body or revision: neither read is the current one.
        found[key]['conflict'] = True
    # Each query reads its own pull request fields; every copy must be complete.
    found[key]['prs'].append(t.get('closedByPullRequestsReferences'))


def resolve(world, read=True, reader=None):
    reader = reader or Reader(read)
    out = {}
    for key, t in sorted(tickets(world).items()):
        pointers = [m for m in (BULLET.fullmatch(b) for b in owned_bullets(t['body'])) if m]
        if not pointers:
            continue
        try:
            if t.get('conflict') or len({(p['o'].lower(), p['r'].lower(), p['i'], p['c']) for p in pointers}) != 1:
                raise Refused('conflicting')
            # Live pull request state is read in full, every open head known, or nothing is trusted.
            for prs in t['prs']:
                if not isinstance(prs, dict) or (prs.get('pageInfo') or {}).get('hasNextPage') is not False \
                        or any(not isinstance(p, dict) or (p.get('state') == 'OPEN' and not p.get('headRefOid'))
                               for p in prs.get('nodes') or []):
                    raise Refused('unread')
            out[key] = verify(reader, world, t, pointers[0])
        except Refused as e:
            out[key] = {'why': e.why}
    return out


def main(argv):
    read = argv[1:] != ['--no-read']
    if argv[1:] not in ([], ['--no-read']):
        sys.stderr.write('usage: ownership.py [--no-read] < world.json\n')
        return 2
    try:
        world = json.load(sys.stdin)
        if not isinstance(world, dict) or not isinstance(world.get('now'), (int, float)) \
                or not isinstance(world.get('repo'), str):
            raise ValueError
    except ValueError:
        sys.stderr.write('ownership.py: the world is not readable\n')
        return 2
    sys.stdout.write(json.dumps(resolve(world, read), sort_keys=True) + '\n')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
