"""Start gates (openwizdev/OpenWiz#6011): gates/__init__.py and fleet.sh's one call.

Run from anywhere: python3 -I skills/launch-fleet/scripts/test-gates.py
Synthetic gates only; the fleet.sh cases run test.sh's own synthetic GitHub.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
INIT = os.path.join(HERE, 'gates', '__init__.py')
CASE = 'nightly: absent workflow preserves other due work'  # prints `start #13: ...`

GATES = {
    'ok': 'from gates import ok\ndef check(start):\n    return ok()\n',
    'hold': 'from gates import hold\ndef check(start):\n    return hold("synthetic hold for #%d" % start["number"])\n',
    'boom': 'def check(start):\n    raise RuntimeError("synthetic private detail")\n',
    'odd': 'def check(start):\n    return True\n',
    'broken': 'def check(start:\n',
    'nocheck': 'X = 1\n',
    'slow': 'import time\ndef check(start):\n    time.sleep(60)\n',
    'multiline': 'from gates import hold\ndef check(start):\n    return hold("first\\nsecond")\n',
}

LINES = 'look #4: something else\nstart #13: W3: widget page (spec #10)\nmerge #12 at abc\n'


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

    def test_ok_gate_passes_every_line(self):
        # catches: an ok gate that still rewrites or drops a start or another line
        self.assertEqual(self.gated(['ok']), LINES)

    def test_no_gate_file_passes_every_line(self):
        # catches: the runner holding starts when the folder has only __init__.py
        self.assertEqual(self.gated([]), LINES)

    def test_empty_input(self):
        # catches: the runner inventing output on an empty due list
        self.assertEqual(self.gated(['hold'], ''), '')

    def test_hold_leaves_the_start_with_its_reason(self):
        # catches: a hold that still prints `start #N` (the start would run) or loses the reason
        self.assertEqual(self.gated(['hold']), self.held('gate hold: synthetic hold for #13'))

    def test_first_hold_wins_in_name_order(self):
        # catches: gates run in directory order, or a later ok overriding an earlier hold
        self.assertEqual(self.gated(['hold', 'ok']), self.held('gate hold: synthetic hold for #13'))

    def test_raising_gate_holds_without_its_message(self):
        # catches: an erroring gate letting the start through (fails open) or echoing its message
        out = self.gated(['boom'])
        self.assertEqual(out, self.held('gate boom: failed (RuntimeError)'))
        self.assertNotIn('private', out)

    def test_unknown_result_holds(self):
        # catches: a truthy non-ok() result being taken as ok
        self.assertEqual(self.gated(['odd']), self.held('gate odd: returned neither ok() nor hold()'))

    def test_unloadable_gate_holds(self):
        # catches: a syntax error or missing check() crashing the read or skipping the gate
        self.assertEqual(self.gated(['broken']), self.held('gate broken: could not be loaded'))
        self.assertEqual(self.gated(['nocheck']), self.held('gate nocheck: could not be loaded'))

    def test_slow_gate_holds(self):
        # catches: a hung gate hanging fleet.sh's read instead of holding the start
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, 'slow.py'), 'w') as f:
                f.write(GATES['slow'])
            shutil.copy(INIT, os.path.join(d, '__init__.py'))
            code = 'import sys; sys.path.insert(0, %r); import gates; gates.LIMIT = 1; sys.exit(gates.main())' % os.path.dirname(d)
            p = subprocess.run([sys.executable, '-I', '-c', code.replace("import gates", "import importlib; gates = importlib.import_module(%r)" % os.path.basename(d))],
                               input=LINES, capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout, self.held('gate slow: timed out after 1 seconds'))

    def test_reason_stays_on_one_line(self):
        # catches: a reason with a newline forging a second due line
        self.assertEqual(self.gated(['multiline']), self.held('gate multiline: first second'))


class FleetSh(unittest.TestCase):
    """fleet.sh with gates dropped into a copy of this folder, on test.sh's synthetic case."""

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

    def test_no_gates_keeps_the_start_unchanged(self):
        # catches: the gate call changing fleet.sh's output when no gate exists
        p = self.run_case([])
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_ok_gate_keeps_the_start_unchanged(self):
        # catches: fleet.sh's gate call mangling output when every gate says ok
        p = self.run_case(['ok'])
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_hold_gate_turns_the_start_into_a_held_line(self):
        # catches: fleet.sh not calling the gates before a start, so a hold still starts
        p = self.run_case(['hold'])
        self.assertNotEqual(p.returncode, 0)
        self.assertIn('-start #13: W3: widget page (spec #10)', p.stdout)
        self.assertIn('+look #13: start held by gate hold: synthetic hold for #13; tried again on the next wake',
                      p.stdout)

    def test_erroring_gate_holds_the_start(self):
        # catches: fleet.sh letting a start through when a gate raises (fails open)
        p = self.run_case(['boom'])
        self.assertIn('+look #13: start held by gate boom: failed (RuntimeError); tried again on the next wake',
                      p.stdout)
        self.assertNotIn('+start #13', p.stdout)


if __name__ == '__main__':
    unittest.main(verbosity=2)
