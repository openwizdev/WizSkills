import ast
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
GATES_DIR = HERE / 'gates'
INIT = GATES_DIR / '__init__.py'
TEMPO = GATES_DIR / 'tempo.py'
NOW = 1797400800
NOW_ISO = '2026-12-16T06:00:00Z'
HOUR_AGO_ISO = '2026-12-16T05:00:00Z'
RECENT_ISO = '2026-12-16T05:30:00Z'
OLD_ISO = '2026-12-16T04:00:00Z'
VERY_OLD_ISO = '2026-12-10T06:00:00Z'
PRIOR_RESET_ISO = '2026-12-16T05:30:00Z'
CURRENT_RESET_ISO = '2026-12-16T10:30:00Z'
CASE = 'nightly: absent workflow preserves other due work'
LINES = 'look #4: something else\nstart #13: W3: widget page (spec #10)\nmerge #12 at abc\n'
TWO_STARTS = (
    'start #13: W3: widget page (spec #10)\n'
    'start #14: W4: billing page (spec #10)\n'
    'start #15: W5: admin page (spec #10)\n'
)

FAKE_OPENWIZ = """#!/bin/sh
if [ -n "${FAKE_OPENWIZ_LOG:-}" ]; then
  printf '%s\\n' "$*" >> "$FAKE_OPENWIZ_LOG"
fi
if [ -n "${FAKE_OPENWIZ_ENV_LOG:-}" ]; then
  printf 'GH=%s GITHUB=%s KEY=%s\\n' "${GH_TOKEN:-unset}" "${GITHUB_TOKEN:-unset}" "${OPENWIZ_GITHUB_APP_KEY:-unset}" >> "$FAKE_OPENWIZ_ENV_LOG"
fi
case "${FAKE_OPENWIZ_MODE:-ok}" in
  ok)
    cat "$FAKE_OPENWIZ_JSON" ;;
  badjson)
    printf '{not json\\n' ;;
  badschema)
    printf '{"schema":"wrong.v1","lanes":[]}\\n' ;;
  fail)
    printf 'SYNTHETIC_SECRET_ERR\\n' >&2
    exit 1 ;;
  hang)
    printf '%s\\n' "$$" > "$FAKE_OPENWIZ_HANG_PID"
    sleep 60 ;;
esac
"""

TRAP_BIN = """#!/bin/sh
printf '%s %s\\n' "$(basename "$0")" "$*" >> "$FAKE_NET_LOG"
exit 99
"""


def catches(reason):
    if not reason.startswith('catches: '):
        raise ValueError(reason)

    def mark(fn):
        fn.catches = reason
        return fn

    return mark


def make_usage(lanes):
    return json.dumps({'schema': 'openwiz.usage.v1', 'lanes': lanes})


def healthy_lanes(left_credits=None):
    lane = {
        'lane': 'local:claude:demo',
        'label': 'demo',
        'driver': 'local',
        'source': 'local meter',
        'status': 'signed-in',
        'windows': [{'label': '5h', 'used_percent': 25, 'resets_at': '2026-12-16T09:00:00Z'}],
        'checked_at': NOW_ISO,
    }
    if left_credits is not None:
        lane['left'] = {'amount': left_credits, 'unit': 'credits'}
    return [lane]


def unavailable_lanes():
    return [{
        'lane': 'local:claude:demo',
        'label': 'demo',
        'driver': 'local',
        'source': 'local meter',
        'status': 'unavailable',
        'reason': 'probe-failed',
        'message': 'probe failed',
        'windows': [],
        'checked_at': NOW_ISO,
    }]


def history_row(checked_at, left_credits=None, status='signed-in', resets_at=CURRENT_RESET_ISO, lane='local:claude:demo'):
    row = {
        'lane': lane,
        'label': 'demo',
        'driver': 'local',
        'source': 'local meter',
        'status': status,
        'windows': [] if status != 'signed-in' else [{'label': '5h', 'used_percent': 25, 'resets_at': resets_at}],
        'checked_at': checked_at,
    }
    if status == 'unavailable':
        row['reason'] = 'probe-failed'
        row['message'] = 'probe failed'
    if left_credits is not None and status == 'signed-in':
        row['left'] = {'amount': left_credits, 'unit': 'credits'}
    return row


def write_exec(path, text):
    path.write_text(text, encoding='utf-8')
    path.chmod(0o755)


