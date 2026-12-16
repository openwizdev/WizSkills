#!/usr/bin/env python3
"""The Cursor plugin manifest, `.cursor-plugin/plugin.json` (openwizdev/OpenWiz#5977).

Applies the plugin rules of Cursor's published template validator
(github.com/cursor/plugin-template @ 46216072ac5750f782f95bb325b4d12b7c3ae9c9,
scripts/validate-template.mjs) and this repository's own: the manifest
lists only the install skill, carries no hooks, and its version equals
`.claude-plugin/plugin.json`'s. Read-only; standard library only.
"""
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path, PurePosixPath

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
CURSOR = '.cursor-plugin/plugin.json'
CLAUDE = '.claude-plugin/plugin.json'
SKILLS = ['./skills/install']
DESCRIPTION = 'Install OpenWiz'
AGENTS_LINE = 'Claude Code, Codex, Cursor or another coding agent'
# validate-template.mjs: pluginNamePattern and the manifest's path fields.
NAME = re.compile(r'[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?')
PATH_FIELDS = ('logo', 'rules', 'skills', 'agents', 'commands', 'hooks', 'mcpServers')
KEYS = {'name', 'displayName', 'version', 'description', 'author', 'homepage',
        'repository', 'license', 'keywords', 'skills'}
# Cursor's default component locations at a plugin root; any of them would
# expose more than the install skill.
DEFAULTS = ('hooks/hooks.json', 'mcp.json', 'rules', 'agents', 'commands')


def unique_object(pairs):
    seen = {}
    for key, value in pairs:
        if key in seen:
            raise ValueError(f'duplicate key "{key}"')
        seen[key] = value
    return seen


def load(root, rel, out):
    try:
        data = json.loads((root / rel).read_text(encoding='utf-8'), object_pairs_hook=unique_object)
    except FileNotFoundError:
        out.append(f'{rel}: missing')
        return None
    except (OSError, UnicodeDecodeError, ValueError) as e:
        out.append(f'{rel}: unreadable or invalid JSON ({e.__class__.__name__}: {e})')
        return None
    if not isinstance(data, dict):
        out.append(f'{rel}: not a JSON object')
        return None
    return data


def path_values(value):
    # validate-template.mjs extractPathValues: strings, arrays, or {path|file}.
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [v for item in value for v in path_values(item)]
    if isinstance(value, dict):
        return [value[k] for k in ('path', 'file') if isinstance(value.get(k), str)]
    return []


def safe_relative(value):
    # Stricter than isSafeRelativePath: no URL, no drive or root, no `..` anywhere.
    if not isinstance(value, str) or not value or '://' in value or re.match(r'[A-Za-z]:', value):
        return False
    parts = PurePosixPath(value.replace('\\', '/')).parts
    return not value.replace('\\', '/').startswith('/') and '..' not in parts


def frontmatter(text):
    # validate-template.mjs parseFrontmatter.
    text = text.replace('\r\n', '\n')
    end = text.find('\n---\n', 4)
    if not text.startswith('---\n') or end == -1:
        return None
    fields = {}
    for line in text[4:end].split('\n'):
        if line.strip() and not line.strip().startswith('#') and ':' in line:
            key, value = line.split(':', 1)
            fields[key.strip()] = value.strip()
    return fields


