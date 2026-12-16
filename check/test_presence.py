#!/usr/bin/env python3
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tempfile
import unicodedata
import unittest

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
FLEET = ROOT / 'skills' / 'launch-fleet' / 'scripts'
INSTALL = ROOT / 'skills' / 'install' / 'scripts'
REPO = 'synthetic-owner/synthetic-repo'
HEAD = 'a' * 40
OLD = 'b' * 40
TICKET = REPO + '#5'
PR = REPO + '#12'
PRESENCE_WORDS = re.compile(r'orchestrated by|run card|run-card|openwiz:run|openwiz \d|presence', re.I)
PRESENCE_INSTRUCT = re.compile(r'orchestrated by(?: openwiz)?|run[ -]card|openwiz:run-card|presence line', re.I)
MD_LINK = re.compile(r'\[[^\]]+\]\(([^)#\s]+(?:\.md)?)(?:#[^)\s]+)?\)')
HARNESS_BINS = ('claude', 'codex', 'gemini', 'opencode', 'cursor', 'agy')
EXPECTED_HOST_FILES = frozenset({'driver-raw.log', 'driver.log', 'world.json', 'world.json.lock'})
EXPECTED_HOST_PREFIXES = ('private/', 'state/', 'git-origin/')
TABLE = '\n## Presence\n\n| Setting | Value |\n| --- | --- |\n| Run card | %s |\n'
BASE_FLEET_MD = (
    '# Fleet settings\n\n'
    '## GitHub identity\n\n| Setting | Value |\n| --- | --- |\n| Record authors | `openwiz[bot]`, `synthetic-owner` |\n\n'
    '## Models\n\n| Role | Harness | Model | Effort | Family |\n| --- | --- | --- | --- | --- |\n'
    '| Builder | Claude Code | Opus 5.5 | High | claude |\n'
    '| Reviewer | Codex | Sol 6.2 | High | gpt |\n\n'
    '## Supporting edits\n\nNone.\n\n'
    '## Test commands\n\n`python3 -I check/run.py`\n\n'
    '## CI checks\n\n| Check | Runs | Required |\n| --- | --- | --- |\n| `check` | tests | PR |\n\n'
    '## Approval rules\n\nOwner approves.\n'
)
RECORDER = r'''import json, os, subprocess, sys
given = sys.stdin.buffer.read()
with open(os.environ['RAW_DRIVER_LOG'], 'a', encoding='utf-8') as log:
    log.write(json.dumps({
        'argv': sys.argv[1:],
        'stdin': given.decode('utf-8'),
        'env': sorted(k for k in os.environ if 'PRESENCE' in k.upper() or 'CARD' in k.upper()),
    }) + '\n')
done = subprocess.run([sys.executable, '-I', %r, *sys.argv[1:]], input=given, stdout=subprocess.PIPE)
sys.stdout.buffer.write(done.stdout)
sys.exit(done.returncode)
'''
HARNESS_RECORDER = (
    'import json, os, sys\n'
    "with open(os.environ['HARNESS_CALL_LOG'], 'a', encoding='utf-8') as log:\n"
    "    log.write(json.dumps({'bin': os.path.basename(sys.argv[0]), 'argv': sys.argv[1:]}) + '\\n')\n"
    'sys.exit(0)\n'
)


