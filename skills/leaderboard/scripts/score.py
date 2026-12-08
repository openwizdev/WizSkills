#!/usr/bin/env python3
"""Compute this factory's shipped-work score on this machine (openwiz.leaderboard.v1).

score.py --handle H --from YYYY-MM-DD --to YYYY-MM-DD --repo OWNER/NAME [--repo ...]
         --record-author LOGIN [...] --out FILE [--budget SECONDS] [--replace]

Reads only, through the user's own signed-in `gh`: each repository's facts, its
merged pull requests and their fleet records. Applies the contract's score rule
and writes only the published score record to FILE, atomically, after every read
succeeded. Exit 0 written, 1 refused (nothing read or written), 2 a read failed
or was incomplete (FILE untouched).
Contract: https://github.com/openwizdev/OpenWiz/blob/main/contracts/leaderboard.v1.md
"""
import argparse
import datetime
import json
import os
import re
import subprocess
import sys
import tempfile
import time

VERSION = 'openwiz.leaderboard.v1'
WEIGHTS = {'S': 1, 'M': 2, 'L': 4}
DAILY_CAP = 12
PUBLISHED = ('version', 'handle', 'period', 'pull_requests', 'points', 'by_size')
HANDLE = re.compile(r'[A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){0,38}')
REPO = re.compile(r'[A-Za-z0-9-]+/[A-Za-z0-9._-]+')
LIST_LIMIT = 1000
# The models contract's families, keyed by the harness a status note names.
FAMILIES = {'claude code': 'claude', 'claude-code': 'claude', 'codex': 'gpt',
            'antigravity': 'gemini', 'google antigravity': 'gemini'}
MARKER = '<!-- openwiz:status v1 -->'
VERDICT = re.compile(r'VERDICT: (APPROVE|CHANGES) at ([0-9a-f]{40})')
CLOSES = re.compile(r'(?im)^\s*(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s+([A-Za-z0-9-]+/[A-Za-z0-9._-]+)?#(\d+)\b')
WRITE_FLAGS = {'-X', '--method', '-f', '-F', '--field', '--raw-field', '--input'}


class Refused(Exception):
    """A refusal before anything is read or written: exit 1."""


class Unread(Exception):
    """A read failed or may be incomplete: exit 2, nothing written."""


