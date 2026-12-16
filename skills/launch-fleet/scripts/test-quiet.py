#!/usr/bin/env python3
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True

LAUNCH_FLEET = Path(__file__).resolve().parent.parent
SKIP_DIRS = {'evidence', 'fixtures', 'test', '__pycache__'}
TEXT_EXTS = {'.md', '.py', '.sh', '.json', '.yaml', '.yml', '.conf', '.txt'}
SCRIPT_EXTS = {'.py', '.sh'}

T3_SEND_SHELL = re.compile(r'\bt3\s+thread\s+send\b', re.I)
T3_SEND_WITH_ARGS = re.compile(r'\bt3\s+thread\s+send\s+(?!or\b|and\b|[`.,;)\]])\S', re.I)
T3_SEND_ARGV = re.compile(r'''['"]t3['"]\s*,\s*['"]thread['"]\s*,\s*['"]send['"]''', re.I)
ROOM_TELL_OWNER = re.compile(
    r'''\broom-cli\s+thread\s+tell\b[^\n]*(?:orchestrator|owner|wiz|needs[- ]you|home[- ]project|["']Needs you:)''', re.I)
ROOM_TELL_OWNER_ARGV = re.compile(
    r'''['"]room-cli['"]\s*,\s*['"]thread['"]\s*,\s*['"]tell['"][^\n]*(?:orchestrator|owner|wiz|needs[- ]you|Needs you:)''', re.I)
PROSE_TELL_OWNER = re.compile(
    r'''\b(?:tell|send(?:\s+a\s+message)?\s+to|message\s+in)\s+the\s+'''
    r'''(?:orchestrator(?:'s)?|owner(?:'s)?(?:\s+wiz|\s+needs\s+you)?|wiz|needs\s+you)\s+thread\b''', re.I)
T3_START_HOME_SHELL = re.compile(
    r'''\bt3\s+thread\s+(?:new|start|create|spawn)\b[^\n]*(?:(?:--project|-p)(?:\s+|=)["']?'''
    r'''(?:\$\{?(?:OPENWIZ_)?HOME_PROJECT\}?|<[^>]*home[^>]*>|home(?:[-_]project)?)\b|in\s+the\s+home\s+project\b)''', re.I)
T3_START_HOME_ARGV = re.compile(
    r'''['"]t3['"]\s*,\s*['"]thread['"]\s*,\s*['"](?:new|start|create|spawn)['"][^\n]*(?:home[-_]?project|['"]home['"])''', re.I)
ROOM_SPAWN_HOME_SHELL = re.compile(
    r'''\broom-cli\s+thread\s+spawn\b[^\n]*(?:--project|-p)(?:\s+|=)["']?'''
    r'''(?:\$\{?(?:OPENWIZ_)?HOME_PROJECT\}?|<[^>]*home[^>]*>|home(?:[-_]project)?)\b''', re.I)
ROOM_SPAWN_HOME_ARGV = re.compile(
    r'''['"]room-cli['"]\s*,\s*['"]thread['"]\s*,\s*['"]spawn['"][^\n]*(?:home[-_]?project|['"]home['"])''', re.I)
PROSE_START_HOME = re.compile(
    r'''\b(?:start|spawn|create)\b[^.\n]*\b(?:agent\s+)?threads?\b[^.\n]*\bin\s+the\s+home\s+project\b''', re.I)
NEGATED_SEND = re.compile(r'''\b(?:never|no\b[^.\n]*\bsends?|not\s+with|rather\s+than|without|cannot|can't)\b''', re.I)
NEGATED_START = re.compile(r'\b(?:never|not)\s+(?:in\s+the\s+home\s+project|start|spawn|create)\b', re.I)

SYNTHETIC_SHA = '1' * 40
SYNTHETIC_BRIEFS = (
    ('builder', 'syn-owner/syn-app#12'),
    ('reviewer', 'syn-owner/syn-app#34', SYNTHETIC_SHA),
    ('re-check', 'syn-owner/syn-app#34', SYNTHETIC_SHA, '2' * 40, 'R1', 'none'),
    ('fresh', 'syn-owner/syn-app#12', 'syn-owner/syn-app#34', 'room/syn-12', SYNTHETIC_SHA),
    ('diagnose',),
    ('fleet', '10', 'syn-owner/syn-app'),
    ('wake', '10', 'syn-owner/syn-app'),
    ('tick', 'syn-owner/syn-app', 'thr_syn-orch'),
    ('wakes', 'syn-owner/syn-app', 'thr_syn-orch'),
)


def is_test_file(path):
    return path.name.startswith(('test-', 'test_')) or path.name == 'test.sh'


