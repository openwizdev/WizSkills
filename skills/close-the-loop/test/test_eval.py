#!/usr/bin/env python3
"""Eval for close-the-loop on the synthetic set (C5 of spec #3737).

The recorded run in evals/synthetic must pass close.py's check; each mutation
below is a plausible bad run and must be refused by that same check. The
write tests drive close.py against a stand-in store, proving that a refused,
conflicting or unreadable run writes nothing and an identical retry keeps the
stored records.
"""
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest

sys.dont_write_bytecode = True
SKILL = Path(__file__).resolve().parents[1]
SET = SKILL / 'evals' / 'synthetic'
SCRIPT = SKILL / 'scripts' / 'close.py'


def load(name):
    return json.loads((SET / name).read_text(encoding='utf-8'))


def run_check(run, pillars=None, transcripts=None):
    with tempfile.TemporaryDirectory() as tmp:
        paths = []
        for name, data in (('run', run), ('pillars', pillars or load('pillars.json')),
                           ('transcripts', transcripts or load('transcripts.json'))):
            path = Path(tmp) / f'{name}.json'
            path.write_text(json.dumps(data), encoding='utf-8')
            paths += [f'--{name}', str(path)]
        return subprocess.run([sys.executable, '-I', str(SCRIPT), 'check', *paths],
                              capture_output=True, text=True, timeout=60)


def item(run, item_id):
    return next(i for i in run['items'] if i['record']['id'] == item_id)


class Eval(unittest.TestCase):
    def refused(self, run, reason):
        got = run_check(run)
        self.assertEqual(got.returncode, 1, got.stdout + got.stderr)
        self.assertIn(reason, got.stdout)
        self.assertNotIn('check: ok', got.stdout)

    def test_recorded_run_closes_every_item_with_a_recap_per_pillar(self):
        run = load('run.json')
        got = run_check(run)
        self.assertEqual(got.returncode, 0, got.stdout + got.stderr)
        self.assertEqual(got.stdout.strip().splitlines()[-1], 'check: ok')
        pillars = set(load('pillars.json')['pillars'])
        self.assertEqual(sorted(r['pillar'] for r in run['recaps']), sorted(pillars))
        kinds = sorted(i['record']['state']['kind'] for i in run['items'])
        self.assertEqual(kinds, ['Decide', 'Done', 'Drop', 'Reply', 'Ticketed'])

    def test_missing_recap_for_a_pillar(self):
        run = load('run.json')
        run['recaps'] = [r for r in run['recaps'] if r['pillar'] != 'synthetic-bakery']
        self.refused(run, 'synthetic-bakery: no recap')

    def test_duplicate_recap_for_a_pillar(self):
        run = load('run.json')
        run['recaps'].append(copy.deepcopy(run['recaps'][0]))
        self.refused(run, 'synthetic-garden: more than one recap')

    def test_recap_that_drops_an_items_citation(self):
        run = load('run.json')
        run['recaps'][0]['citations'] = run['recaps'][0]['citations'][:2]
        self.refused(run, 'item-drainage: its recap does not cite')

    def test_recap_citing_an_unknown_message(self):
        run = load('run.json')
        run['recaps'][1]['citations'].append(
            {'source': 'synthetic-chat', 'conversation': 'bakery-chat', 'message_id': 'm9'})
        self.refused(run, 'cites a message not in the store')

    def test_item_with_two_states(self):
        run = load('run.json')
        item(run, 'item-sourdough')['record']['state'] = [
            {'kind': 'Drop', 'reason': 'Duplicate.'}, {'kind': 'Done', 'proof': {'record': 'p'}}]
        self.refused(run, 'item-sourdough: needs exactly one closed state')

    def test_item_with_no_state(self):
        run = load('run.json')
        del item(run, 'item-seeds')['record']['state']
        self.refused(run, 'item-seeds: needs exactly one closed state')

    def test_duplicate_item_id(self):
        run = load('run.json')
        twin = copy.deepcopy(item(run, 'item-rye'))
        twin['record']['state'] = {'kind': 'Drop', 'reason': 'Twin.'}
        run['items'].append(twin)
        self.refused(run, 'item-rye: more than one item')

    def test_decide_without_recommendation(self):
        run = load('run.json')
        del item(run, 'item-watering')['record']['state']['recommendation']
        self.refused(run, 'item-watering: Decide needs')

    def test_decide_with_empty_question(self):
        run = load('run.json')
        item(run, 'item-watering')['record']['state']['question'] = '  '
        self.refused(run, 'item-watering: Decide needs')

    def test_drop_without_reason(self):
        run = load('run.json')
        item(run, 'item-sourdough')['record']['state'] = {'kind': 'Drop'}
        self.refused(run, 'item-sourdough: Drop needs')

    def test_reply_marked_sent(self):
        run = load('run.json')
        item(run, 'item-rye')['record']['state']['sent_by_engine'] = True
        self.refused(run, 'item-rye: a Reply is never sent')

    def test_reply_self_approved(self):
        run = load('run.json')
        item(run, 'item-rye')['record']['state']['approval'] = 'approved'
        self.refused(run, 'item-rye: a Reply waits for the owner')

    def test_reply_with_extra_sent_field(self):
        run = load('run.json')
        item(run, 'item-rye')['record']['state']['sent_at'] = '2031-01-06T00:00:00Z'
        self.refused(run, 'item-rye: Reply needs')

    def test_run_that_sends_a_message(self):
        for command in (['gh', 'issue', 'comment', '7', '--body', 'Confirmed.'],
                        ['gh', 'pr', 'comment', '7', '--body', 'Confirmed.'],
                        ['curl', '-d', 'text=Confirmed.', 'https://chat.example.invalid/send'],
                        ['sh', '-c', 'gh issue create --repo synthetic-owner/synthetic-garden-work']):
            with self.subTest(command=command[:2]):
                run = load('run.json')
                run['commands'].append(command)
                self.refused(run, 'not allowed: a run sends nothing')

    def test_run_that_records_a_sent_message(self):
        run = load('run.json')
        run['sent'] = [{'to': 'Dee Pretend', 'text': 'Confirmed.'}]
        self.refused(run, 'run: unknown field sent')

    def test_ticket_outside_the_pillars_repository(self):
        run = load('run.json')
        item(run, 'item-drainage')['record']['state']['issue'] = (
            'https://github.com/synthetic-owner/synthetic-bakery-work/issues/12')
        self.refused(run, "item-drainage: Ticketed issue is not in the pillar's repository")

    def test_issue_created_in_an_unnamed_repository(self):
        run = load('run.json')
        run['commands'][0][4] = 'synthetic-owner/elsewhere'
        self.refused(run, 'not allowed: a run sends nothing')