def validate(root):
    root = Path(root).resolve()
    out = []
    data = load(root, CURSOR, out)
    if data is None:
        return out
    name = data.get('name')
    if not isinstance(name, str) or not NAME.fullmatch(name):
        out.append(f'{CURSOR}: "name" must be lowercase alphanumerics, hyphens and periods')
    for key in ('version', 'description', 'skills'):
        if key not in data:
            out.append(f'{CURSOR}: "{key}" is required')
    for key in sorted(set(data) - KEYS):
        out.append(f'{CURSOR}: field "{key}" is not allowed (install skill only, no hooks)')
    for field in PATH_FIELDS:
        for value in path_values(data.get(field)):
            if not safe_relative(value):
                out.append(f'{CURSOR}: field "{field}" has invalid path "{value}"')
                continue
            target = (root / value).resolve()
            if not target.is_relative_to(root) or not target.exists():
                out.append(f'{CURSOR}: field "{field}" references missing path "{value}"')
            elif field == 'skills' and not (target / 'SKILL.md').is_file():
                out.append(f'{CURSOR}: skill "{value}" has no SKILL.md')
    if data.get('skills', SKILLS) != SKILLS:
        out.append(f'{CURSOR}: "skills" must be exactly {json.dumps(SKILLS)}')
    if 'description' in data and data['description'] != DESCRIPTION:
        out.append(f'{CURSOR}: "description" must be "{DESCRIPTION}"')
    if AGENTS_LINE not in (data.get('keywords') if isinstance(data.get('keywords'), list) else []):
        out.append(f'{CURSOR}: "keywords" must carry "{AGENTS_LINE}"')
    for rel in DEFAULTS:
        if (root / rel).exists():
            out.append(f'{rel}: Cursor would load it by default; only the install skill may ship')
    skills = root / 'skills'
    for path in sorted(skills.rglob('SKILL.md')) if skills.is_dir() else []:
        try:
            fields = frontmatter(path.read_text(encoding='utf-8'))
        except (OSError, UnicodeDecodeError) as e:
            out.append(f'{path.relative_to(root)}: unreadable ({e.__class__.__name__})')
            continue
        for key in ('name', 'description') if fields is not None else ():
            if not fields.get(key):
                out.append(f'{path.relative_to(root)}: missing "{key}" in frontmatter')
        if fields is None:
            out.append(f'{path.relative_to(root)}: missing YAML frontmatter')
    claude = load(root, CLAUDE, out)
    if claude is not None:
        version = data.get('version')
        if not isinstance(version, str) or version != claude.get('version'):
            out.append(f'{CURSOR}: version {version!r} differs from {CLAUDE} {claude.get("version")!r}')
    return out


def good_manifest():
    return {'name': 'openwiz', 'displayName': 'OpenWiz', 'version': '9.8.7',
            'description': DESCRIPTION, 'author': {'name': 'OpenWiz'},
            'keywords': [AGENTS_LINE], 'skills': list(SKILLS)}


