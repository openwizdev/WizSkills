#!/usr/bin/env python3
import base64
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.parse import quote

LOGIN = re.compile(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})(?:\[bot\])?')
REPO_NAME = re.compile(r'[A-Za-z0-9-]+/[A-Za-z0-9_.-]+')
VERDICT = re.compile(r'VERDICT: (APPROVE|CHANGES) at ([0-9a-f]{40})')
FINDINGS = r'R\d+(?:(?:, R\d+)* and R\d+)?'
DECISION = re.compile(r'\*\*Orchestrator decision:\*\* (?:(fix once more)|(log and merge)): '
                      rf'({FINDINGS}) at ([0-9a-f]{{40}})\. '
                      r'(?(2)Polish issues: #\d+(?:, #\d+)*\. )Why: \S.*')
PARK = re.compile(rf'Next: park ({FINDINGS}) as a decision for Jake\.')
START = re.compile(r'launch-fleet: (?:started|start checked)\b')
VERSION_MILESTONE = re.compile(r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)')
CHANGELOG_LINE = re.compile(r'changes/([1-9][0-9]*)\.md')
NOREPLY = re.compile(r'(?:\d+\+)?(' + LOGIN.pattern + r')@users\.noreply\.github\.com')
C3_EMAIL = re.compile(r'(?:[1-9][0-9]*\+[A-Za-z0-9][A-Za-z0-9-]*(?:\[bot\])?|'
                      r'[A-Za-z0-9][A-Za-z0-9-]*)@users\.noreply\.github\.com')
MESSAGE_EMAIL = re.compile(r'[A-Za-z0-9._%+-]+@[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?\.[A-Za-z]{2,}')
MESSAGE_THREAD = re.compile(r'\bthr_[A-Za-z0-9][A-Za-z0-9_-]*')
FAMILY_TRAILER = re.compile(r'^(?:Built-by|Fixed-by):[ \t]+(\S.*)$', re.I)
MODEL_FAMILY = re.compile(
    r'\b(?:claude|anthropic|opus|sonnet|fable|haiku|codex|openai|gpt|sol'
    r'|gemini|google|neon|antigravity|grok|xai|deepseek|qwen|kimi|glm|llama|mistral)\b',
    re.I,
)
ALLOWED_EMAIL_DOMAINS = {'example.com', 'example.org', 'example.net', 'example.invalid'}
ALLOWED_EXACT_EMAILS = {'noreply@github.com', 'git@github.com', 'user@github.com', 'pass@github.com'}
IDENTITY = re.compile(r'.* <([^<>]*)> [0-9]+ [+-][0-9]{4}')
GITHUB_SHA = re.compile(r'[0-9a-f]{40}')
SEED_FROM = re.compile(rf'({REPO_NAME.pattern})@({GITHUB_SHA.pattern}):([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*)')
PUSH_OPTIONS = {'-q', '--quiet', '-v', '--verbose', '-u', '--set-upstream', '--porcelain', '--progress',
                '--no-progress', '--atomic', '--no-verify', '--verify', '-f', '--force', '--force-with-lease',
                '--force-if-includes'}
PUSH_REFUSED = 'push refused: the command must push HEAD to origin (git push [options] origin HEAD); nothing pushed'
POST_TIMEOUT = 30
RATE_LIMIT = re.compile(r'api rate limit|secondary rate limit|rate limit (?:already )?exceeded|http 429', re.I)
NOT_FOUND = re.compile(r'\bhttp 404\b|\bnot found\b|\bno parent issue found\b', re.I)


class Unreadable(Exception):
    def __init__(self, message, *, not_found=False):
        super().__init__(message)
        self.not_found = not_found


class Untrusted(Unreadable):
    pass


class RateLimited(Exception):
    def __init__(self, pool, reset):
        super().__init__(f'rate limited: GitHub {pool} pool resets at {reset}')
        self.pool = pool
        self.reset = reset


def rate_limit_reset(pool):
    try:
        r = subprocess.run(['gh', 'api', 'rate_limit'], capture_output=True, text=True, timeout=POST_TIMEOUT)
        if r.returncode:
            return 'unknown'
        reset = json.loads(r.stdout)['resources'][pool]['reset']
    except (OSError, UnicodeDecodeError, subprocess.TimeoutExpired, ValueError, TypeError, KeyError):
        return 'unknown'
    if type(reset) is not int or reset <= 0:
        return 'unknown'
    return datetime.fromtimestamp(reset, tz=timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def run(argv, what, timeout=120, *, env=None, pool=None, cwd=None):
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=env, cwd=cwd)
    except (OSError, UnicodeDecodeError, subprocess.TimeoutExpired):
        raise Unreadable(f'cannot read {what}')
    if r.returncode:
        detail = f'{r.stderr}\n{r.stdout}'
        if pool and RATE_LIMIT.search(detail):
            raise RateLimited(pool, rate_limit_reset(pool))
        raise Unreadable(f'cannot read {what}', not_found=bool(NOT_FOUND.search(detail)))
    return r.stdout


def gh_json(argv, what, *, pool=None):
    inferred = pool or ('core' if argv[:1] == ['api'] and argv[1:2] != ['graphql'] else 'graphql')
    try:
        return json.loads(run(['gh', *argv], what, pool=inferred))
    except ValueError:
        raise Unreadable(f'cannot read {what}: not JSON')


def section(text, heading):
    lines, inside = [], False
    for line in text.splitlines():
        if line.startswith('## '):
            inside = line[3:].strip().lower() == heading
            continue
        if inside:
            lines.append(line)
    return lines


def owned_bullets(body, ticket_repo):
    out = []
    for line in section(body, 'owned paths'):
        if not line.startswith('- '):
            continue
        text = line[2:].strip()
        all_tokens = list(re.finditer(r'`([^`]*)`', text))
        repos = {m.group(1).lower() for m in all_tokens
                 if REPO_NAME.fullmatch(m.group(1)) and text[:m.start()].endswith('in ')}
        note_starts, note_spans = [], []
        for token in re.finditer(r'`[^`]*`|[()]', text):
            if token[0] == '(':
                note_starts.append(token.start())
            elif token[0] == ')' and note_starts:
                start = note_starts.pop()
                while note_spans and note_spans[-1][0] > start:
                    note_spans.pop()
                note_spans.append((start, token.end()))
        outside = text
        for start, end in reversed(note_spans):
            outside = outside[:start] + outside[end:]
        tokens = list(re.finditer(r'`([^`]*)`', outside))
        paths = [m.group(1) for m in tokens
                 if m.group(1).lower() not in repos and m.group(1).strip() == m.group(1)
                 and m.group(1) and ' ' not in m.group(1) and not m.group(1).startswith('/')
                 and '..' not in m.group(1).split('/') and '<' not in m.group(1)]
        if len(repos) > 1:
            paths = []
        repo = next(iter(repos)) if repos else ticket_repo.lower()
        notes = [text[start:end] for start, end in note_spans]
        rest = re.sub(r'`[^`]*`', '', outside)
        plain = not re.sub(r'\b(in|and)\b|[,\s]', '', rest)
        out.append({'text': text, 'paths': [(p, repo) for p in paths],
                    'annotated': bool(paths) and not plain,
                    'note': notes[0] if plain and len(paths) == 1 and len(notes) == 1 else ''})
    return out