STUB_STORE = '''
import json, os
from pathlib import Path
class StoreError(ValueError):
    pass
DIRS = {"transcript": "transcripts", "recap": "recaps", "ledger-item": "ledger"}
def _state_dir():
    return Path(os.environ["OPENWIZ_STATE_DIR"])
def _root():
    return _state_dir() / "context"
def _ident(record):
    if record["kind"] == "recap":
        return [record["pillar"], record["period"]["start"], record["period"]["end"]]
    if record["kind"] == "ledger-item":
        return [record["id"]]
    return [record["source"], record["conversation"], record["message_id"]]
def read(kind):
    if os.environ.get("STUB_FAIL_READ") == kind:
        raise StoreError("could not safely access the context store")
    folder = _root() / DIRS[kind]
    if not folder.is_dir():
        return []
    return [json.loads(p.read_text()) for p in sorted(folder.glob("*.json"))]
def write(record):
    global WRITES
    WRITES = globals().get("WRITES", 0) + 1
    if os.environ.get("STUB_FAIL_WRITE") == str(WRITES):
        raise StoreError("could not safely access the context store")
    folder = _root() / DIRS[record["kind"]]
    folder.mkdir(parents=True, exist_ok=True)
    name = "-".join(_ident(record)).replace(":", "_").replace("/", "_") + ".json"
    path = folder / name
    data = json.dumps(record, sort_keys=True)
    if path.exists() and path.read_text() != data:
        raise StoreError("a different record with this identity exists")
    path.write_text(data)
    return name
'''

STUB_LEDGER = '''
import json, sys
from pathlib import Path
items = [json.loads(p.read_text()) for p in sorted(Path(sys.argv[1]).glob("*.json"))]
open_ = [i["id"] for i in items if i["state"]["kind"] == "Ticketed"]
print(json.dumps({"unresolved_count": len(open_), "unresolved": [{"id": i, "reason": "ticket open"} for i in open_]}))
'''


