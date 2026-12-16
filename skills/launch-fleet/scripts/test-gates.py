import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
INIT = os.path.join(HERE, 'gates', '__init__.py')
CASE = 'nightly: absent workflow preserves other due work'

GATES = {
    'ok': 'from gates import ok\ndef check(start):\n    return ok()\n',
    'hold': 'from gates import hold\ndef check(start):\n    return hold("synthetic hold for #%d" % start["number"])\n',
    'boom': 'def check(start):\n    raise RuntimeError("synthetic private detail")\n',
    'odd': 'def check(start):\n    return True\n',
    'broken': 'def check(start:\n',
    'nocheck': 'X = 1\n',
    'slow': 'import time\ndef check(start):\n    time.sleep(60)\n',
    'slowload': 'import time\ntime.sleep(60)\ndef check(start):\n    return None\n',
    'slowclass': ('import time\nclass Odd:\n    @property\n    def __class__(self):\n        time.sleep(60)\n'
                  '        return object\ndef check(start):\n    return Odd()\n'),
    'slowreason': ('import time\nfrom gates import hold\nclass Reason:\n    def __str__(self):\n'
                   '        time.sleep(60)\n        return "x"\ndef check(start):\n    return hold(Reason())\n'),
    'multiline': 'from gates import hold\ndef check(start):\n    return hold("first\\nsecond")\n',
}

LINES = 'look #4: something else\nstart #13: W3: widget page (spec #10)\nmerge #12 at abc\n'



def catches(reason):
    if not reason.startswith('catches: '):
        raise ValueError(reason)

    def mark(fn):
        fn.catches = reason
        return fn

    return mark


def run_filter(folder, text):
    shutil.copy(INIT, os.path.join(folder, '__init__.py'))
    return subprocess.run([sys.executable, '-I', os.path.join(folder, '__init__.py')], input=text,
                          capture_output=True, text=True, timeout=60)


class Filter(unittest.TestCase):
    def gated(self, names, text=LINES):
        with tempfile.TemporaryDirectory() as d:
            for n in names:
                with open(os.path.join(d, n + '.py'), 'w') as f:
                    f.write(GATES[n])
            p = run_filter(d, text)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(p.stderr, '')
            return p.stdout

    def held(self, reason):
        return LINES.replace('start #13: W3: widget page (spec #10)',
                             'look #13: start held by %s; tried again on the next wake' % reason)

    @catches('catches: an ok gate that still rewrites or drops a start or another line')
    def test_ok_gate_passes_every_line(self):
        self.assertEqual(self.gated(['ok']), LINES)

    @catches('catches: the runner holding starts when the folder has only __init__.py')
    def test_no_gate_file_passes_every_line(self):
        self.assertEqual(self.gated([]), LINES)

    @catches('catches: the runner inventing output on an empty due list')
    def test_empty_input(self):
        self.assertEqual(self.gated(['hold'], ''), '')

    @catches('catches: a hold that still prints `start #N` (the start would run) or loses the reason')
    def test_hold_leaves_the_start_with_its_reason(self):
        self.assertEqual(self.gated(['hold']), self.held('gate hold: synthetic hold for #13'))

    @catches('catches: gates run in directory order, or a later ok overriding an earlier hold')
    def test_first_hold_wins_in_name_order(self):
        self.assertEqual(self.gated(['hold', 'ok']), self.held('gate hold: synthetic hold for #13'))

    @catches('catches: an erroring gate letting the start through (fails open) or echoing its message')
    def test_raising_gate_holds_without_its_message(self):
        out = self.gated(['boom'])
        self.assertEqual(out, self.held('gate boom: failed (RuntimeError)'))
        self.assertNotIn('private', out)

    @catches('catches: a truthy non-ok() result being taken as ok')
    def test_unknown_result_holds(self):
        self.assertEqual(self.gated(['odd']), self.held('gate odd: returned neither ok() nor hold()'))

    @catches('catches: a syntax error or missing check() crashing the read or skipping the gate')
    def test_unloadable_gate_holds(self):
        self.assertEqual(self.gated(['broken']), self.held('gate broken: could not be loaded'))
        self.assertEqual(self.gated(['nocheck']), self.held('gate nocheck: could not be loaded'))

    def limited(self, name):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, name + '.py'), 'w') as f:
                f.write(GATES[name])
            shutil.copy(INIT, os.path.join(d, '__init__.py'))
            code = ('import sys, importlib; sys.path.insert(0, %r); gates = importlib.import_module(%r); '
                    'gates.LIMIT_SECONDS = 1; sys.exit(gates.main())') % (os.path.dirname(d), os.path.basename(d))
            try:
                p = subprocess.run([sys.executable, '-I', '-c', code], input=LINES, capture_output=True,
                                   text=True, timeout=20)
            except subprocess.TimeoutExpired:
                self.fail('gate %s stalled the due read past 20 seconds with a 1 second limit' % name)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout, self.held('gate %s: timed out after 1 seconds' % name))

    @catches("catches: a hung gate hanging fleet.sh's read instead of holding the start")
    def test_slow_gate_holds(self):
        self.limited('slow')

    @catches("catches: a gate whose import hangs stalling the whole due read, since the limit started after imports")
    def test_slow_import_holds(self):
        self.limited('slowload')

    @catches('catches: gate code in a returned object (its __class__) running outside the time limit')
    def test_slow_result_type_holds(self):
        self.limited('slowclass')

    @catches("catches: gate code in a hold's reason (its __str__) running outside the time limit")
    def test_slow_reason_holds(self):
        self.limited('slowreason')

    @catches('catches: a reason with a newline forging a second due line')
    def test_reason_stays_on_one_line(self):
        self.assertEqual(self.gated(['multiline']), self.held('gate multiline: first second'))