def rest_state_reason(value):
    return value.upper() if isinstance(value, str) and value else None


def rest_pages(path, what):
    pages = gh_json(['api', '--paginate', '--slurp', path], what, pool='core')
    if not isinstance(pages, list) or not all(isinstance(p, list) for p in pages):
        raise Unreadable(f'cannot read {what}: unexpected shape')
    items = [item for page in pages for item in page]
    if not all(isinstance(item, dict) for item in items):
        raise Unreadable(f'cannot read {what}: unexpected shape')
    return items


def ticket_rest(repo, n):
    data = gh_json(['api', f'repos/{repo}/issues/{n}'], f'ticket #{n}', pool='core')
    if (not isinstance(data, dict) or 'pull_request' in data
            or not isinstance(data.get('number'), int)
            or not isinstance(data.get('title'), str)
            or not isinstance(data.get('state'), str)
            or not isinstance(data.get('body'), str)
            or not isinstance(data.get('labels'), list)):
        raise Unreadable(f'cannot read ticket #{n}: unexpected shape')
    labels = [{'name': l['name']} for l in data['labels']
              if isinstance(l, dict) and isinstance(l.get('name'), str)]
    blocked_nodes = []
    for item in rest_pages(f'repos/{repo}/issues/{n}/dependencies/blocked_by', f'blockers on #{n}'):
        if (not isinstance(item.get('number'), int)
                or not isinstance(item.get('state'), str)
                or not isinstance(item.get('html_url'), str)):
            raise Unreadable(f'cannot read blockers on #{n}: unexpected shape')
        blocked_nodes.append({'number': item['number'], 'state': item['state'].upper(),
                              'stateReason': rest_state_reason(item.get('state_reason')),
                              'url': item['html_url']})
    blocking_nodes = []
    for item in rest_pages(f'repos/{repo}/issues/{n}/dependencies/blocking', f'blocking links on #{n}'):
        if not isinstance(item.get('number'), int) or not isinstance(item.get('state'), str):
            raise Unreadable(f'cannot read blocking links on #{n}: unexpected shape')
        blocking_nodes.append({'number': item['number'], 'state': item['state'].upper()})
    try:
        parent_data = gh_json(['api', f'repos/{repo}/issues/{n}/parent'], f'parent of #{n}', pool='core')
    except Unreadable as e:
        if not e.not_found:
            raise
        parent = None
    else:
        if not isinstance(parent_data, dict) or not isinstance(parent_data.get('number'), int):
            raise Unreadable(f'cannot read parent of #{n}: unexpected shape')
        parent = {'number': parent_data['number']}
    ms = data.get('milestone')
    milestone = {'title': ms['title']} if isinstance(ms, dict) and isinstance(ms.get('title'), str) else None
    return {'number': data['number'], 'title': data['title'], 'state': data['state'].upper(),
            'labels': labels, 'body': data['body'], 'parent': parent, 'milestone': milestone,
            'blockedBy': {'nodes': blocked_nodes, 'totalCount': len(blocked_nodes)},
            'blocking': {'nodes': blocking_nodes, 'totalCount': len(blocking_nodes)}}


def ticket(repo, n):
    try:
        data = gh_json(['issue', 'view', str(n), '--repo', repo, '--json',
                        'number,title,state,labels,body,blockedBy,blocking,parent,milestone'],
                       f'ticket #{n}', pool='graphql')
    except RateLimited as limited:
        try:
            return ticket_rest(repo, n)
        except Unreadable as e:
            if e.not_found:
                raise
            raise limited
    if not isinstance(data, dict) or not isinstance(data.get('body'), str):
        raise Unreadable(f'cannot read ticket #{n}: unexpected shape')
    return data


def milestone_title(data):
    ms = data.get('milestone')
    if isinstance(ms, dict) and isinstance(ms.get('title'), str) and ms['title']:
        return ms['title']
    return None


LINK_ENDPOINTS = {'blockedBy': 'blocked_by', 'blocking': 'blocking'}


def rest_links(repo, n, key):
    endpoint = LINK_ENDPOINTS.get(key)
    if not endpoint:
        return None
    items = rest_pages(f'repos/{repo}/issues/{n}/dependencies/{endpoint}',
                       f'ticket links ({key}) on #{n}')
    out = []
    for item in items:
        if type(item.get('number')) is not int or not isinstance(item.get('state'), str):
            raise Unreadable(f'cannot read ticket links: unexpected shape in {key}')
        node = {'number': item['number'], 'state': item['state'].upper()}
        if key == 'blockedBy':
            if not isinstance(item.get('html_url'), str):
                raise Unreadable(f'cannot read ticket links: unexpected shape in {key}')
            node['url'] = item['html_url']
            node['stateReason'] = rest_state_reason(item.get('state_reason'))
        out.append(node)
    return out


def links(data, key, repo=None, n=None):
    value = data.get(key)
    nodes = value.get('nodes') if isinstance(value, dict) else None
    total = value.get('totalCount') if isinstance(value, dict) else None
    if (not isinstance(nodes, list) or not all(isinstance(x, dict) for x in nodes)
            or type(total) is not int or total < 0):
        raise Unreadable(f'cannot read ticket links: incomplete blocker data in {key}')
    if total == len(nodes):
        return nodes
    if total > len(nodes) and repo is not None and n is not None:
        try:
            fetched = rest_links(repo, n, key)
        except Unreadable:
            fetched = None
        if fetched is not None and len(fetched) >= total:
            return fetched
    raise Unreadable(f'cannot read ticket links: incomplete blocker data in {key}')


def blocker_reason(node):
    if 'stateReason' in node:
        return node.get('state'), node.get('stateReason')
    m = re.match(r'https://github\.com/([^/]+/[^/]+)/issues/\d+$', str(node.get('url', '')))
    if not m:
        raise Unreadable(f'cannot read blocker #{node.get("number")}: no repository')
    try:
        data = gh_json(['issue', 'view', str(node['number']), '--repo', m.group(1), '--json',
                        'state,stateReason'], f'blocker #{node["number"]}', pool='graphql')
    except RateLimited as limited:
        try:
            rest = gh_json(['api', f'repos/{m.group(1)}/issues/{node["number"]}'],
                           f'blocker #{node["number"]}', pool='core')
        except Unreadable as e:
            if e.not_found:
                raise
            raise limited
        if not isinstance(rest, dict) or not isinstance(rest.get('state'), str):
            raise Unreadable(f'cannot read blocker #{node["number"]}: unexpected shape')
        return rest['state'].upper(), rest_state_reason(rest.get('state_reason'))
    return data.get('state'), data.get('stateReason')


