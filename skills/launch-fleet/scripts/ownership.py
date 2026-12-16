#!/usr/bin/env python3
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
START_REC = re.compile(r'^(?:starting|started|start checked)(?:\b|$)')
GH_READ_SECONDS = 20
RUN_READ_SECONDS = 90
MAX_COMMENT_PAGES = 10


def is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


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
    trimmed = path[:-1] if path.endswith('/') else path
    parts = trimmed.split('/')
    return not (path.startswith('/') or ' ' in path or any(p in ('', '.', '..') for p in parts))


class Reader:
    def __init__(self, enabled, now=time.monotonic):
        self.enabled, self.now = enabled, now
        self.deadline = now() + RUN_READ_SECONDS

    def get(self, path):
        if not self.enabled:
            raise Refused('unread')
        left = self.deadline - self.now()
        if left <= 0:
            raise Refused('unread')
        try:
            done = subprocess.run(['gh', 'api', '-H', 'Accept: application/vnd.github+json', '--', path],
                                  stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                  timeout=min(GH_READ_SECONDS, left))
        except (OSError, subprocess.SubprocessError):
            raise Refused('unread')
        if done.returncode != 0:
            raise Refused('missing' if 'HTTP 404' in done.stderr else 'unread')
        try:
            return json.loads(done.stdout)
        except ValueError:
            raise Refused('unread')


def login(user):
    name = user.get('login') if isinstance(user, dict) else None
    return name.lower() if isinstance(name, str) and name else None


def normalize_paths(repo, ticket_repo, number, path):
    if repo == ticket_repo and path in ('changes', 'changes/'):
        return ['changes/%d.md' % number]
    if path in ('.changeset', '.changeset/'):
        return ['.changeset/%d-*' % number, '.changeset/%d.*' % number]
    return [path]


def fleet_rec(body):
    first = next((line.strip() for line in lines(body) if line.strip()), '')
    if not first.startswith('launch-fleet:'):
        return None
    return first[len('launch-fleet:'):].strip()


def canonical_prs(prs, default_repo):
    if not isinstance(prs, dict) or (prs.get('pageInfo') or {}).get('hasNextPage') is not False:
        raise Refused('unread')
    nodes = prs.get('nodes')
    if not isinstance(nodes, list):
        raise Refused('unread')
    out = []
    for p in nodes:
        if not isinstance(p, dict) or not is_int(p.get('number')) or p['number'] <= 0 \
                or not isinstance(p.get('state'), str) or not p['state']:
            raise Refused('unread')
        pr_id = p.get('id')
        if pr_id is not None and not isinstance(pr_id, str):
            raise Refused('unread')
        head = p.get('headRefOid')
        if head is not None and not isinstance(head, str):
            raise Refused('unread')
        if p['state'] == 'OPEN' and not head:
            raise Refused('unread')
        repo_obj = p.get('repository')
        if repo_obj is None:
            pr_repo = default_repo
        elif isinstance(repo_obj, dict) and isinstance(repo_obj.get('nameWithOwner'), str) and repo_obj['nameWithOwner']:
            pr_repo = repo_obj['nameWithOwner'].lower()
        else:
            raise Refused('unread')
        out.append((pr_repo, p['number'], pr_id or '', p['state'], head or ''))
    out.sort()
    return out


def canonical_comments(comments):
    if not isinstance(comments, dict) or (comments.get('pageInfo') or {}).get('hasPreviousPage') is not False:
        raise Refused('unread')
    nodes = comments.get('nodes')
    if not isinstance(nodes, list):
        raise Refused('unread')
    out = []
    for c in nodes:
        if not isinstance(c, dict) or not is_int(c.get('databaseId')) or c['databaseId'] <= 0 \
                or not isinstance(c.get('createdAt'), str) or epoch(c['createdAt']) is None \
                or not isinstance(c.get('body'), str):
            raise Refused('unread')
        out.append((c['databaseId'], c['createdAt'], c['body']))
    out.sort()
    return out


