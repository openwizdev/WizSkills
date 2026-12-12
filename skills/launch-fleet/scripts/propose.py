#!/usr/bin/env python3
import argparse
import ast
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import sys
import unicodedata

sys.dont_write_bytecode = True

HERE = Path(__file__).resolve().parent
SKILL_ROOT = HERE.parent
_post_spec = importlib.util.spec_from_file_location('launch_fleet_post', HERE / 'post.py')
post = importlib.util.module_from_spec(_post_spec)
_post_spec.loader.exec_module(post)

PROPOSAL_MARKER = 'openwiz:setting-proposal v1'
DECISION_MARKER = 'openwiz:setting-decision v1'
PROPOSAL_KEYS = ('path', 'current', 'proposed', 'reason', 'role')
SETTINGS_ROLES = frozenset({'orchestrator', 'builder', 'fixer', 'reviewer', 'small_builder'})
PROPOSAL_ROLES = frozenset({'orchestrator', 'builder', 'fixer', 'reviewer', 'small_builder', 'fleet'})
HOME_HOST_ROLES = frozenset({'orchestrator', 'builder', 'reviewer'})

LABEL_RE = re.compile(r'^[A-Za-z0-9_-]{1,32}$')
HOST_RE = re.compile(r'^[a-z0-9]+(-[a-z0-9]+)*$')
REPO_RE = re.compile(r'^[A-Za-z0-9](?:-?[A-Za-z0-9]){0,38}/[A-Za-z0-9._-]{1,100}$')
LANE_RE = re.compile(r'^[a-z0-9]+(-[a-z0-9]+)*:[A-Za-z0-9._-]+:[A-Za-z0-9_-]{1,32}$')
PATH_CHARS_RE = re.compile(r'^[A-Za-z0-9._:/-]+$')

NO_KEY_RE = re.compile(
    r'sk-[A-Za-z0-9_-]{8,}|gh[pousr]_[A-Za-z0-9_-]{8,}|github_pat_|glpat-|xox[abprs]-'
    r'|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{16,}|eyJ[A-Za-z0-9_-]{8,}\.|-----BEGIN'
)
NO_PRIVATE_ID_RE = re.compile(
    r'[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}'
    r'|\b(?:acct|usr|user|org|team|proj|prj|mch|auto|thr|loop|cr)_[A-Za-z0-9_-]{3,}'
    r'|/(?:Users|home)/'
)
LONG_TOKEN_RE = re.compile(r'[A-Za-z0-9+=_-]{40,}')

SETTINGS_NAME = 'settings.json'
NON_INSTALLED_DIRS = frozenset({'test', 'tests', 'fixtures', 'evidence', '__pycache__'})
WRITE_METHODS = frozenset({'write_text', 'write_bytes', 'touch', 'unlink', 'rename', 'replace'})
WRITE_OS_FUNCS = frozenset({'replace', 'rename', 'unlink', 'remove'})
WRITE_SHUTIL_FUNCS = frozenset({'copy', 'copy2', 'copyfile', 'move'})
OS_WRITE_FLAGS = frozenset({'O_WRONLY', 'O_RDWR', 'O_CREAT', 'O_APPEND', 'O_TRUNC'})
EXEC_FUNCS = frozenset({'run', 'Popen', 'call', 'check_call', 'check_output', 'system', 'popen'})
SHELL_WRITE_RE = re.compile(
    r'(?:^|[^<&0-9])>{1,2}|\btee\b|\b(?:mv|cp|rm|install|truncate)\b'
    r'|\b(?:sed|perl)\s+-[^\s]*i|\bdd\b.*\bof='
)
CLI_MUTATE_RE = re.compile(r'\bopenwiz\s+settings\s+(?!show\b)[A-Za-z0-9_-]+')
JS_WRITE_RE = re.compile(
    r'\b(?:writeFile|writeFileSync|appendFile|appendFileSync|createWriteStream'
    r'|rename|renameSync|unlink|unlinkSync|rm|rmSync|copyFile|copyFileSync)\b'
)

NOT_SET = object()


class Refused(Exception):
    pass


