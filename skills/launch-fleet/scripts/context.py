#!/usr/bin/env python3
import argparse
import os
from pathlib import Path
import re
import subprocess
import sys


CARD = 'docs/agents/public-writes.md'
FLEET = 'docs/agents/fleet.md'
AGENTS = 'docs/agents/'
GLOSSARY = 'GLOSSARY.md'
WORDS = ('Use the words in `GLOSSARY.md`; read it when you name something new, '
         'and the ADRs in `docs/adr/` that touch your area.')
ROLE_SECTIONS = {
    'builder': ('Supporting edits', 'Test commands', 'Approval rules'),
    'reviewer': ('Supporting edits', 'Test commands', 'CI checks', 'Approval rules'),
    'planner': ('Labels', 'Supporting edits'),
}
LEGACY_REVIEWER_MODELS = ('Reviewer for Claude-built', 'Reviewer for GPT-built')
OPTIONAL_LEGACY_REVIEWER_MODELS = ('Reviewer for Gemini-built',)
LEGACY_MODELS = {'Builder', 'Builder for small tickets', *LEGACY_REVIEWER_MODELS, *OPTIONAL_LEGACY_REVIEWER_MODELS, 'Fixer'}


def git(root, *args):
    env = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
    env['GIT_NO_LAZY_FETCH'] = '1'
    result = subprocess.run(['git', *args], cwd=root, env=env, capture_output=True, text=True)
    return result.stdout.rstrip('\n') if result.returncode == 0 else ''


def sections(text):
    result = {}
    heading = None
    fence = ''
    for line in text.splitlines(keepends=True):
        marker = re.match(r'^ {0,3}(`{3,}|~{3,})(.*)$', line)
        if marker:
            run, tail = marker.groups()
            if not fence:
                fence = run
            elif run.startswith(fence) and not tail.strip():
                fence = ''
        if not fence and line.startswith('## '):
            heading = line[3:].strip()
            result[heading] = []
        if heading is not None:
            result[heading].append(line)
    return {name: ''.join(lines).strip() for name, lines in result.items()}


_MARKDOWN_LINK = re.compile(r'\[[^\]]*\]\([^)]*\)')
_PRIVATE_RECORD = re.compile(r'\[private record\]\((https://[^)\s]+)\)')
_CITATION_LINK = re.compile(
    r'\[(?:AGENTS\.md(?:, Commands|, Live work and approvals)?'
    r'|ci\.yml|the CI workflow|ADR(?: \d+)?)\]\([^)]*\)'
)
_SOURCE = re.compile(r'(?:^|(?<=[.!?])[ \t]+)Source:[ \t]+(.*)$')
_DATE = r'\d{4}-\d{2}-\d{2}'
_RECORDS = r'\((?:(?:J\d+|ADR \d+|spec #\d+|' + _DATE + r')(?:: [^()]*)?; )?@record(?:; @record)*\)'
_CITATION = re.compile(
    rf'(?:@link(?:(?:,?(?: and)?|;) @link)*'
    rf'|(?:[A-Z][A-Za-z -]*, {_DATE}(?:(?:,| and) {_DATE})*|provenance) {_RECORDS}'
    rf'(?:; (?:also|the Fixer as J\d+) {_RECORDS})*'
    r'(?:; the Orchestrator as the Builder, which starts the fleet thread today)?'
    r'(?:; (?:release rules in )?@link)?'
    r'|the first six rows are the fleet\'s action gates; the next three are the "Jake approves first" '
    r'list in @link; the last two are @link)\.?'
)
_CI_SOURCE = re.compile(
    r'\[the workflow\]\([^)]*\) and the repository ruleset "CI must pass":[ \t]+'
)


def source_sentences(text):
    masked = _MARKDOWN_LINK.sub(lambda link: 'x' * len(link[0]), text)
    start = 0
    for end in re.finditer(r'(?<=\.)[ \t]+', masked):
        yield text[start:end.start()]
        start = end.end()
    yield text[start:]


def split_source(text):
    match = _CI_SOURCE.match(text)
    if match:
        return text[match.end():], []
    kept = []
    links = []
    shortened = False
    for sentence in source_sentences(text):
        form = _PRIVATE_RECORD.sub('@record', sentence)
        form = _CITATION_LINK.sub('@link', form)
        if _CITATION.fullmatch(form):
            links.extend(_PRIVATE_RECORD.findall(sentence))
            shortened = True
        else:
            kept.append(sentence)
    return (' '.join(kept), links) if shortened else (None, [])