class TempoEnv:
    def __init__(self, root):
        self.root = Path(root)
        self.cwd = self.root / 'repo'
        self.state = self.root / 'state'
        self.bin = self.root / 'bin'
        self.cwd.mkdir()
        self.state.mkdir()
        self.bin.mkdir()
        self.net_log = self.root / 'net.log'
        self.openwiz_log = self.root / 'openwiz.log'
        self.openwiz_env_log = self.root / 'openwiz-env.log'
        self.openwiz_json = self.root / 'usage.json'
        self.hang_pid = self.root / 'hang.pid'
        self.runs = self.state / 'runs.json'
        self.costs = self.state / 'costs.jsonl'
        self.events = self.state / 'tempo' / 'events.jsonl'
        self.openwiz_json.write_text(make_usage(healthy_lanes()), encoding='utf-8')
        write_exec(self.bin / 'openwiz', TRAP_BIN)
        for tool in ('gh', 'room-cli', 'curl', 'wget'):
            write_exec(self.bin / tool, TRAP_BIN)

    def write_fleet(self, body):
        p = self.cwd / 'docs' / 'agents' / 'fleet.md'
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding='utf-8')
        return p

    def write_runs(self, runs_map, repo='example/project'):
        self.runs.write_text(json.dumps({'repo': repo, 'runs': runs_map}), encoding='utf-8')
        return self.runs

    def write_costs(self, rows):
        text = ''.join((r if isinstance(r, str) else json.dumps(r)) + '\n' for r in rows)
        self.costs.write_text(text, encoding='utf-8')
        return self.costs

    def write_history(self, rows):
        p = self.cwd / '.openwiz' / 'usage' / 'history.v1.jsonl'
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(''.join((r if isinstance(r, str) else json.dumps(r)) + '\n' for r in rows), encoding='utf-8')
        return p

    def env(self, extra=None, include_runs=True, include_costs=False, include_openwiz=True):
        path = os.environ.get('PATH', '')
        if include_openwiz:
            path = f'{self.bin}{os.pathsep}{path}'
        else:
            no_ow = self.root / 'bin-no-ow'
            no_ow.mkdir(exist_ok=True)
            for tool in ('gh', 'room-cli', 'curl', 'wget'):
                write_exec(no_ow / tool, TRAP_BIN)
            path = f'{no_ow}{os.pathsep}{path}'
        env = {
            'PATH': path,
            'HOME': str(self.root / 'home'),
            'LAUNCH_FLEET_STATE_DIR': str(self.state),
            'LAUNCH_FLEET_NOW': str(NOW),
            'FAKE_NET_LOG': str(self.net_log),
            'FAKE_OPENWIZ_LOG': str(self.openwiz_log),
            'FAKE_OPENWIZ_ENV_LOG': str(self.openwiz_env_log),
            'FAKE_OPENWIZ_JSON': str(self.openwiz_json),
            'FAKE_OPENWIZ_HANG_PID': str(self.hang_pid),
            'GH_TOKEN': 'synthetic-token-must-not-reach-openwiz',
            'GITHUB_TOKEN': 'synthetic-token-must-not-reach-openwiz',
            'OPENWIZ_GITHUB_APP_KEY': 'synthetic-key-must-not-reach-openwiz',
        }
        if include_runs:
            env['LAUNCH_FLEET_RUNS'] = str(self.runs)
        if include_costs:
            env['LAUNCH_FLEET_COSTS'] = str(self.costs)
        if extra:
            for k, v in extra.items():
                if v is None:
                    env.pop(k, None)
                else:
                    env[k] = v
        return env

    def run_gate(self, text=LINES, **kwargs):
        self.assert_exists_tempo()
        return subprocess.run(
            [sys.executable, '-I', str(INIT)],
            input=text,
            cwd=str(self.cwd),
            env=self.env(**kwargs),
            capture_output=True,
            text=True,
            timeout=30,
        )

    def assert_exists_tempo(self):
        if not TEMPO.is_file():
            raise AssertionError('missing gate file: ' + str(TEMPO))

    def read_events(self):
        if not self.events.exists():
            return []
        return [json.loads(line) for line in self.events.read_text(encoding='utf-8').splitlines() if line.strip()]


