#!/usr/bin/env python3
import argparse
import datetime
import json
import os
import re
import runpy
import shutil
import stat
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUNDLE = 'wizskills'
BUMPS = ('patch', 'minor', 'major')
NAME = r'[a-z0-9]+(?:-[a-z0-9]+)*'
RELEASE_LINE = re.compile(rf'(?:"({NAME})"|\'({NAME})\'|({NAME})): (\S+)')
VERSION_LINE = re.compile(r"""( *)version: +(["']?)([^"'\s]+)\2 *""")
PLAIN = re.compile(r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)')
SHAPE = 'opens with `---`, one `"<skill>": patch|minor|major` line each, then `---` and a summary'
CHANGESETS = 'node_modules/@changesets/cli/bin.js'
IGNORED = ('AGENTS.md', 'CLAUDE.md', 'GEMINI.md')
IGNORED_WHY = 'is a name Changesets ignores: rename it (see .changeset/README.md)'
FIRST = '0.2.0'
BRIEF = 'skills/launch-fleet/scripts/brief.py'
PLUGIN = '.claude-plugin/plugin.json'
STAMP = re.compile(r"(?m)^(WIZSKILLS_VERSION = ')([^']+)(')$")
RELEASE_STAGE = '.wizskills-release'


class Unusable(Exception):
    pass


def git(*args):
    p = subprocess.run(['git', *args], cwd=ROOT, capture_output=True)
    if p.returncode:
        raise Unusable(f'git {" ".join(args)} failed')
    return p.stdout.decode('utf-8')


class Anything:
    def __contains__(self, _):
        return True


def parse_note(text, skills, gone=()):
    lines = text.split('\n')
    if lines[0] != '---' or '---' not in lines[1:]:
        raise ValueError(SHAPE)
    end = lines.index('---', 1)
    releases, dropped = {}, set()
    for line in lines[1:end]:
        m = RELEASE_LINE.fullmatch(line)
        if not m:
            raise ValueError(SHAPE)
        name, bump = m.group(1) or m.group(2) or m.group(3), m.group(4)
        if bump not in BUMPS:
            raise ValueError('a bump is patch, minor or major')
        if name in releases or name in dropped:
            raise ValueError(f'names `{name}` twice')
        if name != BUNDLE and name not in skills:
            if name not in gone:
                raise ValueError(f'`{name}` is not a skill or `{BUNDLE}`')
            dropped.add(name)
            continue
        releases[name] = bump
    if not releases and not dropped:
        raise ValueError(f'names no skill and no `{BUNDLE}`')
    summary = '\n'.join(lines[end + 1:]).strip()
    if not summary:
        raise ValueError('has no summary')
    return releases, summary


def note_kind(rel):
    parts = rel.split('/')
    if len(parts) != 2 or parts[0] != '.changeset' or not parts[1].endswith('.md') or parts[1] == 'README.md':
        return None
    name = parts[1]
    if name.startswith('.') or name.lower() == 'readme.md' or name in IGNORED:
        return 'ignored'
    return 'note'


def without_version(text):
    lines = text.split('\n')
    field = version_field(lines)
    if field:
        del lines[field[0]]
    return '\n'.join(lines)


def tree_skills(ref):
    return {p.split('/')[1] for p in git('ls-tree', '-r', '--name-only', ref, '--', 'skills/').splitlines()
            if p.count('/') == 2 and p.endswith('/SKILL.md')}


def tree_mode(ref, rel):
    line = git('ls-tree', ref, '--', rel).splitlines()
    return line[0].split(' ', 1)[0] if line else ''


def blobs(ref):
    out = {}
    for line in git('ls-tree', '-z', ref, '--', '.changeset/').split('\0'):
        if line:
            meta, path = line.split('\t', 1)
            out[path] = meta.split()[2]
    return out


def git_show(ref, rel):
    p = subprocess.run(['git', 'show', f'{ref}:{rel}'], cwd=ROOT, capture_output=True)
    if p.returncode:
        return None
    try:
        return p.stdout.decode('utf-8')
    except UnicodeDecodeError:
        return None


def plugin_version_at(ref):
    text = git_show(ref, PLUGIN)
    if text is None:
        return None
    try:
        version = json.loads(text).get('version')
    except (ValueError, AttributeError):
        return None
    return version if isinstance(version, str) and PLAIN.fullmatch(version) else None