def compact_sources(text):
    out = []
    links = []
    fence = ''
    for line in text.splitlines():
        marker = re.match(r'^ {0,3}(`{3,}|~{3,})(.*)$', line)
        if marker:
            run, tail = marker.groups()
            if not fence:
                fence = run
            elif run.startswith(fence) and not tail.strip():
                fence = ''
        if not fence and '|' not in line:
            match = _SOURCE.search(line)
            if match:
                instruction, records = split_source(match[1])
                if instruction is not None:
                    links.extend(records)
                    prefix = line[:match.start()].rstrip()
                    kept = ' '.join(part for part in (prefix, instruction) if part)
                    if kept:
                        out.append(kept)
                    continue
        if line == '' and (not out or out[-1] == ''):
            continue
        out.append(line)
    body = '\n'.join(out).strip()
    if links:
        source = 'Source: ' + ', '.join(dict.fromkeys(links))
        body = f'{body}\n\n{source}' if body else source
    return body


def selected_sections(path, text, names, role):
    found = sections(text)
    if names is None:
        excluded = {'Test commands', 'Supporting edits'}
        if 'Models' in found:
            excluded.update(LEGACY_MODELS)
        names = [name for name in found if name not in excluded]
    elif role == 'reviewer':
        model_sections = ('Models',) if 'Models' in found else (
            *LEGACY_REVIEWER_MODELS,
            *(name for name in OPTIONAL_LEGACY_REVIEWER_MODELS if name in found),
        )
        names = (*model_sections, *names)
    picked = [found.get(name, f'No `{name}` section in `{path}`.') for name in names]
    if path == FLEET and role in ('reviewer', 'fleet'):
        return [compact_sources(item) for item in picked]
    return picked


def read_optional(path):
    try:
        return path.read_text(encoding='utf-8')
    except FileNotFoundError:
        return None


def print_role(role, root):
    head = git(root, 'rev-parse', 'HEAD')
    short = git(root, 'rev-parse', '--short', head) if head else 'no commit'
    blobs = []
    parts = []
    sources = [(CARD, None), (FLEET, ROLE_SECTIONS.get(role))]
    if role == 'fleet':
        sources += [(AGENTS + 'triage-labels.md', None), (AGENTS + 'host.md', None)]
    if role == 'planner':
        sources += [(AGENTS + 'issue-tracker.md', ('Where things live', 'Repositories')),
                    (AGENTS + 'domain.md', ('Private storage',)), (AGENTS + 'roads.md', None)]
    if role != 'fleet':
        sources.append((GLOSSARY, None))
    for path, names in sources:
        if path == GLOSSARY:
            text = '' if (root / path).is_file() else None
        else:
            text = read_optional(root / path)
        if text is None:
            if path == CARD:
                parts.append('Missing public-writes card: read the open-development contract before your first public write.')
            if path == FLEET:
                parts.append('No `docs/agents/fleet.md`: run the `setup` skill first.')
            continue
        blob = git(root, 'rev-parse', '--verify', f'{head}:{path}') if head else ''
        blobs.append(f'{path} {blob or "untracked"}')
        if path == GLOSSARY:
            parts.append(WORDS)
        elif path == FLEET or names is not None:
            parts.extend(selected_sections(path, text, names, role))
        else:
            parts.append(text.rstrip('\n'))
    print(f'# Context for {role} at {short}\n\nBlobs: ' + (', '.join(blobs) or 'none') + '\n')
    if parts:
        print('\n\n'.join(parts))


