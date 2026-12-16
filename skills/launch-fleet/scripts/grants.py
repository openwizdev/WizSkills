import copy
from datetime import datetime, timezone
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import tempfile

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location('ops_protocol', ROOT / 'skills/launch-fleet/test/ops-protocol/protocol.py')
protocol = importlib.util.module_from_spec(spec)
spec.loader.exec_module(protocol)
BINDING = ('repository', 'spec', 'ticket', 'approval')
TERMINAL = {'revoked', 'completed', 'replaced', 'refused', 'uncertain'}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def wire(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)


def load_json(raw):
    def unique(pairs):
        value = {}
        for key, item in pairs:
            require(key not in value, 'duplicate persisted key')
            value[key] = item
        return value
    return json.loads(raw, object_pairs_hook=unique)


def digest(value):
    return hashlib.sha256(wire(value).encode()).hexdigest()


def material(sources):
    require(type(sources) is dict and set(sources) == {'intent', 'evidence', 'ownership', 'purposes', 'rule'},
            'incomplete material sources')
    return {f'{"purpose" if k == "purposes" else k}_digest': digest(v) for k, v in sources.items()}


def evidence_matches(record, sources):
    require(type(sources['evidence']) is list and sources['evidence'], 'unread source evidence')
    entries = []
    for source in sources['evidence']:
        require(type(source) is dict and set(source) == {'evidence_class', 'source', 'value'}, 'incomplete evidence source')
        entries.append(dict(evidence_class=source['evidence_class'], source=source['source'], digest=digest(source['value'])))
    require(record['evidence'] == entries, 'evidence source content or identity changed')


def checked(record, kind=None):
    value = protocol.read_record(wire(record))
    require(kind is None or value['kind'] == kind, 'wrong record kind')
    return value


def bound(left, right):
    return all(left[k] == right[k] for k in BINDING)


def canonical(path):
    return (type(path) is str and re.fullmatch(r'[A-Za-z0-9_./-]+', path) is not None
            and all(p not in ('', '.', '..') for p in path.split('/')))


def current_diff(paths, snapshot, assessment, changes):
    require(type(changes) is list and changes, 'missing complete diff')
    require(type(snapshot['head']) is str and re.fullmatch(r'[0-9a-f]{40}', snapshot['head']) is not None,
            'identified implementation commit required')
    require(assessment['head'] == snapshot['head'] and assessment['diff_digest'] == digest(changes),
            'fresh exact-head assessment required')
    require(type(assessment['findings']) is list and not assessment['findings'], 'scope assessment refused')
    require(not snapshot['paused'] and not snapshot['revoked'] and not snapshot['holds'] and not snapshot['gates'],
            'an independent gate remains')
    allowed = {p['path']: p for p in paths}
    require(len(allowed) == len(paths), 'ambiguous effective paths')
    seen = set()
    for change in changes:
        require(type(change) is dict and set(change) == {
            'path', 'previous_path', 'resolved_path', 'owner_ticket', 'shared_section', 'patch'}, 'incomplete change')
        require(type(change['patch']) is str and change['patch'], 'unread actual change')
        require(change['path'] not in seen, 'duplicate diff path')
        seen.add(change['path'])
        require(canonical(change['path']) and change['resolved_path'] == change['path'], 'path alias or symlink')
        for path in [change['path']] + ([] if change['previous_path'] is None else [change['previous_path']]):
            require(canonical(path) and path in allowed, 'uncovered rename or change')
            entry = allowed[path]
            require(type(change['owner_ticket']) is int and entry['owner_ticket'] == change['owner_ticket'] == snapshot['ticket']
                    and entry['shared_section'] == change['shared_section'], 'ownership or shared section changed')
    return True


def check_envelope(envelope, snapshot, sources, assessment, changes):
    result = dict(purpose_current=False, diff_current=False, next='end', effects=[])
    try:
        checked(envelope, 'envelope')
        checked(snapshot, 'snapshot')
        require(snapshot['complete'] and bound(envelope, snapshot), 'stale or unread approval')
        require(envelope['subject'] == {'kind': 'issue', 'number': snapshot['ticket']} and
                envelope['operation_key'] == '0' * 64, 'wrong envelope subject or operation')
        require(envelope['rule']['name'] == 'approved-envelope' and envelope['rule'] == snapshot['rule']
                and envelope['rule']['revision'] == envelope['material']['rule_digest'], 'wrong operative rule')
        evidence_matches(envelope, sources)
        paths = envelope['paths'] + envelope['supporting']
        require(envelope['material'] == snapshot['material'] == material(sources)
                and sources['purposes'] == paths, 'changed envelope material')
        require(type(sources['ownership']) is list and sorted(sources['ownership'], key=wire) ==
                sorted([{k: p[k] for k in ('path', 'owner_ticket', 'shared_section')} for p in paths], key=wire),
                'changed envelope ownership')
        require(type(assessment) is dict and set(assessment) == {
            'role', 'operation_key', 'approval', 'material', 'head', 'diff_digest', 'paths', 'findings'}, 'incomplete assessment')
        require(assessment['role'] in {'builder', 'reviewer'} and assessment['operation_key'] == '0' * 64
                and assessment['approval'] == envelope['approval'] and assessment['material'] == envelope['material']
                and assessment['paths'] == paths, 'unbound supporting-edit assessment')
        result['purpose_current'] = True
        result['diff_current'] = current_diff(paths, snapshot, assessment, changes)
    except (ValueError, KeyError, TypeError):
        pass
    return result