def brief_stamp_release(merge_base):
    old_plugin, new_plugin = plugin_version_at(merge_base), plugin_version_at('HEAD')
    if not old_plugin or not new_plugin:
        return False
    if tuple(map(int, new_plugin.split('.'))) <= tuple(map(int, old_plugin.split('.'))):
        return False
    old_brief, new_brief = git_show(merge_base, BRIEF), git_show('HEAD', BRIEF)
    if old_brief is None or new_brief is None:
        return False
    old_match, new_match = STAMP.search(old_brief), STAMP.search(new_brief)
    if not old_match or not new_match or new_match.group(2) != new_plugin:
        return False
    if tree_mode(merge_base, BRIEF) != tree_mode('HEAD', BRIEF):
        return False
    return STAMP.sub(lambda m: m.group(1) + new_plugin + m.group(3), old_brief, count=1) == new_brief


def check(base):
    merge_base = git('merge-base', base, 'HEAD').strip()
    head_skills = tree_skills('HEAD')
    before = set(git('ls-tree', '-r', '--name-only', merge_base, '--', 'skills/').splitlines())
    diff = git('diff', '--name-only', '--no-renames', '-z', merge_base, 'HEAD', '--', 'skills/')
    changed = set()
    for rel in filter(None, diff.split('\0')):
        parts = rel.split('/')
        if len(parts) < 3:
            continue
        name = parts[1]
        if rel == f'skills/{name}/SKILL.md' and name in head_skills and rel in before:
            same_text = without_version(git('show', f'{merge_base}:{rel}')) == without_version(
                git('show', f'HEAD:{rel}'))
            if same_text and tree_mode(merge_base, rel) == tree_mode('HEAD', rel):
                continue
        if rel == BRIEF and name in head_skills and rel in before and brief_stamp_release(merge_base):
            continue
        changed.add(name)
    refusals, named = [], set()
    added = {p for p in git('diff', '--name-only', '--no-renames', '--diff-filter=A', '-z', merge_base, 'HEAD',
                            '--', '.changeset/').split('\0') if note_kind(p)}
    older = blobs(merge_base)
    for rel, blob in sorted(blobs('HEAD').items()):
        kind = note_kind(rel)
        if kind == 'ignored':
            refusals.append(f'{rel} {IGNORED_WHY}')
            continue
        if kind is None:
            continue
        gone = Anything() if older.get(rel) == blob else ()
        try:
            releases, _ = parse_note(git('show', f'HEAD:{rel}'), head_skills, gone)
        except ValueError as why:
            refusals.append(f'{rel} {why}')
            continue
        if rel in added:
            named.update(releases)
    for name in sorted(changed):
        if name in head_skills and name not in named:
            refusals.append(f'`{name}` changed but no new changeset names it: '
                            'add one under .changeset/ (see .changeset/README.md)')
        elif name not in head_skills and BUNDLE not in named:
            refusals.append(f'`{name}` was removed but no new changeset names `{BUNDLE}`')
    for line in refusals:
        print(f'changeset check: {line}')
    if refusals:
        print('changeset check: fail')
        return 1
    print(f'changeset check: pass ({", ".join(sorted(changed)) or "no skill changed"})')
    return 0


def version_field(lines):
    end = lines.index('---', 1) if lines[:1] == ['---'] and '---' in lines[1:] else 0
    found = []
    metadata = False
    for i in range(1, end):
        line = lines[i]
        if not line.startswith(' '):
            metadata = line == 'metadata:'
        if line.lstrip().startswith('version:'):
            match = VERSION_LINE.fullmatch(line)
            if not match or (match[1] and not (metadata and match[1] == '  ')):
                return None
            found.append((i, match))
    return found[0] if len(found) == 1 else None


def version_source(path):
    lines = path.read_text(encoding='utf-8').split('\n')
    field = version_field(lines)
    if not field:
        raise Unusable(f'{path.relative_to(ROOT).as_posix()} has no valid `version:`: run check/run.py')
    return lines, *field


def skill_version(path):
    _, _, match = version_source(path)
    return match[3]


def stamped_brief(version):
    path = ROOT / BRIEF
    if not path.is_file():
        return None
    text = path.read_text(encoding='utf-8')
    match = STAMP.search(text)
    if match is None:
        raise Unusable(f'{BRIEF} has no WIZSKILLS_VERSION stamp')
    if match.group(2) == version:
        return None
    return path, STAMP.sub(lambda found: found.group(1) + version + found.group(3), text, count=1)


def bumped(version, bump):
    m = PLAIN.fullmatch(version)
    if not m:
        raise Unusable(f'the plugin version {version} is not a plain X.Y.Z')
    x, y, z = map(int, m.groups())
    if bump is None:
        return x, y
    return {'major': f'{x + 1}.0.0', 'minor': f'{x}.{y + 1}.0', 'patch': f'{x}.{y}.{z + 1}'}[bump]