ID_SUFFIX = r'_(?!(?:syn|web))[A-Za-z0-9]'
PATTERNS = (
    ('thread id', re.compile(r'(?<![A-Za-z0-9])thr' + ID_SUFFIX)),
    ('loop id', re.compile(r'(?<![A-Za-z0-9])loop' + ID_SUFFIX)),
    ('CloudRoom id', re.compile(r'(?<![A-Za-z0-9])(?:proj|prj|mch|usr|acct|auto|cr)' + ID_SUFFIX)),
    ('sandbox id', re.compile(r'(?<![A-Za-z0-9])bx' + ID_SUFFIX)),
    ('T3 thread id', re.compile(
        r'(?<![A-Za-z0-9])(?:thread:project:(?!(?:syn|web))[A-Za-z0-9_-]+'
        r'|mcp:[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})')),
    ('token shape', re.compile(r'\b(?:gh[pousr]_[A-Za-z0-9]+|github_pat_[A-Za-z0-9_]+'
                               r'|AKIA[0-9A-Z]{16}|(?:sk|xox[baprs]|glpat)-[A-Za-z0-9_-]{16,}'
                               r'|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.)'
                               r'|(?<![A-Za-z0-9])(?i:bearer)[ \t]+(?=[A-Za-z0-9._~+/-]*[0-9])[A-Za-z0-9._~+/-]{20,}')),
    ('private key', re.compile(r'-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----')),
    ('password', re.compile(
        r'''(?i)(?:(?<![A-Za-z0-9])(?:password|passwd|pwd)\b["'\x60]?[ \t]*[:=]'''
        r'''(?:(?P<q>["'\x60])(?![<$%{*\s])(?:(?!(?P=q)).){8,}(?P=q)'''
        r'''|[ \t]+(?P<s>["'\x60])[ \t]*(?![<$%{*\s])(?:(?!(?P=s)).){8,}(?P=s)'''
        r'''|[ \t]*["'\x60]?(?![<$%{*])[^\s"'\x60<>]{8,})'''
        r'''|(?:(?<![A-Za-z0-9])(?:password|passwd|pwd)\b["'\x60][ \t]*[:=]'''
        r'''|(?<![A-Za-z0-9"'\x60])(?:password|passwd|pwd)\b[ \t]*[:=]'''
        r'''|(?<=["])(?:password|passwd|pwd)\b[ \t]*[:=](?=['\x60])'''
        r'''|(?<=['])(?:password|passwd|pwd)\b[ \t]*[:=](?=["\x60])'''
        r'''|(?<=[\x60])(?:password|passwd|pwd)\b[ \t]*[:=](?=["']))'''
        r'''(?P<l>["'\x60])[ \t]+(?![<$%{*\s])(?:(?!(?P=l)).){8,}(?P=l))''')),
    ('quoted decision words', re.compile(r'(?<!\*)\*\*(?=\S)(?:(?!\*\*).)+?:\*\*[ \t]*\\?["“”]')),
    ('Cursor agent session URL', re.compile(
        r'(?<![A-Za-z0-9.-])(?:https?://)?(?:www\.)?cursor\.com/(?:agents/bc-|background-agent\?[^\s"\'`<>)\]]*?\bbcId=bc-)'
        r'(?!00000000-0000-4000-8000-)[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b',
        re.I)),
)
HOME = re.compile(r'''/(?:Users|home)/([^/\s"'\x60>:;,()\[\]{}]+)''')
EMAIL = re.compile(r'(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@([A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?\.[A-Za-z]{2,})')
EXAMPLE_DOMAINS = {'example.com', 'example.org', 'example.net', 'example.invalid', 'users.noreply.github.com'}
CLOSEDWIZ_URL = re.compile(r'''https?://github\.com/jparker2006/ClosedWiz/[^\s"'\x60<>)\]|]+''', re.I)
CLOSEDWIZ_POINTER = re.compile(
    r'https://github\.com/jparker2006/ClosedWiz/(?:issues|pull)/[1-9][0-9]*#issuecomment-[1-9][0-9]*')
OPENWIZDEV_REPO = re.compile(r'(?<![A-Za-z0-9._-])openwizdev/([A-Za-z0-9._-]+)', re.I)
PUBLIC_OPENWIZDEV_REPOS = {
    '.github', 'driver-template', 'lakers', 'marketplace', 'openwiz',
    'todo-demo', 'wizloops', 'wizmarket', 'wizplugins', 'wizsite', 'wizskills',
}
BARE_WIZ_NAME = re.compile(r'(?<![A-Za-z0-9._/-])(Wiz[A-Z][A-Za-z0-9_-]*)(?![A-Za-z0-9_-])(#[0-9]+)?')
PUBLIC_WIZ_NAMES = PUBLIC_OPENWIZDEV_REPOS | {
    'wizbar', 'wizpro', 'wizchat', 'wizmemory', 'wizhome', 'wizdev', 'wizfleet',
    'wizskillsintegrity', 'wizskillsroute',
}
GRILL_PATH = re.compile(r'''(?<![A-Za-z0-9._-])docs/grills/[^\s"'\x60<>()\[\]{}|]*''')
PRIVATE_PATH = re.compile(r'''(?<![A-Za-z0-9._-])private/[^\s"'\x60<>()\[\]{}|]*''')
URL_SPAN = re.compile(r'''https?://[^\s"'\x60<>)\]|]+''', re.I)
MACOS_PRIVATE_SYSTEM = {'tmp', 'var', 'etc'}
PROSE_PUNCTUATION = '.,;:!?'


def is_allowed_openwizdev_repo(raw):
    name = raw.rstrip(PROSE_PUNCTUATION).lower()
    if name.endswith('.git'):
        name = name[:-4]
    if not name or name in PUBLIC_OPENWIZDEV_REPOS:
        return True
    return name in {'example', 'synthetic'} or name.startswith(('example-', 'synthetic-', 'driver-'))


