import os
import shutil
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


if __name__ == '__main__':
    unittest.main(verbosity=2)