def bundle_bump(skill_bumps, explicit, added, removed):
    reasons = {b: [] for b in BUMPS}
    if explicit:
        reasons[explicit].append(f'`{BUNDLE}`: {explicit} in a changeset')
    if 'major' in skill_bumps.values():
        reasons['major'].append("a skill's major bump")
    if added:
        reasons['minor'].append('skills added: ' + ', '.join(added))
    if removed:
        reasons['minor'].append('skills removed: ' + ', '.join(removed))
    if len(skill_bumps) > 3:
        reasons['minor'].append(f'{len(skill_bumps)} skills changed')
    if 'minor' in skill_bumps.values():
        reasons['minor'].append("a skill's minor bump")
    if skill_bumps and set(skill_bumps.values()) == {'patch'}:
        n = len(skill_bumps)
        reasons['patch'].append(f'{n} skill{"s" if n != 1 else ""} changed, all patch')
    for bump in reversed(BUMPS):
        if reasons[bump]:
            return bump, '; '.join(reasons[bump])
    raise AssertionError('a pending changeset always names something')


def note_section(notes, versions):
    lines = []
    for _name, text in notes:
        releases, summary = parse_note(text, Anything())
        summary = ' '.join(summary.split())
        skills = sorted(name for name in releases if name != BUNDLE)
        if skills:
            listed = ', '.join(f'`{name}` {versions[name]}' for name in skills)
            lines.append(f'- {listed}: {summary}')
        else:
            lines.append(f'- {summary}')
    return lines


def market_body(previous, version):
    path = ROOT / '.claude-plugin/marketplace.json'
    if not os.path.lexists(path):
        return None, None
    checker = runpy.run_path(str(Path(__file__).with_name('run.py')))
    out = checker['Findings']()
    market = checker['marketplace'](ROOT, previous, out)
    if out:
        return f'{out[0][1]}: {out[0][3]}', None
    entry = market['plugins'][0]
    if 'version' not in entry:
        return None, None
    entry['version'] = version
    return None, json.dumps(market, indent=2, ensure_ascii=False) + '\n'


def rewritten_skill(path, version):
    lines, index, match = version_source(path)
    start, end = match.span(3)
    lines[index] = lines[index][:start] + version + lines[index][end:]
    return '\n'.join(lines)


@contextmanager
def release_stage(write):
    stage = ROOT / RELEASE_STAGE
    pending = (f'{RELEASE_STAGE} already exists: wait for the running release. After an interruption, '
               f'if {RELEASE_STAGE}/applying exists, restore the remaining originals from {RELEASE_STAGE}/before. '
               f'Then remove {RELEASE_STAGE} and retry.')
    if not write:
        if os.path.lexists(stage):
            raise Unusable(pending)
        yield None
        return
    try:
        stage.mkdir(mode=0o700)
    except FileExistsError:
        raise Unusable(pending) from None
    except OSError as why:
        raise Unusable(f'cannot create release staging ({why.__class__.__name__})') from why
    try:
        yield stage
    finally:
        if not (stage / 'applying').exists():
            try:
                shutil.rmtree(stage)
            except OSError as why:
                raise Unusable(f'release files are settled but {RELEASE_STAGE} could not be removed') from why


def apply_release(pairs, stage):
    applying = stage / 'applying'
    staged = []
    try:
        for path, new in pairs:
            mode = path.lstat().st_mode
            if not stat.S_ISREG(mode):
                raise OSError('release destination is not a regular file')
            relative = path.relative_to(ROOT)
            before = stage / 'before' / relative
            before.parent.mkdir(parents=True, exist_ok=True)
            os.link(path, before)
            after = None
            if new is not None:
                if not (mode & 0o222 and os.access(path, os.W_OK)):
                    raise PermissionError('release destination is not writable')
                after = stage / 'after' / relative
                after.parent.mkdir(parents=True, exist_ok=True)
                after.write_text(new, encoding='utf-8')
                after.chmod(stat.S_IMODE(mode))
            staged.append((path, before, after))
        applying.touch()
    except (OSError, KeyboardInterrupt) as why:
        raise Unusable('could not prepare release files; no release files were changed '
                       f'({why.__class__.__name__})') from why
    attempted = []
    try:
        for path, before, after in staged:
            attempted.append((path, before))
            if after is None:
                path.unlink()
            else:
                os.replace(after, path)
    except (OSError, KeyboardInterrupt) as why:
        try:
            for path, before in reversed(attempted):
                os.replace(before, path)
        except (OSError, KeyboardInterrupt) as rollback:
            raise Unusable(f'release rollback could not finish ({rollback.__class__.__name__}); '
                           f'restore the remaining originals from {RELEASE_STAGE}/before before retrying') from rollback
        applying.unlink()
        raise Unusable(f'a release write failed; the previous files were restored ({why.__class__.__name__})') from why
    applying.unlink()


