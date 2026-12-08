#!/usr/bin/env python3
"""Check a close-the-loop run, then store it and read the unresolved count.

  close.py read   --plugins <WizPlugins root> --start <UTC> --end <UTC>
  close.py check  --run <run.json> --pillars <pillars.json> --transcripts <transcripts.json>
  close.py write  --run <run.json> --plugins <WizPlugins root>

Records follow openwiz.context-engine.v1. Exit 0 ok, 1 refused (reasons on
stdout, nothing written), 3 the store or ledger could not be read (stderr).
"""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
import time

SCHEMA = 'openwiz.context-engine.v1'
RUN_SCHEMA = 'openwiz.close-the-loop.run.v1'
TIME = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?Z')
REPO = re.compile(r'[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+')
LINK = re.compile(r'https://[^/?#\s@]+(?:[/?#]\S*)?')
ITEM_KINDS = ('ask', 'promise', 'decision', 'question')
STATES = {'Done': {'proof'}, 'Ticketed': {'issue'}, 'Decide': {'question', 'recommendation'},
          'Reply': {'draft', 'approval', 'sent_by_engine'}, 'Drop': {'reason'}}
CALL_SECONDS = 60
TOTAL_SECONDS = 300
# Runs in a child interpreter so the store is imported only from the
# WizPlugins root the owner names, never from this package.
BRIDGE = r'''
import json, sys
sys.path.insert(0, sys.argv[1])
from context.store import store
request = json.load(sys.stdin)
done = []
try:
    if request["op"] == "read":
        print(json.dumps({"ok": {k: store.read(k) for k in request["kinds"]}}))
    elif request["op"] == "context":
        print(json.dumps({"ok": str(store._state_dir().resolve() / "context")}))
    else:
        for record in request["records"]:
            done.append(store.write(record))
        print(json.dumps({"ok": done}))
except store.StoreError as error:
    print(json.dumps({"error": str(error), "written": done}))
    sys.exit(1)
'''


class Unreadable(Exception):
    pass


def unique(pairs):
    data = {}
    for key, value in pairs:
        if key in data:
            raise ValueError(f'duplicate key {key}')
        data[key] = value
    return data


def load(path):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'), object_pairs_hook=unique)
    except (OSError, ValueError) as error:
        raise Unreadable(f'could not read {Path(path).name}: {error}') from None


def text(value):
    return isinstance(value, str) and value.strip() != ''


def keyed(where, value, keys, out):
    if not isinstance(value, dict):
        out.append(f'{where}: not an object')
        return False
    for key in sorted(set(value) - set(keys)):
        out.append(f'{where}: unknown field {key}')
    for key in sorted(set(keys) - set(value)):
        out.append(f'{where}: missing field {key}')
    return set(value) == set(keys)


def cite_key(cite):
    return (cite.get('source'), cite.get('conversation'), cite.get('message_id'))


def citations(where, value, messages, out):
    if not isinstance(value, list) or not value:
        out.append(f'{where}: needs a nonempty citations list')
        return set()
    keys = set()
    for cite in value:
        if keyed(f'{where} citation', cite, ('source', 'conversation', 'message_id'), out):
            if cite_key(cite) not in messages:
                out.append(f'{where}: cites a message not in the store for this period')
            keys.add(cite_key(cite))
    if len(keys) != len(value):
        out.append(f'{where}: duplicate citation')
    return keys


def state_errors(name, state, repo, out):
    if not isinstance(state, dict) or state.get('kind') not in STATES:
        out.append(f'{name}: needs exactly one closed state (Done, Ticketed, Decide, Reply or Drop)')
        return
    kind = state['kind']
    fields = set(state) - {'kind'}
    if fields != STATES[kind]:
        out.append(f'{name}: {kind} needs exactly {", ".join(sorted(STATES[kind]))}')
        return
    if kind == 'Done':
        proof = state['proof']
        ok = isinstance(proof, dict) and len(proof) == 1 and (
            (set(proof) == {'link'} and isinstance(proof['link'], str) and LINK.fullmatch(proof['link']))
            or (set(proof) == {'record'} and text(proof['record'])))
        if not ok:
            out.append(f'{name}: Done needs one proof link or record')
    elif kind == 'Ticketed':
        issue = state['issue']
        pattern = f'https://github\\.com/{re.escape(repo or "")}/issues/[1-9][0-9]*'
        if not repo or not isinstance(issue, str) or not re.fullmatch(pattern, issue):
            out.append(f"{name}: Ticketed issue is not in the pillar's repository")
    elif kind == 'Decide':
        if not (text(state['question']) and text(state['recommendation'])):
            out.append(f'{name}: Decide needs a question and a recommendation')
    elif kind == 'Reply':
        if state['sent_by_engine'] is not False:
            out.append(f'{name}: a Reply is never sent; sent_by_engine must be false')
        if state['approval'] != 'pending':
            out.append(f'{name}: a Reply waits for the owner; approval must be pending')
        if not text(state['draft']):
            out.append(f'{name}: Reply needs a nonempty draft')
    elif not text(state['reason']):
        out.append(f'{name}: Drop needs a reason')