def local_fleet(ref, *, allow_missing_ref=False):
    what = f'docs/agents/fleet.md at {ref}'
    try:
        commit = run(['git', 'rev-parse', '--verify', '--quiet', '--end-of-options', f'{ref}^{{commit}}'], what).strip()
    except Unreadable:
        if allow_missing_ref:
            return None
        raise
    listed = run(['git', 'ls-tree', '--name-only', commit, '--', 'docs/agents/fleet.md'], what).strip()
    if not listed:
        return None
    return run(['git', 'show', f'{commit}:docs/agents/fleet.md'], what)


def remote_fleet(repo):
    what = f'docs/agents/fleet.md in {repo}'
    if not isinstance(repo, str) or not REPO_NAME.fullmatch(repo):
        raise Unreadable(f'cannot read {what}')
    info = gh_json(['api', f'repos/{repo}'], what, pool='core')
    branch = info.get('default_branch') if isinstance(info, dict) else None
    if not isinstance(branch, str) or not branch:
        raise Unreadable(f'cannot read {what}: unexpected shape')
    blob = gh_json(['api', f'repos/{repo}/contents/docs/agents/fleet.md?ref={quote(branch, safe="")}'],
                   what, pool='core')
    if not isinstance(blob, dict) or blob.get('encoding') != 'base64' or not isinstance(blob.get('content'), str):
        raise Unreadable(f'cannot read {what}: unexpected shape')
    try:
        return base64.b64decode(''.join(blob['content'].split()), validate=True).decode('utf-8')
    except (ValueError, UnicodeDecodeError):
        raise Unreadable(f'cannot read {what}: invalid encoding')


def record_authors(ref, repo=None, *, explicit_ref=False):
    text = local_fleet(ref, allow_missing_ref=(repo is not None and not explicit_ref))
    if text is None:
        if repo is None or explicit_ref:
            raise Unreadable(f'cannot read docs/agents/fleet.md at {ref}')
        text = remote_fleet(repo)
    return parse_record_authors(text)


def parse_record_authors(text):
    rows = [l for l in section(text, 'github identity') if re.match(r'\|\s*Record authors\s*\|', l)]
    if len(rows) != 1:
        raise Untrusted('no single Record authors row in the GitHub identity table: trust nobody')
    cell = rows[0].split('|')[2].strip()
    logins = [x.strip() for x in cell.split(',')] if cell else []
    names = [x[1:-1] if len(x) > 1 and x[0] == x[-1] == '`' else '' for x in logins]
    if not names or not all(LOGIN.fullmatch(x) for x in names):
        raise Untrusted('malformed Record authors row: trust nobody')
    return [x.lower() for x in names]


def comments(repo, number):
    pages = gh_json(['api', '--paginate', '--slurp', f'repos/{repo}/issues/{number}/comments'],
                    f'comments on #{number}')
    if not isinstance(pages, list) or not all(isinstance(p, list) for p in pages):
        raise Unreadable(f'cannot read comments on #{number}: unexpected shape')
    return [c for page in pages for c in page if isinstance(c, dict)]


def author_of(comment):
    user = comment.get('user')
    login = user.get('login') if isinstance(user, dict) else None
    return login.lower() if isinstance(login, str) else None


def first_line(comment):
    return next((l.strip() for l in str(comment.get('body', '')).splitlines() if l.strip()), '')


def cmd_read(repo, n, ref, explicit_ref=False):
    t = ticket(repo, n)
    blockers, blocking = links(t, 'blockedBy', repo, n), links(t, 'blocking', repo, n)
    labels = sorted(l.get('name', '') for l in t.get('labels', []))
    print(f'ticket #{t["number"]}: {t["title"]}')
    print(f'state: {t["state"]}; labels: {", ".join(labels) or "none"}')
    parent = t.get('parent') or {}
    print(f'spec: #{parent["number"]}' if parent.get('number') else 'spec: none')
    ms = milestone_title(t)
    if ms is None:
        print('milestone: none')
    elif VERSION_MILESTONE.fullmatch(ms):
        print(f'milestone: {ms}')
    else:
        print(f'milestone: {ms} (not a version milestone)')
    bullets = owned_bullets(t['body'], repo)
    for b in bullets:
        if not b['paths']:
            print(f'owned, not a path: {b["text"]}')
        for path, prepo in b['paths']:
            if b['annotated']:
                print(f'owned, check the bullet: {path} in {prepo}')
            else:
                print(f'owned: {path} in {prepo}' + (f' {b["note"]}' if b['note'] else ''))
        if b['annotated']:
            print(f'bullet: {b["text"]}')
    for line in t['body'].splitlines():
        if line.startswith('**Relies on:**'):
            print('relies on: ' + line[len('**Relies on:**'):].strip())
    reasons = {}
    for b in blockers:
        reasons[b.get('number')] = blocker_reason(b) if b.get('state') == 'CLOSED' else (b.get('state'), None)
        print(f'blocked by: #{b.get("number")} {" ".join(x for x in reasons[b.get("number")] if x)}')
    for b in blocking:
        print(f'blocks: #{b.get("number")} {b.get("state")}')
    authors = record_authors(ref, repo, explicit_ref=explicit_ref)
    starts = [c for c in comments(repo, n) if author_of(c) in authors and START.match(first_line(c))]
    if starts:
        print(f'start: comment {starts[-1].get("id")} by {author_of(starts[-1])}: {first_line(starts[-1])}')
    open_blockers = [b for b in blockers if reasons[b.get('number')][0] != 'CLOSED']
    unfinished = [b for b in blockers if reasons[b.get('number')][0] == 'CLOSED'
                  and reasons[b.get('number')][1] != 'COMPLETED']
    if t['state'] != 'OPEN':
        why = f'the ticket is {t["state"]}'
    elif 'ready-for-agent' not in labels:
        why = 'no ready-for-agent label'
    elif 'held' in labels:
        why = 'ticket is held'
    elif 'needs-info' in labels:
        why = 'needs-info is open'
    elif 'needs-triage' in labels:
        why = 'needs-triage is open'
    elif 'ready-for-human' in labels:
        why = 'ticket is ready-for-human'
    elif 'wontfix' in labels:
        why = 'ticket is wontfix'
    elif open_blockers:
        why = ', '.join(f'#{b.get("number")}' for b in open_blockers) + ' is open'
    elif unfinished:
        b = unfinished[0]
        why = f'#{b.get("number")} was closed as {reasons[b.get("number")][1] or "unknown"}'
    elif not any(b['paths'] for b in bullets):
        why = 'no owned paths'
    elif not starts:
        why = 'no launch-fleet start record from a record author'
    else:
        print('ready: yes')
        return 0
    print(f'ready: no: {why}')
    return 1


