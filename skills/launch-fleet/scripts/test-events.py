#!/usr/bin/env python3
from concurrent.futures import ThreadPoolExecutor
import hashlib
import hmac
import json
import os
from pathlib import Path
import resource
import secrets
import subprocess
import sys
import tempfile
import unittest

ROUTER = Path(__file__).resolve().with_name('events.py')
FIXTURES = ROUTER.parents[3] / 'contracts/fixtures/github-events'
REPO = 'example-org/example-repo'
LEDGER = Path('.openwiz/home/github-events.json')

FAKE_GH = r"""#!/usr/bin/env python3
import json
import os
from pathlib import Path
import re
import sys

log = Path('reads')
if (sys.argv[1:] != ['api', 'graphql', '--input', '-']
        or 'OPENWIZ_WEBHOOK_SECRET' in os.environ):
    with log.open('a') as f:
        f.write('unexpected command or environment\n')
    sys.exit(1)
request = json.load(sys.stdin)
query = request['query']
if not query.startswith('query ') or re.search(r'\bmutation\b', query):
    with log.open('a') as f:
        f.write('unexpected query\n')
    sys.exit(1)
with log.open('a') as f:
    f.write('read\n')
variables = request['variables']
repo = variables['owner'] + '/' + variables['name']
world = json.loads(Path('world.json').read_text())

def issue(ref):
    repo, number = ref.split('#')
    return {'repository': {'nameWithOwner': repo}, 'number': int(number)}

def ticket(ref):
    parent = world['parents'].get(ref)
    return dict(issue(ref), parent=issue(parent) if parent else None)

items = {}
for alias, number, fragment in re.findall(
        r'(i[0-9]+): issueOrPullRequest\(number: ([0-9]+)\) \{ ... on (Issue|PullRequest)\b', query):
    ref = repo + '#' + number
    if fragment == 'PullRequest':
        refs = world['closing_tickets'].get(ref, [])
        page = int(variables.get('after' + number) or '0')
        pages = world.get('pages', {}).get(ref, [refs])
        cursor = str(page + 1) if page + 1 < len(pages) else None
        items[alias] = {'closingIssuesReferences': {
            'pageInfo': {'hasNextPage': cursor is not None, 'endCursor': cursor},
            'nodes': [ticket(ref) for ref in pages[page]],
        }}
    else:
        items[alias] = ticket(ref)
if not items or 'parent { number repository { nameWithOwner } }' not in query:
    sys.exit(1)
answer = {'data': {'repository': items}}
if Path('fail-read').exists():
    answer['errors'] = [{'message': 'example partial response'}]
print(json.dumps(answer))
"""