def scan_content(rel, text, is_script):
    findings, fence = [], None
    for lineno, line in enumerate(text.splitlines(), 1):
        stripped = line.lstrip()
        if not is_script:
            if fence:
                if stripped.startswith(fence):
                    fence = None
                    continue
            else:
                opener = next((f for f in ('```', '~~~') if stripped.startswith(f)), None)
                if opener:
                    fence = opener
                    continue
        strict = is_script or fence is not None
        if (T3_SEND_ARGV.search(line) or T3_SEND_SHELL.search(line)) and (
                strict or T3_SEND_WITH_ARGS.search(line) or not NEGATED_SEND.search(line)):
            findings.append(f'{rel}:{lineno}: owner-thread-send: t3 thread send')
        if (ROOM_TELL_OWNER_ARGV.search(line) or ROOM_TELL_OWNER.search(line)) and (
                strict or 'Needs you:' in line or not NEGATED_SEND.search(line)):
            findings.append(f'{rel}:{lineno}: owner-thread-send: room-cli thread tell to owner thread')
        if not strict and PROSE_TELL_OWNER.search(line) and not NEGATED_SEND.search(line):
            findings.append(f'{rel}:{lineno}: owner-thread-send: instruction sends to owner thread')
        if (T3_START_HOME_ARGV.search(line) or T3_START_HOME_SHELL.search(line)
                or ROOM_SPAWN_HOME_ARGV.search(line) or ROOM_SPAWN_HOME_SHELL.search(line)):
            findings.append(f'{rel}:{lineno}: home-project-thread-start: thread start targets home project')
        elif not strict and PROSE_START_HOME.search(line) and not NEGATED_START.search(line):
            findings.append(f'{rel}:{lineno}: home-project-thread-start: instruction starts thread in home project')
    return findings


def check_reference_docs(root):
    findings = []
    for rel in ('references/fleet-threads.md', 'references/user.md'):
        try:
            text = (root / rel).read_text(encoding='utf-8')
        except (OSError, UnicodeDecodeError):
            findings.append(f'{rel}: unreadable: missing or unreadable reference')
            continue
        low = text.lower()
        if not ('github' in low and 'wiz' in low and 'needs you' in low and ('never' in low or 'no brief' in low)):
            findings.append(f'{rel}: docs-quiet-rules: must state GitHub-only reporting and quiet owner chat')
        if not ('fleet project' in low and 'home project' in low and 'never' in low):
            findings.append(f'{rel}: docs-quiet-rules: must state agent threads start in a separate fleet project, never the home project')
        if 'contracts/feed.v1.md' not in text and 'openwiz.feed.v1' not in text:
            findings.append(f'{rel}: docs-quiet-rules: must cite the feed contract (contracts/feed.v1.md)')
    return findings


def check_generated_briefs(root):
    brief_py = root / 'scripts/brief.py'
    if not brief_py.is_file():
        return []
    findings, env = [], {k: v for k, v in os.environ.items() if k != 'OPENWIZ_TOKEN_SERVICE'}
    with tempfile.TemporaryDirectory(prefix='quiet-spec-') as spec_dir:
        spec = Path(spec_dir) / 'spec.md'
        spec.write_bytes(b'## Goal\n\nSynthetic approved goal.\n')
        spec_args = ['--spec', str(spec), '--spec-hash', '03546cfb70f0830883eb2c2d43d0a02610acf126b44de6a4e91a40425db0f332']
        for args in SYNTHETIC_BRIEFS:
            try:
                given = [*args, *spec_args] if args[0] in ('builder', 'fresh', 'reviewer', 're-check') else list(args)
                proc = subprocess.run([sys.executable, '-I', str(brief_py), *given], capture_output=True, text=True,
                                      timeout=15, stdin=subprocess.DEVNULL, env=env)
            except (OSError, subprocess.TimeoutExpired):
                findings.append(f'scripts/brief.py ({args[0]}): unreadable: brief.py failed to run')
                continue
            if proc.returncode != 0:
                findings.append(f'scripts/brief.py ({args[0]}): unreadable: brief.py exited {proc.returncode}')
                continue
            findings.extend(scan_content(f'brief:{args[0]}', proc.stdout, is_script=True))
    return findings


def check_tree(root):
    root = Path(root)
    if not root.is_dir():
        return [f'{root}: unreadable: launch-fleet directory is missing']
    findings = []
    for folder, dirs, files in os.walk(root, onerror=lambda e: findings.append(f'{e.filename}: unreadable: directory read failed')):
        here = Path(folder)
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for name in sorted(files):
            path = here / name
            if is_test_file(path) or path.suffix.lower() not in TEXT_EXTS:
                continue
            rel = path.relative_to(root).as_posix()
            if path.is_symlink():
                findings.append(f'{rel}: unreadable: symlink not allowed in launch-fleet')
                continue
            try:
                text = path.read_text(encoding='utf-8')
            except (OSError, UnicodeDecodeError):
                findings.append(f'{rel}: unreadable: file could not be read as UTF-8')
                continue
            findings.extend(scan_content(rel, text, is_script=path.suffix.lower() in SCRIPT_EXTS))
    return findings + check_reference_docs(root) + check_generated_briefs(root)