def covers(rule, path):
    return path.startswith(rule) if rule.endswith('/') else path == rule


GRANT_LINE = re.compile(r'\*\*F4 supporting edit granted:\*\* `([^`]*)`(.*)')
CHECK_GRANT = re.compile(r'F4 supporting edits? granted', re.I)
GRANT_REPO = re.compile(r'\bin\s+(`?)(' + REPO_NAME.pattern + r')\1(?=$|[\s,;.)])')


def scope_path(token):
    return (bool(token) and token.strip() == token and ' ' not in token and not token.startswith('/')
            and '..' not in token.split('/') and '<' not in token)


def fleet_supporting(text, n):
    rules = []
    for line in section(text, 'supporting edits'):
        if re.match(r'\d+\. ', line):
            for token in re.findall(r'`([^`]*)`', line):
                rule = (token.replace('<ticket>', str(n)), '<ticket>' in token)
                if scope_path(rule[0]) and rule not in rules:
                    rules.append(rule)
    return rules


def fleet_covers(rule, path, n):
    path_rule, named = rule
    if not path_rule.endswith('/') or named:
        return covers(path_rule, path)
    rest = path[len(path_rule):] if path.startswith(path_rule) else ''
    return re.fullmatch(rf'{n}(?:[-.][^/]*)?', rest) is not None


def check_grant_paths(body, here):
    m = CHECK_GRANT.search(body)
    if not m:
        return set()
    text, owner = body[m.end():], here.split('/')[0]
    repos, paths = set(), set()
    for t in re.finditer(r'`([^`]*)`', text):
        token = t.group(1)
        if (REPO_NAME.fullmatch(token) and text[:t.start()].endswith('in ')
                and (token.split('/')[0].lower() == owner or '.' not in token.split('/')[1])):
            repos.add(token.lower())
        elif scope_path(token):
            paths.add(token)
    return paths if not repos or here in repos else set()


def granted(items, trusted, here):
    paths = []
    for c in items:
        if author_of(c) not in trusted:
            continue
        body = str(c.get('body') or '')
        for line in body.splitlines():
            m = GRANT_LINE.fullmatch(line.strip())
            if not m:
                continue
            repos = {r.group(2).lower() for r in GRANT_REPO.finditer(m.group(2))}
            if (not repos or repos == {here}) and m.group(1) in check_grant_paths(body, here):
                paths.append(m.group(1))
    return paths


class ScopeSources:
    def __init__(self, repo, n, base, here):
        self.repo, self.n, self.base, self.here = repo, n, base, here
        self.text = self.fleet = self.grants = None

    def fleet_rules(self):
        if self.fleet is None:
            self.text = local_fleet(self.base)
            self.fleet = fleet_supporting(self.text or '', self.n)
        return self.fleet

    def granted(self):
        if self.grants is None:
            self.fleet_rules()
            self.grants = []
            if self.text is None:
                print(f'scope: note: no docs/agents/fleet.md at {self.base}: no F4 grant is trusted')
                return self.grants
            try:
                trusted = parse_record_authors(self.text)
            except Untrusted as e:
                print(f'scope: note: {str(e).rpartition(": ")[0]}: no F4 grant is trusted')
                return self.grants
            self.grants = granted(comments(self.repo, self.n), trusted, self.here)
        return self.grants


def changed(base):
    run(['git', 'rev-parse', '--verify', '--quiet', base + '^{commit}'], f'base {base}')
    paths = set()
    fields = run(['git', 'diff', '--name-status', '-z', '--find-renames', f'{base}...HEAD'],
                 'the diff').split('\0')
    i = 0
    while i < len(fields) and fields[i]:
        count = 2 if fields[i][:1] in ('R', 'C') else 1
        paths.update(fields[i + 1:i + 1 + count])
        i += 1 + count
    fields = run(['git', 'status', '--porcelain=v1', '-z', '--untracked-files=all'],
                 'git status').split('\0')
    i = 0
    while i < len(fields) and fields[i]:
        entry = fields[i]
        paths.add(entry[3:])
        if entry[:1] in ('R', 'C') or entry[1:2] in ('R', 'C'):
            i += 1
            paths.add(fields[i])
        i += 1
    return sorted(p for p in paths if p)


def active_changelog_lines(base):
    paths = set()
    fields = run(['git', 'diff', '--name-status', '-z', '--diff-filter=ACMR', '--find-renames',
                  f'{base}...HEAD', '--', 'changes/'], 'the diff').split('\0')
    i = 0
    while i < len(fields) and fields[i]:
        kind = fields[i][:1]
        if kind in ('R', 'C'):
            paths.add(fields[i + 2])
            i += 3
        else:
            paths.add(fields[i + 1])
            i += 2
    fields = run(['git', 'status', '--porcelain=v1', '-z', '--untracked-files=all', '--', 'changes/'],
                 'git status').split('\0')
    i = 0
    while i < len(fields) and fields[i]:
        entry = fields[i]
        status, rel = entry[:2], entry[3:]
        if 'D' in status:
            paths.discard(rel)
        else:
            paths.add(rel)
        if status[:1] in ('R', 'C') or status[1:2] in ('R', 'C'):
            i += 1
            paths.discard(fields[i])
        i += 1
    found = []
    for path in sorted(paths):
        match = CHANGELOG_LINE.fullmatch(path)
        if match:
            found.append((path, int(match[1])))
    return found


def cmd_scope(repo, n, base, supporting, by_hand):
    here = gh_json(['repo', 'view', '--json', 'nameWithOwner'], 'the checkout repository')
    here = here.get('nameWithOwner', '') if isinstance(here, dict) else ''
    if not REPO_NAME.fullmatch(here):
        raise Unreadable('cannot read the checkout repository')
    here = here.lower()
    t = ticket(repo, n)
    bullets = owned_bullets(t['body'], repo)
    plain = [p for b in bullets if not b['annotated'] for p, r in b['paths'] if r == here]
    annotated = [p for b in bullets if b['annotated'] for p, r in b['paths'] if r == here]
    if by_hand and not any(b['annotated'] and any(r == here for _, r in b['paths']) for b in bullets):
        raise Unreadable('--owned: no annotated owned bullet for this repository: ask first')
    outside = 0
    sources = ScopeSources(repo, n, base, here)
    for path in changed(base):
        if any(covers(rule, path) for rule in plain):
            print(f'owned: {path}')
        elif any(covers(rule, path) for rule in annotated):
            print(f'owned, check the bullet: {path}')
        elif any(covers(rule, path) for rule in by_hand):
            print(f'owned, resolved by hand: {path}')
        elif any(covers(rule, path) for rule in supporting):
            print(f'supporting: {path}')
        elif any(fleet_covers(rule, path, n) for rule in sources.fleet_rules()):
            print(f'supporting: {path} (fleet.md)')
        elif any(covers(rule, path) for rule in sources.granted()):
            print(f'supporting: {path} (F4 grant)')
        else:
            print(f'OUT: {path}')
            outside += 1
    bad_changelog = 0
    for path, number in active_changelog_lines(base):
        ms = milestone_title(t if number == n else ticket(repo, number))
        if ms is None or not VERSION_MILESTONE.fullmatch(ms):
            print(f'changelog: {path}: ticket #{number} has no version milestone '
                  f'(milestone: {ms or "none"}); remove {path} for non-product changes or ask on #{number} '
                  f'before pushing')
            bad_changelog += 1
    if outside or bad_changelog:
        parts = []
        if outside:
            parts.append(f'{outside} path(s) outside the owned paths: ask first')
        if bad_changelog:
            parts.append(f'{bad_changelog} changelog line(s) without a version milestone')
        print('scope: ' + '; '.join(parts))
        return 1
    print('scope: ok')
    return 0


