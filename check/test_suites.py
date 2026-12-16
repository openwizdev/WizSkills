import contextlib
import importlib.util
import io
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('wizskills_run', HERE / 'run.py')
run = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run)


def listed(name):
    return [command[-1] for command in run.SUITES.get(name, [])]


class CheckSuites(unittest.TestCase):
    def test_every_check_test_runs_in_the_check_suite(self):
        tests = sorted(p.relative_to(HERE.parent).as_posix() for folder in (HERE, HERE.parent / 'mcp')
                       for p in folder.glob('test*.py'))
        self.assertIn('check/test_notice.py', tests)
        self.assertEqual(sorted(listed('check')), tests)

    def test_an_unlisted_check_test_fails_the_inventory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'check').mkdir()
            (root / 'check' / 'test_synthetic.py').write_text('', encoding='utf-8')
            (root / 'skills').mkdir()
            out = io.StringIO()
            saved = run.SUITES
            run.SUITES = {}
            try:
                with contextlib.redirect_stdout(out):
                    ok = run.suites(root)
            finally:
                run.SUITES = saved
        self.assertFalse(ok)
        self.assertIn('suite inventory: check/test_synthetic.py: unlisted', out.getvalue())

    def test_drivers_suite_discovers_sibling_unittest_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tests_dir = root / 'skills' / 'drivers' / 'tests'
            tests_dir.mkdir(parents=True)
            for name in ('test_install.py', 'test_fetch.py'):
                (tests_dir / name).write_text(
                    'import unittest\n\nclass Case(unittest.TestCase):\n    def test_ok(self):\n        pass\n',
                    encoding='utf-8',
                )
            self.assertEqual(run.unlisted_tests(root), [])
        self.assertEqual(
            run.SUITES.get('drivers'),
            [['python3', '-I', '-m', 'unittest', 'discover', '-s', 'skills/drivers/tests']],
        )


SYNTHETIC = {
    'alpha': [['python3', '-I', 'skills/alpha/test_one.py'],
              ['python3', '-I', 'skills/alpha/test_two.py']],
    'beta': [['python3', '-I', 'skills/beta/test_three.py']],
    'gamma': [['python3', '-I', 'skills/gamma/test_four.py']],
}
SUITE_LINE = re.compile(r'suite (\S+): (.+): (pass|fail \(\d+\)) in \d+\.\d+s')


