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
HARNESS_SETTINGS = ('.claude', '.claude.json', '.codex', '.gemini', '.cursor', '.antigravity', '.config/claude',
                    '.config/codex', '.config/gemini', '.bashrc', '.bash_profile', '.zshrc', '.zprofile',
                    '.profile', '.config/fish', 'CLAUDE.md', 'AGENTS.md', 'GEMINI.md', '.mcp.json')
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


class Presence(unittest.TestCase):
    @catches('catches: presence or run-card instructions leaking into any fleet brief handed to a model; '
             'session tests only capture builder and reviewer start requests, missing re-check, fresh, '
             'diagnose, fleet, wake, tick and wakes briefs.')
    def test_p1_briefs_carry_no_presence_or_run_card_instructions(self):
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
        base_env = clean_brief_env()
        flagged_env = {**base_env, 'OPENWIZ_RUN_CARD': 'on', 'OPENWIZ_PRESENCE': '1'}
        for args in cases:
            with self.subTest(kind=args):
                plain = subprocess.run([sys.executable, '-I', str(FLEET / 'brief.py'), *args],
                                       capture_output=True, text=True, timeout=30, env=base_env)
                flagged = subprocess.run([sys.executable, '-I', str(FLEET / 'brief.py'), *args],
                                         capture_output=True, text=True, timeout=30, env=flagged_env)
                self.assertEqual((plain.returncode, plain.stderr), (0, ''), args)
                self.assertEqual((flagged.returncode, flagged.stderr), (0, ''), args)
                self.assertEqual(plain.stdout, flagged.stdout, args)
                self.assertTrue(plain.stdout.strip(), args)
                self.assertIsNone(PRESENCE_WORDS.search(plain.stdout), plain.stdout)
                self.assertNotIn('<!--', plain.stdout)
                self.assertNotIn('-->', plain.stdout)
                self.assertEqual(has_hidden_chars(plain.stdout), [], args)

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

    @catches('catches: host.py leaking Run card consent or presence env vars into driver start/wake requests '
             'or mutating harness settings or Git history; full session tests only exercise start through '
             'session.py and miss direct host.py start and wake handoffs.')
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
                    '.zshrc': '# synthetic\n',
                    'repo/CLAUDE.md': '# synthetic\n',
                }
                for rel, text in planted.items():
                    target = home / rel
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(text, encoding='utf-8')

                env = {
                    **git_env,
                    'OPENWIZ_ADAPTERS': str(home / 'adapters'),
                    'LAUNCH_FLEET_RUNS': str(runs),
                    'RAW_DRIVER_LOG': str(raw_log),
                    'FAKE_DRIVER_LOG': str(home / 'driver.log'),
                    'FAKE_WORLD': str(world),
                    'XDG_STATE_HOME': str(home / 'state'),
                    'PATH': '%s:%s' % (bin_dir, os.environ['PATH']),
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
                for name in changed:
                    parts = Path(name).parts
                    self.assertFalse(any(name == s or name.startswith(s + '/') or '/' + s + '/' in '/' + name + '/'
                                         or parts[-1] == s for s in HARNESS_SETTINGS), (state, name))
                    self.assertFalse(name.startswith(('repo/', 'origin.git/')), (state, name))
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