def gh(args, timeout):
    """Run one read-only gh command and return its JSON. Any write form is refused unsent."""
    reads = (args[:1] == ['api'] and len(args) > 1 and not args[1].startswith('-')) or args[:2] == ['pr', 'list']
    if not reads or any(a.split('=')[0] in WRITE_FLAGS for a in args):
        raise Refused('refused a GitHub write: gh %s' % ' '.join(args[:2]))
    if timeout <= 0:
        raise Unread('the time budget ran out before gh %s' % args[1])
    try:
        r = subprocess.run(['gh', *args], capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise Unread('the time budget ran out during gh %s' % args[1]) from None
    except OSError as e:
        raise Unread('gh could not run: %s' % e.strerror) from None
    if r.returncode:
        raise Unread('gh %s failed: %s' % (args[1], (r.stderr.strip().splitlines() or ['exit %d' % r.returncode])[-1]))
    try:
        return json.loads(r.stdout) if r.stdout.strip() else []
    except ValueError:
        raise Unread('gh %s printed something that is not JSON' % args[1]) from None


def size(lines):
    return 'S' if lines <= 100 else 'M' if lines <= 500 else 'L'


def score_rule(data, handle):
    """The contract's score rule, steps 1 to 6, on a scorer input."""
    period = data['period']
    seen, days, by_size = set(), {}, {'S': 0, 'M': 0, 'L': 0}
    for pr in data['pull_requests']:
        day = (pr['merged_at'] or '')[:10]
        if not pr['merged_at'] or not period['from'] <= day <= period['to']:
            continue
        key = (pr['repository'].lower(), pr['number'])
        if key in seen:
            continue
        seen.add(key)
        if not any(r['state'] == 'APPROVED' and r['commit'] == pr['head'] and r['family'] is not None
                   and r['family'] != pr['builder_family'] for r in pr['reviews']):
            continue
        kind = size(pr['additions'] + pr['deletions'])
        facts = pr['repository_facts']
        solo = facts['owners'] == 1 and not (facts['other_contributors'] or facts['stars'] or facts['forks'])
        by_size[kind] += 1
        days[day] = days.get(day, 0) + WEIGHTS[kind] * (0.5 if solo else 1)
    points = sum(min(DAILY_CAP, p) for p in days.values())
    return {'version': VERSION, 'handle': handle, 'period': dict(period), 'pull_requests': sum(by_size.values()),
            'points': int(points) if points == int(points) else points, 'by_size': by_size}


def family(notes, agent):
    """One known family from a ticket's record-author status notes of this agent kind, else None."""
    found = {FAMILIES.get(n.get('harness', '').strip().lower()) for n in notes if n.get('agent') == agent}
    return found.pop() if len(found) == 1 else None


def status_notes(comments, authors):
    notes = []
    for c in comments:
        body = (c.get('body') or '').replace('\r\n', '\n')
        if (c.get('user') or {}).get('login', '').lower() in authors and body.split('\n')[0] == MARKER:
            notes.append(dict(line.split(': ', 1) for line in body.split('\n')[1:] if ': ' in line))
    return notes


def pages(value):
    return [item for page in value for item in page] if isinstance(value, list) else []


class Reader:
    def __init__(self, authors, budget):
        self.authors, self.deadline = authors, time.monotonic() + budget

    def read(self, *args):
        return gh(list(args), min(60.0, self.deadline - time.monotonic()))

    def comments(self, repo, number):
        return pages(self.read('api', 'repos/%s/issues/%d/comments?per_page=100' % (repo, number), '--paginate', '--slurp'))

    def facts(self, repo):
        info = self.read('api', 'repos/' + repo)
        owner = info['owner']['login'].lower()
        people = pages(self.read('api', 'repos/%s/contributors?per_page=100' % repo, '--paginate', '--slurp'))
        others = {p['login'].lower() for p in people if p.get('type') != 'Bot' and p['login'].lower() != owner}
        return {'owners': 1, 'other_contributors': len(others), 'stars': info['stargazers_count'],
                'forks': info['forks_count']}

    def pull_requests(self, repo, period):
        start = datetime.date.fromisoformat(period['from']) - datetime.timedelta(days=1)
        end = datetime.date.fromisoformat(period['to']) + datetime.timedelta(days=1)
        listed = self.read('pr', 'list', '--repo', repo, '--state', 'merged', '--search', 'merged:%s..%s' % (start, end),
                           '--limit', str(LIST_LIMIT), '--json', 'number,mergedAt,headRefOid,additions,deletions,body')
        if len(listed) >= LIST_LIMIT:
            raise Unread('the merged list for one repository reached %d and may be incomplete; '
                         'score a shorter period' % LIST_LIMIT)
        facts = self.facts(repo)
        out = []
        for pr in listed:
            if not period['from'] <= (pr.get('mergedAt') or '')[:10] <= period['to']:
                continue  # the search is a day wider on each side; the rule keeps only the period's UTC days
            tickets = {(m[0] or repo, int(m[1])) for m in CLOSES.findall(pr.get('body') or '')}
            notes = status_notes(self.comments(*tickets.pop()), self.authors) if len(tickets) == 1 else []
            builder = family(notes, 'builder')
            if builder is None:
                continue  # an unknown builder family can never pass the review rule
            reviewer = family(notes, 'reviewer')
            reviews = []
            for c in self.comments(repo, pr['number']):
                lines = (c.get('body') or '').replace('\r\n', '\n').split('\n')
                found = VERDICT.fullmatch(lines[0].strip())
                if found and (c.get('user') or {}).get('login', '').lower() in self.authors:
                    same = any(line.strip() == 'same-family review' for line in lines[1:3])
                    reviews.append({'state': 'APPROVED' if found[1] == 'APPROVE' else 'CHANGES_REQUESTED',
                                    'commit': found[2], 'family': builder if same else reviewer})
            out.append({'repository': repo, 'number': pr['number'], 'merged_at': pr['mergedAt'],
                        'head': pr['headRefOid'], 'builder_family': builder, 'additions': pr['additions'],
                        'deletions': pr['deletions'], 'repository_facts': facts, 'reviews': reviews})
        return out


def check_record(record):
    """R8: the listed fields and nothing else, counts that agree."""
    sizes = record['by_size']
    if (tuple(record) != PUBLISHED or set(sizes) != set(WEIGHTS) or sum(sizes.values()) != record['pull_requests']
            or record['points'] > sum(WEIGHTS[k] * n for k, n in sizes.items()) or record['points'] * 2 % 1):
        raise Refused('the score record does not hold to the contract; nothing written')


def saved(path):
    try:
        with open(path, 'rb') as f:
            data = json.loads(f.read())
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return False
    return data if isinstance(data, dict) and data.get('version') == VERSION and 'handle' in data else False


def write(path, record):
    folder = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix='.score-', dir=folder)
    try:
        with os.fdopen(fd, 'w') as f:
            f.write(json.dumps(record, indent=2) + '\n')
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


