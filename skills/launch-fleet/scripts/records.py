#!/usr/bin/env python3
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys

ID = re.compile(r'\bthr_[A-Za-z0-9][A-Za-z0-9_-]*')
SHA = r'[0-9a-f]{40}'
VERDICT_LINE = re.compile(rf'^VERDICT: (?:APPROVE|CHANGES) at ({SHA})\s*$')


def unique(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError('duplicate JSON key')
        value[key] = item
    return value


def first(body):
    return next((line.strip() for line in body.splitlines() if line.strip()), '')


def private_state(repo):
    path = os.environ.get('LAUNCH_FLEET_STATE')
    if not path:
        return {}
    source = Path(path)
    if not source.is_absolute():
        raise ValueError('private state needs an absolute path')
    value = json.loads(source.read_text(), object_pairs_hook=unique)
    if (not isinstance(value, dict) or set(value) != {'repo', 'threads'} or value['repo'] != repo
            or not isinstance(value['threads'], dict)
            or not all(isinstance(k, str) and isinstance(v, str) and ID.fullmatch(v)
                       for k, v in value['threads'].items())):
        raise ValueError('unreadable private record map')
    return value['threads']


LOCAL_THREAD_LIST = ['room-cli', 'thread', 'list', '--include-archived', '--include-hidden', '--json']
CLOUD_OWN_SUBAGENT_LIST = ['room-cli', 'thread', 'list', '--include-archived', '--json']
CLOUD_REFUSES_INCLUDE_HIDDEN = 2


def discover():
    try:
        r = subprocess.run(LOCAL_THREAD_LIST, capture_output=True, text=True, timeout=10)
        if r.returncode == CLOUD_REFUSES_INCLUDE_HIDDEN:
            r = subprocess.run(CLOUD_OWN_SUBAGENT_LIST, capture_output=True, text=True, timeout=10)
        if r.returncode:
            return None
        rows = json.loads(r.stdout, object_pairs_hook=unique)
        if isinstance(rows, dict):
            rows = rows.get('children')
        if not isinstance(rows, list) or any(not isinstance(t, dict) or not isinstance(t.get('id'), str)
                                            or not ID.fullmatch(t['id']) for t in rows):
            return None
        if len({t['id'] for t in rows}) != len(rows):
            return None
        return rows
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def unreachable(repo):
    if os.environ.get('LAUNCH_FLEET_STATE'):
        return 'thread discovery is out of reach'
    name = repo if isinstance(repo, str) and repo else '<owner/name>'
    empty = json.dumps({'repo': name, 'threads': {}})
    return 'private thread map LAUNCH_FLEET_STATE is unset; create it outside the checkout with ' + empty


def choose(key, matches, state, threads, repo=None):
    saved = state.get(key)
    if threads is None:
        return (saved, None) if saved else (None, unreachable(repo))
    if len(matches) > 1:
        return None, 'two threads match ' + key
    found = matches[0]['id'] if matches else None
    if saved and found and saved != found:
        return None, 'private state and CloudRoom disagree for ' + key
    if saved:
        return saved, None
    return (found, None) if found else (None, 'no thread matches ' + key)


UNREADABLE, UNSET, MISSING = object(), object(), object()


def driver_runs(repo):
    path = os.environ.get('LAUNCH_FLEET_RUNS')
    if not path:
        return UNSET
    if not os.path.exists(path):
        return MISSING
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location('launch_fleet_host', Path(__file__).resolve().parent / 'host.py')
    host = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(host)
    try:
        return host.load(repo)['runs']
    except host.Unreadable:
        return UNREADABLE


def builder_thread(n, branch, threads, state, runs=None, repo=None):
    if runs is UNREADABLE:
        return None, 'the private runs file is unreadable'
    if runs is MISSING:
        return None, 'the private run map LAUNCH_FLEET_RUNS was not restored from the private state'
    if isinstance(runs, dict) and str(n) in runs:
        return f'run:{n}', None
    saved = state.get(f'builder:{n}')
    if branch and any(t['id'] == saved and t.get('branch') is not None and t['branch'] != branch for t in threads or []):
        return None, 'private state disagrees with the checked builder branch'
    matches = [t for t in threads or [] if isinstance(t.get('title'), str)
               and t['title'].startswith(f'#{n}: ')
               and (branch is None or t.get('branch') == branch)]
    live = [t for t in matches if not t.get('archivedAt') and not t.get('archived')]
    if live:
        matches = live
    found, error = choose(f'builder:{n}', matches, state, threads, repo)
    if runs is UNSET and error == f'no thread matches builder:{n}':
        error += ', and no private run map LAUNCH_FLEET_RUNS was restored'
    return found, error


def pull_key(repo, obj):
    other = obj.get('repository')
    other = other.get('nameWithOwner') if isinstance(other, dict) else None
    if isinstance(other, str) and other.lower() != repo.lower():
        return f'{other.lower()}#{obj["number"]}'
    return str(obj['number'])


def review_keys(state):
    keys = {}
    for key, value in state.items():
        qualified = re.fullmatch(r'(review:)([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)(#[0-9]+:.+)', key)
        key = qualified[1] + qualified[2].lower() + qualified[3] if qualified else key
        if keys.get(key, value) != value:
            raise ValueError('two review keys differ only in case')
        keys[key] = value
    return keys


def reviewer_thread(n, commit, threads, state, claim=None, retired=(), key=None, repo=None):
    key = key or str(n)
    saved = state.get(f'review:{key}:claim:{claim}')
    if saved:
        state = {**state, f'review:{key}:{commit}': saved}
    threads = [t for t in threads if t['id'] not in retired] if threads is not None else None
    pull = f'(?i:{re.escape(key)})' if '#' in key else f'#{n}'
    pattern = re.compile(rf'Review {pull} at ([0-9a-f]{{1,40}})')
    matches = [t for t in threads or [] if (m := pattern.fullmatch(t.get('title') or '')) and commit.startswith(m[1])]
    return choose(f'review:{key}:{commit}', matches, state, threads, repo)


def reviewer_run(n, runs):
    run = runs.get(str(n)) if isinstance(runs, dict) else None
    if run and not run.get('stopped'):
        return f'run:{n}', None
    return None, f'no live private driver run for reviewer #{n}'


def annotate(world, repo, private, threads, state):
    runs = driver_runs(repo)
    state = review_keys(state)

    def item(obj):
        span = []
        retired = set()
        start = None
        start_claim = None
        driver_review = False
        routes = dict(state)
        key = pull_key(repo, obj)
        comments = sorted(obj.get('comments', {}).get('nodes', []), key=lambda c: (c['createdAt'], c['databaseId']))
        settled_at = {}
        for c in comments:
            body = c.get('body') or ''
            if body.startswith('VERDICT: '):
                matched = VERDICT_LINE.fullmatch(body.splitlines()[0])
                if matched:
                    pos = (c['createdAt'], c['databaseId'])
                    if pos > settled_at.get(matched[1], ('', -1)):
                        settled_at[matched[1]] = pos
        for c in comments:
            line = first(c['body']).removeprefix('launch-fleet: ')
            c['recordError'] = None
            legacy = ID.search(line)
            if legacy:
                if not private:
                    c['recordError'] = 'legacy thread record is not accepted in public'
                    continue
                if ', thread ' + legacy[0] in line:
                    c['resolvedThread'] = legacy[0]
                gave_up = re.fullmatch(rf'review failed {SHA}, thread thr_[A-Za-z0-9_-]+: .+', line)
                line = re.sub(rf'^(review started {SHA}), thread thr_[A-Za-z0-9_-]+ \(.+\)$',
                              r'\1', line)
                line = re.sub(r', thread thr_[A-Za-z0-9_-]+', '', line)
                if gave_up:
                    line = line.replace('review failed ', 'review given up ', 1)
            branch = re.fullmatch(r'start checked, branch ([A-Za-z0-9._/-]+)', line)
            if not legacy and (line == 'started' or branch):
                c['resolvedThread'], c['recordError'] = builder_thread(obj['number'], branch[1] if branch else None, threads, state, runs, repo)
            review = re.fullmatch(rf'(review started|re-check sent|review told again|review given up) ({SHA})(?:: .+)?', line)
            if review:
                kind, commit = review.groups()
                if kind == 'review given up' and start is None and legacy:
                    start = commit
                edited_start = kind == 'review given up' and f'review:{key}:claim:{c["databaseId"]}' in state
                marked_driver_start = not legacy and c['body'].splitlines()[1:2] in (
                    ['Driver review: other-family'], ['Driver review: same-family'])
                if kind == 'review started' or edited_start or (kind == 'review given up' and marked_driver_start):
                    span, start, start_claim = [], commit, c['databaseId']
                    driver_review = marked_driver_start
                    if legacy and c.get('resolvedThread'):
                        routes[f'review:{key}:{commit}'] = c['resolvedThread']
                span.append(c)
                if kind == 'review given up':
                    identity = state.get(f'review:{key}:claim:{c["databaseId"]}')
                    identity = identity or state.get(f'review:{key}:claim:{start_claim}')
                    identity = identity or next((r.get('archiveThread') or r.get('resolvedThread')
                                                 for r in span if r.get('archiveThread') or r.get('resolvedThread')), None)
                    if driver_review:
                        identity = None
                    elif identity is None:
                        identity, _ = reviewer_thread(obj['number'], start or commit, threads, routes, start_claim, retired, key, repo)
                    c['archiveThread'] = identity
                    if identity:
                        retired.add(identity)
                    for record in span:
                        record['reviewClosed'] = True
                        if driver_review:
                            record['resolvedThread'] = None
                        elif record.get('resolvedThread'):
                            retired.add(record['resolvedThread'])
                        record['recordError'] = None
                    c['givenUp'] = True
                elif start is None:
                    c['recordError'] = 'review record has no readable start on this pull request'
                elif driver_review and not legacy and not any(record.get('givenUp') for record in span):
                    c['resolvedThread'], c['recordError'] = reviewer_run(obj['number'], runs)
                    if (c['recordError'] is not None and runs not in (UNREADABLE, MISSING)
                            and settled_at.get(commit, ('', -1)) > (c['createdAt'], c['databaseId'])):
                        for record in span:
                            record['resolvedThread'] = None
                            record['recordError'] = None
                            record['reviewClosed'] = True
                elif not legacy and not driver_review:
                    c['resolvedThread'], c['recordError'] = reviewer_thread(obj['number'], start, threads, routes, start_claim, retired, key, repo)
                    if (threads is not None
                            and c['recordError'] == f'no thread matches review:{key}:{start}'
                            and not any(record.get('givenUp') for record in span)
                            and settled_at.get(commit, ('', -1)) > (c['createdAt'], c['databaseId'])):
                        for record in span:
                            record['resolvedThread'] = None
                            record['recordError'] = None
                            record['reviewClosed'] = True
                if c.get('resolvedThread') in retired:
                    c['recordError'] = 'reviewer was already given up on this pull request'
                if any(record.get('givenUp') for record in span):
                    c['reviewClosed'] = True
                    c['recordError'] = None
            if re.fullmatch(rf'(?:resume starting [0-9]+ for (?:(?i:{re.escape(repo)}))?#[0-9]+|release starting [0-9]+)', line):
                c['resolvedThread'] = state.get('comment:' + str(c['databaseId']))
        for child in obj.get('subIssues', {}).get('nodes', []):
            item(child)
        for child in obj.get('closedByPullRequestsReferences', {}).get('nodes', []):
            item(child)
    for obj in world['specs'] + world['singles']:
        item(obj)
    return world


def _effects():
    import importlib.util
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location('ops_effects', Path(__file__).resolve().parent / 'effects.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def ops_owner(claims, effects=None):
    effects = effects or _effects()
    claims = [effects.read_record(json.dumps(c, allow_nan=False)) for c in claims]
    if any(c['kind'] != 'claim' or c['scope'] != 'generation' for c in claims):
        raise ValueError('not a generation claim')
    if len({(c['repository'], c['spec']) for c in claims}) > 1:
        raise ValueError('generation history spans two fleets')
    claims.sort(key=lambda c: c['generation'])
    if [c['generation'] for c in claims] != list(range(1, len(claims) + 1)):
        raise ValueError('incomplete or forked generation history')
    if not claims:
        return (None, None, 0, None)
    last = claims[-1]
    return (last['repository'], last['spec'], last['generation'], last['owner'])


def ops_pass(view, effect_boundary, effects=None):
    effects = effects or _effects()
    repository, spec, generation, owner = ops_owner(view['generations'], effects)
    mine = (view['pass']['generation'], view['pass']['owner'])

    def result(intent, state, reason):
        key = intent.get('operation_key') if isinstance(intent, dict) else None
        ident = intent.get('id') if isinstance(intent, dict) else None
        key = key if isinstance(key, str) and re.fullmatch('[0-9a-f]{64}', key) else '0' * 64
        ident = ident if isinstance(ident, str) and re.fullmatch('[a-z][a-z0-9-]{0,79}', ident) else 'unreadable'
        return dict(schema='openwiz.ops-dispatch.v1', kind='result', operation_key=key, intent_id=ident,
                    state=state, reason=reason, next='end', effects=[])

    def fleet(record):
        return isinstance(record, dict) and (record.get('repository'), record.get('spec')) == (repository, spec)

    def bound(intent, operation, outcome):
        if outcome['reason'] in ('incomplete_read', 'stale_binding'):
            return False
        probe = effects.resume(intent, operation['claim'], [], dict(operation['snapshot'], uncertain_keys=[]),
                               effect_boundary)
        return probe['reason'] not in ('incomplete_read', 'stale_binding')

    def current(intent, operation):
        claim, snapshot = operation['claim'], operation['snapshot']
        return (mine == (generation, owner) and all(map(fleet, (intent, claim, snapshot)))
                and all((record['generation'], record['owner']) == (generation, owner)
                        for record in (claim, snapshot)))

    candidates = []
    for operation in view['operations']:
        intent = operation.get('intent') if isinstance(operation, dict) else None
        try:
            intent = effects.read_record(json.dumps(intent, allow_nan=False))
            if intent['kind'] != 'intent':
                raise ValueError('not an intent')
            outcome = effects.read_record(json.dumps(effects.resume(
                intent, operation['claim'], operation['history'], operation['snapshot'], effect_boundary)))
            valid = bound(intent, operation, outcome)
        except (KeyError, TypeError, ValueError):
            candidates.append((intent, None, result(intent, 'refused', 'incomplete_read'), False))
            continue
        unsure = outcome['state'] == 'reconcile'
        if not valid and unsure:
            outcome = result(intent, 'refused', 'stale_binding')
        candidates.append((intent, operation if valid else None, outcome, unsure))
    uncertain = {intent['operation_key'] for intent, _, _, unsure in candidates if unsure}
    consumed = set()
    results = []
    for intent, operation, outcome, _ in candidates:
        if operation is None:
            results.append(outcome)
            continue
        key = intent['operation_key']
        if key in consumed:
            results.append(result(intent, 'duplicate', 'record_only'))
        elif key in uncertain:
            consumed.add(key)
            results.append(result(intent, 'reconcile', 'uncertain_outcome'))
        elif not current(intent, operation):
            results.append(result(intent, 'refused', 'stale_claim'))
        else:
            consumed.add(key)
            results.append(outcome)
    return results


def main():
    if sys.argv[1:] == ['ops-pass']:
        def refuse(*_):
            raise RuntimeError('OB-A1: effects are disabled')
        try:
            view = json.loads(sys.stdin.read(), object_pairs_hook=unique)
            for item in ops_pass(view, refuse):
                print(json.dumps(item, sort_keys=True))
        except (OSError, ValueError, KeyError, TypeError) as error:
            print(f'records: ops pass refused: {error}', file=sys.stderr)
            return 2
        return 0
    world = json.load(sys.stdin)
    repo, private = sys.argv[1:]
    def needed(x):
        if isinstance(x, dict):
            if isinstance(x.get('body'), str) and re.match(r'^launch-fleet: (started$|start checked, branch |review started |re-check sent )', first(x['body'])) and not ID.search(first(x['body'])):
                return True
            return any(needed(v) for v in x.values())
        return isinstance(x, list) and any(needed(v) for v in x)
    empty = json.dumps({'repo': repo, 'threads': {}})
    try:
        state = private_state(repo)
    except FileNotFoundError:
        print(f'records: private thread map LAUNCH_FLEET_STATE is missing; create it with {empty}', file=sys.stderr)
        return 2
    except ValueError as error:
        if str(error) == 'private state needs an absolute path':
            print(f'records: LAUNCH_FLEET_STATE needs an absolute path; create it outside the checkout with {empty}',
                  file=sys.stderr)
        else:
            print(f'records: private thread map LAUNCH_FLEET_STATE could not be read; expected {empty}',
                  file=sys.stderr)
        return 2
    except (OSError, KeyError, TypeError):
        print(f'records: private thread map LAUNCH_FLEET_STATE could not be read; expected {empty}', file=sys.stderr)
        return 2
    try:
        threads = discover() if os.environ.get('LAUNCH_FLEET_GITHUB_ONLY') != '1' and needed(world) else None
        json.dump(annotate(world, repo, private == 'true', threads, state), sys.stdout)
    except (OSError, ValueError, KeyError, TypeError):
        print('records: private routing state could not be read', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