SIZE_PLANS = {'S': 200, 'M': 400}
SIZE_FILES = 10
TEST_PATH = re.compile(r'(?:^|/)(?:tests?|__tests__|fixtures)/|(?:^|/)test_[^/]*$|_test\.[^/]+$'
                       r'|\.(?:test|spec)\.[^/]+$')


def cmd_size(repo, n):
    body = ticket(repo, n)['body']
    sizes = re.findall(r'\bSize: ([A-Za-z]+)\b', body)
    if len(sizes) != 1 or sizes[0] not in SIZE_PLANS:
        raise Unreadable(f'ticket #{n} needs exactly one `Size: S` or `Size: M`')
    plan = sizes[0]
    if plan == 'M' and not any(re.fullmatch(r'Why M: *\S.*', line.rstrip()) for line in section(body, 'parent')):
        print('plan: M without a `Why M:` line, judged as S')
        plan = 'S'
    run(['git', 'rev-parse', '--verify', '--quiet', 'origin/main^{commit}'], 'base origin/main')
    fields = run(['git', 'diff', '--numstat', '-z', '--find-renames', 'origin/main...HEAD'],
                 'the diff').split('\0')
    count = {False: [0, 0], True: [0, 0]}
    i = 0
    while i < len(fields) and fields[i]:
        added, deleted, path = fields[i].split('\t', 2)
        source = path
        if not path:
            source, path, i = fields[i + 1], fields[i + 2], i + 2
        new_test, old_test = bool(TEST_PATH.search(path)), bool(TEST_PATH.search(source))
        count[new_test][0] += int(added) if added.isdigit() else 0
        count[old_test][0] += int(deleted) if deleted.isdigit() else 0
        for test in {new_test, old_test}:
            count[test][1] += 1
        i += 1
    (lines, files), (test_lines, test_files) = count[False], count[True]
    target = f'{plan}: about {SIZE_PLANS[plan]} lines and {SIZE_FILES} files'
    print(f'changed: {lines} lines in {files} files; tests apart: {test_lines} lines in {test_files} files')
    print(f'plan: {target}')
    if lines > SIZE_PLANS[plan] or files > SIZE_FILES:
        print(f'size: over ({lines} lines, {files} files against {target})')
        return 1
    print('size: ok')
    return 0


def ids(text):
    found = re.findall(r'R\d+', text)
    return set(found) if len(found) == len(set(found)) else None


def last_line(comment):
    return next((l.strip() for l in reversed(str(comment.get('body', '')).splitlines()) if l.strip()), '')


def binding(c, at, verdict, head):
    m = DECISION.fullmatch(first_line(c))
    if not m or ids(m.group(3)) is None:
        return 'not a decision line'
    if verdict is None or at < verdict[0]:
        return 'it precedes the newest verdict'
    park = PARK.fullmatch(last_line(verdict[1]))
    if not park or ids(park.group(1)) is None:
        return 'the newest verdict parks nothing'
    if m.group(4) != head:
        return f'{m.group(4)} is not the current head'
    if verdict[2] != head:
        return f'the park report is at {verdict[2]}, not the current head'
    parked, named = ids(park.group(1)), ids(m.group(3))
    if named - parked:
        return f'{", ".join(sorted(named - parked))} was not parked at {head}'
    if parked - named:
        return f'{", ".join(sorted(parked - named))} parked at {head} is not named'
    return None


def cmd_records(repo, n, ref, on_ticket, named, explicit_ref=False):
    authors = record_authors(ref, repo, explicit_ref=explicit_ref)
    items = comments(repo, n)
    trusted = [c for c in items if author_of(c) in authors]
    print('authors: ' + ', '.join(authors))
    if named is not None:
        c = next((c for c in items if str(c.get('id')) == named), None)
        if c is None:
            print(f'comment {named}, trusted: no: not on #{n}')
            return 1
        line = f'comment {named} by {author_of(c)}: {first_line(c)}, trusted: '
        print(line + ('yes' if c in trusted else 'no: not a record author'))
        return 0 if c in trusted else 1
    fleet = [c for c in trusted if first_line(c).startswith('launch-fleet:')]
    c = fleet[-1] if fleet else None
    print(f'launch-fleet: comment {c.get("id")} by {author_of(c)}: {first_line(c)}' if c
          else 'launch-fleet: none')
    if on_ticket:
        print(f'ignored: {len(items) - len(trusted)} comment(s) not by a record author')
        return 0
    pr = gh_json(['api', f'repos/{repo}/pulls/{n}'], f'pull request #{n}')
    head = (pr.get('head') or {}).get('sha') if isinstance(pr, dict) else None
    if not isinstance(head, str) or not re.fullmatch(r'[0-9a-f]{40}', head):
        raise Unreadable(f'cannot read the head of pull request #{n}')
    verdicts = [(i, c, VERDICT.fullmatch(first_line(c))) for i, c in enumerate(trusted)]
    verdicts = [(i, c, m) for i, c, m in verdicts if m]
    verdict = None
    if verdicts:
        i, c, m = verdicts[-1]
        verdict = (i, c, m.group(2))
        current = 'yes' if m.group(2) == head else f'no ({head})'
        print(f'verdict: comment {c.get("id")} by {author_of(c)}: {m.group(1)} at {m.group(2)}, '
              f'current head: {current}')
        nxt = last_line(c)
        print('next: ' + (nxt if nxt.startswith('Next:') else 'none'))
    else:
        print('verdict: none')
    decisions = [(i, c) for i, c in enumerate(trusted)
                 if first_line(c).startswith('**Orchestrator decision:**')]
    if decisions:
        reasons = [(c, binding(c, i, verdict, head)) for i, c in decisions]
        c, why = next(((c, why) for c, why in reversed(reasons) if why is None), reasons[-1])
        m = DECISION.fullmatch(first_line(c))
        summary = f'{m.group(1) or m.group(2)} {m.group(3)} at {m.group(4)}' if m else first_line(c)
        print(f'decision: comment {c.get("id")} by {author_of(c)}: {summary}, '
              f'bound: {"yes" if why is None else "no: " + why}')
    else:
        print('decision: none')
    print(f'ignored: {len(items) - len(trusted)} comment(s) not by a record author')
    return 0