def check_grant(grant, envelope, intent, snapshot, sources, assessment, changes, history,
                *, protected=None, owner=None, grant_comment=None, authors=None, fleet_md=None):
    result = dict(purpose_current=False, diff_current=False, next='end', effects=[])
    try:
        for record, kind in [(grant, 'grant'), (envelope, 'envelope'), (intent, 'intent'), (snapshot, 'snapshot')]:
            checked(record, kind)
        require(protocol.grant_current(grant, snapshot), 'stale grant material or approval')
        require(snapshot['intents'].count(intent) == 1, 'missing or ambiguous durable intent read-back')
        evidence_matches(grant, sources)
        require(bound(envelope, snapshot) and bound(intent, snapshot), 'wrong approval or subject')
        require(envelope['subject'] == grant['subject'] == intent['subject'] == {'kind': 'issue', 'number': grant['ticket']},
                'grant must be recorded on its work ticket')
        require(envelope['rule']['name'] == 'approved-envelope' and envelope['operation_key'] == '0' * 64,
                'wrong envelope rule')
        require(grant['envelope_id'] == envelope['id'], 'wrong envelope')
        require(intent['action'] == 'grant' and intent['destination'] == 'ops'
                and intent['operation_key'] == grant['operation_key'] and intent['created_at'] <= grant['created_at'],
                'wrong grant operation')
        require(grant['material'] == material(sources) and grant['paths'] == sources['purposes'], 'changed source material')
        require(type(assessment) is dict and set(assessment) == {
            'role', 'operation_key', 'approval', 'material', 'head', 'diff_digest', 'paths', 'findings'}, 'incomplete assessment')
        require(assessment['role'] == 'ops' and assessment['operation_key'] == grant['operation_key']
                and assessment['approval'] == grant['approval'] and assessment['material'] == grant['material']
                and assessment['paths'] == grant['paths'], 'independent ops assessment required')
        require(type(sources['ownership']) is list, 'unread owners')
        owners = {p['path']: p for p in sources['ownership']}
        require(len(owners) == len(sources['ownership']), 'ambiguous ownership')
        for path in grant['paths']:
            require(owners.get(path['path']) == {k: path[k] for k in ('path', 'owner_ticket', 'shared_section')}
                    and path['owner_ticket'] == snapshot['ticket'], 'another owner')
        require(type(history) is list, 'unread history')
        ids = {grant['id']}
        for event in history:
            checked(event, 'grant')
            require(event['id'] not in ids, 'duplicate immutable record identity')
            ids.add(event['id'])
            if event['grant_id'] == grant['grant_id']:
                require(bound(event, grant) and event['operation_key'] == grant['operation_key'], 'conflicting grant identity')
                require(event['status'] not in TERMINAL and event['supersedes'] is None, 'ended or replaced grant')
                require(event == grant, 'contradictory grant decision')
        require(type(fleet_md) is str and protected is None and owner is None and authors is None,
                'missing protected-path policy')
        protected = protected_paths(fleet_md)
        authors = record_authors(fleet_md)
        owner = owner_login(fleet_md) if protected else None
        if protected:
            touched = [p['path'] for p in grant['paths']]
            if type(changes) is list:
                for change in changes:
                    if type(change) is dict:
                        if type(change.get('path')) is str:
                            touched.append(change['path'])
                        if type(change.get('previous_path')) is str:
                            touched.append(change['previous_path'])
            touched_protected = [p for p in touched if is_protected(p, protected)]
            if touched_protected:
                bots = {a.lower() for a in (authors or ()) if type(a) is str and a.lower().endswith('[bot]')}
                require(grant_comment is not None and _grant_comment_bound(grant_comment, grant)
                        and is_trusted_bot(grant_comment, bots)
                        and has_owner_thumbs_up(grant_comment, owner), 'protected grant requires owner thumbs-up')
                f4 = _protected_f4_grant_paths(grant_comment.get('body') or '', grant['repository'].lower())
                require(all(any(exact_path(r, p) for r in f4) for p in touched_protected),
                        'protected grant comment must explicitly name each protected path')
        result['purpose_current'] = True
        result['diff_current'] = current_diff(envelope['paths'] + envelope['supporting'] + grant['paths'],
                                               snapshot, assessment, changes)
    except (ValueError, KeyError, TypeError):
        pass
    return result


LOGIN = r'`[A-Za-z0-9](?:-?[A-Za-z0-9])*(?:\[bot\])?`'
CELL = re.compile(rf'\s*{LOGIN}(?:\s*,\s*{LOGIN})*\s*')


def record_authors(fleet_md):
    section, rows = None, []
    for line in fleet_md.splitlines():
        if line.startswith('## '):
            section = line
        elif section == '## GitHub identity' and re.match(r'\| *Record authors *\|', line):
            rows.append(line)
    cells = rows[0].split('|') if len(rows) == 1 else []
    require(len(cells) == 4 and not cells[3].strip() and CELL.fullmatch(cells[2]),
            'docs/agents/fleet.md names no record authors')
    logins = re.findall(r'`([^`]*)`', cells[2])
    return frozenset(x.lower() for x in logins)


def authored(author, authors):
    return type(author) is str and author.lower() in authors


REPO_NAME = re.compile(r'[A-Za-z0-9-]+/[A-Za-z0-9_.-]+')
GRANT = re.compile(r'F4 supporting edits? granted', re.I)
PROTECTED_F4_LINE = re.compile(
    r'^[ ]{0,3}(?:\*\*F4 supporting edits? granted:\*\*|\*\*F4 supporting edits? granted\*\*:|'
    r'F4 supporting edits? granted:)\s*(.*?)\s*$', re.I)
PROTECTED_F4_BULLET = re.compile(r'^[ ]{0,3}[-*]\s+(.*?)\s*$')
PROTECTED_F4_NEGATION = re.compile(
    r'\b(?:exclud(?:e[sd]?|ing)|not|cannot|except|without|never|no|none|deny|denied|'
    r'refus(?:e[sd]?|ing)|revok(?:e[sd]?|ing)|withdraw(?:n|ing)?|rescind(?:ed|ing)?|'
    r'unapproved|disapproved|outside|unrelated|instead|rather|'
    r'omit(?:ted|ting)?|reject(?:ed|ing)?|skip(?:ped|ping)?|other\s+than)\b', re.I)
PROTECTED_F4_RESIDUAL = re.compile(r'[\s,;:.]*(?:and[\s,;:.]*)*', re.I)
STANDALONE_APPROVAL = re.compile(r'^\s*\*\*Approved on its own by\b', re.I)
OWNED_PATHS_LINE = re.compile(r'^\s*Owned paths:\s*(.+)$', re.I)
REPO_IN = re.compile(r'\bin\s+(`?)([A-Za-z0-9-]+/[A-Za-z0-9_.-]+)\1(?=$|[\s,;.)])')
ISO_TIMESTAMP = re.compile(
    r'^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,6})\d*)?(Z|[+-]\d{2}:\d{2})$')
COMMENT_URL = re.compile(
    r'^https://github\.com/([A-Za-z0-9-]+/[A-Za-z0-9_.-]+)/(issues|pull)/([1-9][0-9]*)#issuecomment-([1-9][0-9]*)$',
    re.I)
COMMENT_REF_ID = re.compile(r'^(?:issue)?comment:([A-Za-z0-9_=-]+)$', re.I)
STANDALONE_PART_OF = re.compile(
    r'^(?:\*\*Part of:?\*\*|Part of:?)\s+'
    r'(?:https://github\.com/([A-Za-z0-9-]+/[A-Za-z0-9_.-]+)/issues/([1-9][0-9]*)'
    r'|([A-Za-z0-9-]+/[A-Za-z0-9_.-]+)?#([1-9][0-9]*))\.?[ \t]*$', re.I)
