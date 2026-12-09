#!/usr/bin/env python3
"""Quota fallback (openwizdev/OpenWiz#3500): where a role's next launch goes when its choice is at a usage limit.

  fallback.py limit LANE start-refusal|run-limit [RESETS_AT]
      record a driver's usage-limit start refusal, or a run that ended on the limit outcome, on LANE

host.py calls before_start() before each start. It does nothing unless $LAUNCH_FLEET_FALLBACK names the launch's
private plan, an absolute JSON file outside the checkout:

  {"roles": {"<role>": [{"choice": "<harness>:<model>:<effort>:<account-label>",
                         "lane": "<driver>:<harness or plan>:<account-label>", "reserved": false}, ...]},
   "usage": <what `openwiz usage --json` printed>}

A role's list is its choice, then its fallback entries in order. An entry takes a new launch when its account is not
reserved, its lane is not signed out, no window of its lane is at 100% before that window's reset, and no recorded
limit holds on its lane. A lane with no reading, or an unavailable one, is not at a limit. The launch goes to the
first such entry; with none, the start waits for the next wake (exit 1 from host.py: nothing is started, posted or
retried). Leaving an entry at a limit is a switch, and going back up the list a return: each sends one transition
(role, from, to, reason, observed_at, resets_at) to quota_feed.py's card writer, once, on the issue being started.
A wait, a repeat, or leaving a reserved or signed-out entry sends none. This script reads no run and calls no
driver: a running job is never moved, stopped or started again.

The role's current entry, recorded limits and cards not yet settled are kept owner-only beside the plan, in
`<plan>.state`, under `<plan>.lock`. The state is saved before a card is sent; a card whose write is unknown or
refused stays there and is sent again at the next start (the writer reads the issue first and keeps a card that
landed) until its reset passes. A limit recorded with no reset time holds for 10 minutes.

`limit` exits 0 with `recorded: ...`; 1 with a `refused: ...` line; 2 for bad arguments or an unreadable plan or
state, when nothing is written.
"""
import calendar
from contextlib import contextmanager
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time

sys.dont_write_bytecode = True
_spec = importlib.util.spec_from_file_location('launch_fleet_quota_feed',
                                               Path(__file__).resolve().with_name('quota_feed.py'))
quota_feed = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(quota_feed)
Stop = quota_feed.Stop

PLAN = 'LAUNCH_FLEET_FALLBACK'
LANE = re.compile(r'[a-z0-9]+(-[a-z0-9]+)*:[A-Za-z0-9._-]+:[A-Za-z0-9_-]{1,32}')
KINDS = {'start-refusal': 'start refused', 'run-limit': 'run limit'}
FULL, RESET = 'window full', 'window reset'
HOLD = 600
UTC = '%Y-%m-%dT%H:%M:%SZ'
STATUSES = ('signed-in', 'signed-out', 'unavailable')
ROWS = {'Builder': 'builder', 'Small builder': 'small_builder', 'Fixer': 'fixer', 'Reviewer': 'reviewer',
        'Orchestrator': 'orchestrator'}
SKILLS = {'build-ticket': 'builder', 'review-ticket': 'reviewer', 'launch-fleet': 'orchestrator'}
SETTLED = ('posted ', 'kept ', 'skipped: ')


class Unreadable(Exception):
    """The plan or the state can't be read as itself: nothing is started and nothing is written."""


class Wait(Exception):
    """No entry of the role's list has room: the start waits for the next wake."""


def stamp(seconds):
    return time.strftime(UTC, time.gmtime(seconds))


def seconds(value):
    return calendar.timegm(time.strptime(value, UTC))


def strict(path, what):
    try:
        return json.loads(path.read_text(), object_pairs_hook=quota_feed.post.unique)
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError) as e:
        raise Unreadable('%s %s is unreadable (%s)' % (what, path, type(e).__name__))


def reset_ok(value):
    return value is None or quota_feed.utc(value)