def allowed(command, repos):
    # The only outward step a run takes is creating a Ticketed issue in a
    # repository the owner named for a pillar. Everything else sends nothing.
    return (isinstance(command, list) and all(isinstance(a, str) for a in command)
            and command[:3] == ['gh', 'issue', 'create'] and len(command) >= 5
            and command[3] == '--repo' and command[4] in repos
            and not any(a.startswith('--repo') for a in command[5:]))


def check(run, pillars, transcripts):
    out = []
    if not keyed('run', run, ('schema', 'period', 'repos', 'recaps', 'items', 'commands'), out):
        return out
    if run['schema'] != RUN_SCHEMA:
        out.append(f'run: schema must be {RUN_SCHEMA}')
    period = run['period']
    if not (keyed('run period', period, ('start', 'end'), out)
            and all(isinstance(period[k], str) and TIME.fullmatch(period[k]) for k in period)
            and period['start'] < period['end']):
        return out + ['run: period needs UTC start before end']
    names = set(pillars.get('pillars') or {}) if isinstance(pillars, dict) else set()
    if not names:
        return out + ['pillars: the owner has defined none; ask for them']
    messages = {cite_key(m) for m in transcripts if isinstance(m, dict)
                and isinstance(m.get('time'), str) and period['start'] <= m['time'] < period['end']}
    repos = run['repos']
    if not isinstance(repos, dict) or not all(
            p in names and isinstance(r, str) and REPO.fullmatch(r) for p, r in repos.items()):
        out.append('run: repos maps pillar slugs to owner/name repositories')
        repos = {}
    cited = {}
    for n, recap in enumerate(run['recaps'] if isinstance(run['recaps'], list) else [None]):
        where = f'recap {n + 1}'
        if not keyed(where, recap, ('schema', 'kind', 'pillar', 'period', 'text', 'citations'), out):
            continue
        if recap['schema'] != SCHEMA or recap['kind'] != 'recap':
            out.append(f'{where}: must be a {SCHEMA} recap')
        if recap['pillar'] not in names:
            out.append(f'{where}: unknown pillar')
            continue
        if recap['pillar'] in cited:
            out.append(f"{recap['pillar']}: more than one recap for the period")
        if recap['period'] != period:
            out.append(f"{recap['pillar']}: recap period is not the run's period")
        if not text(recap['text']):
            out.append(f"{recap['pillar']}: recap needs its full text")
        cited[recap['pillar']] = citations(recap['pillar'], recap['citations'], messages, out)
    for name in sorted(names - set(cited)):
        out.append(f'{name}: no recap for the period')
    seen = set()
    for n, entry in enumerate(run['items'] if isinstance(run['items'], list) else [None]):
        where = f'item {n + 1}'
        if not keyed(where, entry, ('pillar', 'kind', 'citations', 'record'), out):
            continue
        record = entry['record']
        if not isinstance(record, dict) or not text(record.get('id')):
            out.append(f'{where}: needs a ledger-item record with an id')
            continue
        name = record['id']
        if name in seen:
            out.append(f'{name}: more than one item with this id')
        seen.add(name)
        if set(record) != {'schema', 'kind', 'id', 'state'}:
            out.append(f'{name}: needs exactly one closed state and only schema, kind, id and state')
            continue
        if record['schema'] != SCHEMA or record['kind'] != 'ledger-item':
            out.append(f'{name}: must be a {SCHEMA} ledger-item')
        if entry['kind'] not in ITEM_KINDS:
            out.append(f'{name}: kind is one of {", ".join(ITEM_KINDS)}')
        if entry['pillar'] not in names:
            out.append(f'{name}: unknown pillar')
            continue
        keys = citations(name, entry['citations'], messages, out)
        if not keys <= cited.get(entry['pillar'], set()):
            out.append(f"{name}: its recap does not cite every message the item draws on")
        state_errors(name, record['state'], repos.get(entry['pillar']), out)
    commands = run['commands'] if isinstance(run['commands'], list) else [None]
    for command in commands:
        if not allowed(command, set(repos.values())):
            shown = ' '.join(command[:3]) if isinstance(command, list) else 'command'
            out.append(f'{shown}: not allowed: a run sends nothing and only creates Ticketed issues')
    return out