class QuietChatTests(unittest.TestCase):
    def make_clean_tree(self, tmp):
        root = Path(tmp) / 'launch-fleet'
        (root / 'references').mkdir(parents=True)
        (root / 'scripts').mkdir(parents=True)
        doc = (
            "Builders, reviewers, fixers and fleet threads report only to GitHub records. "
            "No brief, template or script sends to the owner's Wiz thread or Needs you thread with `t3 thread send` "
            "or any other route. Results reach the owner only as feed cards under "
            "[contracts/feed.v1.md](https://github.com/openwizdev/OpenWiz/blob/main/contracts/feed.v1.md) (`openwiz.feed.v1`).\n"
            "Agent threads in T3 start in a separate fleet project named for the home project, never in the home project.\n"
        )
        (root / 'references/fleet-threads.md').write_text(doc, encoding='utf-8')
        (root / 'references/user.md').write_text(doc, encoding='utf-8')
        (root / 'scripts/wake.sh').write_text(
            '#!/usr/bin/env sh\nroom-cli thread tell "$AGENT_THREAD" --mode queue --message-file "$FILE"\n'
            't3 thread new --project "fleet-$PROJECT_NAME" --title "Builder #1"\n', encoding='utf-8')
        return root

    def test_real_launch_fleet_tree_is_quiet_and_documented(self):
        findings = check_tree(LAUNCH_FLEET)
        self.assertEqual(findings, [], '\n'.join(findings))

    def test_seeded_send_to_owner_thread_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.make_clean_tree(tmp)
            (root / 'scripts/notify.sh').write_text('#!/usr/bin/env sh\nt3 thread send wiz "Build #12 done"\n', encoding='utf-8')
            (root / 'scripts/notify.py').write_text("cmd = ['t3', 'thread', 'send', 'needs-you', 'done']\n", encoding='utf-8')
            (root / 'references/extra.md').write_text(
                'Tell the orchestrator\'s thread `Needs you: #12` with `room-cli thread tell <the orchestrator\'s thread> "Needs you: #12"`.\n',
                encoding='utf-8')
            joined = '\n'.join(check_tree(root))
            for expected in ('scripts/notify.sh:2: owner-thread-send', 'scripts/notify.py:1: owner-thread-send',
                             'references/extra.md:1: owner-thread-send'):
                self.assertIn(expected, joined)

    def test_seeded_thread_start_in_home_project_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.make_clean_tree(tmp)
            (root / 'scripts/spawn.sh').write_text(
                '#!/usr/bin/env sh\nt3 thread new --project home-project --title "Builder #12"\n'
                'room-cli thread spawn --project "$OPENWIZ_HOME_PROJECT" --title "Builder #12"\n', encoding='utf-8')
            (root / 'scripts/spawn.py').write_text("cmd = ['t3', 'thread', 'spawn', '--project', 'home', 'builder']\n", encoding='utf-8')
            (root / 'references/spawn.md').write_text('Start agent threads in the home project for every ticket.\n', encoding='utf-8')
            joined = '\n'.join(check_tree(root))
            for expected in ('scripts/spawn.sh:2: home-project-thread-start', 'scripts/spawn.sh:3: home-project-thread-start',
                             'scripts/spawn.py:1: home-project-thread-start', 'references/spawn.md:1: home-project-thread-start'):
                self.assertIn(expected, joined)

    def test_legitimate_agent_wake_and_separate_fleet_project_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(check_tree(self.make_clean_tree(tmp)), [])

    def test_failure_path_unreadable_file_fails_closed_and_retry_preserves_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.make_clean_tree(tmp)
            target = root / 'scripts/wake.sh'
            before = target.read_bytes()
            self.assertTrue(any('unreadable:' in f for f in check_tree(Path(tmp) / 'does-not-exist')))
            target.chmod(0o000)
            try:
                if not os.access(target, os.R_OK):
                    self.assertTrue(any('scripts/wake.sh: unreadable:' in f for f in check_tree(root)))
            finally:
                target.chmod(stat.S_IRUSR | stat.S_IWUSR)
            self.assertEqual(check_tree(root), [])
            self.assertEqual(target.read_bytes(), before)

    def test_cli_boundary_exit_codes_and_flags(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.make_clean_tree(tmp)
            run = lambda *a: subprocess.run([sys.executable, '-I', __file__, *a], capture_output=True, text=True, stdin=subprocess.DEVNULL)
            ok = run('--check', str(root))
            self.assertEqual((ok.returncode, ok.stdout.strip(), ok.stderr), (0, 'quiet: ok', ''))
            (root / 'scripts/bad.sh').write_text('t3 thread send wiz hi\n', encoding='utf-8')
            bad = run('--check', str(root))
            self.assertEqual(bad.returncode, 1)
            self.assertIn('owner-thread-send', bad.stdout)
            self.assertEqual(run('--check', str(root), 'extra').returncode, 2)


def main(argv):
    if argv[:1] == ['--check']:
        if len(argv) > 2:
            print('usage: test-quiet.py [--check [DIR]]', file=sys.stderr)
            return 2
        findings = check_tree(Path(argv[1]) if len(argv) == 2 else LAUNCH_FLEET)
        if findings:
            print('\n'.join(findings))
            return 1
        print('quiet: ok')
        return 0
    suite = unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__])
    return 0 if unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful() else 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