def is_host(name):
    return len(name) <= 40 and HOST_RE.fullmatch(name) is not None


def settings_path_ok(path):
    if path == 'telemetry':
        return True
    if path.startswith('hosts.projects.'):
        return REPO_RE.fullmatch(path[len('hosts.projects.'):]) is not None
    if path.startswith('budgets.'):
        rest = path[len('budgets.'):]
        for suffix in ('.amount', '.unit', '.by'):
            if rest.endswith(suffix):
                rest = rest[:-len(suffix)]
                break
        return len(rest) <= 120 and LANE_RE.fullmatch(rest) is not None
    parts = path.split('.')
    if parts[0] == 'roles' and len(parts) in (2, 3) and parts[1] in SETTINGS_ROLES:
        return len(parts) == 2 or parts[2] in {'harness', 'model', 'effort', 'account', 'fallback'}
    if parts[0] == 'accounts' and len(parts) in (3, 4) and LABEL_RE.fullmatch(parts[1]):
        if len(parts) == 3:
            return parts[2] in {'harness', 'host', 'reserved', 'profile'}
        return parts[2] == 'profile' and parts[3] in {'variable', 'folder'}
    if parts[0] == 'hosts':
        if len(parts) == 2:
            return parts[1] in {'overflow', 'max_agents'}
        if len(parts) == 3 and parts[1] == 'home' and parts[2] in HOME_HOST_ROLES:
            return True
        if parts == ['hosts', 'overflow', 'host']:
            return True
    if parts[0] == 'drivers' and len(parts) == 2:
        return is_host(parts[1])
    if parts[0] == 'keys' and len(parts) == 3 and LABEL_RE.fullmatch(parts[1]):
        return parts[2] in {'store', 'entry', 'on'}
    if parts[0] == 'channels' and len(parts) == 2:
        return parts[1] != 't3' and is_host(parts[1])
    return False


def has_private_or_key(text):
    return bool(NO_KEY_RE.search(text) or NO_PRIVATE_ID_RE.search(text) or LONG_TOKEN_RE.search(text))


def check_single_line(name, text, max_length):
    if not isinstance(text, str) or not text.strip():
        raise Refused(f'refused: {name} must be a non-empty single line')
    if len(text) > max_length:
        raise Refused(f'refused: {name} exceeds {max_length} characters')
    if any(ch in '\r\n\u2028\u2029' or unicodedata.category(ch).startswith('C') for ch in text):
        raise Refused(f'refused: {name} must be a single line without control characters')
    if has_private_or_key(text):
        raise Refused(f'refused: {name} carries a key-shaped or private value')


def check_repo(repo):
    if not REPO_RE.fullmatch(repo) or repo.split('/')[1] in ('.', '..'):
        raise Refused('refused: repository must be owner/name')


def check_issue(raw):
    if not re.fullmatch(r'[1-9][0-9]{0,9}', str(raw)):
        raise Refused('refused: issue must be a positive integer')
    number = int(raw)
    if number > 2147483647:
        raise Refused('refused: issue number is out of range')
    return number


def check_path(path):
    if (not isinstance(path, str) or not path or len(path) > 160
            or not PATH_CHARS_RE.fullmatch(path) or has_private_or_key(path)
            or not settings_path_ok(path)):
        raise Refused('refused: path is not a writable settings.v1 path')


def load_settings(settings_file):
    def unique_pairs(items):
        seen = {}
        for key, value in items:
            if key in seen:
                raise Refused('refused: settings file has a duplicate key')
            seen[key] = value
        return seen

    try:
        with open(settings_file, 'r', encoding='utf-8') as stream:
            raw = stream.read()
    except OSError:
        raise Refused('refused: settings file could not be read')
    try:
        doc = json.loads(raw, object_pairs_hook=unique_pairs)
    except ValueError:
        raise Refused('refused: settings file is not valid JSON')
    if not isinstance(doc, dict) or doc.get('schema') != 'openwiz.settings.v1':
        raise Refused('refused: settings file is not openwiz.settings.v1')
    return doc