def parse(body, ticket_repo, number):
    text = [line for line in lines(body) if line]
    if len(text) < 4:
        raise Refused('malformed')
    head, rev, exp = HEAD.fullmatch(text[0]), REVISION.fullmatch(text[1]), EXPIRES.fullmatch(text[2])
    if not (head and rev and exp) or epoch(exp['v']) is None \
            or (rev['v'] != 'unedited' and epoch(rev['v']) is None):
        raise Refused('malformed')
    entries = []
    for line in text[3:]:
        m = ENTRY.fullmatch(line)
        if not m or not path_ok(m['p']):
            raise Refused('malformed')
        repo = (m['repo'] or ticket_repo).lower()
        shared = m['s'] is not None
        for path in normalize_paths(repo, ticket_repo, number, m['p']):
            entries.append({'repo': repo, 'path': path, 'shared': shared})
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
    if not isinstance(record, dict) or not is_int(record.get('id')) or record['id'] != cid \
            or not isinstance(record.get('body'), str) or not isinstance(record.get('issue_url'), str):
        raise Refused('unread')
    issue_suffix = '/repos/%s/%s/issues/%d' % (o.lower(), r.lower(), issue)
    if not record['issue_url'].lower().endswith(issue_suffix):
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
            and str(claim.get('repo') or world['repo']).lower() == ticket['repo']:
        if not is_int(claim.get('id')) or claim['id'] <= 0:
            raise Refused('unread')
        if cid > claim['id']:
            raise Refused('stale')
    starts = [(c_id, epoch(c_at)) for c_id, c_at, c_body in ticket['comments']
              if START_REC.match(fleet_rec(c_body) or '')]
    if starts:
        if any(cid > s_id or created > s_at for s_id, s_at in starts):
            raise Refused('stale')
    elif any(state == 'OPEN' for _, _, _, state, _ in ticket['prs']) \
            or any((fleet_rec(c_body) or '').startswith('re-test starting ') for _, _, c_body in ticket['comments']):
        raise Refused('stale')
    total = reader.get('repos/%s/%s/issues/%d' % (o, r, issue))
    if not isinstance(total, dict) or not is_int(total.get('comments')) or total['comments'] < 0:
        raise Refused('unread')
    seen = []
    for page in range(1, MAX_COMMENT_PAGES + 1):
        batch = reader.get('repos/%s/%s/issues/%d/comments?per_page=100&page=%d' % (o, r, issue, page))
        if not isinstance(batch, list):
            raise Refused('unread')
        seen += batch
        if len(batch) < 100:
            break
    else:
        raise Refused('unread')
    if len(seen) != total['comments']:
        raise Refused('unread')
    seen_ids = set()
    listed = None
    for c in seen:
        if not isinstance(c, dict) or not is_int(c.get('id')) or c['id'] <= 0 \
                or not isinstance(c.get('body'), str) or login(c.get('user')) is None \
                or not isinstance(c.get('issue_url'), str) or not isinstance(c.get('created_at'), str) \
                or not isinstance(c.get('updated_at'), str):
            raise Refused('unread')
        if c['id'] in seen_ids:
            raise Refused('unread')
        seen_ids.add(c['id'])
        if c['id'] == cid:
            listed = c
        elif not c['issue_url'].lower().endswith(issue_suffix):
            raise Refused('unread')
    if listed is None:
        raise Refused('unread')
    if listed['body'] != record['body'] or login(listed['user']) != login(record['user']) \
            or listed['created_at'] != record['created_at'] or listed['updated_at'] != record['updated_at'] \
            or listed['issue_url'].lower() != record['issue_url'].lower():
        raise Refused('conflicting')
    for c in seen:
        if login(c['user']) not in authors:
            continue
        first = next((line for line in lines(c['body']) if line), '')
        m = REVOKE.fullmatch(first)
        if m and int(m['c']) == cid and c['id'] > cid:
            raise Refused('revoked')
    return {'entries': got['entries'], 'record': cid}


def tickets(world):
    found = {}
    for spec in world.get('specs') or []:
        for t in ((spec.get('subIssues') or {}).get('nodes') or []):
            yield_ticket(found, world, t)
    for group in ('singles', 'active'):
        for t in world.get(group) or []:
            yield_ticket(found, world, t)
    return found


def yield_ticket(found, world, t):
    if not isinstance(t, dict) or not is_int(t.get('number')):
        return
    repo = ((t.get('repository') or {}).get('nameWithOwner') or world['repo']).lower()
    key = '%s#%d' % (repo, t['number'])
    view = {'repo': repo, 'number': t['number'], 'body': t.get('body') or '', 'lastEditedAt': t.get('lastEditedAt')}
    if key not in found:
        found[key] = dict(view, prs=[], comments=[], conflict=False)
    elif any(found[key][k] != v for k, v in view.items()):
        found[key]['conflict'] = True
    found[key]['prs'].append(t.get('closedByPullRequestsReferences'))
    found[key]['comments'].append(t.get('comments'))


def resolve(world, read=True, reader=None):
    reader = reader or Reader(read)
    out = {}
    default_repo = world['repo'].lower()
    for key, t in sorted(tickets(world).items()):
        pointers = [m for m in (BULLET.fullmatch(b) for b in owned_bullets(t['body'])) if m]
        if not pointers:
            continue
        try:
            if t.get('conflict') or len({(p['o'].lower(), p['r'].lower(), p['i'], p['c']) for p in pointers}) != 1:
                raise Refused('conflicting')
            pr_views = [canonical_prs(prs, default_repo) for prs in t['prs']]
            if any(v != pr_views[0] for v in pr_views[1:]):
                raise Refused('conflicting')
            comment_views = [canonical_comments(cm) for cm in t['comments']]
            if any(v != comment_views[0] for v in comment_views[1:]):
                raise Refused('conflicting')
            checked = dict(t, prs=pr_views[0], comments=comment_views[0])
            out[key] = verify(reader, world, checked, pointers[0])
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