class EventsTest(unittest.TestCase):
    def sandbox(self, world):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        gh = root / 'gh'
        gh.write_text(FAKE_GH)
        gh.chmod(0o700)
        (root / 'world.json').write_text(json.dumps(world))
        return root

    def run_delivery(self, root, delivery, secret=None, file_suffix=''):
        body = json.dumps(delivery['body'], ensure_ascii=False, indent=2).encode()
        env = dict(os.environ, GH_REPO=REPO, PATH=f"{root}{os.pathsep}{os.environ['PATH']}")
        env.pop('OPENWIZ_WEBHOOK_SECRET', None)
        if secret:
            env['OPENWIZ_WEBHOOK_SECRET'] = secret
        cmd = [sys.executable, '-I', str(ROUTER)]
        if delivery['headers'] is not None:
            headers = delivery['headers'].copy()
            if delivery.get('sign_body'):
                headers['X-Hub-Signature-256'] = 'sha256=' + hmac.new(
                    secret.encode(), body, hashlib.sha256).hexdigest()
            headers_file = root / f'headers{file_suffix}.json'
            body_file = root / f'body{file_suffix}.json'
            headers_file.write_text(json.dumps(headers))
            body_file.write_bytes(body)
            cmd += ['--headers', str(headers_file), '--body', str(body_file)]
        result = subprocess.run(cmd, cwd=root, env=env, input=body, capture_output=True, timeout=30)
        if secret:
            self.assertTrue(secret.encode() not in result.stdout + result.stderr, 'secret leaked to output')
        return result.returncode, result.stdout

    def reads(self, root):
        log = root / 'reads'
        return log.read_text().splitlines() if log.exists() else []

    def seed(self, root, ids):
        ledger = root / LEDGER
        ledger.parent.mkdir(parents=True)
        ledger.write_text(json.dumps(ids))
        return ledger

    def test_contract_fixtures(self):
        fixtures = sorted(FIXTURES.glob('*.json'))
        self.assertTrue(fixtures, 'no contract fixtures found')
        for fixture in fixtures:
            world = json.loads(fixture.read_text())
            root = self.sandbox(world)
            secret = secrets.token_hex(32) if world.get('secret_configured') else None
            if 'ledger_fill' in world:
                self.seed(root, [f'example-history-{i}' for i in range(1, world['ledger_fill'] + 1)])
            for index, delivery in enumerate(world['deliveries']):
                with self.subTest(fixture=fixture.stem, delivery=index):
                    before = len(self.reads(root))
                    expected = delivery['expected']
                    stdout = ''.join(line + '\n' for line in expected['stdout']).encode()
                    self.assertEqual(self.run_delivery(root, delivery, secret), (expected['exit_code'], stdout))
                    reads = self.reads(root)[before:]
                    self.assertLessEqual(len(reads), 3)
                    self.assertTrue(all(call == 'read' for call in reads))
                    if expected['exit_code'] == 2 or (fixture.stem == 'duplicate-delivery' and index):
                        self.assertEqual(reads, [])
                    if secret:
                        self.assertFalse(any(secret.encode() in file.read_bytes()
                                             for file in root.rglob('*') if file.is_file()), 'secret leaked to a file')

    def test_failed_read_preserves_ledger_and_allows_retry(self):
        world = json.loads((FIXTURES / 'duplicate-delivery.json').read_text())
        root = self.sandbox(world)
        ledger = self.seed(root, ['example-earlier-delivery'])
        previous = ledger.read_bytes()
        failure = root / 'fail-read'
        failure.touch()
        delivery = world['deliveries'][0]
        self.assertEqual(self.run_delivery(root, delivery), (2, b''))
        self.assertEqual(ledger.read_bytes(), previous)
        failure.unlink()
        stdout = ''.join(line + '\n' for line in delivery['expected']['stdout']).encode()
        self.assertEqual(self.run_delivery(root, delivery), (0, stdout))
        self.assertEqual(json.loads(ledger.read_text()),
                         ['example-earlier-delivery', delivery['headers']['X-GitHub-Delivery']])
        self.assertEqual(self.run_delivery(root, delivery), (0, b''))
        self.assertEqual(self.reads(root), ['read', 'read'])

    def test_paged_references_respect_read_budget(self):
        world = json.loads((FIXTURES / 'pull-request-synchronized.json').read_text())
        delivery = world['deliveries'][0]
        pull = next(iter(world['closing_tickets']))
        outside = 'example-org/example-other#18020'
        world['parents'][outside] = REPO + '#1008'
        other_spec = 'example-org/example-other#18021'
        world['parents'][other_spec] = 'example-org/example-other#333'
        pages = [world['closing_tickets'][pull], [other_spec], [outside]]
        for extra_page in (False, True):
            with self.subTest(extra_page=extra_page):
                world['pages'] = {pull: pages + ([[]] if extra_page else [])}
                root = self.sandbox(world)
                expected = (2, b'') if extra_page else (0, b'check spec 82\ncheck spec 1008\n')
                self.assertEqual(self.run_delivery(root, delivery), expected)
                self.assertEqual(self.reads(root), ['read'] * 3)

    def test_concurrent_deliveries_claim_once(self):
        world = json.loads((FIXTURES / 'duplicate-delivery.json').read_text())
        root = self.sandbox(world)
        delivery = world['deliveries'][0]
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda suffix: self.run_delivery(root, delivery, file_suffix=suffix), ('1', '2')))
        stdout = ''.join(line + '\n' for line in delivery['expected']['stdout']).encode()
        self.assertCountEqual(results, [(0, stdout), (0, b'')])
        self.assertEqual(self.reads(root), ['read'])


WAKES = Path('.openwiz/home/github-wakes.json')
SIGNED = 'duplicate-delivery.json'