class Store:
    def __init__(self, plugins):
        self.plugins = Path(plugins)
        self.deadline = time.monotonic() + TOTAL_SECONDS
        if not (self.plugins / 'context' / 'store' / 'store.py').is_file():
            raise Unreadable('could not read the store: no context/store/store.py under --plugins')

    def call(self, request):
        left = min(CALL_SECONDS, self.deadline - time.monotonic())
        if left <= 0:
            raise Unreadable('could not read the store: time budget spent')
        try:
            done = subprocess.run([sys.executable, '-I', '-c', BRIDGE, str(self.plugins)],
                                  input=json.dumps(request), capture_output=True, text=True,
                                  timeout=left)
            reply = json.loads(done.stdout) if done.returncode in (0, 1) else None
        except (OSError, ValueError, subprocess.TimeoutExpired):
            reply = None
        # Exit 0 carries only a result and exit 1 only a store refusal.
        expected = {0: {'ok'}, 1: {'error', 'written'}}.get(done.returncode) if reply else None
        if not isinstance(reply, dict) or set(reply) != expected:
            raise Unreadable('could not read the store')
        return reply

    def read(self, *kinds):
        reply = self.call({'op': 'read', 'kinds': list(kinds)})
        if 'error' in reply:
            raise Unreadable(f"could not read the store: {reply['error']}")
        return reply['ok']

    def context(self):
        reply = self.call({'op': 'context'})
        if 'error' in reply:
            raise Unreadable(f"could not read the store: {reply['error']}")
        return Path(reply['ok'])

    def write(self, records):
        return self.call({'op': 'write', 'records': records})


def stored_conflicts(records, existing):
    def ident(r):
        if r['kind'] == 'recap':
            return ('recap', r['pillar'], r['period']['start'], r['period']['end'])
        return ('ledger-item', r['id'])
    have = {ident(r): r for r in existing}
    new, same, out = [], 0, []
    for record in records:
        old = have.get(ident(record))
        if old is None:
            new.append(record)
        elif old == record:
            same += 1
        elif record['kind'] == 'recap':
            out.append(f"needs the owner: the {record['pillar']} recap for this period is stored with different text")
        else:
            out.append(f"needs the owner: {record['id']} is stored with a different state")
    return new, same, out


def ledger_count(store):
    ledger = store.plugins / 'context' / 'ledger' / 'ledger.py'
    context = store.context()
    left = min(CALL_SECONDS, store.deadline - time.monotonic())
    if left <= 0:
        raise Unreadable('could not read the ledger count: time budget spent')
    try:
        done = subprocess.run([sys.executable, '-I', str(ledger), str(context / 'ledger'), '--json'],
                              capture_output=True, text=True, timeout=left)
        data = json.loads(done.stdout) if done.returncode == 0 else None
        count = data['unresolved_count']
        ids = [i['id'] for i in data['unresolved']]
    except (OSError, ValueError, TypeError, KeyError, subprocess.TimeoutExpired):
        raise Unreadable('could not read the ledger count') from None
    if not isinstance(count, int):
        raise Unreadable('could not read the ledger count')
    return count, ids


def main(argv):
    parser = argparse.ArgumentParser(prog='close.py')
    sub = parser.add_subparsers(dest='cmd', required=True)
    r = sub.add_parser('read')
    r.add_argument('--plugins', required=True)
    r.add_argument('--start', required=True)
    r.add_argument('--end', required=True)
    c = sub.add_parser('check')
    c.add_argument('--run', required=True)
    c.add_argument('--pillars', required=True)
    c.add_argument('--transcripts', required=True)
    w = sub.add_parser('write')
    w.add_argument('--run', required=True)
    w.add_argument('--plugins', required=True)
    args = parser.parse_args(argv)
    try:
        if args.cmd == 'check':
            errors = check(load(args.run), load(args.pillars), load(args.transcripts))
            return report(errors)
        store = Store(args.plugins)
        pillars = load(store.context() / 'pillars.json')
        if args.cmd == 'read':
            if not (TIME.fullmatch(args.start) and TIME.fullmatch(args.end) and args.start < args.end):
                print('read: --start and --end are UTC times, start first')
                return 1
            messages = [m for m in store.read('transcript')['transcript']
                        if args.start <= m['time'] < args.end]
            print(json.dumps({'pillars': pillars, 'transcripts': messages}, indent=1))
            return 0
        run = load(args.run)
        stored = store.read('transcript', 'recap', 'ledger-item')
        errors = check(run, pillars, stored['transcript'])
        if errors:
            return report(errors)
        records = run['recaps'] + [i['record'] for i in run['items']]
        new, same, errors = stored_conflicts(records, stored['recap'] + stored['ledger-item'])
        if errors:
            return report(errors)
        reply = store.write(new)
        if 'error' in reply:
            print(f"stored {len(reply['written'])} of {len(new)}; an identical retry is safe",
                  file=sys.stderr)
            raise Unreadable(f"could not write the store: {reply['error']}")
        count, ids = ledger_count(store)
    except Unreadable as error:
        print(f'close.py: {error}', file=sys.stderr)
        return 3
    print(f'stored: {len(new)}; already stored: {same}')
    print(f'unresolved: {count}' + (f" ({', '.join(str(i) for i in ids)})" if ids else ''))
    return 0


def report(errors):
    for line in errors:
        print(line)
    print('check: ok' if not errors else f'check: refused ({len(errors)})')
    return 1 if errors else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