def lookup_value(doc, path):
    if path == 'telemetry':
        return doc.get('telemetry', NOT_SET)
    if path.startswith('hosts.projects.'):
        projects = doc.get('hosts', {}).get('projects') if isinstance(doc.get('hosts'), dict) else None
        if not isinstance(projects, dict):
            return NOT_SET
        return projects.get(path[len('hosts.projects.'):], NOT_SET)
    if path.startswith('budgets.'):
        budgets = doc.get('budgets')
        if not isinstance(budgets, dict):
            return NOT_SET
        rest = path[len('budgets.'):]
        for suffix in ('.amount', '.unit', '.by'):
            if rest.endswith(suffix):
                lane = rest[:-len(suffix)]
                entry = budgets.get(lane)
                return entry.get(suffix[1:], NOT_SET) if isinstance(entry, dict) else NOT_SET
        return budgets.get(rest, NOT_SET)
    parts = path.split('.')
    current = doc
    for part in parts:
        if not isinstance(current, dict) or part not in current:
            return NOT_SET
        current = current[part]
    return current


def format_value(value):
    if value is NOT_SET:
        return 'not set'
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if value is None:
        return 'null'
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            raise Refused('refused: current setting value is not finite')
        return json.dumps(value)
    if isinstance(value, (list, dict)):
        return json.dumps(value, separators=(',', ':'), ensure_ascii=False, allow_nan=False)
    raise Refused('refused: unsupported current setting value')


def format_proposal(path, current, proposed, reason, role):
    check_path(path)
    if role not in PROPOSAL_ROLES:
        raise Refused('refused: role is not allowed by feed.v1')
    check_single_line('current', current, 160)
    check_single_line('proposed', proposed, 160)
    check_single_line('reason', reason, 200)
    if proposed == current:
        raise Refused('refused: proposed equals current')
    return (
        f'{PROPOSAL_MARKER}\n'
        f'path: {path}\n'
        f'current: {current}\n'
        f'proposed: {proposed}\n'
        f'reason: {reason}\n'
        f'role: {role}\n'
    )


def parse_proposal_path(body):
    if not isinstance(body, str):
        return None
    lines = body.replace('\r\n', '\n').split('\n')
    if lines and lines[-1] == '':
        lines = lines[:-1]
    if len(lines) != 6 or lines[0] != PROPOSAL_MARKER:
        return None
    fields = {}
    keys = []
    for line in lines[1:]:
        if ': ' not in line:
            return None
        key, value = line.split(': ', 1)
        keys.append(key)
        fields[key] = value
    if tuple(keys) != PROPOSAL_KEYS:
        return None
    return fields['path']


def decision_closes(body, comment_id):
    if not isinstance(body, str):
        return False
    lines = [line.strip() for line in body.replace('\r\n', '\n').splitlines()]
    non_empty = [line for line in lines if line]
    if not non_empty:
        return False
    first = non_empty[0]
    if first != DECISION_MARKER and not first.startswith(DECISION_MARKER + ' '):
        return False
    token = re.compile(rf'(?<![0-9]){comment_id}(?![0-9])')
    if token.search(first[len(DECISION_MARKER):]):
        return True
    target = f'proposal: {comment_id}'
    return any(line == target for line in non_empty[1:])


def open_proposal_id(comments, path, auth):
    proposals = []
    for idx, item in enumerate(comments):
        if not post.ours(item, auth):
            continue
        cid = item.get('id')
        if type(cid) is not int or cid <= 0:
            continue
        found_path = parse_proposal_path(item.get('body'))
        if found_path == path:
            proposals.append((idx, cid))
    for idx, cid in proposals:
        closed = any(
            post.ours(later, auth) and decision_closes(later.get('body'), cid)
            for later in comments[idx + 1:]
        )
        if not closed:
            return cid
    return None