class FleetSh(unittest.TestCase):
    def run_case(self, names):
        with tempfile.TemporaryDirectory() as d:
            copy = os.path.join(d, 'scripts')
            shutil.copytree(HERE, copy, ignore=shutil.ignore_patterns('__pycache__'))
            for n in names:
                with open(os.path.join(copy, 'gates', n + '.py'), 'w') as f:
                    f.write(GATES[n])
            env = dict(os.environ, TEST_ONLY=CASE, FLEET_SH=os.path.join(copy, 'fleet.sh'), TEST_JOBS='1')
            env.pop('TEST_SHARD', None)
            return subprocess.run(['sh', os.path.join(HERE, 'test.sh')], env=env, capture_output=True,
                                  text=True, timeout=600)

    @catches("catches: the gate call changing fleet.sh's output when no gate exists")
    def test_no_gates_keeps_the_start_unchanged(self):
        p = self.run_case([])
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    @catches("catches: fleet.sh's gate call mangling output when every gate says ok")
    def test_ok_gate_keeps_the_start_unchanged(self):
        p = self.run_case(['ok'])
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    @catches('catches: fleet.sh not calling the gates before a start, so a hold still starts')
    def test_hold_gate_turns_the_start_into_a_held_line(self):
        p = self.run_case(['hold'])
        self.assertNotEqual(p.returncode, 0)
        self.assertIn('-start #13: W3: widget page (spec #10)', p.stdout)
        self.assertIn('+look #13: start held by gate hold: synthetic hold for #13; tried again on the next wake',
                      p.stdout)

    @catches('catches: fleet.sh letting a start through when a gate raises (fails open)')
    def test_erroring_gate_holds_the_start(self):
        p = self.run_case(['boom'])
        self.assertIn('+look #13: start held by gate boom: failed (RuntimeError); tried again on the next wake',
                      p.stdout)
        self.assertNotIn('+start #13', p.stdout)