STANDALONE_LINK_LINE = re.compile(
    r'^[ ]{0,3}(?:\*\*(?:Part of|Refs|Closes?|Fixes?|Resolves?):?\*\*|(?:Part of|Refs|Closes?|Fixes?|Resolves?):?)\s+'
    r'(?:https://github\.com/[A-Za-z0-9-]+/[A-Za-z0-9_.-]+/issues/[1-9][0-9]*'
    r'|(?:[A-Za-z0-9-]+/[A-Za-z0-9_.-]+)?#[1-9][0-9]*)\.?[ \t]*$', re.I)
FENCE_OPEN = re.compile(r'^[ ]{0,3}(`{3,}|~{3,})(.*)$')
ATX_HEADING = re.compile(r'^[ ]{0,3}#{1,6}(?:[ \t]|$)')
SETEXT_UNDERLINE = re.compile(r'^[ ]{0,3}(?:=+|-+)[ \t]*$')
HTML_MARKUP = re.compile(r'<(?:[!?/]|[A-Za-z][A-Za-z0-9-]*(?:[\s/>]|$))')
TICKET_REF = re.compile(
    r'(?:https://github\.com/([A-Za-z0-9-]+/[A-Za-z0-9_.-]+)/issues/([1-9][0-9]*)\b'
    r'|(?<![A-Za-z0-9_.-])([A-Za-z0-9-]+/[A-Za-z0-9_.-]+)?#([1-9][0-9]*)\b)', re.I)

POLICY_QUERY = '''query($owner: String!, $name: String!, $expression: String!) {
  repository(owner: $owner, name: $name) {
    object(expression: $expression) { ... on Blob { text } } } }'''
ISSUE_COMMENTS_QUERY = '''query($owner: String!, $name: String!, $number: Int!, $after: String) {
  repository(owner: $owner, name: $name) { issue(number: $number) { number
    comments(first: 100, after: $after) { pageInfo { hasNextPage endCursor }
      nodes { id databaseId url createdAt lastEditedAt author { __typename login } body
        reactions(first: 100, content: THUMBS_UP) { pageInfo { hasNextPage endCursor }
          nodes { content createdAt user { __typename login } } } } } } } }'''
PR_COMMENTS_QUERY = '''query($owner: String!, $name: String!, $number: Int!, $after: String) {
  repository(owner: $owner, name: $name) { pullRequest(number: $number) {
    number body
    closingIssuesReferences(first: 50) { nodes { number repository { nameWithOwner } } }
    comments(first: 100, after: $after) { pageInfo { hasNextPage endCursor }
      nodes { id databaseId url createdAt lastEditedAt author { __typename login } body
        reactions(first: 100, content: THUMBS_UP) { pageInfo { hasNextPage endCursor }
          nodes { content createdAt user { __typename login } } } } } } } }'''
REACTIONS_QUERY = '''query($id: ID!, $after: String) {
  node(id: $id) { ... on IssueComment {
    reactions(first: 100, content: THUMBS_UP, after: $after) {
      pageInfo { hasNextPage endCursor }
      nodes { content createdAt user { __typename login } } } } } }'''


def _is_path(token):
    return (bool(token) and token.strip() == token and ' ' not in token and not token.startswith('/')
            and '..' not in token.split('/') and '<' not in token)


def covers(rule, path):
    rule = rule[2:] if rule.startswith('./') else rule
    if any(c in rule for c in '*?['):
        pattern = ''
        for part in re.split(r'(\*\*/?|\*|\?)', rule.rstrip('/')):
            pattern += {'**/': '(?:.*/)?', '**': '.*', '*': '[^/]*', '?': '[^/]'}.get(part, re.escape(part))
        return re.fullmatch(pattern + r'(?:/.*)?', path) is not None
    rule = rule.rstrip('/')
    return path == rule or path.startswith(rule + '/')


def owner_login(fleet_md):
    humans = sorted(x for x in record_authors(fleet_md) if not x.endswith('[bot]'))
    require(len(humans) == 1, 'docs/agents/fleet.md names no single owner login')
    return humans[0]


def bot_authors(fleet_md):
    return frozenset(x for x in record_authors(fleet_md) if x.endswith('[bot]'))


def exact_path(rule, path):
    rule = rule[2:] if rule.startswith('./') else rule
    return not any(c in rule for c in '*?[') and not rule.endswith('/') and rule == path


def is_trusted_bot(comment, bots):
    if type(comment) is not dict:
        return False
    a = comment.get('author')
    if type(a) is str:
        login = a.lower()
        return login.endswith('[bot]') and login in bots
    if type(a) is dict:
        login = str(a.get('login') or '').lower()
        return a.get('__typename') == 'Bot' and bool(login) and (login + '[bot]') in bots
    return False


PROTECTED_NONE_LINE = re.compile(r'^(?:-\s+)?`?none`?\.?$', re.I)
PROTECTED_BULLET_ANY = re.compile(r'^\s*(?:[-*+]|\d+\.)\s+')


def protected_paths(fleet_md):
    require(type(fleet_md) is str, 'invalid fleet policy')
    headings = sum(1 for line in fleet_md.splitlines()
                   if line.startswith('## ') and line[3:].strip().lower() == 'protected paths')
    require(headings >= 1, 'docs/agents/fleet.md is missing ## Protected paths section')
    require(headings == 1, 'docs/agents/fleet.md has duplicate ## Protected paths sections')
    inside, sec_lines = False, []
    for line in fleet_md.splitlines():
        if line.startswith('## '):
            inside = line[3:].strip().lower() == 'protected paths'
            continue
        if inside:
            sec_lines.append(line)
    non_blank = [line for line in sec_lines if line.strip()]
    if any(PROTECTED_NONE_LINE.fullmatch(line.strip()) for line in non_blank):
        require(len(non_blank) == 1 and not non_blank[0].startswith(('    ', '\t')),
                'malformed protected path entry in docs/agents/fleet.md')
        return []
    paths = []
    for line in sec_lines:
        if line.startswith('- '):
            tokens = re.findall(r'`([^`]*)`', line[2:])
            valid = [t for t in tokens if _is_path(t)]
            require(bool(valid) and len(valid) == len(tokens), 'malformed protected path entry in docs/agents/fleet.md')
            for p in valid:
                if p not in paths:
                    paths.append(p)
        elif PROTECTED_BULLET_ANY.match(line):
            raise ValueError('malformed protected path entry in docs/agents/fleet.md')
    require(bool(paths), 'docs/agents/fleet.md has an empty ## Protected paths section')
    return paths


def is_protected(path, protected):
    return type(path) is str and any(covers(rule, path) for rule in protected)