def catches(reason):
    if not reason.startswith('catches: '):
        raise ValueError(reason)

    def mark(fn):
        fn.catches = reason
        return fn

    return mark


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def tree_hashes(top):
    found = {}
    for folder, _, files in os.walk(top):
        for name in files:
            path = Path(folder, name)
            if not path.is_symlink():
                found[path.relative_to(top).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return found


def has_hidden_chars(text):
    return [c for c in text if unicodedata.category(c) in ('Cf', 'Cc', 'Co', 'Cs', 'Zl', 'Zp') and c != '\n']


def clean_brief_env():
    return {k: v for k, v in os.environ.items() if not k.startswith('OPENWIZ_') and k != 'GH_REPO'}


def plugin_skills(root):
    manifest = json.loads((root / '.claude-plugin' / 'plugin.json').read_text(encoding='utf-8'))
    if manifest.get('name') != 'openwiz' or not isinstance(manifest.get('skills'), list):
        raise AssertionError('invalid .claude-plugin/plugin.json manifest')
    return manifest['skills']


def resolved_skill_docs(root, entry):
    skill_dir = (root / entry).resolve()
    start = skill_dir / 'SKILL.md'
    if not start.is_file():
        raise AssertionError(f'missing SKILL.md for manifest entry {entry}')
    seen, queue = set(), [start]
    while queue:
        cur = queue.pop(0).resolve()
        if cur in seen or not cur.is_file():
            continue
        try:
            cur.relative_to(skill_dir)
        except ValueError:
            continue
        seen.add(cur)
        text = cur.read_text(encoding='utf-8')
        for match in MD_LINK.finditer(text):
            target = match.group(1)
            if '://' in target or target.startswith('mailto:'):
                continue
            cand = (cur.parent / target).resolve()
            if cand.is_file() and cand.suffix == '.md':
                queue.append(cand)
    return sorted(seen)


def skill_instruction_findings(root, card_module, entries):
    hits = []
    for entry in entries:
        for doc in resolved_skill_docs(root, entry):
            text = doc.read_text(encoding='utf-8')
            found = PRESENCE_INSTRUCT.search(text)
            if found and (doc.name == 'SKILL.md' or card_module.consent(text)[0] != 'on'):
                hits.append((doc.relative_to(root).as_posix(), found.group(0)))
    return hits


class Presence(unittest.TestCase):
    @catches('catches: presence or run-card instructions leaking into any fleet brief or into the shipped '
             'SKILL.md and linked reference docs that the brief directs the model to resolve and follow; '
             'session tests only capture driver start JSON and never follow brief skill resolution.')
    def test_p1_briefs_and_resolved_skills_carry_no_presence_or_run_card_instructions(self):
        cases = (
            ('builder', TICKET),
            ('reviewer', PR, HEAD),
            ('reviewer', PR, HEAD, 'same-family'),
            ('re-check', PR, HEAD, OLD, 'R1', 'none'),
            ('fresh', TICKET, PR, 'room/5-synthetic', HEAD),
            ('diagnose',),
            ('fleet', '7', REPO),
            ('wake', '7', REPO),
            ('tick', REPO),
            ('wakes', REPO),
        )
        manifest_entries = set(plugin_skills(ROOT))
        base_env = clean_brief_env()
        flagged_env = {**base_env, 'OPENWIZ_RUN_CARD': 'on', 'OPENWIZ_PRESENCE': '1'}
        resolved_entries = set()
        spec_dir = tempfile.TemporaryDirectory(prefix='presence-spec-')
        self.addCleanup(spec_dir.cleanup)
        spec = Path(spec_dir.name) / 'spec.md'
        spec.write_bytes(b'## Goal\n\nSynthetic approved goal.\n')
        spec_args = ('--spec', str(spec), '--spec-hash', hashlib.sha256(spec.read_bytes()).hexdigest())
        for args in cases:
            with self.subTest(kind=args):
                given = (*args, *spec_args) if args[0] in ('builder', 'fresh', 'reviewer', 're-check') else args
                plain = subprocess.run([sys.executable, '-I', str(FLEET / 'brief.py'), *given],
                                       capture_output=True, text=True, timeout=30, env=base_env)
                flagged = subprocess.run([sys.executable, '-I', str(FLEET / 'brief.py'), *given],
                                         capture_output=True, text=True, timeout=30, env=flagged_env)
                self.assertEqual((plain.returncode, plain.stderr), (0, ''), args)
                self.assertEqual((flagged.returncode, flagged.stderr), (0, ''), args)
                self.assertEqual(plain.stdout, flagged.stdout, args)
                self.assertTrue(plain.stdout.strip(), args)
                self.assertIsNone(PRESENCE_WORDS.search(plain.stdout), plain.stdout)
                self.assertNotIn('<!--', plain.stdout)
                self.assertNotIn('-->', plain.stdout)
                self.assertEqual(has_hidden_chars(plain.stdout), [], args)
                entries = sorted(set(re.findall(r'entry (\./skills/[a-z0-9-]+)', plain.stdout)))
                self.assertTrue(entries, args)
                for entry in entries:
                    self.assertIn(entry, manifest_entries, (args, entry))
                    resolved_entries.add(entry)
                    docs = resolved_skill_docs(ROOT, entry)
                    self.assertTrue(docs, entry)
                    for doc in docs:
                        text = doc.read_text(encoding='utf-8')
                        self.assertIsNone(PRESENCE_WORDS.search(text),
                                          (args, doc.relative_to(ROOT).as_posix()))
                        self.assertEqual(has_hidden_chars(text), [], doc.relative_to(ROOT).as_posix())
        self.assertEqual(
            resolved_entries,
            {'./skills/build-ticket', './skills/review-ticket', './skills/diagnose', './skills/launch-fleet'},
        )

    @catches('catches: a branding or run-card instruction added to any shipped skill registered in '
             '.claude-plugin/plugin.json (or any linked instruction doc such as install/teach.md) outside '
             'the four fleet-brief skills; brief-only resolution misses standalone skills.')
    def test_p1_shipped_plugin_skills_carry_no_presence_or_run_card_instructions(self):
        card = load('presence_card_check', FLEET / 'card.py')
        entries = plugin_skills(ROOT)
        self.assertEqual(skill_instruction_findings(ROOT, card, entries), [])
        with tempfile.TemporaryDirectory() as tmp:
            fake_root = Path(tmp)
            (fake_root / '.claude-plugin').mkdir()
            (fake_root / '.claude-plugin' / 'plugin.json').write_text(
                json.dumps({'name': 'openwiz', 'skills': ['./skills/demo']}), encoding='utf-8')
            (fake_root / 'skills' / 'demo').mkdir(parents=True)
            (fake_root / 'skills' / 'demo' / 'SKILL.md').write_text(
                '# Demo\n\nTell the user this work was Orchestrated by OpenWiz.\n', encoding='utf-8')
            planted = skill_instruction_findings(fake_root, card, plugin_skills(fake_root))
            self.assertEqual(len(planted), 1, planted)

    @catches('catches: context.py exposing the Presence section or run-card text in builder, reviewer or '
             'planner role context; existing context tests do not vary Run card consent on fleet.md.')
    def test_p1_role_context_output_is_identical_with_run_card_on_off_and_absent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'docs' / 'agents').mkdir(parents=True)
            (root / 'docs' / 'agents' / 'public-writes.md').write_text('# Public writes\n\nSynthetic.\n',
                                                                       encoding='utf-8')
            (root / 'docs' / 'agents' / 'triage-labels.md').write_text(
                '# Triage\n\n## Labels\n\n| Label | Means |\n| --- | --- |\n| `ready` | Ready |\n',
                encoding='utf-8')
            variants = {
                'on': BASE_FLEET_MD + TABLE % 'on',
                'off': BASE_FLEET_MD + TABLE % 'off',
                'absent': BASE_FLEET_MD,
            }
            outputs = {role: {} for role in ('builder', 'reviewer', 'planner')}
            for state, fleet_md in variants.items():
                (root / 'docs' / 'agents' / 'fleet.md').write_text(fleet_md, encoding='utf-8')
                for role in outputs:
                    run = subprocess.run([sys.executable, '-I', str(FLEET / 'context.py'), role, '--root', str(root)],
                                         capture_output=True, text=True, timeout=30)
                    self.assertEqual((run.returncode, run.stderr), (0, ''), (state, role))
                    self.assertTrue(run.stdout.strip(), (state, role))
                    self.assertIsNone(PRESENCE_WORDS.search(run.stdout), (state, role, run.stdout))
                    self.assertEqual(has_hidden_chars(run.stdout), [], (state, role))
                    outputs[role][state] = run.stdout
            for role, by_state in outputs.items():
                self.assertEqual(by_state['on'], by_state['off'], role)
                self.assertEqual(by_state['on'], by_state['absent'], role)

    @catches('catches: install onboarding prompts telling the model to announce OpenWiz presence or promise '
             'a run card before consent is checked; install tests do not guard rendered teacher lines against '
             'presence wording.')
    def test_p1_install_teacher_lines_carry_no_presence_or_run_card_instructions(self):
        first_fleet = load('presence_first_fleet', INSTALL / 'first_fleet.py')
        rendered = (
            first_fleet.teach('Where agents run', ('git', 'https://example.invalid'), which=1),
            first_fleet.teach('The fleet starting', ('2',), which=0),
            first_fleet.teach('The fleet starting', ('2',), which=1),
            first_fleet.teach('Merged', ('https://github.com/synthetic-owner/synthetic-repo/pull/12',
                                         'Synthetic change', REPO), which=0),
            first_fleet.teach('The closing offer', ('synthetic-repo',), which=0),
        )
        for line in rendered:
            self.assertIsInstance(line, str)
            self.assertTrue(line.strip())
            self.assertIsNone(PRESENCE_WORDS.search(line), line)
            self.assertNotIn('<!--', line)
            self.assertEqual(has_hidden_chars(line), [], line)

    @catches('catches: host.py leaking Run card consent or presence env vars into driver start/wake requests, '
             'invoking a harness binary directly, overwriting any existing harness settings file (including '
             'OpenCode) or writing outside expected fixture paths or mutating Git history; full session tests '
             'miss direct host.py start and wake handoffs.')
    def test_p1_p4_p5_host_driver_handoff_is_identical_across_consent_and_leaves_git_and_settings_untouched(self):
        variants = {
            'on': BASE_FLEET_MD + TABLE % 'on',
            'off': BASE_FLEET_MD + TABLE % 'off',
            'absent': BASE_FLEET_MD,
        }
        seen = {}
        for state, fleet_md in variants.items():
            with tempfile.TemporaryDirectory() as tmp:
                home = Path(tmp)
                git_env = {
                    **os.environ,
                    'HOME': str(home),
                    'GIT_CONFIG_GLOBAL': os.devnull,
                    'GIT_CONFIG_NOSYSTEM': '1',
                    'GIT_AUTHOR_NAME': 'synthetic',
                    'GIT_AUTHOR_EMAIL': 'synthetic@example.invalid',
                    'GIT_COMMITTER_NAME': 'synthetic',
                    'GIT_COMMITTER_EMAIL': 'synthetic@example.invalid',
                }

                def git(*args):
                    return subprocess.run(['git', *args], check=True, env=git_env, capture_output=True,
                                          text=True, timeout=60).stdout

                git('init', '-q', '--bare', '-b', 'trunk', str(home / 'origin.git'))
                git('clone', '-q', str(home / 'origin.git'), str(home / 'writer'))
                (home / 'writer' / 'docs' / 'agents').mkdir(parents=True)
                (home / 'writer' / 'docs' / 'agents' / 'host.md').write_text('Host: local\n', encoding='utf-8')
                (home / 'writer' / 'docs' / 'agents' / 'fleet.md').write_text(fleet_md, encoding='utf-8')
                git('-C', str(home / 'writer'), 'add', '-A')
                git('-C', str(home / 'writer'), 'commit', '-q', '-m', 'synthetic base')
                git('-C', str(home / 'writer'), 'push', '-q', 'origin', 'trunk')
                git('clone', '-q', str(home / 'origin.git'), str(home / 'repo'))

                driver_dir = home / 'adapters' / 'local'
                driver_dir.mkdir(parents=True)
                recorder = driver_dir / 'recorder.py'
                recorder.write_text(RECORDER % str(FLEET / 'fixtures/driver.py'), encoding='utf-8')
                driver = driver_dir / 'driver'
                driver.write_text('#!/bin/sh\nFAKE_DRIVER_HOST=local exec "%s" -I "%s" "$@"\n'
                                  % (sys.executable, recorder), encoding='utf-8')
                driver.chmod(0o755)

                bin_dir = home / 'bin'
                bin_dir.mkdir()
                gh = bin_dir / 'gh'
                gh.write_text('#!/bin/sh\nexec "%s" -I "%s" "$@"\n'
                              % (sys.executable, FLEET / 'fixtures/fake_github.py'), encoding='utf-8')
                gh.chmod(0o755)
                harness_log = home / 'harness-calls.log'
                for name in HARNESS_BINS:
                    src = bin_dir / (name + '.src')
                    src.write_text(HARNESS_RECORDER, encoding='utf-8')
                    exe = bin_dir / name
                    exe.write_text('#!/bin/sh\nexec "%s" -I "%s" "$@"\n' % (sys.executable, src), encoding='utf-8')
                    exe.chmod(0o755)

                world = home / 'world.json'
                world.write_text(json.dumps({
                    'repo': REPO, 'me': 'openwiz[bot]', 'fleet_md': fleet_md,
                    'next_id': 5000, 'comments': {}, 'writes': [], 'faults': {},
                }), encoding='utf-8')
                raw_log = home / 'driver-raw.log'
                runs = home / 'private' / 'runs.json'
                runs.parent.mkdir()

                planted = {
                    '.claude/settings.json': '{"statusLine": null}\n',
                    '.codex/config.toml': '# synthetic\n',
                    '.config/opencode/opencode.json': '{"synthetic": true}\n',
                    '.zshrc': '# synthetic\n',
                    'repo/CLAUDE.md': '# synthetic\n',
                }
                for rel, text in planted.items():
                    target = home / rel
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(text, encoding='utf-8')

                clean_path = [d for d in os.environ['PATH'].split(os.pathsep)
                              if not any(os.path.exists(os.path.join(d, b)) for b in HARNESS_BINS)]
                env = {
                    **git_env,
                    'OPENWIZ_ADAPTERS': str(home / 'adapters'),
                    'LAUNCH_FLEET_RUNS': str(runs),
                    'RAW_DRIVER_LOG': str(raw_log),
                    'HARNESS_CALL_LOG': str(harness_log),
                    'FAKE_DRIVER_LOG': str(home / 'driver.log'),
                    'FAKE_WORLD': str(world),
                    'XDG_STATE_HOME': str(home / 'state'),
                    'PATH': os.pathsep.join([str(bin_dir), *clean_path]),
                    **runpy.run_path(str(FLEET / 'fixtures/git_origin.py'))['env'](home, {REPO: fleet_md}),
                }

                history_before = [
                    git('-C', str(home / 'repo'), 'log', '--all', '--format=%H %an <%ae> %cn <%ce>%n%B'),
                    git('-C', str(home / 'repo'), 'for-each-ref'),
                    git('-C', str(home / 'repo'), 'config', '--local', '--list'),
                ]
                origin_before = tree_hashes(home / 'origin.git')
                home_before = tree_hashes(home)

                start = subprocess.run(
                    [sys.executable, '-I', str(FLEET / 'host.py'), 'start', REPO, '5', 'claude', 'synthetic-builder'],
                    cwd=home / 'repo', env=env, capture_output=True, text=True, timeout=60,
                )
                wake = subprocess.run(
                    [sys.executable, '-I', str(FLEET / 'host.py'), 'wake', REPO, '5'],
                    cwd=home / 'repo', env=env, capture_output=True, text=True, timeout=60,
                )
                self.assertEqual((start.returncode, start.stderr), (0, ''), (state, start.stdout))
                self.assertEqual((wake.returncode, wake.stderr), (0, ''), (state, wake.stdout))
                self.assertFalse(harness_log.exists(), (state, harness_log.read_text() if harness_log.exists() else ''))

                captured = [json.loads(line) for line in raw_log.read_text(encoding='utf-8').splitlines()]
                starts = [item for item in captured if item['argv'] == ['start']]
                wakes = [item for item in captured if item['argv'] == ['wake']]
                self.assertEqual((len(starts), len(wakes)), (1, 1), (state, captured))
                self.assertEqual(
                    starts[0]['stdin'],
                    '{"repository": "synthetic-owner/synthetic-repo", "ticket": 5, "skill": "build-ticket", '
                    '"harness": "claude", "model": "synthetic-builder"}',
                    state,
                )
                for item in captured:
                    self.assertEqual(item['env'], [], (state, item))
                    self.assertIsNone(PRESENCE_WORDS.search(item['stdin']), (state, item))
                seen[state] = [(item['argv'], item['stdin']) for item in captured]

                home_after = tree_hashes(home)
                changed = sorted(name for name in set(home_before) | set(home_after)
                                 if home_before.get(name) != home_after.get(name))
                unexpected = [name for name in changed
                              if name not in EXPECTED_HOST_FILES and not name.startswith(EXPECTED_HOST_PREFIXES)]
                self.assertEqual(unexpected, [], (state, unexpected))
                for rel, text in planted.items():
                    self.assertEqual((home / rel).read_text(encoding='utf-8'), text, (state, rel))
                self.assertEqual([
                    git('-C', str(home / 'repo'), 'log', '--all', '--format=%H %an <%ae> %cn <%ce>%n%B'),
                    git('-C', str(home / 'repo'), 'for-each-ref'),
                    git('-C', str(home / 'repo'), 'config', '--local', '--list'),
                ], history_before, state)
                self.assertEqual(tree_hashes(home / 'origin.git'), origin_before, state)
                self.assertEqual(git('-C', str(home / 'repo'), 'status', '--porcelain', '--', '.', ':!CLAUDE.md').strip(),
                                 '', state)

        self.assertEqual(seen['on'], seen['off'])
        self.assertEqual(seen['on'], seen['absent'])


if __name__ == '__main__':
    unittest.main()