def post_proposal(repo, number, path, proposed, reason, role, settings_file, authors_repo=None, dry_run=False):
    check_repo(repo)
    if authors_repo is not None:
        check_repo(authors_repo)
    check_path(path)
    if role not in PROPOSAL_ROLES:
        raise Refused('refused: role is not allowed by feed.v1')
    check_single_line('proposed', proposed, 160)
    check_single_line('reason', reason, 200)
    doc = load_settings(settings_file)
    current = format_value(lookup_value(doc, path))
    body = format_proposal(path, current, proposed, reason, role)
    if dry_run:
        return body
    try:
        auth = post.authors(authors_repo or repo)
    except post.Stop as error:
        raise Refused(str(error)) from None
    before = post.thread(repo, number)
    if before is None:
        raise Refused(f'unknown: #{number} could not be read before writing; nothing was written')
    existing = open_proposal_id(before, path, auth)
    if existing is not None:
        raise Refused(f'refused: #{number} already has an open setting proposal for {path} (comment {existing})')
    seen = {c.get('id') for c in before}
    try:
        text = post.write(f'#{number}', '--method', 'POST', f'repos/{repo}/issues/{number}/comments', '-f', f'body={body}')
    except post.Stop as error:
        raise Refused(str(error)) from None
    try:
        made = None if text is None else json.loads(text)
    except ValueError:
        made = None
    if not isinstance(made, dict) or type(made.get('id')) is not int:
        raise Refused(f'unknown: the write on #{number} returned no receipt; reconcile #{number} before any retry')
    after = post.thread(repo, number) or []
    found = [
        c for c in after
        if c.get('id') == made['id'] and c.get('id') not in seen
        and c.get('body') == body and post.ours(c, auth)
    ]
    if len(found) != 1:
        raise Refused(f'unknown: the proposal on #{number} could not be read back; read #{number} before any retry')
    return f"posted {found[0]['id']}"


def ast_mentions_settings(node, tracked):
    if node is None:
        return False
    for sub in ast.walk(node):
        if isinstance(sub, ast.Constant) and isinstance(sub.value, str) and SETTINGS_NAME in sub.value:
            return True
        if isinstance(sub, ast.Name) and sub.id in tracked:
            return True
    return False


def string_tokens(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, (ast.List, ast.Tuple)):
        tokens = []
        for elt in node.elts:
            if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                tokens.append(elt.value)
        return tokens
    return []


def mode_is_write(node):
    if node is None:
        return False
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return any(flag in node.value for flag in 'wax+')
    return True


def flags_have_write(node):
    if node is None:
        return False
    for sub in ast.walk(node):
        if isinstance(sub, ast.Attribute) and sub.attr in OS_WRITE_FLAGS:
            return True
        if isinstance(sub, ast.Name) and sub.id in OS_WRITE_FLAGS:
            return True
    return False