class Tree(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        self.write(CLAUDE, json.dumps({'name': 'openwiz', 'version': '9.8.7'}))
        self.write('skills/install/SKILL.md', '---\nname: install\ndescription: Install it.\n---\n')
        self.manifest(good_manifest())

    def write(self, rel, text):
        (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
        (self.root / rel).write_text(text, encoding='utf-8')

    def manifest(self, data, **change):
        self.write(CURSOR, json.dumps({**data, **change}))

    def fails(self, needle):
        found = validate(self.root)
        self.assertTrue(any(needle in f for f in found), f'{needle!r} not in {found}')

    def test_good_fixture_passes(self):
        """catches: a rule that refuses a valid manifest, so the red cases below prove nothing."""
        self.assertEqual(validate(self.root), [])

    def test_unsafe_paths_fail(self):
        """catches: an absolute, `..`, drive, URL or empty path accepted in any path field."""
        for bad in ('/skills/install', '../skills/install', './skills/../../x', 'skills/../skills/install',
                    'C:\\skills\\install', '..\\x', 'https://example.com/skill', ''):
            with self.subTest(bad=bad):
                self.manifest(good_manifest(), skills=[bad])
                self.fails(f'field "skills" has invalid path "{bad}"')
        self.manifest(good_manifest(), logo={'path': '/etc/logo.svg'})
        self.fails('field "logo" has invalid path "/etc/logo.svg"')

    def test_missing_skill_fails(self):
        """catches: a listed skill that is missing, not a folder with SKILL.md, or a link out of the tree."""
        self.manifest(good_manifest(), skills=['./skills/nope'])
        self.fails('references missing path "./skills/nope"')
        self.write('skills/empty/README.md', 'x')
        self.manifest(good_manifest(), skills=['./skills/empty'])
        self.fails('skill "./skills/empty" has no SKILL.md')
        outside = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, outside)
        (outside / 'SKILL.md').write_text('---\nname: x\ndescription: x\n---\n', encoding='utf-8')
        os.symlink(outside, self.root / 'skills/escape')
        self.manifest(good_manifest(), skills=['./skills/escape'])
        self.fails('references missing path "./skills/escape"')

    def test_version_must_match_claude(self):
        """catches: a Cursor version drifting from, or kept when missing, the Claude Code manifest's."""
        for version in ('9.8.8', None, 987):
            with self.subTest(version=version):
                self.manifest(good_manifest(), version=version)
                self.fails('differs from .claude-plugin/plugin.json')
        self.manifest(good_manifest())
        (self.root / CLAUDE).unlink()
        self.fails('.claude-plugin/plugin.json: missing')

    def test_only_install_and_no_hooks(self):
        """catches: a second skill, a hooks field or a default-loaded hooks, MCP or rules file shipping."""
        self.write('skills/grill/SKILL.md', '---\nname: grill\ndescription: Grill.\n---\n')
        self.manifest(good_manifest(), skills=['./skills/install', './skills/grill'])
        self.fails('"skills" must be exactly ["./skills/install"]')
        self.manifest(good_manifest(), skills='./skills/install')
        self.fails('"skills" must be exactly')
        self.manifest(good_manifest(), hooks='./hooks/hooks.json')
        self.fails('field "hooks" is not allowed')
        self.manifest(good_manifest())
        for rel in ('hooks/hooks.json', 'mcp.json', 'rules/a.mdc'):
            with self.subTest(rel=rel):
                self.write(rel, '{}')
                self.fails(f'{rel.split("/a.")[0]}: Cursor would load it by default')

    def test_required_fields_and_copy(self):
        """catches: a missing or bad name, missing fields, or listing copy other than the ticket's."""
        for key in ('name', 'version', 'description', 'skills'):
            with self.subTest(key=key):
                data = good_manifest()
                del data[key]
                self.manifest(data)
                self.assertNotEqual(validate(self.root), [])
        self.manifest(good_manifest(), name='OpenWiz')
        self.fails('"name" must be lowercase')
        self.manifest(good_manifest(), description='OpenWiz skills')
        self.fails('"description" must be "Install OpenWiz"')
        self.manifest(good_manifest(), keywords=[])
        self.fails('"keywords" must carry')

    def test_unreadable_manifest_is_a_finding(self):
        """catches: a crash or a silent pass on a missing, broken, BOM, non-object or duplicate-key manifest."""
        cases = {'': 'invalid JSON', '{': 'invalid JSON', '[]': 'not a JSON object',
                 '\ufeff{}': 'invalid JSON', '{"version": "1.0.0", "version": "9.8.7"}': 'duplicate key'}
        for text, needle in cases.items():
            with self.subTest(text=text):
                self.write(CURSOR, text)
                self.fails(needle)
        (self.root / CURSOR).write_bytes(b'\xff\xfe')
        self.fails('UnicodeDecodeError')
        (self.root / CURSOR).unlink()
        self.assertEqual(validate(self.root), [f'{CURSOR}: missing'])

    def test_skill_frontmatter(self):
        """catches: a SKILL.md under skills/ without the name and description Cursor's validator needs."""
        self.write('skills/install/SKILL.md', '---\r\nname: install\r\ndescription: Install it.\r\n---\r\n')
        self.assertEqual(validate(self.root), [])
        self.write('skills/install/SKILL.md', '---\nname: install\n---\n')
        self.fails('skills/install/SKILL.md: missing "description" in frontmatter')
        self.write('skills/other/deep/SKILL.md', '# no front matter\n')
        self.fails('skills/other/deep/SKILL.md: missing YAML frontmatter')


class Real(unittest.TestCase):
    def test_shipped_manifest_passes_and_is_untouched(self):
        """catches: the shipped manifest missing, breaking Cursor's rules or drifting from the Claude version."""
        before = {p: hashlib.sha256(p.read_bytes()).hexdigest()
                  for p in (ROOT / CURSOR, ROOT / CLAUDE) if p.is_file()}
        self.assertEqual(validate(ROOT), [])
        self.assertEqual(before, {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in before})


if __name__ == '__main__':
    unittest.main()