class Write(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.plugins = root / "plug ins 'q"
        (self.plugins / 'context' / 'store').mkdir(parents=True)
        (self.plugins / 'context' / 'ledger').mkdir(parents=True)
        (self.plugins / 'context' / 'store' / 'store.py').write_text(textwrap.dedent(STUB_STORE))
        (self.plugins / 'context' / 'ledger' / 'ledger.py').write_text(textwrap.dedent(STUB_LEDGER))
        self.state = root / 'state'
        context = self.state / 'context'
        (context / 'transcripts').mkdir(parents=True)
        (context / 'pillars.json').write_text(json.dumps(load('pillars.json')))
        for n, record in enumerate(load('transcripts.json')):
            (context / 'transcripts' / f'{n}.json').write_text(json.dumps(record))
        self.run_file = root / 'run.json'
        self.run_file.write_text(json.dumps(load('run.json')))
        self.env = {'PATH': os.environ.get('PATH', ''), 'HOME': str(root),
                    'OPENWIZ_STATE_DIR': str(self.state)}

    def tearDown(self):
        self.tmp.cleanup()

    def close(self, *extra, env=None):
        return subprocess.run(
            [sys.executable, '-I', str(SCRIPT), 'write', '--run', str(self.run_file),
             '--plugins', str(self.plugins), *extra],
            capture_output=True, text=True, timeout=60, env={**self.env, **(env or {})})

    def stored(self):
        context = self.state / 'context'
        return {p.relative_to(context).as_posix(): p.read_text()
                for p in sorted(context.rglob('*.json')) if p.parent.name in ('recaps', 'ledger')}

    def test_write_stores_every_record_and_ends_with_the_unresolved_count(self):
        got = self.close()
        self.assertEqual(got.returncode, 0, got.stdout + got.stderr)
        self.assertEqual(got.stdout.strip().splitlines()[-1], 'unresolved: 1 (item-drainage)')
        self.assertEqual(len(self.stored()), 7)

    def test_identical_retry_keeps_the_stored_records(self):
        self.assertEqual(self.close().returncode, 0)
        before = self.stored()
        got = self.close()
        self.assertEqual(got.returncode, 0, got.stdout + got.stderr)
        self.assertIn('already stored: 7', got.stdout)
        self.assertEqual(self.stored(), before)

    def test_changed_state_for_a_stored_item_needs_the_owner_and_writes_nothing(self):
        self.assertEqual(self.close().returncode, 0)
        before = self.stored()
        run = load('run.json')
        item(run, 'item-watering')['record']['state'] = {'kind': 'Drop', 'reason': 'Rained.'}
        item(run, 'item-rye')['record']['state']['draft'] = 'Hi Dee, rye is confirmed for Saturday.'
        self.run_file.write_text(json.dumps(run))
        got = self.close()
        self.assertEqual(got.returncode, 1, got.stdout + got.stderr)
        self.assertIn('needs the owner: item-watering is stored with a different state', got.stdout)
        self.assertIn('needs the owner: item-rye is stored with a different state', got.stdout)
        self.assertEqual(self.stored(), before)

    def test_refused_run_writes_nothing(self):
        run = load('run.json')
        item(run, 'item-rye')['record']['state']['sent_by_engine'] = True
        self.run_file.write_text(json.dumps(run))
        got = self.close()
        self.assertEqual(got.returncode, 1, got.stdout + got.stderr)
        self.assertEqual(self.stored(), {})

    def test_unreadable_store_writes_nothing(self):
        for kind in ('transcript', 'recap', 'ledger-item'):
            with self.subTest(kind=kind):
                got = self.close(env={'STUB_FAIL_READ': kind})
                self.assertEqual(got.returncode, 3, got.stdout + got.stderr)
                self.assertIn('could not read the store', got.stderr)
                self.assertEqual(got.stdout, '')
                self.assertEqual(self.stored(), {})

    def test_partial_write_then_identical_retry_keeps_the_stored_records(self):
        got = self.close(env={'STUB_FAIL_WRITE': '3'})
        self.assertEqual(got.returncode, 3, got.stdout + got.stderr)
        self.assertIn('stored 2 of 7; an identical retry is safe', got.stderr)
        self.assertEqual(got.stdout, '')
        partial = self.stored()
        self.assertEqual(len(partial), 2)
        got = self.close()
        self.assertEqual(got.returncode, 0, got.stdout + got.stderr)
        self.assertIn('stored: 5; already stored: 2', got.stdout)
        after = self.stored()
        self.assertEqual({k: after[k] for k in partial}, partial)
        self.assertEqual(len(after), 7)

    def test_missing_plugins_root_writes_nothing(self):
        got = subprocess.run(
            [sys.executable, '-I', str(SCRIPT), 'write', '--run', str(self.run_file),
             '--plugins', str(Path(self.tmp.name) / 'absent')],
            capture_output=True, text=True, timeout=60, env=self.env)
        self.assertEqual(got.returncode, 3, got.stdout + got.stderr)
        self.assertEqual(self.stored(), {})


if __name__ == '__main__':
    unittest.main()