def author_identity():
    try:
        user = gh_json(['api', 'user'], 'the GitHub user')
    except Unreadable:
        gql = gh_json(['api', 'graphql', '-f', 'query=query { viewer { login databaseId } }'],
                      'the GitHub user', pool='graphql')
        if not isinstance(gql, dict) or gql.get('errors'):
            raise Unreadable('cannot read the GitHub user: unexpected shape')
        data = gql.get('data')
        viewer = data.get('viewer') if isinstance(data, dict) else None
        login = viewer.get('login') if isinstance(viewer, dict) else None
        uid = viewer.get('databaseId') if isinstance(viewer, dict) else None
    else:
        if not isinstance(user, dict):
            raise Unreadable('cannot read the GitHub user: unexpected shape')
        login, uid = user.get('login'), user.get('id')
    if not (isinstance(login, str) and LOGIN.fullmatch(login) and type(uid) is int and uid > 0):
        raise Unreadable('cannot read the GitHub user: unexpected shape')
    return login, uid


def cmd_author():
    login, uid = author_identity()
    email = f'{uid}+{login}@users.noreply.github.com'
    run(['git', 'config', 'user.name', login], 'git config')
    run(['git', 'config', 'user.email', email], 'git config')
    for who in ('author', 'committer'):
        ident = run(['git', 'var', f'GIT_{who.upper()}_IDENT'], f'the {who} git would use')
        if not ident.startswith(f'{login} <{email}> '):
            print(f'author refused: the {who} git would use is not {login} <{email}>; unset what overrides it')
            return 1
    print(f'author: {login} <{email}>')
    return 0


def push_reach(command, seed=False):
    args, env = list(command), dict(os.environ)
    if args[:1] == ['env']:
        args.pop(0)
        while args and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*=.*', args[0], re.S):
            name, _, value = args.pop(0).partition('=')
            env[name] = value
    if args[:1] != ['git']:
        return None
    git = [args.pop(0)]
    while args[:1] == ['-c'] and len(args) > 1:
        git += args[:2]
        del args[:2]
    if args[:1] != ['push']:
        return None
    args.pop(0)
    positional = []
    while args:
        item = args.pop(0)
        if item == '--':
            positional += args
            break
        if positional or not item.startswith('-'):
            positional.append(item)
        elif seed and (item in ('-f', '--no-verify') or item.startswith('--force')):
            return None
        elif item in ('-o', '--push-option') and args:
            args.pop(0)
        elif not item.startswith(('--push-option=', '--force-with-lease=')) and item not in PUSH_OPTIONS:
            return None
    if len(positional) < 2 or positional[0] != 'origin':
        return None
    if seed and len(positional) != 2:
        return None

    def same(*argv):
        r = subprocess.run([*git, *argv], capture_output=True, text=True, env=env)
        return r.stdout.strip() if r.returncode == 0 else None

    if (same('config', '--type=bool', 'push.followTags') == 'true'
            or same('config', '--type=bool', 'remote.origin.mirror') == 'true'):
        return None
    head = same('rev-parse', '--verify', '-q', 'HEAD^{commit}')
    for spec in positional[1:]:
        src, _, dst = spec.removeprefix('+').partition(':')
        if seed and (src != 'HEAD' or spec.startswith('+') or (dst and not dst.startswith('refs/heads/'))):
            return None
        if not src or '*' in spec or (':' in spec and not dst):
            return None
        if not head or same('rev-parse', '--verify', '-q', '--end-of-options', src + '^{commit}') != head:
            return None
    return env, git, head


def origin_tips(env, git, *, all_refs=False):
    what = "origin's refs: nothing pushed" if all_refs else "origin's branches and tags: nothing pushed"

    def reach(*argv):
        try:
            r = subprocess.run([*git, *argv], capture_output=True, text=True, env=env, timeout=120)
        except (OSError, subprocess.TimeoutExpired):
            raise Unreadable(f'cannot read {what}')
        if r.returncode:
            raise Unreadable(f'cannot read {what}')
        return r.stdout

    urls = reach('remote', 'get-url', '--push', '--all', 'origin').splitlines()
    if len(urls) != 1:
        raise Unreadable('origin has more than one push URL: nothing pushed')
    url = urls[0]
    tips = {}
    selectors = ('--refs',) if all_refs else ('--heads', '--tags')
    for line in reach('ls-remote', *selectors, '--end-of-options', url).splitlines():
        sha, _, ref = line.partition('\t')
        if not re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}', sha) or not ref:
            raise Unreadable(f'cannot read {what}')
        if not ref.endswith('^{}'):
            tips[ref] = sha

    def lacking():
        return [ref for ref, sha in tips.items()
                if subprocess.run([*git, 'cat-file', '-e', sha], capture_output=True, env=env).returncode]

    if not all_refs and lacking():
        reach('fetch', '-q', '--no-tags', '--no-write-fetch-head', '--end-of-options', url, *lacking())
        if lacking():
            raise Unreadable(f'cannot read {what}')
    return sorted(set(tips.values()))


def allowed_message_email(address):
    _, _, domain = address.rpartition('@')
    if domain in ALLOWED_EMAIL_DOMAINS or domain.endswith('.example'):
        return True
    if domain == 'users.noreply.github.com':
        return bool(C3_EMAIL.fullmatch(address))
    return address in ALLOWED_EXACT_EMAILS


def family_trailer_violation(message):
    paragraphs = [p for p in re.split(r'\r?\n[ \t]*\r?\n', message.strip()) if p.strip()]
    lines = paragraphs[-1].splitlines() if len(paragraphs) >= 2 else []
    values = [m[1].strip() for line in lines for m in [FAMILY_TRAILER.fullmatch(line.strip())] if m]
    if not values:
        return 'is missing a Built-by: or Fixed-by: model-family trailer'
    if not any(MODEL_FAMILY.search(v) for v in values):
        return 'Built-by:/Fixed-by: trailer names no recognized model family'
    return None