def is_allowed_bare_wiz_name(name, shorthand):
    lower = name.lower()
    return lower in (PUBLIC_OPENWIZDEV_REPOS if shorthand else PUBLIC_WIZ_NAMES)


def is_macos_system_private(line, match, path):
    start = match.start()
    if start < 1 or line[start - 1] != '/':
        return False
    if start >= 2 and line[start - 2] not in ' \t"\'`(<[=:,;|':
        return False
    first = path[len('private/'):].split('/', 1)[0]
    return first in MACOS_PRIVATE_SYSTEM


def private_kinds(line):
    for kind, pattern in PATTERNS:
        if pattern.search(line):
            yield kind
    if any(name not in {'runner', 'cache', 'token', 'secret', 'someone'}
           and not name.startswith(('synthetic', 'example', '<')) for name in HOME.findall(line)):
        yield 'home folder'
    if any(m[1].lower() not in EXAMPLE_DOMAINS and not m[1].lower().endswith('.example')
           and m[0].lower() != 'noreply@github.com' for m in EMAIL.finditer(line)):
        yield 'email address'
    if any(not CLOSEDWIZ_POINTER.fullmatch(url.rstrip(PROSE_PUNCTUATION)) for url in CLOSEDWIZ_URL.findall(line)):
        yield 'non-pointer ClosedWiz URL'
    non_url = URL_SPAN.sub(' ', line)
    if (any(not is_allowed_openwizdev_repo(repo) for repo in OPENWIZDEV_REPO.findall(line))
            or any(not is_allowed_bare_wiz_name(name, shorthand)
                   for name, shorthand in BARE_WIZ_NAME.findall(non_url))):
        yield 'unlisted openwizdev repository'
    grill_paths = (path.rstrip(PROSE_PUNCTUATION) for path in GRILL_PATH.findall(line))
    if any(path != 'docs/grills/' and path.partition('#')[0] != 'docs/grills/README.md'
           for path in grill_paths):
        yield 'private grill path'
    if any(path != 'private/' and not is_macos_system_private(non_url, match, path)
           for match in PRIVATE_PATH.finditer(non_url)
           for path in (match.group(0).rstrip(PROSE_PUNCTUATION),)):
        yield 'private folder path'


def file_label(path, index):
    return path if path.isprintable() and not next(private_kinds(path), None) else f'file {index}'


def delegated_findings(tool, path, root):
    result = subprocess.run([sys.executable, '-I', '-B', tool, '--title-file', os.devnull, '--body-file', path],
                            cwd=root, capture_output=True)
    if result.returncode == 0:
        return []
    if result.returncode != 1:
        raise OSError('project privacy check could not run')
    rules = re.findall(rb'^(T[123]|READ) pr-body:([1-9][0-9]{0,8})$', result.stdout, re.M)
    return [(line.decode(), f'project privacy check {rule.decode()}') for rule, line in rules] or [
        ('1', 'project privacy check')]


def check_files(root, files):
    tool = root / 'tools/privacy-check/check.py'
    try:
        tool.lstat()
    except FileNotFoundError:
        tool = None
    count = 0
    for index, path in enumerate(files, 1):
        label = file_label(path, index)
        try:
            lines = Path(path).read_text(encoding='utf-8').splitlines()
        except (OSError, UnicodeError, ValueError):
            print(f'{label}: could not read public text')
            return 2
        findings = [(number, kind) for number, line in enumerate(lines, 1) for kind in private_kinds(line)]
        if tool is not None:
            try:
                findings.extend(delegated_findings(tool, Path(path).absolute(), root))
            except OSError:
                print(f'{label}: project privacy check could not run')
                return 2
        for line, kind in findings:
            print(f'{label}:{line}: {kind}')
        count += len(findings)
    print(f'check: refused ({count})' if count else 'check: ok')
    return int(bool(count))


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(2, 'context.py: invalid arguments\n')


def main():
    parser = Parser(description="Print a fleet role's project context or check text before a public write.")
    commands = parser.add_subparsers(dest='role', required=True)
    for role in (*ROLE_SECTIONS, 'fleet'):
        commands.add_parser(role).add_argument('--root', type=Path)
    commands.add_parser('check').add_argument('files', nargs='+')
    args = parser.parse_args()
    try:
        root = getattr(args, 'root', None)
        if root is None:
            root = Path(git(Path.cwd(), 'rev-parse', '--show-toplevel') or '.')
        root = root.absolute()
        if args.role == 'check':
            return check_files(root, args.files)
        print_role(args.role, root)
        return 0
    except (OSError, UnicodeError, ValueError):
        print('context.py: could not read project context', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