def parse_timestamp(value):
    if type(value) is not str:
        return None
    m = ISO_TIMESTAMP.fullmatch(value)
    if not m:
        return None
    base, frac, tz = m.groups()
    frac_part = f'.{frac.ljust(6, "0")}' if frac else ''
    tz_part = '+00:00' if tz == 'Z' else tz
    try:
        dt = datetime.fromisoformat(f'{base}{frac_part}{tz_part}')
    except ValueError:
        return None
    return dt.astimezone(timezone.utc) if dt.tzinfo is not None else None


def comment_author_logins(comment):
    if type(comment) is not dict:
        return set()
    a = comment.get('author')
    if type(a) is str:
        return {a.lower()} if a else set()
    if type(a) is dict:
        login = str(a.get('login') or '').lower()
        if not login:
            return set()
        return {login, login + '[bot]'} if a.get('__typename') == 'Bot' else {login}
    return set()


def _strip_parens(text):
    out, depth = [], 0
    for ch in text:
        if ch == '(':
            depth += 1
        elif ch == ')' and depth:
            depth -= 1
        elif depth == 0:
            out.append(ch)
    return ''.join(out)


def _standalone_owned_paths(body, repo):
    if not STANDALONE_APPROVAL.match(body):
        return []
    owner = repo.split('/')[0]
    found = []
    for line in body.splitlines():
        m = OWNED_PATHS_LINE.match(line)
        if not m:
            continue
        text = _strip_parens(m.group(1))
        repos, repo_spans = set(), []
        for rm in REPO_IN.finditer(text):
            cand = rm.group(2)
            if cand.split('/')[0].lower() == owner or '.' not in cand.split('/')[1]:
                repos.add(cand.lower())
                if rm.group(1):
                    repo_spans.append((rm.start(2) - 1, rm.end(2) + 1))
        if len(repos) > 1 or (repos and repo not in repos):
            continue
        for t in re.finditer(r'`([^`]*)`', text):
            if any(start <= t.start() and t.end() <= end for start, end in repo_spans):
                continue
            token = t.group(1)
            if _is_path(token) and not token.startswith('-'):
                found.append(token)
    return found


def _f4_grant_paths(body, repo):
    m = GRANT.search(body)
    if not m:
        return []
    text = body[m.end():]
    owner = repo.split('/')[0]
    repos, paths = set(), []
    for t in re.finditer(r'`([^`]*)`', text):
        token = t.group(1)
        if (REPO_NAME.fullmatch(token) and text[:t.start()].endswith('in ')
                and (token.split('/')[0].lower() == owner or '.' not in token.split('/')[1])):
            repos.add(token.lower())
        elif _is_path(token):
            paths.append(token)
    return paths if (not repos or repo in repos) else []


def _parse_protected_f4_entry(text, owner, repos, paths):
    pos = 0
    before = len(paths)
    residual_parts = []
    for t in re.finditer(r'`([^`]*)`', text):
        prefix = text[pos:t.start()]
        token = t.group(1)
        in_repo = re.search(r'\bin\s+$', prefix, re.I)
        if (in_repo and REPO_NAME.fullmatch(token)
                and (token.split('/')[0].lower() == owner or '.' not in token.split('/')[1])):
            repos.add(token.lower())
            residual_parts.append(prefix[:in_repo.start()])
        elif _is_path(token):
            paths.append(token)
            residual_parts.append(prefix)
        else:
            return False
        pos = t.end()
    residual_parts.append(text[pos:])
    residual = ''.join(residual_parts)
    if len(paths) == before or '`' in residual or PROTECTED_F4_NEGATION.search(residual):
        return False
    return PROTECTED_F4_RESIDUAL.fullmatch(residual) is not None