def inspect_python_file(path, rel):
    try:
        source = path.read_text(encoding='utf-8')
        tree = ast.parse(source, filename=str(path))
    except (OSError, UnicodeDecodeError, SyntaxError) as error:
        return [f'{rel}: unreadable or invalid python ({type(error).__name__})']

    tracked = set()
    mutating_cmds = set()
    changed = True
    while changed:
        changed = False
        for node in ast.walk(tree):
            targets = []
            value = None
            if isinstance(node, ast.Assign):
                targets, value = node.targets, node.value
            elif isinstance(node, ast.AnnAssign):
                targets, value = [node.target], node.value
            elif isinstance(node, ast.NamedExpr):
                targets, value = [node.target], node.value
            if value is not None:
                if ast_mentions_settings(value, tracked):
                    for target in targets:
                        if isinstance(target, ast.Name) and target.id not in tracked:
                            tracked.add(target.id)
                            changed = True
                tokens = string_tokens(value)
                is_mut_cmd = (
                    (len(tokens) >= 3 and tokens[0] == 'openwiz' and tokens[1] == 'settings' and tokens[2] != 'show')
                    or (len(tokens) == 1 and (CLI_MUTATE_RE.search(tokens[0]) or (SETTINGS_NAME in tokens[0] and SHELL_WRITE_RE.search(tokens[0]))))
                )
                if is_mut_cmd:
                    for target in targets:
                        if isinstance(target, ast.Name) and target.id not in mutating_cmds:
                            mutating_cmds.add(target.id)
                            changed = True

    findings = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        line = getattr(node, 'lineno', 0)
        if isinstance(func, ast.Name):
            name = func.id
            if name == 'open':
                target = node.args[0] if node.args else next((kw.value for kw in node.keywords if kw.arg == 'file'), None)
                mode = node.args[1] if len(node.args) >= 2 else next((kw.value for kw in node.keywords if kw.arg == 'mode'), None)
                if ast_mentions_settings(target, tracked) and mode_is_write(mode):
                    findings.append(f'{rel}:{line}: write open targeting settings file')
            elif name in WRITE_OS_FUNCS or name in WRITE_SHUTIL_FUNCS:
                if any(ast_mentions_settings(arg, tracked) for arg in node.args):
                    findings.append(f'{rel}:{line}: {name} targeting settings file')
            elif name in EXEC_FUNCS and node.args:
                arg0 = node.args[0]
                tokens = string_tokens(arg0)
                if isinstance(arg0, ast.Name) and arg0.id in mutating_cmds:
                    findings.append(f'{rel}:{line}: mutating openwiz settings command')
                elif len(tokens) >= 3 and tokens[0] == 'openwiz' and tokens[1] == 'settings' and tokens[2] != 'show':
                    findings.append(f'{rel}:{line}: mutating openwiz settings command')
                elif len(tokens) == 1:
                    cmd = tokens[0]
                    if CLI_MUTATE_RE.search(cmd) or (SETTINGS_NAME in cmd and SHELL_WRITE_RE.search(cmd)):
                        findings.append(f'{rel}:{line}: shell write targeting settings file')
        elif isinstance(func, ast.Attribute):
            attr = func.attr
            receiver = func.value
            if attr == 'open':
                if isinstance(receiver, ast.Name) and receiver.id == 'os':
                    target = node.args[0] if node.args else None
                    flags = node.args[1] if len(node.args) >= 2 else next((kw.value for kw in node.keywords if kw.arg == 'flags'), None)
                    if ast_mentions_settings(target, tracked) and flags_have_write(flags):
                        findings.append(f'{rel}:{line}: os.open write targeting settings file')
                elif isinstance(receiver, ast.Name) and receiver.id == 'io':
                    target = node.args[0] if node.args else None
                    mode = node.args[1] if len(node.args) >= 2 else next((kw.value for kw in node.keywords if kw.arg == 'mode'), None)
                    if ast_mentions_settings(target, tracked) and mode_is_write(mode):
                        findings.append(f'{rel}:{line}: io.open write targeting settings file')
                else:
                    mode = node.args[0] if node.args else next((kw.value for kw in node.keywords if kw.arg == 'mode'), None)
                    if ast_mentions_settings(receiver, tracked) and mode_is_write(mode):
                        findings.append(f'{rel}:{line}: Path.open write targeting settings file')
            elif attr in WRITE_METHODS:
                if ast_mentions_settings(receiver, tracked) or any(ast_mentions_settings(arg, tracked) for arg in node.args):
                    findings.append(f'{rel}:{line}: {attr} targeting settings file')
            elif attr in WRITE_OS_FUNCS and isinstance(receiver, ast.Name) and receiver.id == 'os':
                if any(ast_mentions_settings(arg, tracked) for arg in node.args):
                    findings.append(f'{rel}:{line}: os.{attr} targeting settings file')
            elif attr in WRITE_SHUTIL_FUNCS and isinstance(receiver, ast.Name) and receiver.id == 'shutil':
                if any(ast_mentions_settings(arg, tracked) for arg in node.args):
                    findings.append(f'{rel}:{line}: shutil.{attr} targeting settings file')
            elif attr in EXEC_FUNCS and node.args:
                arg0 = node.args[0]
                tokens = string_tokens(arg0)
                if isinstance(arg0, ast.Name) and arg0.id in mutating_cmds:
                    findings.append(f'{rel}:{line}: mutating openwiz settings command')
                elif len(tokens) >= 3 and tokens[0] == 'openwiz' and tokens[1] == 'settings' and tokens[2] != 'show':
                    findings.append(f'{rel}:{line}: mutating openwiz settings command')
                elif len(tokens) == 1:
                    cmd = tokens[0]
                    if CLI_MUTATE_RE.search(cmd) or (SETTINGS_NAME in cmd and SHELL_WRITE_RE.search(cmd)):
                        findings.append(f'{rel}:{line}: shell write targeting settings file')
    return findings