def plan(names, versions, plugin_version, notes):
    if not (ROOT / CHANGESETS).is_file():
        raise Unusable('Changesets is not installed: run `npm ci` at the repository root')
    with tempfile.TemporaryDirectory(prefix='wizskills-release-') as tmp:
        work = Path(tmp)
        packages = {n: work / 'skills' / n for n in names}
        packages[BUNDLE] = work / 'release-bundle'
        for name, folder in packages.items():
            folder.mkdir(parents=True)
            version = plugin_version if name == BUNDLE else versions[name]
            (folder / 'package.json').write_text(json.dumps({'name': name, 'version': version, 'private': True}))
        (work / 'package.json').write_text(json.dumps(
            {'name': 'wizskills-release-plan', 'private': True, 'workspaces': ['skills/*', 'release-bundle']}))
        (work / 'package-lock.json').write_text(json.dumps({'lockfileVersion': 3, 'packages': {}}))
        (work / '.changeset').mkdir()
        shutil.copy(ROOT / '.changeset/config.json', work / '.changeset/config.json')
        for name, text in notes:
            (work / '.changeset' / name).write_text(text, encoding='utf-8')
        (work / 'node_modules').symlink_to(ROOT / 'node_modules')
        env = {k: v for k, v in os.environ.items() if k not in ('GH_TOKEN', 'GITHUB_TOKEN')}
        p = subprocess.run(['node', str(work / CHANGESETS), 'version'], cwd=work, capture_output=True,
                           text=True, env={**env, 'CI': '1'})
        if p.returncode:
            raise Unusable('Changesets refused the pending changesets: ' + ' '.join(p.stderr.split()[-12:]))
        left = sorted(name for name, _ in notes if (work / '.changeset' / name).exists())
        if left:
            raise Unusable('Changesets did not process ' + ', '.join(f'.changeset/{n}' for n in left)
                           + ': nothing written')
        new = {}
        for name, folder in packages.items():
            version = json.loads((folder / 'package.json').read_text())['version']
            if name != BUNDLE and version != versions[name]:
                new[name] = version
        return new


def older_skills(path, text):
    rel = f'.changeset/{path.name}'
    commit = git('log', '-1', '--format=%H', 'HEAD', '--', rel).strip()
    if not commit:
        return set()
    p = subprocess.run(['git', 'show', f'HEAD:{rel}'], cwd=ROOT, capture_output=True)
    if p.returncode or p.stdout.decode('utf-8', 'replace') != text:
        return set()
    return tree_skills(commit)