def read_plan(path):
    """The plan's role lists and its usage lanes by lane id, each in exactly its shape."""
    plan = strict(path, 'the fallback plan')
    if not isinstance(plan, dict) or set(plan) != {'roles', 'usage'} or not isinstance(plan['roles'], dict) \
            or not set(plan['roles']) <= set(quota_feed.ROLES):
        raise Unreadable('the fallback plan %s is not {"roles": {<role>: [...]}, "usage": {...}}' % path)
    for role, order in plan['roles'].items():
        if not isinstance(order, list) or not all(
                isinstance(e, dict) and set(e) == {'choice', 'lane', 'reserved'} and type(e['reserved']) is bool
                and type(e['choice']) is str and quota_feed.CHOICE.fullmatch(e['choice'])
                and type(e['lane']) is str and LANE.fullmatch(e['lane']) for e in order):
            raise Unreadable("the fallback plan's %s list is not entries of choice, lane and reserved" % role)
        if len({e['choice'] for e in order}) != len(order):
            raise Unreadable("the fallback plan's %s list names a choice twice" % role)
    usage = plan['usage']
    rows = usage.get('lanes') if isinstance(usage, dict) and usage.get('schema') == 'openwiz.usage.v1' else None
    if not isinstance(rows, list) or not all(
            isinstance(r, dict) and type(r.get('lane')) is str and r.get('status') in STATUSES
            and isinstance(r.get('windows'), list) and all(
                isinstance(w, dict) and type(w.get('used_percent')) in (int, float)
                and 0 <= w['used_percent'] <= 100 and reset_ok(w.get('resets_at')) for w in r['windows'])
            for r in rows):
        raise Unreadable("the fallback plan's usage is not an openwiz.usage.v1 answer")
    lanes = {r['lane']: r for r in rows}
    if len(lanes) != len(rows):
        raise Unreadable("the fallback plan's usage names a lane twice")
    return plan['roles'], lanes


def state_path(plan):
    return Path(str(plan) + '.state')


def load_state(plan):
    state = strict(state_path(plan), 'the fallback state')
    if state is None:
        return {'limits': {}, 'roles': {}}
    if not (isinstance(state, dict) and set(state) == {'limits', 'roles'}
            and isinstance(state['limits'], dict) and isinstance(state['roles'], dict)
            and all(LANE.fullmatch(k) and isinstance(v, dict) and set(v) == {'kind', 'observed_at', 'resets_at', 'until'}
                    and v['kind'] in KINDS and type(v['until']) is int and reset_ok(v['resets_at'])
                    for k, v in state['limits'].items())
            and all(k in quota_feed.ROLES and isinstance(v, dict) and set(v) == {'card', 'current', 'pending'}
                    and type(v['current']) is str and isinstance(v['pending'], list)
                    and all(isinstance(p, dict) and set(p) == {'number', 'repo', 'transition'}
                            and isinstance(p['transition'], dict) for p in v['pending'])
                    for k, v in state['roles'].items())):
        raise Unreadable('the fallback state %s is not this script\'s' % state_path(plan))
    return state


def save_state(plan, state):
    path = state_path(plan)
    try:
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.fallback-')
        with os.fdopen(fd, 'w') as f:
            json.dump(state, f, sort_keys=True)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except OSError as e:
        raise Unreadable('the fallback state %s could not be saved (%s)' % (path, type(e).__name__))


@contextmanager
def locked(plan):
    try:
        lock = open(str(plan) + '.lock', 'a')
    except OSError as e:
        raise Unreadable('the lock beside %s does not open (%s)' % (plan, type(e).__name__))
    with lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def blocker(entry, lanes, limits, now):
    """Why ENTRY takes no new launch now, as (word, whether it is a usage limit, its reset or None); None: room."""
    if entry['reserved']:
        return 'reserved', False, None
    held = limits.get(entry['lane'])
    if held and held['until'] > now:
        return KINDS[held['kind']], True, held['resets_at']
    lane = lanes.get(entry['lane'])
    if lane is None or lane['status'] == 'unavailable':
        return None
    if lane['status'] == 'signed-out':
        return 'signed out', False, None
    resets = [w.get('resets_at') for w in lane['windows']
              if w['used_percent'] >= 100 and (w.get('resets_at') is None or seconds(w['resets_at']) > now)]
    if resets:
        return FULL, True, None if None in resets else max(resets)
    return None


def decide(role, order, lanes, limits, current, now):
    """(the entry the next launch goes to, or None to wait; the transition to send, or None)."""
    blocked = [blocker(entry, lanes, limits, now) for entry in order]
    at = next((i for i, why in enumerate(blocked) if why is None), None)
    if at is None:
        return None, None
    choices = [entry['choice'] for entry in order]
    was = choices.index(current) if current in choices else 0
    if at < was:
        later = sorted(w['resets_at'] for w in lanes.get(order[at]['lane'], {}).get('windows', [])
                       if w.get('resets_at') and seconds(w['resets_at']) > now)
        reason, reset = RESET, later[0] if later else None
    elif at > was and blocked[was][1]:
        reason, reset = blocked[was][0], blocked[was][2]
    else:
        return order[at], None
    return order[at], {'role': role, 'from': choices[was], 'to': choices[at], 'reason': reason,
                       'observed_at': stamp(now), 'resets_at': reset}