class WakeGateTest(unittest.TestCase):

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def gate(self, lines='', now=None, window=None, extra=(), root=None, no_writes=False):
        env = dict(os.environ)
        env.pop('LAUNCH_FLEET_WAKE_WINDOW', None)
        if window is not None:
            env['LAUNCH_FLEET_WAKE_WINDOW'] = window
        cmd = [sys.executable, '-I', str(ROUTER), 'wake', *extra]
        if now is not None:
            cmd += ['--now', str(now)]
        limit = (lambda: resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))) if no_writes else None
        result = subprocess.run(cmd, cwd=root or self.root, env=env, input=lines.encode(), capture_output=True,
                                timeout=30, preexec_fn=limit)
        return result.returncode, result.stdout.decode()

    def routed_through_the_router_then_the_gate(self, events):
        world = json.loads((FIXTURES / SIGNED).read_text())
        world['secret_configured'] = True
        secret = secrets.token_hex(32)
        router = EventsTest()
        root = router.sandbox(world)
        starts = []
        for index, (now, signed) in enumerate(events):
            delivery = json.loads(json.dumps(world['deliveries'][0]))
            delivery['headers']['X-GitHub-Delivery'] = f'example-burst-{index}'
            delivery['sign_body'] = signed
            if not signed:
                delivery['headers'].pop('X-Hub-Signature-256', None)
            code, out = router.run_delivery(root, delivery, secret, file_suffix=str(index))
            if code:
                starts.append((now, 'refused'))
                continue
            code, printed = self.gate(out.decode(), now=now, root=root)
            self.assertEqual(code, 0)
            if printed:
                starts.append((now, printed))
        self.addCleanup(router.doCleanups)
        return starts, root

    def test_a_burst_of_ten_signed_events_starts_one_thread_then_one_trailing_wake(self):
        starts, root = self.routed_through_the_router_then_the_gate([(1000 + 50 * i, True) for i in range(10)])
        self.assertEqual(starts, [(1000, 'check spec 1008\n')])
        self.assertEqual(self.gate(now=1599, root=root), (0, ''))
        self.assertEqual(self.gate(now=1600, root=root), (0, 'check spec 1008\n'))
        self.assertEqual(self.gate(now=1601, root=root), (0, ''))
        self.assertEqual(self.gate(now=9000, root=root), (0, ''))

    def test_the_trailing_wake_runs_once_after_the_window_and_a_covered_burst_runs_none(self):
        self.assertEqual(self.gate('check spec 7\n', now=1000), (0, 'check spec 7\n'))
        for now in range(1060, 1600, 60):
            self.assertEqual(self.gate('check spec 9\ncheck spec 7\n', now=now), (0, ''))
        self.assertEqual(self.gate(now=1599), (0, ''))
        self.assertEqual(self.gate(now=1600), (0, 'check spec 7\ncheck spec 9\n'))
        self.assertEqual(self.gate(now=2300), (0, ''))
        self.assertEqual(self.gate('check spec 4\n', now=2301), (0, 'check spec 4\n'))
        self.assertEqual(self.gate('check spec 4\n', now=2302), (0, ''))
        self.assertEqual(self.gate(extra=['--covered'], now=2400), (0, ''))
        self.assertEqual(self.gate(now=4000), (0, ''), 'a full pass after the event already covered it')

    def test_two_bursts_more_than_the_window_apart_give_two_starts(self):
        first = [(1000 + 10 * i, 'check spec 5\n') for i in range(3)]
        second = [(1000 + 601 + 10 * i, 'check spec 5\n') for i in range(3)]
        printed = [self.gate(lines, now=now)[1] for now, lines in first + second]
        self.assertEqual(printed, ['check spec 5\n', '', '', 'check spec 5\n', '', ''])

    def test_a_window_of_zero_starts_one_thread_per_event_as_today(self):
        printed = [self.gate('check spec 3\n', now=1000, window='0') for _ in range(10)]
        self.assertEqual(printed, [(0, 'check spec 3\n')] * 10)
        self.assertEqual(self.gate(extra=['--event'], now=1000, window='0'), (0, 'wake\n'))

    def test_unsigned_or_refused_deliveries_start_no_window_and_no_thread(self):
        events = [(1000, False), (1001, False), (1002, True), (1003, True)]
        starts, root = self.routed_through_the_router_then_the_gate(events)
        self.assertEqual(starts, [(1000, 'refused'), (1001, 'refused'), (1002, 'check spec 1008\n')])
        self.assertEqual(self.gate(now=1601, root=root), (0, ''), 'the duplicate at 1003 was never routed')
        self.assertEqual(self.gate('', now=1004), (0, ''), 'an ignored delivery is no event')
        self.assertFalse((self.root / WAKES).exists())

    def test_cloudroom_runs_count_each_run_as_one_event(self):
        printed = [self.gate(extra=['--event'], now=1000 + i)[1] for i in range(10)]
        self.assertEqual(printed, ['wake\n'] + [''] * 9)
        self.assertEqual(self.gate(now=1600), (0, 'wake held\n'))
        self.assertEqual(self.gate(extra=['--event'], now=2300), (0, 'wake\n'))
        brief = subprocess.run([sys.executable, '-I', str(ROUTER.with_name('brief.py')), 'wakes', REPO],
                               capture_output=True, text=True, timeout=30, env={'PATH': os.environ['PATH']})
        self.assertEqual(brief.returncode, 0)
        self.assertIn('A `wake held` line below means the wake gate held earlier messages of a burst', brief.stdout)

    def test_the_generated_loop_script_coalesces_real_runs(self):
        code, script = self.gate(extra=['script'], window='600')
        self.assertEqual(code, 0)
        path = self.root / 'wakes.sh'
        path.write_text(script)
        path.chmod(0o700)
        runs = [subprocess.run([str(path)], cwd=self.root, capture_output=True, timeout=30,
                               env={'PATH': os.environ['PATH']}) for _ in range(5)]
        self.assertEqual([(r.returncode, r.stdout) for r in runs], [(0, b'wake\n')] + [(0, b'')] * 4)
        self.assertEqual(json.loads((self.root / WAKES).read_text())['due'], True)
        self.assertEqual(self.gate(extra=['script'], window='0; touch pwned')[0], 2)
        self.assertFalse((self.root / 'pwned').exists())

    def test_bad_input_or_setting_refuses_and_keeps_the_record(self):
        self.assertEqual(self.gate('check spec 7\n', now=1000), (0, 'check spec 7\n'))
        self.assertEqual(self.gate('check spec 8\n', now=1001), (0, ''))
        record = (self.root / WAKES).read_bytes()
        for lines, window in (('check spec 0\n', None), ('run rm -rf\n', None), ('check spec 9', None),
                              ('check spec 9\n', '-1'), ('check spec 9\n', '6e2'), ('check spec 9\n', '')):
            with self.subTest(lines=lines, window=window):
                self.assertEqual(self.gate(lines, now=1700, window=window), (2, ''))
                self.assertEqual((self.root / WAKES).read_bytes(), record)
        self.assertEqual(self.gate(now=1700), (0, 'check spec 8\n'))

    def test_a_failed_read_or_write_keeps_the_pending_wake_for_a_safe_retry(self):
        self.assertEqual(self.gate('check spec 7\n', now=1000), (0, 'check spec 7\n'))
        self.assertEqual(self.gate('check spec 8\n', now=1001), (0, ''))
        state = self.root / WAKES
        record = state.read_bytes()
        state.write_text('{not json')
        self.assertEqual(self.gate('check spec 9\n', now=1700), (2, ''))
        self.assertEqual(state.read_text(), '{not json')
        state.write_bytes(record)
        self.assertEqual(self.gate(now=1700, no_writes=True), (2, ''),
                         'an unwritable record prints no start it cannot keep')
        self.assertEqual(state.read_bytes(), record)
        self.assertEqual(self.gate(now=1700), (0, 'check spec 8\n'))
        self.assertEqual(self.gate(now=1701), (0, ''))

    def test_unknown_options_refuse_without_a_record(self):
        for extra in (['--bogus'], ['--event', '--covered'], ['script', '--event'], ['--now', 'nan'], ['other']):
            with self.subTest(extra=extra):
                self.assertEqual(self.gate('check spec 7\n', extra=extra), (2, ''))
        self.assertFalse((self.root / WAKES).exists())

    def test_a_clock_that_moves_back_never_holds_a_wake(self):
        self.assertEqual(self.gate('check spec 7\n', now=5000), (0, 'check spec 7\n'))
        self.assertEqual(self.gate('check spec 8\n', now=4000), (0, 'check spec 8\n'))

    def test_concurrent_events_start_one_thread(self):
        with ThreadPoolExecutor(max_workers=6) as pool:
            printed = list(pool.map(lambda _: self.gate('check spec 6\n', now=1000)[1], range(6)))
        self.assertEqual(sorted(printed), [''] * 5 + ['check spec 6\n'])


if __name__ == '__main__':
    unittest.main()