def release(since, date, stage, first=False):
    names = sorted(e.name for e in (ROOT / 'skills').iterdir() if (e / 'SKILL.md').is_file())
    if BUNDLE in names:
        raise Unusable(f'a skill may not be named `{BUNDLE}`, the bundle')
    files = sorted(p for p in (ROOT / '.changeset').iterdir() if p.is_file())
    kinds = {p: note_kind(f'.changeset/{p.name}') for p in files}
    note_files = [p for p in files if kinds[p] == 'note']
    refused = [f'release: .changeset/{p.name} {IGNORED_WHY}' for p in files if kinds[p] == 'ignored']
    if not note_files and not refused:
        print('release: nothing pending')
        return 0
    if since is None:
        since = git('describe', '--tags', '--abbrev=0', '--match', 'v*', 'HEAD').strip()
    before = tree_skills(since)
    skill_bumps, explicit, notes = {}, None, []
    for path in note_files:
        text = path.read_text(encoding='utf-8')
        try:
            releases, summary = parse_note(text, set(names), older_skills(path, text))
        except ValueError as why:
            refused.append(f'release: .changeset/{path.name} {why}')
            continue
        if not releases:
            releases = {BUNDLE: 'patch'}
        for name, bump in releases.items():
            if name == BUNDLE:
                explicit = max(explicit or bump, bump, key=BUMPS.index)
            else:
                skill_bumps[name] = max(skill_bumps.get(name, bump), bump, key=BUMPS.index)
        lines = ['---', *(f'"{n}": {b}' for n, b in releases.items()), '---', '', summary, '']
        notes.append((path.name, '\n'.join(lines)))
    if refused:
        print('\n'.join(refused))
        return 1
    added, removed = sorted(set(names) - before), sorted(before - set(names))
    versions = {n: skill_version(ROOT / 'skills' / n / 'SKILL.md') for n in names}
    plugin_path = ROOT / '.claude-plugin/plugin.json'
    plugin_data = json.loads(plugin_path.read_text(encoding='utf-8'))
    due = bumped(plugin_data['version'], None) < (0, 2)
    if first and not due:
        print(f'release: --first cuts the first bundle once; {BUNDLE} is already {plugin_data["version"]}')
        return 1
    if due and not first:
        print(f'release: the first bundle is {FIRST} with every skill at {FIRST}: run `release --first`')
        return 1
    if first:
        off = [f'`{n}` is {versions[n]}' for n in names if versions[n] != FIRST]
        if off:
            print(f'release: --first needs every skill at {FIRST}: ' + ', '.join(off))
            return 1
        bump, why, version = 'first bundle', f'the first bundle, every skill at {FIRST}', FIRST
    else:
        bump, why = bundle_bump(skill_bumps, explicit, added, removed)
        version = bumped(plugin_data['version'], bump)
    new = plan(names, versions, plugin_data['version'], notes)
    if first:
        new = {}
    display = {**versions, **new}
    section = [f'## {version} - {date}', '']
    section += [f'- Skills added: {", ".join(f"`{n}`" for n in added)}.'] if added else []
    section += [f'- Skills removed: {", ".join(f"`{n}`" for n in removed)}.'] if removed else []
    section += note_section(notes, display)
    print(f'release: {BUNDLE} {plugin_data["version"]} -> {version} ({bump})')
    print(f'why: {why}')
    for n in sorted(new):
        print(f'skill {n}: {versions[n]} -> {new[n]} ({skill_bumps[n]})')
    if stage is None:
        print('dry run: nothing written')
        print('\n' + '\n'.join(section))
        return 0
    changelog_path = ROOT / 'CHANGELOG.md'
    changelog = changelog_path.read_text(encoding='utf-8')
    header = '# Changelog\n\n'
    if not changelog.startswith(header):
        raise Unusable('CHANGELOG.md does not open with `# Changelog` and a blank line')
    problem, market = market_body(plugin_data['version'], version)
    if problem:
        print(f'release: {problem}')
        return 1
    pairs = [(ROOT / 'skills' / n / 'SKILL.md', rewritten_skill(ROOT / 'skills' / n / 'SKILL.md', new[n]))
             for n in sorted(new)]
    plugin_data['version'] = version
    pairs.append((plugin_path, json.dumps(plugin_data, indent=2, ensure_ascii=False) + '\n'))
    brief_pair = stamped_brief(version)
    if brief_pair is not None:
        pairs.append(brief_pair)
    if market is not None:
        pairs.append((ROOT / '.claude-plugin/marketplace.json', market))
    pairs.append((changelog_path, header + '\n'.join(section) + '\n\n' + changelog[len(header):]))
    pairs.extend((path, None) for path in note_files)
    apply_release(pairs, stage)
    print('\n' + '\n'.join(section))
    s, c = len(new), len(note_files)
    print(f'written: {s} skill{"s" if s != 1 else ""}, plugin.json, CHANGELOG.md; '
          f'{c} changeset{"s" if c != 1 else ""} consumed')
    return 0


def valid_date(text):
    try:
        return bool(re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', text)) and bool(datetime.date.fromisoformat(text))
    except ValueError:
        return False


def main(argv):
    parser = argparse.ArgumentParser(prog='check/changesets.py')
    sub = parser.add_subparsers(dest='command', required=True)
    gate = sub.add_parser('check')
    gate.add_argument('--base', required=True)
    rel = sub.add_parser('release')
    rel.add_argument('--since')
    rel.add_argument('--date', default=datetime.datetime.now(datetime.timezone.utc).date().isoformat())
    rel.add_argument('--write', action='store_true')
    rel.add_argument('--first', action='store_true')
    args = parser.parse_args(argv)
    if args.command == 'release' and not valid_date(args.date):
        print('changesets: --date is YYYY-MM-DD', file=sys.stderr)
        return 2
    try:
        if args.command == 'check':
            return check(args.base)
        with release_stage(args.write) as stage:
            return release(args.since, args.date, stage, args.first)
    except Unusable as why:
        print(f'changesets: {why}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