class BundledWake(unittest.TestCase):
    def stage_skills(self, root, gates=None, include_init=True):
        skills = os.path.join(root, 'plugin cache', 'skills')
        scripts = os.path.join(skills, 'launch-fleet', 'scripts')
        for rel in (os.path.join(scripts, 'carried'), os.path.join(scripts, 'github-app'),
                    os.path.join(skills, 'to-tickets'), os.path.join(skills, 'setup', 'scripts')):
            os.makedirs(rel, exist_ok=True)
        for src, dst in (
            ('loop.sh', 'loop.sh'), ('fleet.sh', 'fleet.sh'), ('records.py', 'records.py'),
            ('budget.py', 'budget.py'), ('carried/alarm.py', 'carried/alarm.py'),
            ('github-app/agent-token.py', 'github-app/agent-token.py'),
        ):
            shutil.copy(os.path.join(HERE, src), os.path.join(scripts, dst))
        for name in ('revision.sh', 'check-links.sh'):
            shutil.copy(os.path.join(HERE, '..', '..', 'to-tickets', name), os.path.join(skills, 'to-tickets', name))
        shutil.copy(os.path.join(HERE, '..', '..', 'setup', 'scripts', 'settings.py'),
                    os.path.join(skills, 'setup', 'scripts', 'settings.py'))
        if gates is not None:
            gdir = os.path.join(scripts, 'gates')
            os.makedirs(gdir, exist_ok=True)
            if include_init:
                shutil.copy(INIT, os.path.join(gdir, '__init__.py'))
            for name, content in gates.items():
                with open(os.path.join(gdir, name), 'w', encoding='utf-8') as f:
                    f.write(content)
        return skills

    def bundle(self, skills, repo='synthetic-owner/synthetic-repo'):
        loop_sh = os.path.join(skills, 'launch-fleet', 'scripts', 'loop.sh')
        return subprocess.run(['sh', loop_sh, '--bundle', repo], capture_output=True, text=True, timeout=60)

    def run_bundled_wake(self, work, bundle_text, fleet_md=None, runs_map=None):
        os.makedirs(work, exist_ok=True)
        bundle_path = os.path.join(work, 'bundled-loop.sh')
        with open(bundle_path, 'w', encoding='utf-8') as f:
            f.write(bundle_text)
        syntax = subprocess.run(['sh', '-n', bundle_path], capture_output=True, text=True, timeout=30)
        self.assertEqual(syntax.returncode, 0, syntax.stderr)
        bin_dir, remote, runtime, state = [os.path.join(work, n) for n in ('bin', 'remote', 'runtime', 'state')]
        for d in (bin_dir, remote, runtime, state):
            os.makedirs(d, exist_ok=True)
        fix = os.path.join(HERE, 'fixtures')
        gh_path = os.path.join(bin_dir, 'gh')
        with open(gh_path, 'w', encoding='utf-8') as f:
            f.write('#!/bin/sh\nexec "%s" -I -S "%s" "$@"\n' % (sys.executable, os.path.join(fix, 'gh.py')))
        os.chmod(gh_path, 0o755)
        subprocess.run(['git', '-C', remote, 'init', '-q'], check=True)
        (Path(remote) / 'version').write_text('one\n', encoding='utf-8')
        if fleet_md is not None:
            fdir = Path(remote) / 'docs' / 'agents'
            fdir.mkdir(parents=True, exist_ok=True)
            (fdir / 'fleet.md').write_text(fleet_md, encoding='utf-8')
        subprocess.run(['git', '-C', remote, 'add', '-A'], check=True)
        subprocess.run(['git', '-C', remote, '-c', 'user.name=synthetic', '-c', 'user.email=synthetic@example.invalid',
                        'commit', '-qm', 'one'], check=True)
        world = json.loads((Path(fix) / 'check.json').read_text(encoding='utf-8'))
        for issue in world['issues']:
            if issue['number'] == 12:
                issue['state'] = 'CLOSED'
                issue['comments'].append({'id': 1202, 'at': '2026-11-01T11:05:00Z', 'body': 'launch-fleet: archived'})
        world['pulls'].append(dict(world['pulls'][0], number=22, closes=[12], mergedAt='2026-11-01T11:00:00Z',
                                   files=[{'filename': 'src/store/store.rs', 'status': 'modified'}]))
        world_path = Path(work) / 'world.json'
        world_path.write_text(json.dumps(world), encoding='utf-8')
        env = {k: v for k, v in os.environ.items() if k not in (
            'GH_TOKEN', 'GITHUB_TOKEN', 'OPENWIZ_GITHUB_APP_KEY', 'OPENWIZ_TOKEN_SERVICE',
            'LAUNCH_FLEET_OVERLOAD_INPUT', 'LAUNCH_FLEET_OVERLOAD_STATE', 'LAUNCH_FLEET_OVERLOAD_SUPPLY',
            'LAUNCH_FLEET_REVISION', 'LAUNCH_FLEET_FLEET_MD', 'LAUNCH_FLEET_RUNS',
        )}
        env.update({
            'PATH': bin_dir + os.pathsep + env.get('PATH', ''), 'GH_REPO': 'synthetic-owner/synthetic-repo',
            'FAKE_GH_REMOTE': remote, 'FAKE_GH_WORLD': str(world_path), 'FAKE_GH_LOG': os.path.join(work, 'gh.log'),
            'LAUNCH_FLEET_HOME': os.path.join(work, 'home'), 'LAUNCH_FLEET_CACHE': os.path.join(work, 'cache'),
            'LAUNCH_FLEET_STATE_DIR': state, 'LAUNCH_FLEET_NOW': '1793534400', 'TMPDIR': runtime,
        })
        rev = subprocess.run(['sh', os.path.join(fix, 'revision.sh'), '10'], env=env,
                             capture_output=True, check=True).stdout
        fp = hashlib.sha256(rev).hexdigest()
        for issue in world['issues']:
            for c in issue.get('comments', []):
                c['body'] = c['body'].replace('@@FP@@', fp)
        world_path.write_text(json.dumps(world), encoding='utf-8')
        if runs_map is not None:
            (Path(state) / 'runs.json').write_text(
                json.dumps({'repo': 'synthetic-owner/synthetic-repo', 'runs': runs_map}), encoding='utf-8')
        return subprocess.run(['sh', bundle_path], cwd=work, env=env, capture_output=True, text=True, timeout=120), runtime, state

    @catches('catches: loop.sh --bundle omitting installed start gates or the runtime gates folder so a bundled wake still starts despite a holding gate')
    def test_bundled_wake_with_holding_gate_holds_start_and_prints_reason(self):
        with tempfile.TemporaryDirectory() as work:
            skills = self.stage_skills(work, gates={'b_ok.py': GATES['ok'], 'a_hold.py': GATES['hold']})
            gen = self.bundle(skills)
            self.assertEqual((gen.returncode, gen.stderr), (0, ''))
            shutil.rmtree(os.path.join(work, 'plugin cache'))
            p, runtime, _ = self.run_bundled_wake(work, gen.stdout)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(p.stdout,
                             'look #13: start held by gate a_hold: synthetic hold for #13; tried again on the next wake\n')
            self.assertEqual(os.listdir(runtime), [])

    @catches('catches: a scheduled wake bundle with Tempo enabled offering starts at Max agents capacity')
    def test_bundled_wake_with_tempo_at_capacity_holds_start(self):
        tempo_src = (Path(HERE) / 'gates' / 'tempo.py').read_text(encoding='utf-8')
        with tempfile.TemporaryDirectory() as work:
            skills = self.stage_skills(work, gates={'tempo.py': tempo_src})
            gen = self.bundle(skills)
            self.assertEqual((gen.returncode, gen.stderr), (0, ''))
            shutil.rmtree(os.path.join(work, 'plugin cache'))
            fleet_md = '# Fleet\n\n## Tempo\n\n| Setting | Value |\n| --- | --- |\n| Max agents | 1 |\n'
            p, runtime, state = self.run_bundled_wake(
                work, gen.stdout, fleet_md=fleet_md, runs_map={'10': {'host': 'local', 'run': 'run-10'}},
            )
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(
                p.stdout,
                'look #13: start held by gate tempo: agent cap reached: 1 of 1 agents running; tried again on the next wake\n',
            )
            self.assertEqual(os.listdir(runtime), [])
            row = json.loads((Path(state) / 'tempo' / 'events.jsonl').read_text(encoding='utf-8').splitlines()[0])
            self.assertEqual((row['action'], row['limit']), ('raise', {'max_agents': 1}))

    @catches('catches: loop.sh --bundle changing the generated bundle when no gate files are installed')
    def test_no_gate_files_bundle_matches_main_and_starts(self):
        with tempfile.TemporaryDirectory() as work:
            bundles = [
                self.bundle(self.stage_skills(os.path.join(work, 'none'), gates=None)),
                self.bundle(self.stage_skills(os.path.join(work, 'empty'), gates={}, include_init=False)),
                self.bundle(self.stage_skills(os.path.join(work, 'init'), gates={'.hidden.py': GATES['hold']},
                                              include_init=True)),
            ]
            for res in bundles:
                self.assertEqual((res.returncode, res.stderr), (0, ''))
            self.assertEqual(bundles[0].stdout, bundles[1].stdout)
            self.assertEqual(bundles[0].stdout, bundles[2].stdout)
            bootstrap = bundles[0].stdout.split('cat > "$runtime/skills/launch-fleet/scripts/loop.sh"', 1)[0]
            self.assertNotIn('launch-fleet/scripts/gates', bootstrap)
            emitted = re.findall(r'^cat > "\$runtime/skills/([^"]+)" <<', bundles[0].stdout, re.M)
            self.assertFalse(any(p.startswith('launch-fleet/scripts/gates/') for p in emitted), emitted)
            p, runtime, _ = self.run_bundled_wake(os.path.join(work, 'run'), bundles[0].stdout)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(p.stdout, 'start #13: W3: widget page (spec #10)\n')
            self.assertEqual(os.listdir(runtime), [])

    @catches('catches: loop.sh --bundle emitting a partial or unsafe bundle when __init__.py is missing, a gate collides with the heredoc delimiter, or a gate filename or folder is unsafe or unreadable')
    def test_bundle_refuses_incomplete_or_unsafe_gates_without_output(self):
        with tempfile.TemporaryDirectory() as work:
            cases = [
                ('no-init', {'hold.py': GATES['hold']}, False, 'gates/__init__.py'),
                ('delim', {'hold.py': GATES['hold'] + '\nOPENWIZ_BUNDLED_HELPER_EOF\n'}, True, 'heredoc delimiter'),
                ('bad-space', {'bad name.py': GATES['hold']}, True, 'unsafe gate filename'),
                ('bad-dash', {'-bad.py': GATES['hold']}, True, 'unsafe gate filename'),
            ]
            for slug, gates, init, err_needle in cases:
                res = self.bundle(self.stage_skills(os.path.join(work, slug), gates=gates, include_init=init))
                self.assertEqual((res.returncode, res.stdout), (2, ''), slug)
                self.assertIn(err_needle, res.stderr)
            if os.geteuid() != 0:
                s_unreadable = self.stage_skills(os.path.join(work, 'unreadable'), gates={'hold.py': GATES['hold']})
                gdir = os.path.join(s_unreadable, 'launch-fleet', 'scripts', 'gates')
                os.chmod(gdir, 0)
                try:
                    r4 = self.bundle(s_unreadable)
                finally:
                    os.chmod(gdir, stat.S_IRWXU)
                self.assertEqual((r4.returncode, r4.stdout), (2, ''))
                self.assertIn('gates', r4.stderr)


if __name__ == '__main__':
    unittest.main(verbosity=2)