def first_identity_violation(env, git, tips, head='HEAD'):
    try:
        r = subprocess.run([*git, 'log', '-z', '--format=%H%x1f%P%x1f%an%x1f%ae%x1f%cn%x1f%ce%x1f%B', '--stdin', head],
                           input=''.join(f'^{sha}\n' for sha in tips),
                           capture_output=True, text=True, env=env, timeout=120)
    except (OSError, UnicodeDecodeError, subprocess.TimeoutExpired):
        raise Unreadable('cannot read the outgoing commits: nothing pushed')
    if r.returncode:
        raise Unreadable('cannot read the outgoing commits: nothing pushed')
    for record in r.stdout.split('\0'):
        if not record:
            continue
        fields = record.split('\x1f', 6)
        if len(fields) != 7:
            sha = fields[0] if fields else ''
            return sha, 'author or committer is not a GitHub noreply address'
        sha, parents, an, ae, cn, ce, message = fields
        for who, name, email in (('author', an, ae), ('committer', cn, ce)):
            got = NOREPLY.fullmatch(email)
            if not got:
                return sha, f'{who} is not a GitHub noreply address'
            if name != got[1]:
                return sha, f"{who} name is not its noreply address's login"
        if any(not m[0].startswith(('thr_syn', 'thr_web')) for m in MESSAGE_THREAD.finditer(message)):
            return sha, 'message contains a thread id'
        if any(not allowed_message_email(m[0]) for m in MESSAGE_EMAIL.finditer(message)):
            return sha, 'message contains a non-allowlisted email address'
        if len(parents.split()) < 2:
            missing = family_trailer_violation(message)
            if missing:
                return sha, missing
    return None


def is_ancestor(env, git, ancestor, tip):
    what = 'cannot read seed ancestry: nothing pushed'
    try:
        result = subprocess.run([*git, 'merge-base', '--is-ancestor', ancestor, tip],
                                capture_output=True, env=env, timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        raise Unreadable(what)
    if result.returncode not in (0, 1):
        raise Unreadable(what)
    return result.returncode == 0


def public_split(env, git, source):
    found = SEED_FROM.fullmatch(source)
    if not found or {'.', '..'} & set(found[3].split('/')):
        raise Unreadable('seed source needs OWNER/REPO@COMMIT:PREFIX: nothing pushed')
    repo, commit, prefix = found.groups()
    repository = gh_json(['api', f'repos/{repo}'], 'the seed source repository: nothing pushed')
    if not (isinstance(repository, dict) and isinstance(repository.get('full_name'), str)
            and repository['full_name'].lower() == repo.lower() and repository.get('visibility') == 'public'
            and repository.get('private') is False):
        raise Unreadable('the seed source is not a verified public repository: nothing pushed')
    branch = repository.get('default_branch')
    if not isinstance(branch, str) or not branch:
        raise Unreadable('cannot read the seed source default branch: nothing pushed')
    ref = gh_json(['api', f'repos/{repo}/git/ref/heads/{quote(branch, safe="/")}'],
                  'the seed source default branch: nothing pushed')
    obj = ref.get('object') if isinstance(ref, dict) and ref.get('ref') == f'refs/heads/{branch}' else None
    tip = obj.get('sha') if isinstance(obj, dict) and obj.get('type') == 'commit' else None
    if not isinstance(tip, str) or not GITHUB_SHA.fullmatch(tip):
        raise Unreadable('cannot read the seed source default branch: nothing pushed')
    shallow = run([*git, 'rev-parse', '--is-shallow-repository'], 'the seed checkout: nothing pushed', env=env)
    if shallow.strip() != 'false':
        raise Unreadable('seed history needs a complete checkout: nothing pushed')
    try:
        run([*git, 'cat-file', '-e', f'{tip}^{{commit}}'], 'the seed source tip', env=env)
    except Unreadable:
        run([*git, 'fetch', '-q', '--no-tags', '--no-write-fetch-head', '--end-of-options',
             f'https://github.com/{repo}.git', tip], 'the seed source tip: nothing pushed', env=env)
    if not is_ancestor(env, git, commit, tip):
        raise Unreadable('the seed pin is not on the public default branch: nothing pushed')
    if run([*git, 'cat-file', '-t', f'{commit}:{prefix}'],
           'the public history split: nothing pushed', env=env).strip() != 'tree':
        raise Unreadable('cannot read the public history split: nothing pushed')
    git_dir = run([*git, 'rev-parse', '--absolute-git-dir'], 'the seed checkout: nothing pushed', env=env).strip()
    with tempfile.TemporaryDirectory(prefix='ticket-split-') as temp:
        wt = Path(temp)
        (wt / prefix).mkdir(parents=True)
        split = run([*git, '--git-dir', git_dir, '--work-tree', str(wt), 'subtree', 'split',
                     '--ignore-joins', '--prefix', prefix, commit],
                    'the public history split: nothing pushed', env=env, cwd=wt).strip()
    if not GITHUB_SHA.fullmatch(split):
        raise Unreadable('cannot read the public history split: nothing pushed')
    return split


def first_seed_identity_violation(env, git, split):
    commits = run([*git, 'rev-list', split], 'the seed commits: nothing pushed', env=env).splitlines()
    if not commits:
        raise Unreadable('cannot read the seed commits: nothing pushed')
    for sha in commits:
        raw = run([*git, 'cat-file', 'commit', sha], 'a seed commit: nothing pushed', env=env)
        headers, sep, _ = raw.partition('\n\n')
        if not sep:
            raise Unreadable('cannot read a seed commit: nothing pushed')
        for role in ('author', 'committer'):
            rows = [line for line in headers.splitlines() if line.startswith(role + ' ')]
            identity = IDENTITY.fullmatch(rows[0]) if len(rows) == 1 else None
            if not identity or not (C3_EMAIL.fullmatch(identity[1])
                                    or (role == 'committer' and identity[1] == 'noreply@github.com')):
                return sha, f'{role} is not a GitHub noreply address'
    return None


def outside_checkout(path):
    top = Path(run(['git', 'rev-parse', '--show-toplevel'], 'the checkout').strip()).resolve()
    target = Path(path)
    if not target.is_absolute():
        raise Unreadable('the receipt needs an absolute path outside the checkout')
    resolved = target.parent.resolve() / target.name
    if resolved == top or top in resolved.parents:
        raise Unreadable('the receipt needs an absolute path outside the checkout')
    return target


def earlier_push(branch):
    try:
        out = run(['git', 'ls-remote', 'origin', f'refs/heads/{branch}'], 'the remote branch')
    except Unreadable:
        return None
    sha = out.split()[0] if out.split() else None
    if sha is None:
        return False
    known = subprocess.run(['git', 'cat-file', '-e', f'{sha}^{{commit}}'], capture_output=True)
    if known.returncode:
        return True
    base = subprocess.run(['git', 'merge-base', '--is-ancestor', sha, 'origin/main'], capture_output=True)
    return base.returncode == 1 if base.returncode in (0, 1) else None


def cmd_push(receipt, command, seed_from=None):
    target = outside_checkout(receipt)
    if not command:
        raise Unreadable('no push command after --')
    branch = run(['git', 'symbolic-ref', '--short', 'HEAD'], 'the current branch').strip()
    reach = push_reach(command, seed=seed_from is not None)
    if reach is None:
        print(PUSH_REFUSED)
        return 1
    env, git, checked_head = reach
    if seed_from is None:
        bad = first_identity_violation(env, git, origin_tips(env, git))
    else:
        env['GIT_NO_REPLACE_OBJECTS'] = '1'
        if origin_tips(env, git, all_refs=True):
            print('push refused: seed history requires an empty origin; nothing pushed')
            return 1
        split = public_split(env, git, seed_from)
        if not is_ancestor(env, git, split, checked_head):
            print('push refused: the public split is not in HEAD; nothing pushed')
            return 1
        bad = first_seed_identity_violation(env, git, split) or first_identity_violation(env, git, [split], checked_head)
    if bad:
        print(f'push refused: commit {bad[0][:12]} {bad[1]}; nothing pushed')
        return 1
    if seed_from is not None:
        _, _, dest = command[-1].partition(':')
        dest = dest or run([*git, 'symbolic-ref', 'HEAD'], 'the seed destination: nothing pushed', env=env).strip()
        if not dest.startswith('refs/heads/') or origin_tips(env, git, all_refs=True):
            print('push refused: seed history needs a branch in an empty origin; nothing pushed')
            return 1
        command = [*command[:-1], f'{checked_head}:{dest}']
    earlier = None
    if not target.exists():
        earlier = False if seed_from is not None else earlier_push(branch)
    if subprocess.run(command).returncode:
        print('push failed: no receipt')
        return 1
    if target.exists():
        print(f'receipt kept: {target.read_text(encoding="utf-8").strip()}')
        return 0
    if earlier is not False:
        why = f'an earlier push to {branch} has no receipt' if earlier else \
            f'cannot tell whether {branch} was pushed before'
        print(f'receipt unknown: {why}; record none')
        return 0
    at = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    head = checked_head if seed_from is not None else run(['git', 'rev-parse', 'HEAD'], 'HEAD').strip()
    line = f'First successful push: {head} at {at}\n'
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, 'x', encoding='utf-8') as f:
        f.write(line)
    print('receipt saved: ' + line.strip())
    return 0