def day(text):
    try:
        return datetime.date.fromisoformat(text).isoformat() if re.fullmatch(r'\d{4}-\d{2}-\d{2}', text) else None
    except ValueError:
        return None


class Parser(argparse.ArgumentParser):
    def error(self, message):  # a usage error is a refusal (1), never a failed read (2)
        self.exit(1, 'score.py: %s\n' % message)


def main(argv=None):
    p = Parser(description=__doc__.split('\n')[0])
    p.add_argument('--handle', required=True)
    p.add_argument('--from', dest='start', required=True)
    p.add_argument('--to', dest='end', required=True)
    p.add_argument('--repo', action='append', required=True)
    p.add_argument('--record-author', action='append', required=True)
    p.add_argument('--out', required=True)
    p.add_argument('--budget', type=float, default=600.0, help='total seconds for every read (default 600)')
    p.add_argument('--replace', action='store_true', help="replace a saved score of another handle")
    a = p.parse_args(argv)
    try:
        start, end = day(a.start), day(a.end)
        if not HANDLE.fullmatch(a.handle):
            raise Refused('the handle must be 1 to 39 letters, digits or single inner hyphens')
        if not start or not end or start > end:
            raise Refused('--from and --to must be real days, YYYY-MM-DD, with --from no later than --to')
        if not all(REPO.fullmatch(r) for r in a.repo) or a.budget <= 0:
            raise Refused('each --repo must be OWNER/NAME and --budget above zero')
        old = saved(a.out)
        if old is False:
            raise Refused('%s exists and is not a score record; choose another --out' % os.path.basename(a.out))
        if old and old['handle'].lower() != a.handle.lower() and not a.replace:
            raise Refused('the saved score is for another handle; rerun with --replace to replace it')
        repos = list({r.lower(): r for r in reversed(a.repo)}.values())[::-1]  # the first spelling of each
        period = {'from': start, 'to': end}
        reader = Reader({x.lower() for x in a.record_author}, a.budget)
        prs = [pr for repo in repos for pr in reader.pull_requests(repo, period)]
        record = score_rule({'version': VERSION, 'period': period, 'pull_requests': prs}, a.handle)
        check_record(record)
        try:
            write(a.out, record)
        except OSError as e:
            raise Refused('could not write the score: %s; the saved score is unchanged' % e.strerror) from None
    except Refused as e:
        print('score.py: %s' % e, file=sys.stderr)
        return 1
    except (Unread, KeyError, TypeError, AttributeError) as e:
        why = e if isinstance(e, Unread) else 'a read was missing a field (%s)' % type(e).__name__
        print('score.py: nothing written: %s' % why, file=sys.stderr)
        return 2
    print('score: %s points from %d pull requests, written to %s' % (record['points'], record['pull_requests'], a.out))
    return 0


if __name__ == '__main__':
    sys.exit(main())