class CheckShards(unittest.TestCase):
    def check(self, *argv, root=None, suites=None):
        out = io.StringIO()
        saved = run.ROOT, run.SUITES
        if root is not None:
            run.ROOT, run.SUITES = root, suites
        try:
            with contextlib.redirect_stdout(out):
                code = run.main(list(argv))
        finally:
            run.ROOT, run.SUITES = saved
        return code, out.getvalue().splitlines()

    def synthetic(self, tmp, failing=()):
        root = Path(tmp)
        (root / 'check').mkdir()
        for commands in SYNTHETIC.values():
            for command in commands:
                path = root / command[-1]
                path.parent.mkdir(parents=True, exist_ok=True)
                code = 3 if path.stem in failing else 0
                path.write_text(f"open('ran.log', 'a').write({path.stem!r} + '\\n')\n"
                                f"raise SystemExit({code})\n", encoding='utf-8')
        return root

    def ran(self, root):
        log = root / 'ran.log'
        lines = log.read_text(encoding='utf-8').splitlines() if log.exists() else []
        log.unlink(missing_ok=True)
        return lines

    def test_list_covers_every_suite_exactly_once(self):
        p = subprocess.run([sys.executable, '-I', str(HERE / 'run.py'), '--list'],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.covers_every_suite_exactly_once(json.loads(p.stdout))

    def covers_every_suite_exactly_once(self, shards):
        names = [shard['name'] for shard in shards]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(names[:2], ['rules', 'standalone'])
        self.assertEqual([shard['skill'] for shard in shards[:2]], [None, None])
        standalone = ['python3', '-I', 'check/standalone.py', '--tree', '.']
        self.assertEqual(shards[1]['commands'], [{'suite': standalone, 'argv': standalone, 'cwd': '.'}])
        partitions = [s for s in shards[2:] if '.' not in s['name']]
        listed_commands = sorted((shard['skill'], tuple(command['suite']))
                                 for shard in partitions for command in shard['commands'])
        split = {(row, tuple(suite)) for row, (suite, _, _) in run.PARTS.items()}
        expected = sorted((name, tuple(command)) for name, commands in run.SUITES.items()
                          for command in commands if (name, tuple(command)) not in split)
        self.assertEqual(listed_commands, expected)
        self.assertEqual(len(listed_commands), len(set(listed_commands)))
        for row, (suite, _, _) in run.PARTS.items():
            self.assertEqual(run.SUITES[row].count(suite), 1)
        self.assertEqual([(s['name'], s['skill'], [c['suite'] for c in s['commands']])
                          for s in shards if '.' in s['name']],
                         [(f'{row}.{n}', row, [suite]) for row, (suite, count, _) in run.PARTS.items()
                          for n in range(1, count + 1)])
        for shard in shards:
            self.assertEqual(set(shard), {'name', 'skill', 'commands', 'env'})
            if '.' not in shard['name']:
                self.assertEqual(shard['env'], {})
            for command in shard['commands']:
                self.assertEqual(set(command), {'suite', 'argv', 'cwd'})

    def test_slow_commands_run_on_separate_shards(self):
        shards = run.shards(run.ROOT)
        for skill, count in [('launch-fleet', 4), ('install', 2)]:
            with self.subTest(skill=skill):
                groups = [s for s in shards if s['skill'] == skill and '.' not in s['name']]
                self.assertEqual(len(groups), count)
                owners = {Path(c['suite'][-1]).name: s['name'] for s in groups for c in s['commands']}
                if skill == 'install':
                    self.assertEqual(owners['test_first_fleet.py'], 'install')
                    self.assertEqual({owner for file, owner in owners.items() if file != 'test_first_fleet.py'},
                                     {'install-2'})
                    self.assertEqual(owners['test_onboarding.py'], 'install-2')
                else:
                    self.assertEqual(len({owners[file] for file in (
                        'test-merge.py', 'test-session.py', 'test-status.py', 'test-records.py')}), 4)

    def test_every_listed_command_runs_as_listed(self):
        special = {
            'huntr': [['sh', 'skills/huntr/scripts/test.sh']],
            'unit': [['python3', '-I', 'skills/unit/test_unit.py'],
                     ['python3', '-I', '-m', 'unittest', 'discover', '-s', 'skills/unit/empty']],
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'check').mkdir()
            consumer = root / 'check/fixtures/huntr-project/docs/agents'
            consumer.mkdir(parents=True)
            (consumer / 'huntr.md').write_text('synthetic consumer\n', encoding='utf-8')
            huntr = root / 'skills/huntr/scripts/test.sh'
            huntr.parent.mkdir(parents=True)
            huntr.write_text('set -eu\ntest -f docs/agents/huntr.md\n'
                             'echo huntr >> "$(dirname "$0")/../../../ran.log"\n', encoding='utf-8')
            (root / 'skills/unit/empty').mkdir(parents=True)
            (root / 'skills/unit/test_unit.py').write_text(
                'import unittest\n\nclass Unit(unittest.TestCase):\n    def test_it(self):\n'
                "        open('ran.log', 'a').write('unit\\n')\n", encoding='utf-8')
            (root / 'skills/unit/empty/test_empty.py').write_text(
                'import unittest\n\nclass Empty(unittest.TestCase):\n    pass\n', encoding='utf-8')
            code, lines = self.check('--list', root=root, suites=special)
            self.assertEqual(code, 0, lines)
            listed = [command for shard in json.loads('\n'.join(lines))[2:] for command in shard['commands']]
            for command in listed:
                self.assertIsInstance(command, dict)
            self.assertEqual([command['suite'] for command in listed], [*special['huntr'], *special['unit']])
            self.assertEqual(listed[0]['cwd'], 'check/fixtures/huntr-project')
            codes = []
            for command in listed:
                argv = [sys.executable if command['argv'][0] == 'python3' else command['argv'][0],
                        *command['argv'][1:]]
                codes.append(subprocess.run(argv, cwd=root / command['cwd'], capture_output=True).returncode)
            self.assertEqual(self.ran(root), ['huntr', 'unit'])
            self.assertEqual([code == 0 for code in codes], [True, True, False])
            from_root = subprocess.run(special['huntr'][0], cwd=root, capture_output=True)
            self.assertNotEqual(from_root.returncode, 0)

    def test_a_shard_runs_only_its_own_suites(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.synthetic(tmp)
            code, lines = self.check('--shard', 'beta', root=root, suites=SYNTHETIC)
            self.assertEqual(code, 0, lines)
            self.assertEqual(self.ran(root), ['test_three'])
            self.assertFalse([line for line in lines if line.startswith(('rules', 'standalone'))])
            self.assertEqual(lines[-1], 'check: pass')
            code, lines = self.check('--shard', 'gamma,alpha', root=root, suites=SYNTHETIC)
            self.assertEqual(code, 0, lines)
            self.assertEqual(self.ran(root), ['test_one', 'test_two', 'test_four'])
            code, lines = self.check('--shard', 'standalone', root=root, suites=SYNTHETIC)
            self.assertEqual(self.ran(root), [])
            self.assertIn('standalone: missing check/standalone.py', lines)
            self.assertEqual(code, 1)

    def test_every_shard_together_runs_what_a_plain_run_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.synthetic(tmp, failing={'test_two'})
            plain_code, plain = self.check(root=root, suites=SYNTHETIC)
            plain_ran = self.ran(root)
            names = ','.join(['rules', 'standalone', *SYNTHETIC])
            code, lines = self.check('--shard', names, root=root, suites=SYNTHETIC)
            self.assertEqual(self.ran(root), plain_ran)
            self.assertEqual(plain_ran, ['test_one', 'test_two', 'test_three', 'test_four'])
            elapsed = re.compile(r' in \d+\.\d+s$')
            self.assertEqual([elapsed.sub('', line) for line in lines],
                             [elapsed.sub('', line) for line in plain])
            self.assertEqual((code, plain_code), (1, 1))

    def test_a_plain_run_adds_only_elapsed_seconds_to_suite_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.synthetic(tmp, failing={'test_three'})
            code, lines = self.check(root=root, suites=SYNTHETIC)
        self.assertEqual(code, 1)
        results = [SUITE_LINE.fullmatch(line) for line in lines if line.startswith('suite ')
                   and not line.endswith(': running')]
        self.assertTrue(all(results), lines)
        self.assertEqual([m.group(1, 3) for m in results],
                         [('alpha', 'pass'), ('alpha', 'pass'), ('beta', 'fail (3)'), ('gamma', 'pass')])
        self.assertIn('suite alpha: python3 -I skills/alpha/test_one.py: running', lines)
        self.assertTrue(lines[0].startswith('rules: '))
        self.assertIn('standalone: missing check/standalone.py', lines)
        self.assertEqual(lines[-1], 'check: fail')

    def test_the_suite_inventory_guard_runs_with_any_shard(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.synthetic(tmp)
            (root / 'skills' / 'gamma' / 'test_unlisted.py').write_text('', encoding='utf-8')
            code, lines = self.check('--shard', 'beta', root=root, suites=SYNTHETIC)
            self.assertEqual(self.ran(root), ['test_three'])
        self.assertEqual(code, 1)
        self.assertIn('suite inventory: skills/gamma/test_unlisted.py: unlisted', lines)
        self.assertEqual(lines[-1], 'check: fail')

    def test_list_refuses_while_a_test_file_is_unlisted(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.synthetic(tmp)
            code, lines = self.check('--list', root=root, suites=SYNTHETIC)
            self.assertEqual(code, 0)
            self.assertEqual([shard['name'] for shard in json.loads('\n'.join(lines))],
                             ['rules', 'standalone', 'alpha', 'beta', 'gamma'])
            (root / 'skills' / 'gamma' / 'test_unlisted.py').write_text('', encoding='utf-8')
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                code, lines = self.check('--list', root=root, suites=SYNTHETIC)
            self.assertEqual(self.ran(root), [])
        self.assertEqual((code, lines), (1, []))
        self.assertEqual(err.getvalue().splitlines(),
                         ['suite inventory: skills/gamma/test_unlisted.py: unlisted'])

    def test_list_refuses_while_a_suite_is_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.synthetic(tmp)
            (root / 'skills' / 'beta' / 'test_three.py').unlink()
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                code, lines = self.check('--list', root=root, suites=SYNTHETIC)
        self.assertEqual((code, lines), (1, []))
        self.assertEqual(err.getvalue().splitlines(),
                         ['suite beta: python3 -I skills/beta/test_three.py: missing'])

    def test_an_unknown_shard_or_argument_exits_2_and_runs_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.synthetic(tmp)
            for argv in (['--shard', 'nope'], ['--shard', 'beta,nope'], ['--shard', ''],
                         ['--shard', 'beta,'], ['--shard'], ['--list', 'beta'],
                         ['--list', '--shard', 'beta'], ['--bogus']):
                with self.subTest(argv=argv):
                    with contextlib.redirect_stderr(io.StringIO()):
                        code, lines = self.check(*argv, root=root, suites=SYNTHETIC)
                    self.assertEqual((code, lines, self.ran(root)), (2, [], []))

    def test_multi_command_shard_runs_in_parallel_and_preserves_list_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'check').mkdir()
            many = {'many': [[sys.executable, '-I', f'skills/many/test_{i}.py'] for i in range(6)]}
            body = (
                "import pathlib, sys, time\n"
                "mark = pathlib.Path('marks') / pathlib.Path(__file__).stem\n"
                "mark.parent.mkdir(exist_ok=True)\n"
                "mark.write_text('started')\n"
                "deadline = time.monotonic() + 3.0\n"
                "while len(list(mark.parent.iterdir())) < 2 and time.monotonic() < deadline:\n"
                "    time.sleep(0.02)\n"
                "if len(list(mark.parent.iterdir())) < 2:\n"
                "    sys.exit(9)\n"
            )
            for i in range(6):
                p = root / f'skills/many/test_{i}.py'
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(body, encoding='utf-8')
            saved = os.environ.get('CHECK_JOBS')
            os.environ['CHECK_JOBS'] = '4'
            try:
                code, lines = self.check('--shard', 'many', root=root, suites=many)
            finally:
                if saved is None:
                    os.environ.pop('CHECK_JOBS', None)
                else:
                    os.environ['CHECK_JOBS'] = saved
        self.assertEqual(code, 0, lines)
        running = [line for line in lines if line.endswith(': running')]
        self.assertEqual(
            running,
            [f'suite many: {sys.executable} -I skills/many/test_{i}.py: running' for i in range(6)],
        )

    def test_unit_runner_shards_large_unittest_suites_across_subprocesses(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'check').mkdir()
            target = root / 'skills/many/test_many.py'
            target.parent.mkdir(parents=True, exist_ok=True)
            methods = '\n'.join(
                f"    def test_{i:02d}(self):\n"
                f"        with open('pids.log', 'a') as f:\n"
                f"            f.write(f'{{os.getpid()}} {i}\\n')\n"
                for i in range(16)
            )
            target.write_text(
                f"import os, unittest\n\nclass Many(unittest.TestCase):\n{methods}",
                encoding='utf-8',
            )
            suites = {'many': [['python3', '-I', 'skills/many/test_many.py']]}
            saved = os.environ.get('CHECK_JOBS')
            os.environ['CHECK_JOBS'] = '4'
            try:
                code, lines = self.check('--shard', 'many', root=root, suites=suites)
            finally:
                if saved is None:
                    os.environ.pop('CHECK_JOBS', None)
                else:
                    os.environ['CHECK_JOBS'] = saved
            entries = (root / 'pids.log').read_text(encoding='utf-8').splitlines()
        self.assertEqual(code, 0, lines)
        pids = {line.split()[0] for line in entries}
        cases = sorted(int(line.split()[1]) for line in entries)
        self.assertEqual(cases, list(range(16)))
        self.assertEqual(len(pids), 4, f'expected 4 worker subprocesses, saw pids={pids}')

    def test_unit_runner_handles_set_order_load_tests_with_unique_ids(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'check').mkdir()
            target = root / 'skills/many/test_set_unique.py'
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(
                "import os, unittest\n\n"
                "class Base(unittest.TestCase):\n"
                "    pass\n\n"
                "def _make(name):\n"
                "    def fn(self):\n"
                "        with open('ran.log', 'a') as f:\n"
                "            f.write(f'{os.getpid()} {name}\\n')\n"
                "    return fn\n\n"
                "for idx in range(48):\n"
                "    setattr(Base, f'test_case_{idx:02d}', _make(f'case_{idx:02d}'))\n\n"
                "def load_tests(loader, tests, pattern):\n"
                "    names = {f'test_case_{idx:02d}' for idx in range(48)}\n"
                "    return unittest.TestSuite([Base(name) for name in names])\n",
                encoding='utf-8',
            )
            suites = {'many': [['python3', '-I', 'skills/many/test_set_unique.py']]}
            saved = os.environ.get('CHECK_JOBS')
            os.environ['CHECK_JOBS'] = '4'
            try:
                code, lines = self.check('--shard', 'many', root=root, suites=suites)
            finally:
                if saved is None:
                    os.environ.pop('CHECK_JOBS', None)
                else:
                    os.environ['CHECK_JOBS'] = saved
            entries = (root / 'ran.log').read_text(encoding='utf-8').splitlines()
        self.assertEqual(code, 0, lines)
        pids = {line.split()[0] for line in entries}
        names = [line.split()[1] for line in entries]
        self.assertEqual(len(names), 48, f'expected 48 executions without duplicates or omissions, got {len(names)}')
        self.assertEqual(sorted(names), [f'case_{idx:02d}' for idx in range(48)])
        self.assertEqual(len(pids), 4, f'expected 4 parallel subprocesses, saw pids={pids}')

    def test_unit_runner_falls_back_to_serial_when_case_ids_are_not_unique(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'check').mkdir()
            target = root / 'skills/many/test_param_dup_id.py'
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(
                "import unittest\n\n"
                "class ParamCase(unittest.TestCase):\n"
                "    def __init__(self, methodName='test_param', param=''):\n"
                "        super().__init__(methodName)\n"
                "        self.param = param\n"
                "    def test_param(self):\n"
                "        with open('ran.log', 'a') as f:\n"
                "            f.write(self.param + '\\n')\n\n"
                "def load_tests(loader, tests, pattern):\n"
                "    params = {f'p{idx:02d}' for idx in range(48)}\n"
                "    return unittest.TestSuite([ParamCase('test_param', param=p) for p in params])\n",
                encoding='utf-8',
            )
            suites = {'many': [['python3', '-I', 'skills/many/test_param_dup_id.py']]}
            saved = os.environ.get('CHECK_JOBS')
            os.environ['CHECK_JOBS'] = '4'
            try:
                code, lines = self.check('--shard', 'many', root=root, suites=suites)
            finally:
                if saved is None:
                    os.environ.pop('CHECK_JOBS', None)
                else:
                    os.environ['CHECK_JOBS'] = saved
            names = (root / 'ran.log').read_text(encoding='utf-8').splitlines()
        self.assertEqual(code, 0, lines)
        self.assertEqual(len(names), 48, f'expected 48 executions without duplicates or omissions, got {len(names)}')
        self.assertEqual(sorted(names), [f'p{idx:02d}' for idx in range(48)])

    def test_unit_runner_fails_closed_on_unstable_ids_and_early_worker_exit(self):
        cases = {
            'unstable_ids': (
                "import os, unittest\n\n"
                "class Unstable(unittest.TestCase):\n"
                "    def id(self):\n"
                "        return f'{super().id()}.{os.getpid()}'\n\n"
                "for idx in range(16):\n"
                "    setattr(Unstable, f'test_{idx:02d}', lambda self: None)\n"
            ),
            'early_exit': (
                "import os, unittest\n\n"
                "class Early(unittest.TestCase):\n"
                "    def test_00(self):\n"
                "        os._exit(0)\n\n"
                "for idx in range(1, 16):\n"
                "    setattr(Early, f'test_{idx:02d}', lambda self: None)\n"
            ),
        }
        for kind, source in cases.items():
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / 'check').mkdir()
                target = root / f'skills/many/test_{kind}.py'
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(source, encoding='utf-8')
                suites = {'many': [['python3', '-I', f'skills/many/test_{kind}.py']]}
                saved = os.environ.get('CHECK_JOBS')
                os.environ['CHECK_JOBS'] = '4'
                try:
                    code, lines = self.check('--shard', 'many', root=root, suites=suites)
                finally:
                    if saved is None:
                        os.environ.pop('CHECK_JOBS', None)
                    else:
                        os.environ['CHECK_JOBS'] = saved
                self.assertNotEqual(code, 0, f'{kind} must fail closed instead of exiting 0: {lines}')


FAKE_FLEET = '#!/bin/sh\nexit 0\n'


def part_record(path):
    record = {'groups_ran': []}
    for line in Path(path).read_text(encoding='utf-8').splitlines():
        key, value = line.split()[:2]
        if key == 'group':
            record['groups_ran'].append(int(value))
        else:
            record[key] = int(value)
    return record


def app_identity_fixture_count(root):
    check_json = json.loads((root / 'skills/launch-fleet/scripts/fixtures/check.json').read_text(encoding='utf-8'))
    fleet_md = check_json['files']['docs/agents/fleet.md'].replace('| App | Synthetic, for the factory |\n', '', 1)
    with tempfile.TemporaryDirectory() as tmp:
        base_md = Path(tmp, 'base.md')
        base_md.write_text(fleet_md, encoding='utf-8')
        fix_dir = Path(tmp, 'fixtures')
        fix_dir.mkdir()
        p = subprocess.run(
            [sys.executable, '-I', str(root / 'skills/setup/scripts/test_settings.py'),
             'fixtures', str(base_md), str(fix_dir)],
            capture_output=True, text=True, check=True,
        )
        return len([ln for ln in p.stdout.splitlines() if ln.strip()])


def count_test_sh_groups(test_sh, app_identity_count):
    declared_m = re.search(r'^CASES=([0-9]+)\s*$', test_sh, re.M)
    if not declared_m:
        raise AssertionError('CASES declaration missing from test.sh')
    declared_cases = int(declared_m.group(1))
    raw_lines = test_sh.splitlines()
    lines = []
    in_hd = None
    buf = ''
    for raw in raw_lines:
        if in_hd is not None:
            lines.append(raw)
            if raw.strip() == in_hd:
                in_hd = None
            continue
        if buf:
            raw = buf + raw.lstrip()
            buf = ''
        if raw.endswith('\\') and not raw.lstrip().startswith('#'):
            buf = raw[:-1]
            continue
        lines.append(raw)
        if not raw.lstrip().startswith('#'):
            hm = re.search(r'<<-?\s*[\'"]?([A-Za-z0-9_]+)[\'"]?', raw)
            if hm:
                in_hd = hm.group(1)
    if buf:
        lines.append(buf)
    body_start = next((idx for idx, line in enumerate(lines) if line.strip() == 'case ${TEST_ONLY:-} in'), None)
    footer_idx = next((idx for idx in range(body_start or 0, len(lines))
                       if lines[idx].strip() == '### Every case ran, and every call was a read'), None)
    if body_start is None or footer_idx is None:
        raise AssertionError('test.sh body markers missing')
    group_helpers = {'expect', 'storm_case', 'cache_case', 'parallel_case', 'gi1_case', 'gi1_tools_case'}
    same_group_helpers = {'again', 'same', 'skill_has', 'skill_lacks'}
    group_cases = []
    in_heredoc = None
    in_func_def = False
    func_brace_depth = 0
    for_stack = []
    for i in range(body_start, footer_idx):
        line = lines[i]
        if in_heredoc is not None:
            if line.strip() == in_heredoc:
                in_heredoc = None
            continue
        stripped = line.strip()
        next_heredoc = None
        if not stripped.startswith('#'):
            hm = re.search(r'<<-?\s*[\'"]?([A-Za-z0-9_]+)[\'"]?', line)
            if hm:
                next_heredoc = hm.group(1)
        if not in_func_def and re.match(r'^[A-Za-z_][A-Za-z0-9_]*\(\)\s*\{', stripped):
            if '}' not in stripped.split('{', 1)[1]:
                in_func_def = True
                func_brace_depth = stripped.count('{') - stripped.count('}')
            in_heredoc = next_heredoc
            continue
        if in_func_def:
            func_brace_depth += stripped.count('{') - stripped.count('}')
            if func_brace_depth <= 0:
                in_func_def = False
            in_heredoc = next_heredoc
            continue
        if not stripped or stripped.startswith('#'):
            continue
        if stripped.startswith('for ') and ' in ' in stripped and re.search(r';\s*do\s*$', stripped):
            words_part = re.sub(r';\s*do\s*$', '', stripped.split(' in ', 1)[1])
            for_stack.append((len(shlex.split(words_part)), len(group_cases)))
            in_heredoc = next_heredoc
            continue
        if stripped == 'done' and for_stack:
            n_iter, start_idx = for_stack.pop()
            loop_groups = group_cases[start_idx:]
            for _ in range(n_iter - 1):
                group_cases.extend(loop_groups)
            continue
        cmd_line = re.sub(r'^(?:[A-Za-z_][A-Za-z0-9_]*=(?:\'[^\']*\'|"(?:\\.|[^"])*"|\S+)\s+)+', '', stripped)
        cmd_m = re.match(r'^([A-Za-z_][A-Za-z0-9_]*)\b', cmd_line)
        cmd = cmd_m.group(1) if cmd_m else None
        if cmd in group_helpers:
            group_cases.append(1)
        elif cmd in same_group_helpers:
            if not group_cases:
                raise AssertionError(f'line {i + 1}: {cmd} without preceding group')
            group_cases[-1] += 1
        elif re.search(r'(?:^|\s|!)take(?:\s+heavy)?\b', stripped) and not stripped.startswith('echo '):
            group_cases.append(0)
        elif (inc_m := re.search(r'cases=\$\(\(cases\s*\+\s*(\d+)\)\)', stripped)) is not None:
            if 'bad ' not in stripped:
                inc = int(inc_m.group(1))
                if 'step=world' in stripped and i > 0 and 'while read -r number state title' in lines[i - 1]:
                    group_cases[-1] += app_identity_count * inc
                else:
                    group_cases[-1] += inc
        elif cmd == 'loop_case':
            group_cases[-1] += 1
        in_heredoc = next_heredoc
    if for_stack:
        raise AssertionError('unclosed for loop in test.sh')
    return declared_cases, group_cases


class SplitSuites(unittest.TestCase):
    def test_launch_fleet_map_covers_each_group_once(self):
        parts = [s for s in run.shards(run.ROOT) if s['name'].startswith('launch-fleet.')]
        self.assertIn(len(parts), range(8, 11), 'catches: oversized or undersized fleet matrices')
        self.assertEqual({s['env'].get('TEST_SHARD_MAP') for s in parts}, {'check/launch-fleet-shards.map'})
        rows = (HERE / 'launch-fleet-shards.map').read_text().splitlines()
        pairs = [tuple(map(int, row.split())) for row in rows]
        self.assertTrue(pairs)
        self.assertEqual(sorted(g for g, k in pairs), list(range(1, len(pairs) + 1)))
        self.assertEqual({k for g, k in pairs}, set(range(1, len(parts) + 1)))

    def test_incomplete_map_stops_before_workers(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, 'shard map')
            for data in ('10000 2\n', '1 2\n1 2\n', '1 3\n', ''):
                with self.subTest(data=data):
                    path.write_text(data)
                    env = dict(run.clean_env(), TEST_SHARD='1/2', TEST_SHARD_MAP=str(path), TEST_JOBS='bad')
                    result = subprocess.run(['sh', 'skills/launch-fleet/scripts/test.sh'], cwd=HERE.parent,
                                            env=env, capture_output=True, text=True, timeout=15)
                    self.assertEqual(result.returncode, 1)
                    self.assertIn('FAIL TEST_SHARD_MAP', result.stdout, 'catches: silently dropped groups')

    def test_an_extra_dotted_shard_fails_the_exactly_once_guard(self):
        shards = run.shards(run.ROOT)
        versions = next(c for s in shards if s['name'] == 'check' for c in s['commands']
                        if c['suite'][-1] == 'check/test_versions.py')
        extra = [*shards, {'name': 'check.1', 'skill': 'check', 'commands': [versions], 'env': {}}]
        CheckShards('test_list_covers_every_suite_exactly_once').covers_every_suite_exactly_once(shards)
        with self.assertRaises(AssertionError):
            CheckShards('test_list_covers_every_suite_exactly_once').covers_every_suite_exactly_once(extra)

    def test_a_part_record_path_that_is_a_folder_fails_the_part(self):
        with tempfile.TemporaryDirectory() as tmp:
            groups = Path(tmp, 'map')
            groups.write_text(''.join(f'{g} 2\n' for g in range(1, 10001)), encoding='utf-8')
            folder = Path(tmp, 'record')
            folder.mkdir()
            env = {**run.clean_env(), 'TEST_SHARD': '1/2', 'TEST_SHARD_MAP': str(groups),
                   'TEST_SHARD_RAN': str(folder), 'TEST_JOBS': '1'}
            p = subprocess.run(['sh', 'skills/launch-fleet/scripts/test.sh'], cwd=HERE.parent, env=env,
                               capture_output=True, text=True)
            self.assertEqual(list(folder.iterdir()), [])
        self.assertEqual(p.returncode, 1, p.stdout[-400:])
        self.assertIn("can't write " + str(folder), p.stdout)

    def verify_launch_fleet_partition(self, parts, test_sh, map_text, records, sample, app_identity_count=None):
        shard_specs = {}
        maps = set()
        suite = ['sh', 'skills/launch-fleet/scripts/test.sh']
        for shard in parts:
            self.assertEqual(shard['skill'], 'launch-fleet')
            self.assertEqual([command['suite'] for command in shard['commands']], [suite])
            spec_str = shard['env'].get('TEST_SHARD', '')
            self.assertRegex(spec_str, r'^[1-9][0-9]*/[1-9][0-9]*$', shard)
            k, n = (int(x) for x in spec_str.split('/'))
            self.assertEqual(n, len(parts), shard)
            self.assertNotIn(k, shard_specs, shard)
            shard_specs[k] = shard
            maps.add(shard['env'].get('TEST_SHARD_MAP', ''))
        self.assertEqual(sorted(shard_specs), list(range(1, len(parts) + 1)))
        self.assertEqual(len(maps), 1, f'inconsistent TEST_SHARD_MAP across parts: {maps}')
        self.assertIn(
            'if [ "$1" -le "$SHARD_MAPPED" ]; then [ -e "$SHARED/mine/$1" ]; '
            'else [ $((($1 - 1) % SHARD_N + 1)) = "$SHARD_K" ]; fi',
            test_sh,
        )
        mapped = {}
        if map_text:
            for line in map_text.splitlines():
                if not line.strip():
                    continue
                g_s, s_s = line.split()
                g, s = int(g_s), int(s_s)
                self.assertNotIn(g, mapped)
                self.assertTrue(1 <= s <= len(parts))
                mapped[g] = s
        max_mapped = max(mapped, default=0)
        totals = {(r['total'], r['groups']) for r in records.values()}
        self.assertEqual(len(totals), 1, totals)
        (total, groups), = totals
        self.assertGreater(total, 0)
        self.assertGreater(groups, 0)
        if app_identity_count is None:
            app_identity_count = app_identity_fixture_count(HERE.parent)
        declared_cases, group_cases = count_test_sh_groups(test_sh, app_identity_count)
        self.assertEqual(declared_cases, total)
        self.assertEqual(len(group_cases), groups, 'parsed group count must match live test.sh groups')
        self.assertTrue(all(count > 0 for count in group_cases), 'every group must count at least one case')
        self.assertEqual(sum(group_cases), total, "the parts' cases add up to the whole suite's")
        assigned = {k: [] for k in range(1, len(parts) + 1)}
        for g in range(1, groups + 1):
            owner = mapped.get(g) if g <= max_mapped else ((g - 1) % len(parts)) + 1
            self.assertIn(owner, assigned, f'group {g} assigned to invalid shard {owner}')
            assigned[owner].append(g)
        self.assertEqual(sorted(g for gs in assigned.values() for g in gs), list(range(1, groups + 1)),
                         'every group of the whole suite maps to exactly one part')
        self.assertEqual(
            sum(sum(group_cases[g - 1] for g in gs) for gs in assigned.values()),
            total,
            "the assigned shards' cases add up to the whole suite's",
        )
        for shard in sample:
            k = int(shard['env']['TEST_SHARD'].split('/')[0])
            expected_cases = sum(group_cases[g - 1] for g in assigned[k])
            self.assertEqual(records[shard['name']]['groups_ran'], assigned[k],
                             f'{shard["name"]} ran unexpected groups')
            self.assertEqual(records[shard['name']]['cases'], expected_cases,
                             f'{shard["name"]} case count did not match its assigned groups')

    def test_partition_guard_rejects_mismatched_total_dropped_case_and_sample_drift(self):
        suite = ['sh', 'skills/launch-fleet/scripts/test.sh']
        parts = [shard for shard in run.shards(run.ROOT)
                 if any(command['suite'] == suite for command in shard['commands'])]
        test_sh = (HERE.parent / 'skills/launch-fleet/scripts/test.sh').read_text(encoding='utf-8')
        map_path = parts[0]['env'].get('TEST_SHARD_MAP', '')
        map_text = (HERE.parent / map_path).read_text(encoding='utf-8') if map_path else ''
        mapped = {}
        for line in map_text.splitlines():
            if line.strip():
                g_s, s_s = line.split()
                mapped[int(g_s)] = int(s_s)
        max_mapped = max(mapped, default=0)
        total = int(re.search(r'^CASES=([0-9]+)\s*$', test_sh, re.M).group(1))
        _, group_cases = count_test_sh_groups(test_sh, app_identity_fixture_count(HERE.parent))
        groups = len(group_cases)
        assigned = {k: [] for k in range(1, len(parts) + 1)}
        for g in range(1, groups + 1):
            owner = mapped.get(g) if g <= max_mapped else ((g - 1) % len(parts)) + 1
            assigned[owner].append(g)
        sample = [parts[2], parts[3]]
        base_records = {
            part['name']: {'total': total, 'groups': groups, 'groups_ran': assigned[k],
                           'cases': sum(group_cases[g - 1] for g in assigned[k])}
            for k, part in enumerate(sample, 3)
        }
        self.verify_launch_fleet_partition(parts, test_sh, map_text, base_records, sample)
        with self.subTest('inflated_CASES'):
            bad_sh = re.sub(r'^CASES=[0-9]+$', 'CASES=9999', test_sh, count=1, flags=re.M)
            bad_recs = {k: {**v, 'total': 9999} for k, v in base_records.items()}
            with self.assertRaises(AssertionError):
                self.verify_launch_fleet_partition(parts, bad_sh, map_text, bad_recs, sample)
        with self.subTest('dropped_case_with_unchanged_CASES'):
            bad_sh = re.sub(r"^expect 'nightly: no run is quiet'[^\n]*\n", '', test_sh, count=1, flags=re.M)
            self.assertNotEqual(bad_sh, test_sh)
            with self.assertRaises(AssertionError):
                self.verify_launch_fleet_partition(parts, bad_sh, map_text, base_records, sample)
        with self.subTest('sampled_shard_case_count_drift'):
            bad_recs = {name: dict(record) for name, record in base_records.items()}
            bad_recs[sample[0]['name']]['cases'] -= 1
            with self.assertRaises(AssertionError):
                self.verify_launch_fleet_partition(parts, test_sh, map_text, bad_recs, sample)
        with self.subTest('extra_group_in_unsampled_shard'):
            bad_recs = {k: {**v, 'groups': groups + 1} for k, v in base_records.items()}
            with self.assertRaises(AssertionError):
                self.verify_launch_fleet_partition(parts, test_sh, map_text, bad_recs, sample)

    def test_the_parts_of_launch_fleet_test_sh_run_every_case_once(self):
        p = subprocess.run([sys.executable, '-I', str(HERE / 'run.py'), '--list'],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        suite = ['sh', 'skills/launch-fleet/scripts/test.sh']
        parts = [shard for shard in json.loads(p.stdout)
                 if any(command['suite'] == suite for command in shard['commands'])]
        self.assertTrue(parts and all(shard['name'].startswith('launch-fleet.') for shard in parts),
                        f'launch-fleet test.sh is not split into parts: {[s["name"] for s in parts]}')
        test_sh = (HERE.parent / 'skills/launch-fleet/scripts/test.sh').read_text(encoding='utf-8')
        map_path = parts[0]['env'].get('TEST_SHARD_MAP', '')
        map_text = (HERE.parent / map_path).read_text(encoding='utf-8') if map_path else ''
        sample = [parts[2], parts[3]] if len(parts) >= 4 else ([parts[0], parts[-1]] if len(parts) > 1 else list(parts))
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp, 'fleet.sh')
            fake.write_text(FAKE_FLEET, encoding='utf-8')
            def one(shard):
                record = Path(tmp, shard['name'] + '.ran')
                command = shard['commands'][0]
                env = {**run.clean_env(), **shard['env'], 'FLEET_SH': str(fake),
                       'TEST_SHARD_RAN': str(record), 'TEST_JOBS': '2'}
                subprocess.run(command['argv'], cwd=HERE.parent / command['cwd'], env=env,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self.assertTrue(record.is_file(), f'{shard["name"]} wrote no record')
                return shard['name'], part_record(record)
            with ThreadPoolExecutor(max_workers=len(sample)) as pool:
                records = dict(pool.map(one, sample))
        self.verify_launch_fleet_partition(parts, test_sh, map_text, records, sample)


if __name__ == '__main__':
    unittest.main()