def consult(plan, repo, number, role, now, write=None):
    """None when the plan gives ROLE no list; else {'entry', 'first', 'transition', 'notes'} (entry None: wait)."""
    write = write or quota_feed.write_card
    roles, lanes = read_plan(plan)
    order = roles.get(role)
    if not order:
        return None
    with locked(plan):
        state = load_state(plan)
        mine = state['roles'].setdefault(role, {'card': None, 'current': order[0]['choice'], 'pending': []})
        entry, transition = decide(role, order, lanes, state['limits'], mine['current'], now)
        state['limits'] = {lane: held for lane, held in state['limits'].items() if held['until'] > now}
        mine['pending'] = [p for p in mine['pending'] if not quota_feed.utc(p['transition'].get('resets_at'))
                           or seconds(p['transition']['resets_at']) > now]  # a card past its reset shows nothing
        if transition:
            mine['current'] = transition['to']
            mine['pending'].append({'number': number, 'repo': repo, 'transition': transition})
        save_state(plan, state)  # before any card is sent: a repeat never sends the same switch twice
        notes = []
        for item in list(mine['pending']):
            try:
                outcome = write(item['repo'], item['number'], item['transition'])
            except Stop as stop:
                outcome = str(stop)
            if not outcome.startswith(SETTLED):
                notes.append('the quota card on #%d is not written yet (%s); the next start sends it again'
                             % (item['number'], outcome))
                break
            mine['pending'].remove(item)
            mine['card'] = outcome
            save_state(plan, state)
        return {'entry': entry, 'first': entry is order[0], 'transition': transition, 'notes': notes}


def record_limit(plan, lane, kind, reset, now):
    """Record a start refusal or a run limit outcome on LANE; the time until which it takes no new launch."""
    if not LANE.fullmatch(lane) or kind not in KINDS or not reset_ok(reset):
        raise ValueError('arguments')
    if reset is not None and seconds(reset) <= now:
        raise Stop('refused: that reset time has passed, so the lane has room; nothing was recorded')
    with locked(plan):
        state = load_state(plan)
        until = seconds(reset) if reset else now + HOLD
        held = state['limits'].get(lane)
        if not (held and held['until'] >= until):
            state['limits'][lane] = {'kind': kind, 'observed_at': stamp(now), 'resets_at': reset, 'until': until}
            save_state(plan, state)
        return state['limits'][lane]['until']


def plan_path():
    path = os.environ.get(PLAN, '')
    if path and not os.path.isabs(path):
        raise Unreadable('set %s to an absolute private JSON file, outside the checkout' % PLAN)
    return Path(path) if path else None


def before_start(repo, n, skill, row):
    """host.py's call before a start. None: start as asked. Else {'start': None or the fallback entry's
    {'harness', 'model', 'effort'}, 'line': what was decided, 'notes': [...]}. Wait: nothing is to be started."""
    plan = plan_path()
    role = ROWS.get(row, 'reviewer' if row else None) if row else SKILLS.get(skill)
    if plan is None or role is None:
        return None
    found = consult(plan, repo, int(n), role, int(time.time()))
    if found is None:
        return None
    if found['entry'] is None:
        raise Wait("waits (usage limit): no entry of the %s's fallback list has room, so #%s was not started; the "
                   'next wake tries again' % (role.replace('_', ' '), n))
    if found['first']:
        return {'start': None, 'line': None, 'notes': found['notes']}
    harness, model, effort, _ = found['entry']['choice'].split(':')
    return {'start': {'harness': 'claude' if harness == 'claude-code' else harness, 'model': model, 'effort': effort},
            'line': "quota fallback: #%s's %s starts on %s" % (n, role.replace('_', ' '), found['entry']['choice']),
            'notes': found['notes']}


def main(argv):
    try:
        if len(argv) not in (3, 4) or argv[0] != 'limit':
            raise ValueError('arguments')
        plan = plan_path()
        if plan is None:
            raise Unreadable('set %s to the launch\'s fallback plan' % PLAN)
        read_plan(plan)
        until = record_limit(plan, argv[1], argv[2], argv[3] if len(argv) == 4 else None, int(time.time()))
    except ValueError:
        print(__doc__.split('\n\n')[1], file=sys.stderr)
        return 2
    except Unreadable as e:
        print('fallback.py: %s' % e, file=sys.stderr)
        return 2
    except Stop as refusal:
        print(refusal)
        return 1
    print('recorded: %s takes no new launch until %s' % (argv[1], stamp(until)))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
