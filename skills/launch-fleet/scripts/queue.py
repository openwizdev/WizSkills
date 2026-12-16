#!/usr/bin/env python3
import importlib.util
import json
from pathlib import Path
import re
import sys

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent


def _load(name, file):
    spec = importlib.util.spec_from_file_location(name, HERE / file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


post = _load('launch_fleet_post', 'post.py')
records = _load('launch_fleet_records', 'records.py')
checks = _load('launch_fleet_checks', 'checks.py')

QUERY = '''query($owner: String!, $name: String!, $number: Int!, $removed: String, $checks: String) {
  repository(owner: $owner, name: $name) { pullRequest(number: $number) {
    state headRefOid isInMergeQueue mergeCommit { oid } mergeQueueEntry { headCommit { oid parents(first: 2) { nodes { oid } } } }
    added: timelineItems(itemTypes: [ADDED_TO_MERGE_QUEUE_EVENT], last: 1) {
      nodes { ... on AddedToMergeQueueEvent { createdAt } } }
    removed: timelineItems(itemTypes: [REMOVED_FROM_MERGE_QUEUE_EVENT], first: 100, after: $removed) {
      pageInfo { hasNextPage endCursor } nodes { ... on RemovedFromMergeQueueEvent { createdAt reason actor { login } } } }
    commits(last: 1) { nodes { commit { oid statusCheckRollup { contexts(first: 100, after: $checks) {
      pageInfo { hasNextPage endCursor }
      nodes { __typename ... on CheckRun { databaseId name status conclusion startedAt completedAt checkSuite { status conclusion } } ... on StatusContext { context state createdAt } } } } } } } } } }'''
PAGES = 50
SHA = re.compile(r'[0-9a-f]{40}')
TIME = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z')
REASON = re.compile(r'[a-z][a-z0-9_]{0,63}')
QUEUED = re.compile(r'launch-fleet: merge queued ([0-9a-f]{40})\b')
DROPPED = re.compile(rf'launch-fleet: merge dropped ([0-9a-f]{{40}}): ({REASON.pattern}) at ({TIME.pattern})')
QUEUE_BOT = 'github-merge-queue'
CHECK_CAUSES = ('branch_protection_failure', 'failed_checks')
STATES = ('OPEN', 'CLOSED', 'MERGED')
RUN_STATUS = ('COMPLETED', 'IN_PROGRESS', 'QUEUED', 'WAITING', 'PENDING', 'REQUESTED')
CONCLUSIONS = ('SUCCESS', 'FAILURE', 'CANCELLED', 'SKIPPED', 'NEUTRAL', 'TIMED_OUT', 'ACTION_REQUIRED',
               'STALE', 'STARTUP_FAILURE')
NOT_FAILED = ('SUCCESS', 'SKIPPED', 'NEUTRAL')
CONTEXT_STATES = ('SUCCESS', 'FAILURE', 'ERROR', 'PENDING', 'EXPECTED')
USAGE = '''  queue.py read OWNER/NAME PR HEAD CHECKS

CHECKS are fleet.md's required checks, comma-separated, as for merge.py. It only
reads: one GraphQL query (paged to the end) for the pull request's state, head,
queue entry, latest enqueue, every removal from the queue and every check run on
its head, and the record authors' comments on it, read as merge.py reads them:
the queue receipt `launch-fleet: merge queued <commit>` and the drop record
`launch-fleet: merge dropped <commit>: <reason> at <time>`. It prints one line:

  merged <commit>                      merged (exit 0)
  queued                               in the queue at HEAD (exit 0)
  not queued                           no receipt at HEAD: nothing to judge (exit 0)
  dropped HEAD: <reason> at <time>     a removal after the receipt that no record names yet:
                                       record it (exit 0)
  wait HEAD: <cause>                   a recorded drop whose cause still stands (exit 0)
  requeue HEAD: <why>                  the first recorded drop at HEAD, its cause gone (exit 0)
  blocked HEAD: <why>                  dropped twice at HEAD, or a reason never re-queued
                                       automatically (exit 1)
  unknown: <why>                       a fact unreadable, incomplete or inconsistent (exit 2)

A drop's cause is gone only for GitHub's reasons `branch_protection_failure` and
`failed_checks`, removed by `github-merge-queue`, when nothing on HEAD is running,
every required check's latest run on HEAD is green, and either each of those runs
started after the removal or every failed run of the merge group was a cancelled
duplicate: each run on HEAD that started between the latest enqueue and the removal
and failed was CANCELLED, followed by a green run of the same check. A merge
conflict, a person's removal and any other reason are blocked. Bad arguments
print this usage on stderr and exit 2, reading nothing.
'''


class Unknown(Exception):
    pass


def need(ok, why):
    if not ok:
        raise Unknown(why)


def exact(value, keys, why):
    need(isinstance(value, dict) and set(value) == set(keys), why)
    return value


def time_of(value, why):
    need(isinstance(value, str) and TIME.fullmatch(value), why)
    return value


def page(owner, name, number, removed, checks):
    args = ['api', 'graphql', '-f', f'owner={owner}', '-f', f'name={name}', '-F', f'number={number}',
            *(['-f', f'removed={removed}'] if removed else ['-F', 'removed=null']),
            *(['-f', f'checks={checks}'] if checks else ['-F', 'checks=null']), '-f', f'query={QUERY}']
    text = post.gh(*args)
    try:
        value = json.loads(text, object_pairs_hook=records.unique) if text is not None else None
    except ValueError:
        value = None
    need(isinstance(value, dict) and set(value) == {'data'} and isinstance(value['data'], dict),
         'the queue facts could not be read')
    repo = exact(value['data'], ['repository'], 'the queue facts could not be read')['repository']
    p = exact(repo, ['pullRequest'], 'the repository could not be read')['pullRequest']
    p = exact(p, ['state', 'headRefOid', 'isInMergeQueue', 'mergeCommit', 'mergeQueueEntry', 'added', 'removed',
                  'commits'], 'the pull request could not be read whole')
    need(p['state'] in STATES and isinstance(p['headRefOid'], str) and SHA.fullmatch(p['headRefOid'])
         and type(p['isInMergeQueue']) is bool, 'the pull request could not be read whole')
    merge = p['mergeCommit']
    need(merge is None or (isinstance(exact(merge, ['oid'], 'its merge commit could not be read')['oid'], str)
                           and SHA.fullmatch(merge['oid'])), 'its merge commit could not be read')
    entry = p['mergeQueueEntry']
    if entry is not None:
        commit = exact(entry, ['headCommit'], 'its queue entry could not be read')['headCommit']
        if isinstance(commit, dict) and 'parents' in commit:
            commit = exact(commit, ['oid', 'parents'], 'its queue entry could not be read')
            nodes = exact(commit['parents'], ['nodes'], 'its queue entry could not be read')['nodes']
            need(isinstance(nodes, list) and len(nodes) <= 2, 'its queue entry could not be read')
            for item in nodes:
                poid = exact(item, ['oid'], 'its queue entry could not be read')['oid']
                need(isinstance(poid, str) and SHA.fullmatch(poid), 'its queue entry could not be read')
        else:
            commit = exact(commit, ['oid'], 'its queue entry could not be read')
        need(isinstance(commit['oid'], str) and SHA.fullmatch(commit['oid']), 'its queue entry could not be read')
    added = exact(p['added'], ['nodes'], 'its latest enqueue could not be read')['nodes']
    need(isinstance(added, list) and len(added) <= 1, 'its latest enqueue could not be read')
    for n in added:
        time_of(exact(n, ['createdAt'], 'its latest enqueue could not be read')['createdAt'],
                'its latest enqueue could not be read')
    removed = exact(p['removed'], ['pageInfo', 'nodes'], 'its removals could not be read')
    for n in removed['nodes'] if isinstance(removed['nodes'], list) else [None]:
        exact(n, ['createdAt', 'reason', 'actor'], 'a removal could not be read')
        time_of(n['createdAt'], 'a removal time could not be read')
        need(isinstance(n['reason'], str) and REASON.fullmatch(n['reason']), 'a removal reason could not be read')
        need(n['actor'] is None or (isinstance(exact(n['actor'], ['login'], 'a removal actor could not be read')
                                               ['login'], str)), 'a removal actor could not be read')
    commits = exact(p['commits'], ['nodes'], 'its head commit could not be read')['nodes']
    need(isinstance(commits, list) and len(commits) == 1, 'its head commit could not be read')
    commit = exact(commits[0], ['commit'], 'its head commit could not be read')['commit']
    commit = exact(commit, ['oid', 'statusCheckRollup'], 'its head commit could not be read')
    need(commit['oid'] == p['headRefOid'], 'its head commit could not be read')
    rollup = commit['statusCheckRollup']
    if rollup is None:
        contexts = {'pageInfo': {'hasNextPage': False, 'endCursor': None}, 'nodes': []}
    else:
        contexts = exact(exact(rollup, ['contexts'], 'its checks could not be read')['contexts'],
                         ['pageInfo', 'nodes'], 'its checks could not be read')
    for n in contexts['nodes'] if isinstance(contexts['nodes'], list) else [None]:
        run(n)
    for info, why in ((removed['pageInfo'], 'its removals could not be paged'),
                      (contexts['pageInfo'], 'its checks could not be paged')):
        exact(info, ['hasNextPage', 'endCursor'], why)
        need(type(info['hasNextPage']) is bool and (info['endCursor'] is None or isinstance(info['endCursor'], str))
             and (not info['hasNextPage'] or info['endCursor']), why)
    return p, removed, contexts


def run(n):
    why = 'a check on its head could not be read'
    need(isinstance(n, dict), why)
    if n.get('__typename') == 'CheckRun':
        base_keys = {'__typename', 'name', 'status', 'conclusion', 'startedAt'}
        need(base_keys <= set(n) <= (base_keys | {'databaseId', 'completedAt', 'checkSuite'}), why)
        need(isinstance(n['name'], str) and n['name'] and n['status'] in RUN_STATUS, why)
        run_id = None
        if 'databaseId' in n:
            run_id = n['databaseId']
            need(type(run_id) is int and run_id > 0, why)
        if 'completedAt' in n and n['completedAt'] is not None:
            need(isinstance(n['completedAt'], str)
                 and (checks.is_zero_time(n['completedAt']) or checks.iso_stamp(n['completedAt']) is not None),
                 why)
        if 'checkSuite' in n and n['checkSuite'] is not None:
            suite = exact(n['checkSuite'], ['status', 'conclusion'], why)
            need(suite['status'] in RUN_STATUS
                 and (suite['conclusion'] is None or suite['conclusion'] in CONCLUSIONS), why)
        done = checks.check_completed(n)
        if done:
            need(n['conclusion'] in CONCLUSIONS, why)
        elif n['conclusion'] is not None:
            need(n['conclusion'] in CONCLUSIONS
                 and checks.iso_stamp(n.get('completedAt')) is not None
                 and isinstance(n.get('checkSuite'), dict), why)
        need(n['startedAt'] is None and not done or isinstance(n['startedAt'], str) and TIME.fullmatch(n['startedAt']),
             why)
        return n['name'], ('done' if done else 'running'), (n['conclusion'] if done else None), n['startedAt'], run_id
    exact(n, ['__typename', 'context', 'state', 'createdAt'], why)
    need(n['__typename'] == 'StatusContext' and isinstance(n['context'], str) and n['context']
         and n['state'] in CONTEXT_STATES, why)
    time_of(n['createdAt'], why)
    busy = n['state'] in ('PENDING', 'EXPECTED')
    return n['context'], ('running' if busy else 'done'), (None if busy else n['state']), n['createdAt'], None


def facts(repo, number):
    owner, name = repo.split('/')
    removed_at = checks_at = None
    removals, runs, first = [], [], None
    removals_done = checks_done = False
    for _ in range(PAGES):
        p, removed, contexts = page(owner, name, number, removed_at, checks_at)
        fixed = {k: p[k] for k in ('state', 'headRefOid', 'isInMergeQueue', 'mergeCommit', 'mergeQueueEntry', 'added')}
        if first is None:
            first = fixed
        need(fixed == first, 'the pull request changed while its pages were read; read it again')
        if not removals_done:
            removals += removed['nodes']
            removals_done, removed_at = not removed['pageInfo']['hasNextPage'], removed['pageInfo']['endCursor']
        if not checks_done:
            runs += [run(n) for n in contexts['nodes']]
            checks_done, checks_at = not contexts['pageInfo']['hasNextPage'], contexts['pageInfo']['endCursor']
        if removals_done and checks_done:
            return first, removals, runs
    raise Unknown(f'its facts take more than {PAGES} pages')


def fleet_records(repo, number, head):
    try:
        auth = post.authors(repo)
    except post.Stop:
        raise Unknown('docs/agents/fleet.md names no record authors, so no record can be read')
    items = post.thread(repo, number)
    need(isinstance(items, list), f'the comments on #{number} could not be read')
    receipts, drops = [], set()
    for c in items:
        need(isinstance(c, dict) and (c.get('user') is None or isinstance(c['user'], dict)),
             f'a comment on #{number} could not be read')
        if not post.ours(c, auth):
            continue
        body = c.get('body')
        need(isinstance(body, str), f'a record on #{number} could not be read')
        line = body.replace('\r\n', '\n').split('\n', 1)[0]
        queued = QUEUED.match(line)
        if line.startswith('launch-fleet: merge dropped'):
            dropped = DROPPED.fullmatch(line)
            need(dropped, f'a merge dropped record on #{number} could not be read')
            if dropped.group(1) == head:
                drops.add((dropped.group(3), dropped.group(2)))
        elif queued and queued.group(1) == head:
            receipts.append(time_of(c.get('created_at'), f'a queue receipt record on #{number} could not be read'))
    return receipts, drops


def run_after(later, earlier):
    if later[3] != earlier[3]:
        return later[3] > earlier[3]
    return later[4] is not None and earlier[4] is not None and later[4] > earlier[4]


def cause(head, removal, enqueued, runs, checks):
    at, reason = removal['createdAt'], removal['reason']
    busy = sorted({name for name, state, _, _, _ in runs if state == 'running'})
    if busy:
        return f"wait {head}: still running: {', '.join(busy)}"
    latest, red = {}, []
    for check in checks:
        mine = [r for r in runs if r[0] == check]
        if not mine:
            red.append(f'{check} (no run)')
            continue
        max_time = max(r[3] for r in mine)
        at_max = [r for r in mine if r[3] == max_time]
        if len(at_max) > 1 and all(r[4] is not None for r in at_max):
            top_id = max(r[4] for r in at_max)
            last = [r for r in at_max if r[4] == top_id]
        else:
            last = at_max
        need(len({r[2] for r in last}) == 1, f'{check} has two runs started at {max_time} that disagree')
        latest[check] = last[0]
        if last[0][2] != 'SUCCESS':
            red.append(f'{check} ({last[0][2]})')
    if red:
        return f"wait {head}: not green on it: {', '.join(red)}"
    if all(latest[c][3] > at for c in checks):
        return f'requeue {head}: every required check ran again after the removal and is green'
    group = [r for r in runs if enqueued is not None and enqueued <= r[3] <= at]
    failed = [r for r in group if r[2] not in NOT_FAILED]
    duplicates = failed and all(r[2] == 'CANCELLED' and any(o[0] == r[0] and run_after(o, r) and o[2] == 'SUCCESS'
                                                            for o in runs) for r in failed)
    if duplicates:
        return f'requeue {head}: every required check is green on it, and its failed runs in the merge group were cancelled duplicates'
    stale = [c for c in checks if latest[c][3] <= at]
    return f"wait {head}: {reason} at {at} may still stand: {', '.join(stale)} last ran before it"


def queue_entry_commits(entry):
    if entry is None:
        return None
    commit = entry['headCommit']
    nodes = (commit.get('parents') or {}).get('nodes') or []
    return (commit['oid'], nodes[1]['oid'] if len(nodes) == 2 else None)


def read(repo, number, head, checks):
    p, removals, runs = facts(repo, number)
    need(p['headRefOid'] == head, f"its head is {p['headRefOid']}, not {head}")
    if p['state'] == 'MERGED':
        need(p['mergeCommit'] is not None, 'it reads merged with no merge commit')
        return f"merged {p['mergeCommit']['oid']}", 0
    need(p['state'] == 'OPEN', f"it is {p['state']}")
    entry = queue_entry_commits(p['mergeQueueEntry'])
    if p['isInMergeQueue']:
        need(entry is not None and head in entry,
             f"it is in the queue at {entry[0] if entry else None}, not {head}")
        return 'queued', 0
    need(entry is None, 'it reads out of the queue with a queue entry')
    receipts, drops = fleet_records(repo, number, head)
    if not receipts:
        return 'not queued', 0
    since = min(receipts)
    after = sorted((r for r in removals if r['createdAt'] >= since), key=lambda r: r['createdAt'])
    named = {(r['createdAt'], r['reason']) for r in after}
    for at, reason in sorted(drops):
        need((at, reason) in named, f'a merge dropped record at {head} names no removal after its receipt ({at})')
    fresh = [r for r in after if (r['createdAt'], r['reason']) not in drops]
    if fresh:
        return f"dropped {head}: {fresh[0]['reason']} at {fresh[0]['createdAt']}", 0
    need(after, f'it reads out of the queue at {head}, but no removal after its receipt reads yet')
    if len(after) >= 2:
        return f'blocked {head}: dropped twice at this head', 1
    removal = after[0]
    added = [n['createdAt'] for n in p['added']['nodes']]
    need(not added or added[0] <= removal['createdAt'],
         f"it was re-queued at {added[0] if added else ''} and reads out of the queue with no removal after")
    reason, actor = removal['reason'], (removal['actor'] or {}).get('login')
    if reason == 'dequeued' or actor != QUEUE_BOT:
        return f'blocked {head}: a person took it out of the queue ({reason})', 1
    if reason == 'merge_conflict':
        return f'blocked {head}: merge_conflict needs its builder to merge main in', 1
    if reason not in CHECK_CAUSES:
        return f'blocked {head}: {reason} is never re-queued automatically', 1
    return cause(head, removal, added[0] if added else None, runs, checks), 0


def parse_checks(raw):
    if not isinstance(raw, str) or not raw:
        return None
    if raw.startswith('['):
        try:
            parsed = json.loads(raw)
        except ValueError:
            return None
        if not isinstance(parsed, list) or not parsed or not all(isinstance(c, str) and c for c in parsed):
            return None
        checks = parsed
    else:
        checks = raw.split(',')
        if not checks or not all(checks):
            return None
    return checks if len(set(checks)) == len(checks) else None


def take_checks(rest):
    if not rest:
        return None, rest
    if rest[0] == '--check':
        checks, i = [], 0
        while i < len(rest) and rest[i] == '--check':
            if i + 1 >= len(rest) or not rest[i + 1]:
                return None, rest
            checks.append(rest[i + 1])
            i += 2
        if not checks or len(set(checks)) != len(checks) or '--check' in rest[i:]:
            return None, rest
        return checks, rest[i:]
    if '--check' in rest:
        return None, rest
    checks = parse_checks(rest[0])
    return (checks, rest[1:]) if checks is not None else (None, rest)


def main(argv):
    checks, tail = take_checks(argv[4:]) if len(argv) >= 5 else (None, [])
    if len(argv) < 5 or tail or argv[0] != 'read' or not post.REPO.fullmatch(argv[1]) \
            or not re.fullmatch(r'[1-9][0-9]{0,11}', argv[2]) or not SHA.fullmatch(argv[3]) \
            or checks is None:
        print(USAGE, end='', file=sys.stderr)
        return 2
    try:
        line, code = read(argv[1], int(argv[2]), argv[3], checks)
    except Unknown as why:
        print(f'unknown: {why}')
        return 2
    print(line)
    return code


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