def _protected_f4_grant_paths(body, repo):
    if not body or len(GRANT.findall(body)) != 1:
        return []
    lines = body.splitlines()
    owner = repo.split('/')[0]
    in_fence = False
    decl_idx = None
    decl_rest = ''
    for idx, line in enumerate(lines):
        if re.match(r'^\s*(```|~~~)', line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = PROTECTED_F4_LINE.match(line)
        if m:
            decl_idx = idx
            decl_rest = m.group(1)
            break
    if decl_idx is None:
        return []
    decl_lines = {decl_idx}
    repos, paths = set(), []
    if decl_rest and not _parse_protected_f4_entry(decl_rest, owner, repos, paths):
        return []
    idx = decl_idx + 1
    while idx < len(lines):
        bm = PROTECTED_F4_BULLET.match(lines[idx])
        if not bm:
            break
        decl_lines.add(idx)
        if not _parse_protected_f4_entry(bm.group(1), owner, repos, paths):
            return []
        idx += 1
    if not paths or len(repos) > 1 or (repos and repo not in repos):
        return []
    for idx, line in enumerate(lines):
        if idx in decl_lines:
            if PROTECTED_F4_NEGATION.search(re.sub(r'`[^`]*`', '', line)):
                return []
            continue
        if not PROTECTED_F4_NEGATION.search(line):
            continue
        mentioned = [t.group(1) for t in re.finditer(r'`([^`]*)`', line) if _is_path(t.group(1))]
        if not mentioned or any(covers(m, p) or covers(p, m) for p in paths for m in mentioned):
            return []
    return paths


def grant_paths(body, repo):
    return _f4_grant_paths(body, repo) + _standalone_owned_paths(body, repo)


def has_owner_thumbs_up(comment, owner):
    if not owner or type(comment) is not dict:
        return False
    if 'lastEditedAt' not in comment or 'createdAt' not in comment:
        return False
    created_at = parse_timestamp(comment.get('createdAt'))
    if created_at is None:
        return False
    last_edited_raw = comment.get('lastEditedAt')
    last_edited = None if last_edited_raw is None else parse_timestamp(last_edited_raw)
    if last_edited_raw is not None and last_edited is None:
        return False
    reactions = comment.get('reactions')
    if type(reactions) is not dict:
        return False
    page_info = reactions.get('pageInfo')
    if type(page_info) is not dict or page_info.get('hasNextPage') is not False:
        return False
    nodes = reactions.get('nodes')
    if type(nodes) is not list:
        return False
    for rx in nodes:
        if type(rx) is not dict or rx.get('content') != 'THUMBS_UP':
            continue
        user = rx.get('user')
        if type(user) is not dict:
            continue
        typename = user.get('__typename')
        if typename is not None and typename != 'User':
            continue
        login = user.get('login')
        if type(login) is not str or login.lower() != owner:
            continue
        rx_at = parse_timestamp(rx.get('createdAt'))
        if rx_at is None or rx_at < created_at:
            continue
        if last_edited is not None and last_edited >= rx_at:
            continue
        return True
    return False


def _parse_comment_url(url):
    if type(url) is not str:
        return None
    m = COMMENT_URL.fullmatch(url.strip())
    if not m:
        return None
    repo, kind, number, dbid = m.groups()
    return repo.lower(), {'kind': 'issue' if kind.lower() == 'issues' else 'pull_request', 'number': int(number)}, int(dbid)


def _grant_comment_bound(comment, grant):
    if type(comment) is not dict or type(grant) is not dict:
        return False
    cid = comment.get('id')
    if type(cid) is not str or not cid.strip():
        return False
    repo = comment.get('repository')
    grant_repo = grant.get('repository')
    if (type(repo) is not str or not REPO_NAME.fullmatch(repo) or type(grant_repo) is not str
            or repo.lower() != grant_repo.lower()):
        return False
    subject = comment.get('subject')
    if (type(subject) is not dict or set(subject) != {'kind', 'number'}
            or type(subject['number']) is not int or subject['number'] <= 0):
        return False
    if subject['kind'] == 'issue':
        if subject != grant.get('subject') or subject['number'] != grant.get('ticket'):
            return False
    elif subject['kind'] == 'pull_request':
        linked = comment.get('linked_tickets')
        if type(linked) is not list or not linked:
            return False
        matched_ticket = False
        for item in linked:
            if (type(item) is not dict or set(item) != {'repository', 'number'}
                    or type(item['repository']) is not str or not REPO_NAME.fullmatch(item['repository'])
                    or type(item['number']) is not int or item['number'] <= 0):
                return False
            if item['repository'].lower() == grant_repo.lower() and item['number'] == grant.get('ticket'):
                matched_ticket = True
        if not matched_ticket:
            return False
    else:
        return False
    dbid = comment.get('databaseId')
    if 'databaseId' in comment and dbid is not None and (type(dbid) is not int or dbid <= 0):
        return False
    if 'url' in comment:
        parsed = _parse_comment_url(comment.get('url'))
        if parsed is None or parsed[0] != grant_repo.lower() or parsed[1] != subject:
            return False
        if 'databaseId' in comment and dbid != parsed[2]:
            return False
    for entry in grant.get('evidence') or ():
        if type(entry) is not dict or type(entry.get('source')) is not str:
            continue
        src = entry['source']
        parsed_ev = _parse_comment_url(src)
        if parsed_ev is not None:
            if parsed_ev[0] != grant_repo.lower() or parsed_ev[1] != subject or dbid != parsed_ev[2]:
                return False
            if 'url' in comment and _parse_comment_url(comment.get('url')) != parsed_ev:
                return False
            continue
        m_id = COMMENT_REF_ID.fullmatch(src)
        if m_id is not None:
            ref_id = m_id.group(1)
            if cid != ref_id and not (type(dbid) is int and str(dbid) == ref_id):
                return False
    return True


def _default_graphql(query, variables):
    snap_path = Path(__file__).resolve().parent / 'snapshot.py'
    snap_spec = importlib.util.spec_from_file_location('launch_fleet_snapshot_live', snap_path)
    snap_mod = importlib.util.module_from_spec(snap_spec)
    snap_spec.loader.exec_module(snap_mod)
    argv = ['api', 'graphql', '-f', f'query={query}']
    for k, v in variables.items():
        if type(v) is bool:
            argv += ['-F', f'{k}={str(v).lower()}']
        elif v is not None:
            argv += ['-F' if type(v) is int else '-f', f'{k}={v}']
    try:
        r = snap_mod.gh(*argv)
    except Exception as exc:
        raise ValueError(f'live GraphQL read failed: {exc}') from exc
    if r.returncode != 0 or not r.stdout.strip():
        raise ValueError('live GraphQL read failed')
    try:
        payload = json.loads(r.stdout)
    except ValueError as exc:
        raise ValueError('live GraphQL answer unreadable') from exc
    if type(payload) is not dict or payload.get('errors') or type(payload.get('data')) is not dict:
        raise ValueError('live GraphQL answer returned errors or bad shape')
    return payload['data']


def read_live_fleet_policy(repository, *, base_ref='HEAD', graphql=None):
    require(type(repository) is str and REPO_NAME.fullmatch(repository) is not None, 'invalid repository')
    require(type(base_ref) is str and bool(base_ref.strip()), 'invalid base ref')
    owner, name = repository.split('/', 1)
    call = _default_graphql if graphql is None else graphql
    data = call(POLICY_QUERY, {'owner': owner, 'name': name, 'expression': f'{base_ref}:docs/agents/fleet.md'})
    text = (((data or {}).get('repository') or {}).get('object') or {}).get('text')
    require(type(text) is str, 'missing docs/agents/fleet.md at base')
    protected_paths(text)
    record_authors(text)
    return text


def extract_grant_comment_ref(grant, comment_ref=None):
    require(type(grant) is dict and type(grant.get('repository')) is str
            and REPO_NAME.fullmatch(grant['repository']) is not None, 'invalid grant')
    grant_repo = grant['repository'].lower()
    found = []
    if comment_ref is not None:
        require(type(comment_ref) is dict
                and set(comment_ref) <= {'repository', 'subject', 'comment_id', 'database_id', 'url'},
                'malformed grant comment reference')
        ref_repo = comment_ref.get('repository', grant['repository'])
        require(type(ref_repo) is str and REPO_NAME.fullmatch(ref_repo) is not None
                and ref_repo.lower() == grant_repo, 'grant comment reference repository mismatch')
        subj = comment_ref.get('subject')
        cid = comment_ref.get('comment_id')
        dbid = comment_ref.get('database_id')
        if 'url' in comment_ref and comment_ref['url'] is not None:
            parsed = _parse_comment_url(comment_ref['url'])
            require(parsed is not None and parsed[0] == grant_repo, 'invalid grant comment url')
            if subj is None:
                subj = parsed[1]
            else:
                require(subj == parsed[1], 'grant comment reference subject mismatches url')
            if dbid is None:
                dbid = parsed[2]
            else:
                require(dbid == parsed[2], 'grant comment reference database_id mismatches url')
        require(type(subj) is dict and set(subj) == {'kind', 'number'}
                and subj['kind'] in ('issue', 'pull_request')
                and type(subj['number']) is int and subj['number'] > 0, 'invalid grant comment subject')
        if subj['kind'] == 'issue':
            require(subj['number'] == grant.get('ticket'), 'grant comment reference targets another ticket')
        require((type(cid) is str and bool(cid.strip())) or (type(dbid) is int and dbid > 0),
                'grant comment reference names no comment id')
        if cid is not None:
            require(type(cid) is str and bool(cid.strip()), 'invalid comment_id')
        if dbid is not None:
            require(type(dbid) is int and dbid > 0, 'invalid database_id')
        found.append({'repository': grant['repository'], 'subject': copy.deepcopy(subj),
                      'comment_id': cid, 'database_id': dbid})
    for entry in grant.get('evidence') or ():
        if type(entry) is not dict or type(entry.get('source')) is not str:
            continue
        parsed = _parse_comment_url(entry['source'])
        if parsed is None:
            continue
        require(parsed[0] == grant_repo, 'grant evidence comment repository mismatch')
        if parsed[1]['kind'] == 'issue':
            require(parsed[1]['number'] == grant.get('ticket'), 'grant evidence comment targets another ticket')
        found.append({'repository': grant['repository'], 'subject': parsed[1],
                      'comment_id': None, 'database_id': parsed[2]})
    if not found:
        return None
    base = found[0]
    for other in found[1:]:
        require(other['subject'] == base['subject'], 'conflicting grant comment subjects')
        if base['database_id'] is not None and other['database_id'] is not None:
            require(other['database_id'] == base['database_id'], 'conflicting grant comment database_ids')
        elif other['database_id'] is not None:
            base['database_id'] = other['database_id']
        if base['comment_id'] is not None and other['comment_id'] is not None:
            require(other['comment_id'] == base['comment_id'], 'conflicting grant comment ids')
        elif other['comment_id'] is not None:
            base['comment_id'] = other['comment_id']
    return base


def _scan_html_comments(line, in_comment):
    pos, out, had = 0, [], in_comment
    while pos < len(line):
        if in_comment:
            close_at = line.find('-->', pos)
            nested_at = line.find('<!--', pos)
            if nested_at != -1 and (close_at == -1 or nested_at < close_at):
                return None
            if close_at == -1:
                return ('', True, True)
            in_comment = False
            pos = close_at + 3
        else:
            open_at = line.find('<!--', pos)
            stray_at = line.find('-->', pos)
            if stray_at != -1 and (open_at == -1 or stray_at < open_at):
                return None
            if open_at == -1:
                out.append(line[pos:])
                break
            out.append(line[pos:open_at])
            had = True
            in_comment = True
            pos = open_at + 4
    visible = ''.join(out)
    if had and visible.strip():
        return None
    return (visible, had, in_comment)


def _preamble_part_of_refs(repo, lines):
    fence = None
    in_comment = False
    records = []
    for idx, line in enumerate(lines):
        if fence is not None:
            char, length = fence
            if re.match(r'^[ ]{0,3}' + re.escape(char) + r'{' + str(length) + r',}[ \t]*$', line):
                fence = None
            continue
        scanned = _scan_html_comments(line, in_comment)
        if scanned is None:
            return [], set()
        visible, had_comment, in_comment = scanned
        if had_comment:
            records.append((idx, 'comment', None))
            continue
        fm = FENCE_OPEN.match(visible)
        if fm and not (fm.group(1)[0] == '`' and '`' in fm.group(2)):
            fence = (fm.group(1)[0], len(fm.group(1)))
            records.append((idx, 'other', None))
            continue
        if HTML_MARKUP.search(visible):
            return [], set()
        if ATX_HEADING.match(visible):
            break
        if SETEXT_UNDERLINE.match(visible):
            if records and records[-1][1] in ('link', 'part_of', 'other'):
                records.pop()
                break
            records.append((idx, 'other', None))
            continue
        if not visible.strip():
            records.append((idx, 'blank', None))
            continue
        m = STANDALONE_PART_OF.match(visible)
        if m:
            r = (m.group(1) or m.group(3) or repo).lower()
            n = int(m.group(2) or m.group(4))
            records.append((idx, 'part_of', (r, n)))
        elif STANDALONE_LINK_LINE.match(visible):
            records.append((idx, 'link', None))
        else:
            records.append((idx, 'other', None))
    if fence is not None or in_comment:
        return [], set()
    allowed_neighbor = {'blank', 'comment', 'link', 'part_of'}
    part_of_refs, part_of_lines = [], set()
    for pos, (idx, kind, ref) in enumerate(records):
        if kind != 'part_of':
            continue
        prev_ok = (pos == 0) or (records[pos - 1][1] in allowed_neighbor)
        next_ok = (pos + 1 == len(records)) or (records[pos + 1][1] in allowed_neighbor)
        if prev_ok and next_ok:
            part_of_refs.append(ref)
            part_of_lines.add(idx)
    return part_of_refs, part_of_lines


def _linked_tickets_from_pr(repo, body, closing_nodes):
    refs = []
    for node in closing_nodes or ():
        if type(node) is dict and type(node.get('number')) is int and node['number'] > 0:
            nwo = ((node.get('repository') or {}).get('nameWithOwner') or '')
            if type(nwo) is str and REPO_NAME.fullmatch(nwo):
                refs.append({'repository': nwo.lower(), 'number': node['number']})
    text = (body if type(body) is str else '').replace('\r\n', '\n').replace('\r', '\n')
    lines = text.split('\n')
    part_of_refs, part_of_lines = _preamble_part_of_refs(repo, lines)
    if part_of_refs:
        negated = set()
        for idx, line in enumerate(lines):
            if idx in part_of_lines or not PROTECTED_F4_NEGATION.search(line):
                continue
            for rm in TICKET_REF.finditer(line):
                r = (rm.group(1) or rm.group(3) or repo).lower()
                n = int(rm.group(2) or rm.group(4))
                negated.add((r, n))
        for r, n in part_of_refs:
            if (r, n) not in negated:
                refs.append({'repository': r, 'number': n})
    seen, out = set(), []
    for item in refs:
        key = (item['repository'], item['number'])
        if key not in seen:
            seen.add(key)
            out.append(item)
    return out


def read_protected_grant_evidence(repository, subject, *, comment_id=None, database_id=None, ticket=None,
                                  base_ref='HEAD', graphql=None, fleet_md=None, max_pages=50):
    require(type(repository) is str and REPO_NAME.fullmatch(repository) is not None, 'invalid repository')
    require(type(subject) is dict and set(subject) == {'kind', 'number'}
            and subject['kind'] in ('issue', 'pull_request')
            and type(subject['number']) is int and subject['number'] > 0, 'invalid comment container subject')
    require((type(comment_id) is str and bool(comment_id.strip())) or (type(database_id) is int and database_id > 0),
            'grant comment lookup requires comment_id or database_id')
    if ticket is not None:
        require(type(ticket) is int and ticket > 0, 'invalid ticket number')
        if subject['kind'] == 'issue':
            require(subject['number'] == ticket, 'grant comment container does not match grant ticket')
    call = _default_graphql if graphql is None else graphql
    if fleet_md is None:
        fleet_md = read_live_fleet_policy(repository, base_ref=base_ref, graphql=call)
    else:
        protected_paths(fleet_md)
        record_authors(fleet_md)
    owner, name = repository.split('/', 1)
    query = ISSUE_COMMENTS_QUERY if subject['kind'] == 'issue' else PR_COMMENTS_QUERY
    field = 'issue' if subject['kind'] == 'issue' else 'pullRequest'
    comments, after, linked_tickets = [], None, None
    for _ in range(max_pages):
        data = call(query, {'owner': owner, 'name': name, 'number': subject['number'], 'after': after})
        container = ((data or {}).get('repository') or {}).get(field)
        require(type(container) is dict and container.get('number') == subject['number'],
                'grant comment container missing or mismatched')
        if subject['kind'] == 'pull_request' and linked_tickets is None:
            closing = ((container.get('closingIssuesReferences') or {}).get('nodes'))
            require(type(closing) is list, 'pull request closing issues unreadable')
            linked_tickets = _linked_tickets_from_pr(repository, container.get('body') or '', closing)
            if ticket is not None:
                require(any(lt['repository'] == repository.lower() and lt['number'] == ticket for lt in linked_tickets),
                        'pull request is not linked to grant ticket')
        conn = container.get('comments')
        require(type(conn) is dict and type(conn.get('nodes')) is list and type(conn.get('pageInfo')) is dict,
                'grant comments page unreadable')
        comments.extend(conn['nodes'])
        page_info = conn['pageInfo']
        if not page_info.get('hasNextPage'):
            break
        after = page_info.get('endCursor')
        require(type(after) is str and bool(after), 'missing comment pagination cursor')
    else:
        raise ValueError('comment pagination limit exceeded')
    matches = []
    for node in comments:
        if type(node) is not dict:
            continue
        if comment_id is not None and node.get('id') != comment_id:
            continue
        if database_id is not None and node.get('databaseId') != database_id:
            continue
        matches.append(node)
    require(len(matches) == 1, 'grant comment not found on intended ticket or pull request')
    matched = copy.deepcopy(matches[0])
    if 'url' in matched:
        parsed = _parse_comment_url(matched.get('url'))
        require(parsed is not None and parsed[0] == repository.lower() and parsed[1] == subject,
                'grant comment url mismatches intended container')
        if 'databaseId' in matched:
            require(matched['databaseId'] == parsed[2], 'grant comment url mismatches databaseId')
    rx_conn = matched.get('reactions')
    require(type(rx_conn) is dict and type(rx_conn.get('nodes')) is list and type(rx_conn.get('pageInfo')) is dict,
            'grant comment reactions unreadable')
    if rx_conn['pageInfo'].get('hasNextPage'):
        cid = matched.get('id')
        require(type(cid) is str and bool(cid), 'missing comment id for reaction pagination')
        rx_nodes = list(rx_conn['nodes'])
        rx_after = rx_conn['pageInfo'].get('endCursor')
        for _ in range(max_pages):
            require(type(rx_after) is str and bool(rx_after), 'missing reaction pagination cursor')
            rx_data = call(REACTIONS_QUERY, {'id': cid, 'after': rx_after})
            page = ((rx_data or {}).get('node') or {}).get('reactions')
            require(type(page) is dict and type(page.get('nodes')) is list and type(page.get('pageInfo')) is dict,
                    'grant comment reactions page unreadable')
            rx_nodes.extend(page['nodes'])
            if not page['pageInfo'].get('hasNextPage'):
                matched['reactions'] = {'pageInfo': {'hasNextPage': False, 'endCursor': page['pageInfo'].get('endCursor')},
                                        'nodes': rx_nodes}
                break
            rx_after = page['pageInfo'].get('endCursor')
        else:
            raise ValueError('reaction pagination limit exceeded')
    matched['repository'] = repository
    matched['subject'] = copy.deepcopy(subject)
    if subject['kind'] == 'pull_request':
        matched['linked_tickets'] = linked_tickets
    return {'fleet_md': fleet_md, 'grant_comment': matched}


def check_grant_live(grant, envelope, intent, snapshot, sources, assessment, changes, history, *,
                     comment_ref=None, base_ref='HEAD', graphql=None):
    result = dict(purpose_current=False, diff_current=False, next='end', effects=[])
    try:
        checked(grant, 'grant')
        fleet_md = read_live_fleet_policy(grant['repository'], base_ref=base_ref, graphql=graphql)
        protected = protected_paths(fleet_md)
        touched = [p['path'] for p in grant['paths']]
        if type(changes) is list:
            for change in changes:
                if type(change) is dict:
                    if type(change.get('path')) is str:
                        touched.append(change['path'])
                    if type(change.get('previous_path')) is str:
                        touched.append(change['previous_path'])
        grant_comment = None
        if protected and any(is_protected(p, protected) for p in touched):
            ref = extract_grant_comment_ref(grant, comment_ref)
            require(ref is not None, 'protected grant names no comment reference')
            live = read_protected_grant_evidence(
                ref['repository'], ref['subject'], comment_id=ref['comment_id'],
                database_id=ref['database_id'], ticket=grant['ticket'],
                base_ref=base_ref, graphql=graphql, fleet_md=fleet_md,
            )
            grant_comment = live['grant_comment']
        return check_grant(
            copy.deepcopy(grant), copy.deepcopy(envelope), copy.deepcopy(intent),
            copy.deepcopy(snapshot), copy.deepcopy(sources), copy.deepcopy(assessment),
            copy.deepcopy(changes), copy.deepcopy(history),
            fleet_md=fleet_md, grant_comment=grant_comment,
        )
    except (ValueError, KeyError, TypeError):
        return result


def check_comment_grants(comments, repo, fleet_md, files):
    require(type(comments) is list and type(files) is list and type(repo) is str and REPO_NAME.fullmatch(repo),
            'invalid comment grant inputs')
    repo = repo.lower()
    trusted = record_authors(fleet_md)
    bots = bot_authors(fleet_md)
    protected = protected_paths(fleet_md)
    try:
        owner = owner_login(fleet_md)
    except ValueError:
        owner = None
    granted, protected_granted = [], []
    for c in comments:
        body = c.get('body') or ''
        if comment_author_logins(c) & trusted:
            granted += grant_paths(body, repo)
        if is_trusted_bot(c, bots):
            f4 = _protected_f4_grant_paths(body, repo)
            if f4 and has_owner_thumbs_up(c, owner):
                protected_granted += f4
    admitted, refused = [], []
    for path in files:
        if is_protected(path, protected):
            ok = any(exact_path(r, path) for r in protected_granted)
        else:
            ok = any(covers(r, path) for r in granted)
        if ok:
            admitted.append(path)
        else:
            refused.append(path)
    return {'ok': not refused, 'admitted': admitted, 'refused': refused}


def read_sources(rows, repository, subject=None, authors=frozenset()):
    require(type(rows) is list, 'partial comment page')
    result, comments, ids, sequences = [], set(), set(), set()
    for row in rows:
        require(type(row) is dict
                and set(row) == {'id', 'created_at', 'updated_at', 'repository', 'subject', 'author', 'body'},
                'incomplete comment metadata')
        require(type(row['id']) is int and row['id'] > 0 and row['id'] not in comments, 'duplicate source comment')
        comments.add(row['id'])
        require(row['repository'] == repository and (subject is None or row['subject'] == dict(zip(('kind', 'number'), subject))),
                'wrong source repository or container')
        require(type(row['body']) is str, 'unread comment')
        if 'openwiz.ops-dispatch.' not in row['body'] or not authored(row['author'], authors):
            continue
        record = protocol.read_comment(row['body'], (repository, row['subject']['kind'], row['subject']['number']))
        require(type(row['created_at']) is int and type(row['updated_at']) is int
                and row['created_at'] == row['updated_at'] == record['created_at'], 'edited or misdated immutable record')
        require(record['id'] not in ids, 'duplicate immutable identity')
        ids.add(record['id'])
        if record['kind'] == 'intent':
            sequence = (record['spec'], record['ticket'], wire(record['approval']), record['sequence'])
            require(sequence not in sequences, 'duplicate ticket/revision sequence')
            sequences.add(sequence)
        result.append((row, record))
    return sorted(result, key=lambda pair: (pair[0]['created_at'], pair[0]['id']))


def collect(fetch_page, repository, subject, page_budget=100, authors=frozenset()):
    require(type(page_budget) is int and page_budget > 0, 'invalid page budget')
    rows = []
    for page in range(1, page_budget + 1):
        batch, more = fetch_page(page)
        require(type(batch) is list and type(more) is bool, 'unread pagination')
        rows.extend(batch)
        if not more:
            read_sources(rows, repository, subject, authors)
            return rows
    raise ValueError('page budget exhausted; retain cursor and reconcile')


def position(cursor):
    require(type(cursor) is dict and set(cursor) == {'created_at', 'comment'}
            and all(type(x) is int and 0 <= x <= 9007199254740991 for x in cursor.values()), 'invalid cursor')
    return cursor['created_at'], cursor['comment']


def audit(template, records, assessments, authors=frozenset()):
    checked(template, 'audit')
    start, end = position(template['start']), position(template['end'])
    require(start <= end and template['rule']['name'] == 'audit', 'backwards cursor or wrong audit rule')
    parsed = read_sources(records, template['repository'], authors=authors)
    require(type(assessments) is dict, 'unread assessments')
    intents, decisions, entries = {}, set(), []
    complete = template['complete']
    for row, record in parsed:
        if record['kind'] == 'intent' and record['action'] == 'grant':
            key = record['operation_key']
            require(key not in intents, 'conflicting intent identity')
            intents[key] = record
    uncertain = {record['operation_key'] for row, record in parsed
                 if (row['created_at'], row['id']) <= end and
                 ((record['kind'] == 'transport' and record['state'] in {'accepted', 'uncertain'})
                  or (record['kind'] == 'completion' and record['state'] in {'completed', 'uncertain', 'reconciled_not_executed'}))}
    for row, record in parsed:
        if record['kind'] not in {'grant', 'transport', 'completion'} or not start < (row['created_at'], row['id']) <= end:
            continue
        key = record['operation_key']
        intent = intents.get(key)
        if record['kind'] != 'grant' and intent is None:
            continue
        require(intent is not None and bound(record, intent) and record['subject'] == intent['subject']
                and intent['destination'] == 'ops' and intent['created_at'] <= record['created_at'], 'unbound grant decision')
        require(record.get('intent_id', intent['id']) == intent['id'], 'wrong event intent')
        decisions.add(key)
        decision = assessments.get(row['id'])
        if decision is None:
            complete = False
            decision = dict(valid=None, final_diff_digest=None)
        require(type(decision) is dict and set(decision) == {'valid', 'final_diff_digest'}
                and (decision['valid'] is None or type(decision['valid']) is bool), 'invalid audit assessment')
        status = record.get('status')
        if record['kind'] != 'grant':
            state = record['state']
            status = ('uncertain' if key in uncertain else
                      'refused' if state in {'refused', 'disabled', 'not_attempted'} else
                      'replaced' if state == 'superseded' else 'uncertain')
        remediation = ('escalate' if decision['valid'] is None or status == 'uncertain' else
                       'revoke_and_hold' if status == 'granted' and not decision['valid'] else 'none')
        entries.append(dict(operation_key=key, decision=status, grant_id=record.get('grant_id'),
                            final_diff_digest=decision['final_diff_digest'], remediation=remediation))
    for row, intent in parsed:
        if (intent['kind'] == 'intent' and intent['action'] == 'grant' and intent['operation_key'] not in decisions
                and start < (row['created_at'], row['id']) <= end):
            entries.append(dict(operation_key=intent['operation_key'], decision='uncertain', grant_id=None,
                                final_diff_digest=None, remediation='escalate'))
    return checked(dict(template, entries=entries, complete=complete), 'audit')


def fsync_directory(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def durable_file(path, value, immutable=False):
    fd, name = tempfile.mkstemp(prefix='.audit-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            stream.write(wire(value) + '\n')
            stream.flush()
            os.fsync(stream.fileno())
        if immutable:
            try:
                os.link(name, path)
            except FileExistsError:
                require(path.read_text() == wire(value) + '\n', 'audit identity has different content')
        else:
            os.replace(name, path)
        fsync_directory(path.parent)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def save_audit(directory, report):
    checked(report, 'audit')
    require(report['complete'], 'incomplete audit retains old cursor')
    protocol.audit_cursor(report)
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    reports = directory / 'reports'
    reports.mkdir(exist_ok=True, mode=0o700)
    with (directory / '.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        cursor_path = directory / 'cursor.json'
        if not cursor_path.exists():
            require(position(report['start']) == (0, 0), 'missing cursor; reconcile history before bootstrap')
        cursor = load_json(cursor_path.read_text()) if cursor_path.exists() else report['start']
        require(position(cursor) in (position(report['start']), position(report['end'])), 'audit cursor changed')
        target = reports / f'{report["id"]}.json'
        durable_file(target, report, immutable=True)
        require(checked(load_json(target.read_text()), 'audit') == report, 'audit read-back differs')
        if cursor != report['end']:
            durable_file(cursor_path, report['end'])