class TempoGateTests(unittest.TestCase):
    @catches('catches: absent Tempo table altering due lines, writing events, or running openwiz/network commands')
    def test_no_tempo_table_keeps_start_path_byte_identical(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = TempoEnv(tmp)
            r1 = t.run_gate(LINES)
            self.assertEqual(r1.returncode, 0, r1.stderr)
            self.assertEqual(r1.stdout, LINES)
            self.assertEqual(r1.stderr, '')
            self.assertFalse(t.events.exists())
            self.assertFalse(t.openwiz_log.exists())
            self.assertFalse(t.net_log.exists())

            t.write_fleet('# Fleet\n\n## CI checks\n\n| Check | Runs |\n| --- | --- |\n| `ci` | all |\n')
            r2 = t.run_gate(LINES)
            self.assertEqual(r2.returncode, 0, r2.stderr)
            self.assertEqual(r2.stdout, LINES)
            self.assertFalse(t.events.exists())
            self.assertFalse(t.openwiz_log.exists())
            self.assertFalse(t.net_log.exists())

    @catches('catches: agent cap of 2 with 2 running agents across hosts admitting a 3rd start or omitting cap/count')
    def test_agent_cap_holds_at_cap_and_names_cap_and_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = TempoEnv(tmp)
            t.write_fleet('# Fleet\n\n## Tempo\n\n| Setting | Value |\n| --- | --- |\n| Max agents | 2 |\n')
            t.write_runs({
                '10': {'host': 'local', 'run': 'run-10'},
                '11': {'host': 'vps', 'run': 'run-11'},
                '12': {'host': 'boat', 'run': 'run-12', 'stopped': True},
            })
            r = t.run_gate(LINES)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn('look #13: start held by gate tempo:', r.stdout)
            self.assertNotIn('start #13:', r.stdout)
            self.assertIn('2', r.stdout)
            self.assertIn('2 of 2', r.stdout)
            events = t.read_events()
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0]['action'], 'raise')
            self.assertEqual(events[0]['time'], NOW_ISO)
            self.assertEqual(events[0]['reading'], {'agents': 2})
            self.assertEqual(events[0]['limit'], {'max_agents': 2})

            t.write_runs({'10': {'host': 'local', 'run': 'run-10'}})
            r2 = t.run_gate(TWO_STARTS, extra={'LAUNCH_FLEET_NOW': str(NOW + 60)})
            self.assertEqual(r2.returncode, 0, r2.stderr)
            out_lines = r2.stdout.splitlines()
            self.assertTrue(out_lines[0].startswith('start #13:'), r2.stdout)
            self.assertIn('look #14: start held by gate tempo:', out_lines[1])
            self.assertIn('2 of 2', out_lines[1])
            self.assertIn('look #15: start held by gate tempo:', out_lines[2])

            t.write_fleet('# Fleet\n\n## Tempo\n\n| Setting | Value |\n| --- | --- |\n| Max agents | 0 |\n')
            t.write_runs({})
            r3 = t.run_gate(LINES, extra={'LAUNCH_FLEET_NOW': str(NOW + 120)})
            self.assertIn('look #13: start held by gate tempo:', r3.stdout)
            self.assertIn('0 of 0', r3.stdout)

    @catches('catches: release after an agent-cap hold failing to append a lower event or truncating prior raise events')
    def test_agent_cap_release_appends_lower_event(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = TempoEnv(tmp)
            t.write_fleet('# Fleet\n\n## Tempo\n\n| Setting | Value |\n| --- | --- |\n| Max agents | 2 |\n')
            t.write_runs({
                '10': {'host': 'local', 'run': 'run-10'},
                '11': {'host': 'vps', 'run': 'run-11'},
            })
            r1 = t.run_gate(LINES)
            self.assertIn('look #13: start held by gate tempo:', r1.stdout)
            first_bytes = t.events.read_bytes()

            t.write_runs({
                '10': {'host': 'local', 'run': 'run-10'},
                '11': {'host': 'vps', 'run': 'run-11', 'stopped': True},
            })
            r2 = t.run_gate(LINES, extra={'LAUNCH_FLEET_NOW': str(NOW + 120)})
            self.assertEqual(r2.stdout, LINES)
            second_bytes = t.events.read_bytes()
            self.assertTrue(second_bytes.startswith(first_bytes))
            events = t.read_events()
            self.assertEqual([e['action'] for e in events], ['raise', 'lower'])
            self.assertEqual(events[1]['reading'], {'agents': 1})
            self.assertEqual(events[1]['limit'], {'max_agents': 2})

            r3 = t.run_gate(LINES, extra={'LAUNCH_FLEET_NOW': str(NOW + 240)})
            self.assertEqual(r3.stdout, LINES)
            self.assertEqual(t.events.read_bytes(), second_bytes)

    @catches('catches: hourly spend over the limit failing to hold, counting stale records, invoking live openwiz, or blocking spend at the limit')
    def test_spend_over_hourly_limit_holds_and_at_limit_allows(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = TempoEnv(tmp)
            t.write_fleet('# Fleet\n\n## Tempo\n\n| Setting | Value |\n| --- | --- |\n| Max spend per hour | 10 credits |\n')
            t.write_costs([
                {'time': OLD_ISO, 'credits': 50},
                {'time': RECENT_ISO, 'record': 'launch-fleet: cost: Ticket #10 cost (PR #20): builder 4.00 credits; total 4.00 credits, unknown tokens'},
                {'time': NOW_ISO, 'credits': 6.5},
            ])
            r1 = t.run_gate(LINES, include_costs=True)
            self.assertEqual(r1.returncode, 0, r1.stderr)
            self.assertIn('look #13: start held by gate tempo:', r1.stdout)
            self.assertIn('10.50', r1.stdout)
            self.assertIn('10', r1.stdout)
            self.assertFalse(t.net_log.exists())
            events = t.read_events()
            self.assertEqual(events[-1]['action'], 'raise')
            self.assertEqual(events[-1]['reading']['spend_per_hour'], '10.50')
            self.assertEqual(events[-1]['limit']['max_spend_per_hour'], '10')

            t.write_costs([
                {'time': OLD_ISO, 'credits': 50},
                {'time': RECENT_ISO, 'record': 'launch-fleet: cost: Ticket #10 cost (PR #20): builder 4.00 credits; total 4.00 credits, unknown tokens'},
                {'time': NOW_ISO, 'credits': 6.0},
            ])
            r2 = t.run_gate(LINES, include_costs=True, extra={'LAUNCH_FLEET_NOW': str(NOW + 60)})
            self.assertEqual(r2.stdout, LINES)
            self.assertEqual([e['action'] for e in t.read_events()], ['raise', 'lower'])

    @catches('catches: a usage delta substituting for an absent or incomplete cost feed, or overriding complete costs')
    def test_spend_requires_cost_feed_covering_the_hour(self):
        start = {'time': HOUR_AGO_ISO, 'credits': 2}
        end = {'time': NOW_ISO, 'credits': 3}
        for case, rows in (
            ('missing', None),
            ('empty', []),
            ('late start', [{'time': NOW - 3599, 'credits': 0}, end]),
            ('invalid baseline', [{'time': OLD_ISO}, end]),
            ('stale end', [start, {'time': NOW - 901, 'credits': 0}]),
            ('future only', [start, {'time': NOW + 1, 'credits': 0}]),
            ('partial write', [start, end, '{"time":']),
            ('duplicate key', [start, end, '{"time":1797400800,"credits":30,"credits":0}']),
        ):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as tmp:
                t = TempoEnv(tmp)
                t.write_fleet('## Tempo\n| Setting | Value |\n| --- | --- |\n| Max spend per hour | 10 credits |\n')
                t.write_history([history_row(HOUR_AGO_ISO, left_credits=100), history_row(NOW_ISO, left_credits=95)])
                if rows is not None:
                    t.write_costs(rows)
                held = t.run_gate()
                self.assertEqual(held.returncode, 0, held.stderr)
                self.assertIn('look #13: start held by gate tempo: spend per hour unknown', held.stdout)
                self.assertEqual(t.read_events()[-1]['reading']['spend_per_hour'], 'unknown')
                previous = t.events.read_bytes()

                t.write_history([history_row(HOUR_AGO_ISO, left_credits=100), history_row(NOW_ISO, left_credits=85)])
                feed = t.write_costs([end, start]).read_bytes()
                retry = t.run_gate()
                self.assertEqual(retry.returncode, 0, retry.stderr)
                self.assertEqual(retry.stdout, LINES)
                self.assertEqual(t.costs.read_bytes(), feed)
                self.assertTrue(t.events.read_bytes().startswith(previous))
                self.assertEqual([e['action'] for e in t.read_events()], ['raise', 'lower'])
                self.assertEqual(t.read_events()[-1]['reading']['spend_per_hour'], '5.00')
                t.write_history(['{broken'])
                self.assertEqual(t.run_gate().stdout, LINES)
                self.assertFalse(t.net_log.exists())

    @catches('catches: exact-second cost coverage holding fresh feeds, or stale costs counting as current coverage')
    def test_spend_cost_feed_freshness(self):
        for case, age, max_age, admits in (
            ('one second old', 1, None, True),
            ('default boundary', 900, None, True),
            ('past default', 901, None, False),
            ('override boundary', 60, '60', True),
            ('past override', 61, '60', False),
            ('invalid override uses default', 900, 'invalid', True),
            ('override cannot reach before the hour', 3601, '7200', False),
        ):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as tmp:
                t = TempoEnv(tmp)
                t.write_fleet('## Tempo\n| Setting | Value |\n| --- | --- |\n| Max spend per hour | 10 credits |\n')
                t.write_costs([{'time': NOW - 3601, 'credits': 50}, {'time': NOW - age, 'credits': 5}])
                result = t.run_gate(extra={'LAUNCH_FLEET_TEMPO_MAX_AGE': max_age})
                self.assertEqual(result.returncode, 0, result.stderr)
                if admits:
                    self.assertEqual(result.stdout, LINES)
                else:
                    self.assertIn('look #13: start held by gate tempo: spend per hour unknown', result.stdout)
                    self.assertEqual(t.read_events()[-1]['reading']['spend_per_hour'], 'unknown')

    @catches('catches: unknown spend or usage reading failing open with a spend limit, or blocking when only Max agents is set')
    def test_unknown_spend_holds_when_spend_limit_set_and_ignored_when_only_agent_cap_set(self):
        scenarios = [
            ('missing-costs-and-history', lambda t: None, {}),
            ('corrupt-costs', lambda t: t.write_costs(['{broken']), {'include_costs': True}),
            ('unknown-cost-record', lambda t: t.write_costs([{'time': RECENT_ISO, 'record': 'launch-fleet: cost unknown (PR #20)'}]), {'include_costs': True}),
            ('total-unknown-record', lambda t: t.write_costs([{'time': RECENT_ISO, 'record': 'launch-fleet: cost: Ticket #10 cost (PR #20): builder unknown; total unknown'}]), {'include_costs': True}),
            ('null-credits', lambda t: t.write_costs([{'time': RECENT_ISO, 'credits': None}]), {'include_costs': True}),
            ('unavailable-history-lane', lambda t: t.write_history([history_row(NOW_ISO, status='unavailable')]), {}),
            ('corrupt-history', lambda t: (t.write_costs([{'time': RECENT_ISO, 'credits': 1}]), t.write_history(['{not-json'])), {'include_costs': True}),
        ]
        for label, setup, kwargs in scenarios:
            with self.subTest(mode='spend-limit', case=label), tempfile.TemporaryDirectory() as tmp:
                t = TempoEnv(tmp)
                t.write_fleet('# Fleet\n\n## Tempo\n\n| Setting | Value |\n| --- | --- |\n| Max spend per hour | 10 credits |\n')
                setup(t)
                r = t.run_gate(LINES, **kwargs)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn('look #13: start held by gate tempo:', r.stdout, label)
                self.assertIn('unknown', r.stdout.lower(), label)
                self.assertFalse(t.net_log.exists(), label)

            with self.subTest(mode='agent-cap-only', case=label), tempfile.TemporaryDirectory() as tmp:
                t = TempoEnv(tmp)
                t.write_fleet('# Fleet\n\n## Tempo\n\n| Setting | Value |\n| --- | --- |\n| Max agents | 2 |\n')
                t.write_runs({'10': {'host': 'local', 'run': 'run-10'}})
                setup(t)
                r = t.run_gate(LINES, **kwargs)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(r.stdout, LINES, label)
                self.assertFalse(t.net_log.exists(), label)

    @catches('catches: tempo gate stopping, signalling, or editing any running agent or its runs record')
    def test_running_agents_never_stopped_signalled_or_edited(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = TempoEnv(tmp)
            driver_log = t.root / 'driver.log'
            adapter = t.root / 'adapters' / 'local'
            adapter.mkdir(parents=True)
            write_exec(adapter / 'driver', f'#!/bin/sh\nprintf "%s\\n" "$*" >> "{driver_log}"\nexit 99\n')
            child = subprocess.Popen([sys.executable, '-I', '-c', 'import time; time.sleep(30)'])
            try:
                t.write_runs({
                    '10': {'host': 'local', 'run': f'pid-{child.pid}'},
                    '11': {'host': 'vps', 'run': 'run-11'},
                })
                before_hash = hashlib.sha256(t.runs.read_bytes()).hexdigest()
                t.write_fleet(
                    '# Fleet\n\n## Tempo\n\n| Setting | Value |\n| --- | --- |\n'
                    '| Max agents | 2 |\n| Max spend per hour | 5 credits |\n'
                )
                t.write_costs([{'time': RECENT_ISO, 'credits': 20}])
                extra = {'OPENWIZ_ADAPTERS': str(t.root / 'adapters')}
                r1 = t.run_gate(LINES, include_costs=True, extra=extra)
                self.assertIn('look #13: start held by gate tempo:', r1.stdout)
                t.write_costs(['{broken'])
                r2 = t.run_gate(LINES, include_costs=True, extra={**extra, 'LAUNCH_FLEET_NOW': str(NOW + 60)})
                self.assertIn('look #13: start held by gate tempo:', r2.stdout)
                self.assertIsNone(child.poll())
                self.assertEqual(hashlib.sha256(t.runs.read_bytes()).hexdigest(), before_hash)
                self.assertFalse(driver_log.exists())
            finally:
                child.terminate()
                child.wait(timeout=5)

    @catches('catches: tempo gate making any network call or overwriting/rewriting tempo/events.jsonl')
    def test_events_file_is_append_only_local_and_zero_network_calls(self):
        self.assertTrue(TEMPO.is_file(), 'missing tempo.py')
        tree = ast.parse(TEMPO.read_text(encoding='utf-8'))
        forbidden = {'urllib', 'http', 'socket', 'requests', 'httpx', 'ssl', 'ftplib', 'smtplib', 'subprocess'}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertNotIn(alias.name.split('.')[0], forbidden)
            elif isinstance(node, ast.ImportFrom) and node.module:
                self.assertNotIn(node.module.split('.')[0], forbidden)

        with tempfile.TemporaryDirectory() as tmp:
            t = TempoEnv(tmp)
            t.write_fleet('# Fleet\n\n## Tempo\n\n| Setting | Value |\n| --- | --- |\n| Max agents | 1 |\n')
            t.write_runs({'10': {'host': 'local', 'run': 'run-10'}})
            t.run_gate(LINES)
            snap1 = t.events.read_bytes()
            mode = stat.S_IMODE(t.events.stat().st_mode)
            self.assertEqual(mode, 0o600)

            t.write_runs({'10': {'host': 'local', 'run': 'run-10', 'stopped': True}})
            t.run_gate(LINES, extra={'LAUNCH_FLEET_NOW': str(NOW + 60)})
            snap2 = t.events.read_bytes()
            self.assertTrue(snap2.startswith(snap1))

            t.write_runs({'10': {'host': 'local', 'run': 'run-10'}})
            t.run_gate(LINES, extra={'LAUNCH_FLEET_NOW': str(NOW + 120)})
            snap3 = t.events.read_bytes()
            self.assertTrue(snap3.startswith(snap2))
            self.assertEqual([e['action'] for e in t.read_events()], ['raise', 'lower', 'raise'])
            for ev in t.read_events():
                self.assertTrue({'time', 'reading', 'limit', 'action'} <= set(ev))
            self.assertFalse(t.net_log.exists())

    @catches('catches: malformed Tempo table, bad clock, or corrupt runs file failing open instead of holding')
    def test_malformed_policy_and_corrupt_runs_fail_closed(self):
        bad_tables = [
            ('duplicate-section', '## Tempo\n| Setting | Value |\n| --- | --- |\n| Max agents | 2 |\n\n## Tempo\n| Setting | Value |\n| --- | --- |\n| Max agents | 3 |\n'),
            ('unknown-setting', '## Tempo\n| Setting | Value |\n| --- | --- |\n| Max banana | 2 |\n'),
            ('negative-agents', '## Tempo\n| Setting | Value |\n| --- | --- |\n| Max agents | -1 |\n'),
            ('float-agents', '## Tempo\n| Setting | Value |\n| --- | --- |\n| Max agents | 2.5 |\n'),
            ('wrong-spend-unit', '## Tempo\n| Setting | Value |\n| --- | --- |\n| Max spend per hour | 10 dollars |\n'),
            ('negative-spend', '## Tempo\n| Setting | Value |\n| --- | --- |\n| Max spend per hour | -5 credits |\n'),
            ('empty-tempo-section', '## Tempo\n\nNo limits written here.\n'),
            ('duplicate-row', '## Tempo\n| Setting | Value |\n| --- | --- |\n| Max agents | 2 |\n| Max agents | 3 |\n'),
        ]
        for label, table in bad_tables:
            with self.subTest(case=label), tempfile.TemporaryDirectory() as tmp:
                t = TempoEnv(tmp)
                t.write_fleet('# Fleet\n\n' + table)
                r = t.run_gate(LINES)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn('look #13: start held by gate tempo:', r.stdout, label)

        with self.subTest(case='corrupt-runs'), tempfile.TemporaryDirectory() as tmp:
            t = TempoEnv(tmp)
            t.write_fleet('# Fleet\n\n## Tempo\n| Setting | Value |\n| --- | --- |\n| Max agents | 2 |\n')
            t.runs.write_text('{bad json', encoding='utf-8')
            r = t.run_gate(LINES)
            self.assertIn('look #13: start held by gate tempo:', r.stdout)

        with self.subTest(case='string-stopped-flag'), tempfile.TemporaryDirectory() as tmp:
            t = TempoEnv(tmp)
            t.write_fleet('# Fleet\n\n## Tempo\n| Setting | Value |\n| --- | --- |\n| Max agents | 2 |\n')
            t.write_runs({'10': {'host': 'local', 'run': 'run-10', 'stopped': 'false'}})
            r = t.run_gate(LINES)
            self.assertIn('look #13: start held by gate tempo:', r.stdout)

        with self.subTest(case='missing-explicit-fleet-md'), tempfile.TemporaryDirectory() as tmp:
            t = TempoEnv(tmp)
            r = t.run_gate(LINES, extra={'LAUNCH_FLEET_FLEET_MD': str(t.root / 'missing-fleet.md')})
            self.assertIn('look #13: start held by gate tempo:', r.stdout)

    @catches('catches: failed events write or partial trailing line truncating existing events or breaking retry')
    def test_events_write_failure_and_corrupt_tail_preserve_existing_data_and_allow_safe_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = TempoEnv(tmp)
            t.write_fleet('# Fleet\n\n## Tempo\n| Setting | Value |\n| --- | --- |\n| Max agents | 1 |\n')
            t.write_runs({'10': {'host': 'local', 'run': 'run-10'}})
            t.events.parent.mkdir(parents=True, exist_ok=True)
            seed = '{"action":"raise","limit":{"max_agents":1},"reading":{"agents":1},"time":"2026-12-16T05:00:00Z"}\n{"partial":'
            t.events.write_text(seed, encoding='utf-8')
            t.events.chmod(0o400)
            try:
                r1 = t.run_gate(LINES)
                self.assertIn('look #13: start held by gate tempo:', r1.stdout)
                self.assertEqual(t.events.read_text(encoding='utf-8'), seed)
            finally:
                t.events.chmod(0o600)

            r2 = t.run_gate(LINES, extra={'LAUNCH_FLEET_NOW': str(NOW + 60)})
            self.assertIn('look #13: start held by gate tempo:', r2.stdout)
            after = t.events.read_text(encoding='utf-8')
            self.assertTrue(after.startswith(seed))
            last_row = json.loads(after.splitlines()[-1])
            self.assertEqual(last_row['action'], 'raise')
            self.assertEqual(last_row['time'], '2026-12-16T06:01:00Z')

        with tempfile.TemporaryDirectory() as tmp:
            t = TempoEnv(tmp)
            t.write_fleet('# Fleet\n\n## Tempo\n| Setting | Value |\n| --- | --- |\n| Max agents | 1 |\n')
            t.write_runs({'10': {'host': 'local', 'run': 'run-10'}})
            target = t.root / 'outside.txt'
            target.write_text('keep-me\n', encoding='utf-8')
            t.events.parent.mkdir(parents=True, exist_ok=True)
            t.events.symlink_to(target)
            r = t.run_gate(LINES)
            self.assertIn('look #13: start held by gate tempo:', r.stdout)
            self.assertEqual(target.read_text(encoding='utf-8'), 'keep-me\n')

    @catches('catches: fleet.sh end-to-end start path breaking without Tempo or failing to hold with Tempo')
    def test_fleet_sh_end_to_end_with_and_without_tempo_table(self):
        self.assertTrue(TEMPO.is_file(), 'missing tempo.py')
        with tempfile.TemporaryDirectory() as tmp:
            t = TempoEnv(tmp)
            env_clear = dict(os.environ, TEST_ONLY=CASE, TEST_JOBS='1')
            env_clear.pop('TEST_SHARD', None)
            r_clear = subprocess.run(['sh', str(HERE / 'test.sh')], env=env_clear, capture_output=True, text=True, timeout=600)
            self.assertEqual(r_clear.returncode, 0, r_clear.stdout + r_clear.stderr)

            fleet_file = t.write_fleet('# Fleet\n\n## Tempo\n\n| Setting | Value |\n| --- | --- |\n| Max agents | 1 |\n')
            t.write_runs({'10': {'host': 'local', 'run': 'run-10'}})
            env_hold = dict(
                os.environ,
                TEST_ONLY=CASE,
                TEST_JOBS='1',
                LAUNCH_FLEET_FLEET_MD=str(fleet_file),
                LAUNCH_FLEET_RUNS=str(t.runs),
                LAUNCH_FLEET_STATE_DIR=str(t.state),
                LAUNCH_FLEET_NOW=str(NOW),
            )
            env_hold.pop('TEST_SHARD', None)
            r_hold = subprocess.run(['sh', str(HERE / 'test.sh')], env=env_hold, capture_output=True, text=True, timeout=600)
            self.assertNotEqual(r_hold.returncode, 0)
            self.assertIn('-start #13: W3: widget page (spec #10)', r_hold.stdout)
            self.assertIn('+look #13: start held by gate tempo: agent cap reached: 1 of 1 agents running; tried again on the next wake',
                          r_hold.stdout)
            self.assertEqual([e['action'] for e in t.read_events()], ['raise'])

    @catches('catches: runs-file refresh mid-wake clearing prior wake admissions and admitting more starts than Max agents (R2)')
    def test_runs_file_refresh_retains_wake_admissions_and_reconciles_live_entries(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = TempoEnv(tmp)
            t.write_fleet('# Fleet\n\n## Tempo\n\n| Setting | Value |\n| --- | --- |\n| Max agents | 2 |\n')
            t.write_runs({})
            probe = (
                'import importlib.util, json, os, pathlib, sys\n'
                'init = importlib.util.spec_from_file_location("gates", sys.argv[1])\n'
                'g = importlib.util.module_from_spec(init); init.loader.exec_module(g)\n'
                'sys.modules["gates"] = g\n'
                'spec = importlib.util.spec_from_file_location("gates.tempo", sys.argv[2])\n'
                'tempo = importlib.util.module_from_spec(spec); spec.loader.exec_module(tempo)\n'
                'runs = pathlib.Path(os.environ["LAUNCH_FLEET_RUNS"])\n'
                'r1 = repr(tempo.check({"number": 101}))\n'
                'runs.write_text(json.dumps({"repo": "example/project", "runs": {"99": {"host": "local", "run": "r99", "stopped": True}}}))\n'
                'r2 = repr(tempo.check({"number": 102}))\n'
                'r3 = repr(tempo.check({"number": 103}))\n'
                'runs.write_text(json.dumps({"repo": "example/project", "runs": {"101": {"host": "local", "run": "r101"}, "102": {"host": "vps", "run": "r102", "stopped": True}}}))\n'
                'r4 = repr(tempo.check({"number": 104}))\n'
                'r5 = repr(tempo.check({"number": 105}))\n'
                'print(json.dumps([r1, r2, r3, r4, r5]))\n'
            )
            p = subprocess.run(
                [sys.executable, '-I', '-c', probe, str(INIT), str(TEMPO)],
                cwd=str(t.cwd),
                env=t.env(),
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(p.returncode, 0, p.stderr)
            out = json.loads(p.stdout)
            self.assertEqual(out[0], 'ok()', out)
            self.assertEqual(out[1], 'ok()', out)
            self.assertIn('agent cap reached: 2 of 2', out[2], out)
            self.assertEqual(out[3], 'ok()', out)
            self.assertIn('agent cap reached: 2 of 2', out[4], out)

    @catches('catches: usage history subtracting across plan resets, accepting 14-day baselines, stale current samples, or mid-hour top-ups (R5)')
    def test_usage_history_requires_fresh_sample_same_plan_period_and_hourly_boundary(self):
        cases = [
            ('cross-plan-reset', [
                history_row(HOUR_AGO_ISO, left_credits=100, resets_at=PRIOR_RESET_ISO),
                history_row(NOW_ISO, left_credits=85, resets_at=CURRENT_RESET_ISO),
            ]),
            ('fourteen-day-old-baseline', [
                history_row(VERY_OLD_ISO, left_credits=100, resets_at=CURRENT_RESET_ISO),
                history_row(NOW_ISO, left_credits=85, resets_at=CURRENT_RESET_ISO),
            ]),
            ('two-hour-old-baseline', [
                history_row(OLD_ISO, left_credits=100, resets_at=CURRENT_RESET_ISO),
                history_row(NOW_ISO, left_credits=85, resets_at=CURRENT_RESET_ISO),
            ]),
            ('stale-current-sample', [
                history_row(OLD_ISO, left_credits=100, resets_at=CURRENT_RESET_ISO),
                history_row(HOUR_AGO_ISO, left_credits=85, resets_at=CURRENT_RESET_ISO),
            ]),
            ('mid-hour-top-up', [
                history_row(HOUR_AGO_ISO, left_credits=100, resets_at=CURRENT_RESET_ISO),
                history_row(RECENT_ISO, left_credits=120, resets_at=CURRENT_RESET_ISO),
                history_row(NOW_ISO, left_credits=90, resets_at=CURRENT_RESET_ISO),
            ]),
            ('only-one-current-sample', [
                history_row(NOW_ISO, left_credits=85, resets_at=CURRENT_RESET_ISO),
            ]),
        ]
        for label, rows in cases:
            with self.subTest(case=label), tempfile.TemporaryDirectory() as tmp:
                t = TempoEnv(tmp)
                t.write_fleet('# Fleet\n\n## Tempo\n\n| Setting | Value |\n| --- | --- |\n| Max spend per hour | 10 credits |\n')
                t.write_history(rows)
                r = t.run_gate(LINES, include_costs=False)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn('look #13: start held by gate tempo:', r.stdout, label)
                self.assertIn('unknown', r.stdout.lower(), label)
                self.assertNotIn('15.00', r.stdout, label)

    @catches('catches: concurrent releases reading the tail before acquiring the append lock and writing duplicate lower events (R7)')
    def test_concurrent_releases_append_single_lower_event(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = TempoEnv(tmp)
            t.write_fleet('# Fleet\n\n## Tempo\n\n| Setting | Value |\n| --- | --- |\n| Max agents | 2 |\n')
            t.write_runs({'10': {'host': 'local', 'run': 'run-10'}, '11': {'host': 'vps', 'run': 'run-11'}})
            t.run_gate(LINES)
            self.assertEqual([e['action'] for e in t.read_events()], ['raise'])
            t.write_runs({'10': {'host': 'local', 'run': 'run-10'}})
            probe = (
                'import importlib.util, json, sys, threading\n'
                'init = importlib.util.spec_from_file_location("gates", sys.argv[1])\n'
                'g = importlib.util.module_from_spec(init); init.loader.exec_module(g)\n'
                'sys.modules["gates"] = g\n'
                'spec = importlib.util.spec_from_file_location("gates.tempo", sys.argv[2])\n'
                'tempo = importlib.util.module_from_spec(spec); spec.loader.exec_module(tempo)\n'
                'barrier = threading.Barrier(2)\n'
                'orig = tempo._read_last_event\n'
                'def synced(*a, **kw):\n'
                '    res = orig(*a, **kw)\n'
                '    try:\n'
                '        barrier.wait(timeout=0.5)\n'
                '    except threading.BrokenBarrierError:\n'
                '        pass\n'
                '    return res\n'
                'tempo._read_last_event = synced\n'
                'ev = {"time": "2026-12-16T06:02:00Z", "reading": {"agents": 1}, "limit": {"max_agents": 2}, "action": "lower"}\n'
                'sdir = tempo._state_dir()\n'
                'threads = [threading.Thread(target=tempo._append_event, args=(sdir, ev)) for _ in range(2)]\n'
                'for th in threads: th.start()\n'
                'for th in threads: th.join()\n'
            )
            p = subprocess.run(
                [sys.executable, '-I', '-c', probe, str(INIT), str(TEMPO)],
                cwd=str(t.cwd),
                env=t.env(),
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual([e['action'] for e in t.read_events()], ['raise', 'lower'])

    def _run_tempo_probe(self, t, body, **env_kwargs):
        preamble = (
            'import importlib.util, json, os, pathlib, sys\n'
            'init = importlib.util.spec_from_file_location("gates", sys.argv[1])\n'
            'g = importlib.util.module_from_spec(init); init.loader.exec_module(g); sys.modules["gates"] = g\n'
            'spec = importlib.util.spec_from_file_location("gates.tempo", sys.argv[2])\n'
            'tempo = importlib.util.module_from_spec(spec); spec.loader.exec_module(tempo)\n'
            'sdir = pathlib.Path(os.environ["LAUNCH_FLEET_STATE_DIR"])\n'
            'def wr(p, repo, runs): pathlib.Path(p).write_text(json.dumps({"repo": repo, "runs": runs}))\n'
            'def e(h, r, s=True): return {"host": h, "run": r, "stopped": s}\n'
        )
        p = subprocess.run([sys.executable, '-I', '-c', preamble + body, str(INIT), str(TEMPO)],
                           cwd=str(t.cwd), env=t.env(**env_kwargs), capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout)

    @catches('catches: retrying a stopped ticket with an unchanged stopped runs entry at cap 1 releasing its pending admission and admitting a second start in the same wake')
    def test_retry_with_unchanged_stopped_entry_at_cap_one_admits_only_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = TempoEnv(tmp)
            t.write_fleet('# Fleet\n\n## Tempo\n\n| Setting | Value |\n| --- | --- |\n| Max agents | 1 |\n')
            t.write_runs({'13': {'host': 'local', 'run': 'run-13-old', 'stopped': True}})
            r = t.run_gate(TWO_STARTS)
            self.assertEqual(r.returncode, 0, r.stderr)
            held = 'start held by gate tempo: agent cap reached: 1 of 1 agents running; tried again on the next wake'
            self.assertEqual(r.stdout.splitlines(), ['start #13: W3: widget page (spec #10)', 'look #14: ' + held, 'look #15: ' + held])
            self.assertEqual([ev['action'] for ev in t.read_events()], ['raise'])
            self.assertEqual((t.read_events()[0]['reading'], t.read_events()[0]['limit']), ({'agents': 1}, {'max_agents': 1}))
        with tempfile.TemporaryDirectory() as tmp:
            t = TempoEnv(tmp)
            t.write_fleet('# Fleet\n\n## Tempo\n\n| Setting | Value |\n| --- | --- |\n| Max agents | 2 |\n')
            t.write_runs({'13': {'host': 'local', 'run': 'run-13-old', 'stopped': True}})
            r = t.run_gate('start #13: W3: widget page (spec #10)\n' + TWO_STARTS)
            self.assertEqual(r.returncode, 0, r.stderr)
            lines = r.stdout.splitlines()
            self.assertEqual(lines[:3], ['start #13: W3: widget page (spec #10)', 'start #13: W3: widget page (spec #10)', 'start #14: W4: billing page (spec #10)'])
            self.assertIn('look #15: start held by gate tempo: agent cap reached: 2 of 2 agents running', lines[3])

    @catches('catches: pending retry admission failing to reconcile on a new live or stopped run or state transition, double-counting the new live run, dropping on pruned stopped entry or new runs file, or losing state after an unreadable runs file')
    def test_retry_pending_admission_reconciles_on_new_run_or_state_change_and_survives_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = TempoEnv(tmp)
            t.write_fleet('# Fleet\n\n## Tempo\n\n| Setting | Value |\n| --- | --- |\n| Max agents | 2 |\n')
            t.write_runs({'13': {'host': 'local', 'run': 'run-13-old', 'stopped': True}})
            out = self._run_tempo_probe(t, (
                'runs = os.environ["LAUNCH_FLEET_RUNS"]; out = [repr(tempo.check({"number": 13}))]\n'
                'wr(runs, "example/project", {"13": e("local", "run-13-old"), "99": e("vps", "r99")})\n'
                'out += [repr(tempo.check({"number": 14})), repr(tempo.check({"number": 15}))]\n'
                'wr(runs, "example/project", {"13": e("local", "run-13-new", False)})\n'
                'out.append(repr(tempo.check({"number": 16})))\n'
                'wr(runs, "example/project", {"13": e("local", "run-13-new"), "14": e("vps", "run-14-new")})\n'
                'out.append(repr(tempo.check({"number": 17}))); print(json.dumps(out))\n'
            ))
            self.assertEqual((out[0], out[1], out[4]), ('ok()', 'ok()', 'ok()'), out)
            self.assertIn('agent cap reached: 2 of 2 agents running', out[2], out)
            self.assertIn('agent cap reached: 2 of 2 agents running', out[3], out)
        with tempfile.TemporaryDirectory() as tmp:
            t = TempoEnv(tmp)
            t.write_fleet('# Fleet\n\n## Tempo\n\n| Setting | Value |\n| --- | --- |\n| Max agents | 1 |\n')
            t.write_runs({'13': {'host': 'local', 'run': 'run-13-old', 'stopped': True}})
            out = self._run_tempo_probe(t, (
                'runs = pathlib.Path(os.environ["LAUNCH_FLEET_RUNS"]); out = [repr(tempo.check({"number": 13}))]\n'
                'wr(runs, "example/project", {}); out.append(repr(tempo.check({"number": 14})))\n'
                'runs.write_text("{corrupt"); out.append(repr(tempo.check({"number": 14})))\n'
                'wr(runs, "example/project", {"13": e("local", "run-13-old")}); out.append(repr(tempo.check({"number": 14})))\n'
                'wr(runs, "example/project", {"13": e("local", "run-13-old", False)}); out.append(repr(tempo.check({"number": 14})))\n'
                'wr(runs, "example/project", {"13": e("local", "run-13-old"), "20": e("local", "run-20-old")}); out.append(repr(tempo.check({"number": 20})))\n'
                'wr(runs, "example/project", {"13": e("local", "run-13-old"), "20": e("local", "run-20-new")}); out.append(repr(tempo.check({"number": 21})))\n'
                'print(json.dumps(out))\n'
            ))
            self.assertEqual((out[0], out[5], out[6]), ('ok()', 'ok()', 'ok()'), out)
            for idx in (1, 3, 4):
                self.assertIn('agent cap reached: 1 of 1 agents running', out[idx], out)
            self.assertIn('agent count unknown (limit: 1 agents)', out[2], out)
        with tempfile.TemporaryDirectory() as tmp:
            t = TempoEnv(tmp)
            t.write_fleet('# Fleet\n\n## Tempo\n\n| Setting | Value |\n| --- | --- |\n| Max agents | 1 |\n')
            t.write_runs({'13': {'host': 'local', 'run': 'run-13-old', 'stopped': True}})
            out = self._run_tempo_probe(t, (
                'r1 = repr(tempo.check({"number": 13}))\n'
                'wr(sdir / "runs-vps.json", "example/project", {"99": e("vps", "r99")})\n'
                'print(json.dumps([r1, repr(tempo.check({"number": 14}))]))\n'
            ), include_runs=False)
            self.assertEqual(out[0], 'ok()', out)
            self.assertIn('agent cap reached: 1 of 1 agents running', out[1], out)

    @catches('catches: another repository sharing a ticket number in a shared state dir releasing or skipping a pending retry admission, collapsing cross-repo admissions, or losing aggregate live count (R1)')
    def test_retry_reconciliation_isolates_repositories_sharing_ticket_number(self):
        def seed_pair(tmp, cap, beta_stopped=True):
            t = TempoEnv(tmp)
            t.write_fleet(f'# Fleet\n\n## Tempo\n\n| Setting | Value |\n| --- | --- |\n| Max agents | {cap} |\n')
            (t.state / 'runs-alpha.json').write_text(json.dumps({'repo': 'example/alpha', 'runs': {'13': {'host': 'local', 'run': 'a-old', 'stopped': True}}}), encoding='utf-8')
            (t.state / 'runs-beta.json').write_text(json.dumps({'repo': 'example/beta', 'runs': {'13': {'host': 'local', 'run': 'b-old' if beta_stopped else 'b-live', 'stopped': beta_stopped}}}), encoding='utf-8')
            return t

        held = 'look #14: start held by gate tempo: agent cap reached: 1 of 1 agents running; tried again on the next wake'
        for mode, expect_second in (('unchanged', held), ('other-repo-changed', held), ('own-repo-changed', 'start #14: next')):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                out = self._run_tempo_probe(seed_pair(tmp, 1), (
                    'def stream():\n'
                    '    yield "start #13: retry\\n"\n'
                    f'    if {mode!r} == "other-repo-changed": wr(sdir / "runs-beta.json", "example/beta", {{"13": e("local", "b-new")}})\n'
                    f'    elif {mode!r} == "own-repo-changed": wr(sdir / "runs-alpha.json", "example/alpha", {{"13": e("local", "a-new")}})\n'
                    '    yield "start #14: next\\n"\n'
                    'print(json.dumps([l.rstrip("\\n") for l in g.filter_lines(stream(), [("tempo", tempo.check)])]))\n'
                ), include_runs=False, extra={'GH_REPO': 'Example/Alpha'})
                self.assertEqual(out, ['start #13: retry', expect_second], (mode, out))
        with self.subTest(case='live-cross-repo'), tempfile.TemporaryDirectory() as tmp:
            out = self._run_tempo_probe(seed_pair(tmp, 2, beta_stopped=False), (
                'out = [repr(tempo.check({"number": 13})), repr(tempo.check({"number": 14}))]\n'
                'wr(sdir / "runs-beta.json", "example/beta", {"13": e("local", "b-old")}); out.append(repr(tempo.check({"number": 15})))\n'
                'wr(sdir / "runs-beta.json", "example/beta", {"13": e("local", "b-live-2", False)}); out.append(repr(tempo.check({"number": 16})))\n'
                'wr(sdir / "runs-alpha.json", "example/alpha", {"13": e("local", "a-live", False)}); out.append(repr(tempo.check({"number": 17})))\n'
                'wr(sdir / "runs-beta.json", "", {}); out.append(repr(tempo.check({"number": 18})))\n'
                'print(json.dumps(out))\n'
            ), include_runs=False, extra={'GH_REPO': 'example/alpha'})
            self.assertEqual((out[0], out[2]), ('ok()', 'ok()'), out)
            for idx, want in ((1, '2 of 2 agents running'), (3, '3 of 2 agents running'), (4, '3 of 2 agents running'), (5, 'agent count unknown (limit: 2 agents)')):
                self.assertIn(want, out[idx], out)
        for cap, body, expect in (
            (2, 'print(json.dumps([repr(tempo.check({"number": 13, "repo": "example/alpha"})), repr(tempo.check({"number": 13, "repo": "example/beta"})), repr(tempo.check({"number": 14, "repo": "example/alpha"}))]))\n',
             ('ok()', 'ok()', 'agent cap reached: 2 of 2 agents running')),
            (1, 'r1 = repr(tempo.check({"number": 13})); wr(sdir / "runs-beta.json", "example/beta", {"13": e("local", "b-new")}); print(json.dumps([r1, repr(tempo.check({"number": 14}))]))\n',
             ('ok()', 'agent cap reached: 1 of 1 agents running')),
        ):
            with self.subTest(cap=cap), tempfile.TemporaryDirectory() as tmp:
                out = self._run_tempo_probe(seed_pair(tmp, cap), body, include_runs=False)
                for got, want in zip(out, expect):
                    self.assertIn(want, got, out)


if __name__ == '__main__':
    unittest.main(verbosity=2)