def inspect_shell_file(path, rel):
    try:
        lines = path.read_text(encoding='utf-8').splitlines()
    except (OSError, UnicodeDecodeError) as error:
        return [f'{rel}: unreadable shell file ({type(error).__name__})']
    findings = []
    for lineno, raw in enumerate(lines, start=1):
        stripped = raw.strip()
        if not stripped or stripped.startswith('#'):
            continue
        code = raw.split('#', 1)[0]
        if CLI_MUTATE_RE.search(code):
            findings.append(f'{rel}:{lineno}: mutating openwiz settings command')
        elif SETTINGS_NAME in code and SHELL_WRITE_RE.search(code):
            findings.append(f'{rel}:{lineno}: shell write targeting settings file')
    return findings


def inspect_js_file(path, rel):
    try:
        lines = path.read_text(encoding='utf-8').splitlines()
    except (OSError, UnicodeDecodeError) as error:
        return [f'{rel}: unreadable script file ({type(error).__name__})']
    findings = []
    for lineno, raw in enumerate(lines, start=1):
        code = raw.split('//', 1)[0]
        if CLI_MUTATE_RE.search(code):
            findings.append(f'{rel}:{lineno}: mutating openwiz settings command')
        elif SETTINGS_NAME in code and JS_WRITE_RE.search(code):
            findings.append(f'{rel}:{lineno}: script write targeting settings file')
    return findings


def check_no_settings_writes(root):
    base = Path(root).resolve()
    if not base.is_dir():
        return [f'{root}: not a directory']
    findings = []
    for current, dirs, files in os.walk(base):
        dirs[:] = sorted(d for d in dirs if d not in NON_INSTALLED_DIRS)
        for name in sorted(files):
            if name.startswith(('test-', 'test_')) or name == 'test.sh':
                continue
            path = Path(current) / name
            rel = path.relative_to(base).as_posix()
            if path.is_symlink():
                findings.append(f'{rel}: symlink under skill directory is not allowed')
                continue
            suffix = path.suffix.lower()
            if suffix == '.py':
                findings.extend(inspect_python_file(path, rel))
            elif suffix in ('.sh', '.bash'):
                findings.extend(inspect_shell_file(path, rel))
            elif suffix in ('.js', '.mjs', '.ts'):
                findings.extend(inspect_js_file(path, rel))
    return findings


class Arguments(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, f'propose.py: {message}\n')


def build_parser():
    parser = Arguments(prog='propose.py')
    verbs = parser.add_subparsers(dest='command', required=True)
    outgoing = verbs.add_parser('post')
    outgoing.add_argument('repo')
    outgoing.add_argument('issue')
    outgoing.add_argument('--path', required=True)
    outgoing.add_argument('--proposed', required=True)
    outgoing.add_argument('--reason', required=True)
    outgoing.add_argument('--role', required=True)
    outgoing.add_argument('--settings', default=os.environ.get('OPENWIZ_SETTINGS', '.openwiz/settings.json'))
    outgoing.add_argument('--authors-repo', default=None)
    outgoing.add_argument('--dry-run', action='store_true')

    checker = verbs.add_parser('check-no-writes')
    checker.add_argument('--root', default=str(SKILL_ROOT))
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.command == 'check-no-writes':
        findings = check_no_settings_writes(args.root)
        if findings:
            for item in findings:
                print(item, file=sys.stderr)
            return 1
        print('no-write check: ok')
        return 0
    try:
        number = check_issue(args.issue)
        output = post_proposal(
            args.repo,
            number,
            args.path,
            args.proposed,
            args.reason,
            args.role,
            args.settings,
            authors_repo=args.authors_repo,
            dry_run=args.dry_run,
        )
    except Refused as error:
        print(str(error), file=sys.stderr)
        return 1
    if args.dry_run:
        sys.stdout.write(output)
    else:
        print(output)
    return 0


if __name__ == '__main__':
    sys.exit(main())