def cmd_post_receipt(repo, pr, receipt, ref, explicit_ref=False):
    try:
        body = Path(receipt).read_text(encoding='utf-8')
    except (OSError, UnicodeDecodeError):
        raise Unreadable('cannot read the receipt file')
    if not re.fullmatch(r'First successful push: [0-9a-f]{40} at \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ\n', body):
        raise Unreadable('the receipt file is not one receipt line')
    authors = record_authors(ref, repo, explicit_ref=explicit_ref)

    def existing():
        return next((c for c in comments(repo, pr)
                     if c.get('body') == body and author_of(c) in authors), None)

    found = existing()
    if found:
        print(f'receipt reused: comment {found.get("id")}')
        return 0
    try:
        subprocess.run(['gh', 'api', '--method', 'POST', f'repos/{repo}/issues/{pr}/comments',
                        '-f', 'body=' + body], capture_output=True, timeout=POST_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired):
        pass
    try:
        found = existing()
    except Unreadable:
        print('receipt unknown: read the pull request before posting again')
        return 1
    if found:
        print(f'receipt posted: comment {found.get("id")}')
        return 0
    print('receipt not posted: no copy by a record author; keep the file and run post-receipt again')
    return 1


USAGE = (
    '  ticket.py read REPO N                     owned paths, links, blockers, fleet start, readiness\n'
    '  ticket.py scope REPO N [--base REF] [--supporting PATH]... [--owned PATH]...\n'
    '                                            every changed path: owned, supporting or OUT\n'
    '  ticket.py size REPO N                     changed lines and files against origin/main, tests\n'
    "                                            apart, against the ticket's planned size: ok or over\n"
    '  ticket.py records REPO N [--ticket] [--comment ID] [--fleet-ref REF]\n'
    '                                            trusted verdict, bound decision and fleet record on pull\n'
    '                                            request N, or with --ticket the fleet record on ticket N;\n'
    '                                            --comment checks that one named comment on N is trusted\n'
    "  ticket.py author                          set this clone's git identity to the GitHub user's\n"
    '                                            noreply address; refuse if anything still overrides it\n'
    '  ticket.py push RECEIPT [--seed-from OWNER/REPO@COMMIT:PREFIX] -- PUSH-COMMAND...\n'
    '                                            Push only HEAD to origin and require every outgoing commit\n'
    '                                            to have a noreply\n'
    '                                            author and committer named as its login; then run the\n'
    "                                            push and keep the first success's receipt\n"
    '                                            With --seed-from, require an empty origin and one non-forced\n'
    '                                            branch push. Recreate the published directory split with\n'
    '                                            git subtree split --ignore-joins and check C3 on its history.\n'
    '  ticket.py post-receipt REPO PR RECEIPT    post the receipt once as a record author, read back'
)


def main(argv):
    try:
        args, flags = [], {'--base': [], '--supporting': [], '--owned': [], '--fleet-ref': [],
                           '--comment': [], '--seed-from': []}
        ticket_mode, rest = False, list(argv)
        if '--' in rest:
            rest, command = rest[:rest.index('--')], rest[rest.index('--') + 1:]
        else:
            command = None
        while rest:
            item = rest.pop(0)
            if item == '--ticket':
                ticket_mode = True
            elif item in flags and rest:
                flags[item].append(rest.pop(0))
            elif item.startswith('--'):
                raise ValueError
            else:
                args.append(item)
        explicit_ref = bool(flags['--fleet-ref'])
        ref = flags['--fleet-ref'][-1] if explicit_ref else 'origin/main'
        name = args[:1]
        seeds = flags['--seed-from']
        if (command is not None or seeds) and name != ['push']:
            raise ValueError
        if name == ['read'] and len(args) == 3 and not ticket_mode:
            return cmd_read(args[1], int(args[2]), ref, explicit_ref)
        if name == ['scope'] and len(args) == 3 and not ticket_mode and len(flags['--base']) <= 1:
            base = flags['--base'][0] if flags['--base'] else 'origin/main'
            return cmd_scope(args[1], int(args[2]), base, flags['--supporting'], flags['--owned'])
        if name == ['size'] and len(args) == 3 and not ticket_mode:
            return cmd_size(args[1], int(args[2]))
        if name == ['records'] and len(args) == 3 and len(flags['--comment']) <= 1:
            named = flags['--comment'][0] if flags['--comment'] else None
            if named is not None and not named.isdigit():
                raise ValueError
            return cmd_records(args[1], int(args[2]), ref, ticket_mode, named, explicit_ref)
        if name == ['author'] and len(args) == 1:
            return cmd_author()
        if name == ['push'] and len(args) == 2 and command and len(seeds) <= 1:
            return cmd_push(args[1], command, seeds[0] if seeds else None)
        if name == ['post-receipt'] and len(args) == 4:
            return cmd_post_receipt(args[1], int(args[2]), args[3], ref, explicit_ref)
        raise ValueError
    except ValueError:
        print(USAGE, file=sys.stderr)
        return 2
    except RateLimited as e:
        print(f'ticket.py: {e}', file=sys.stderr)
        return 3
    except Unreadable as e:
        print(f'ticket.py: {e}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
