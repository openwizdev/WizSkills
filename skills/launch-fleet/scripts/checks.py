from datetime import datetime, timezone
import re
import sys

sys.dont_write_bytecode = True

ISO_TIME = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?(?:Z|[+-][0-9]{2}:[0-9]{2})')
GH_CLI_ZERO_TIME = '0001-01-01T00:00:00Z'
ACTION_JOB = re.compile(r'^https://github\.com/[^/]+/[^/]+/actions/runs/[1-9][0-9]*/job/([1-9][0-9]*)$')
FAILURE_CONCLUSIONS = frozenset((
    'FAILURE', 'CANCELLED', 'TIMED_OUT', 'ACTION_REQUIRED', 'STARTUP_FAILURE', 'STALE',
))


def check_kind(item):
    if not isinstance(item, dict):
        return None
    kind = item.get('__typename')
    if kind in ('CheckRun', 'StatusContext'):
        return kind
    if kind is None:
        if 'name' in item and 'context' not in item:
            return 'CheckRun'
        if 'context' in item and 'name' not in item:
            return 'StatusContext'
    return None


def iso_stamp(value):
    if not isinstance(value, str) or value == GH_CLI_ZERO_TIME or not ISO_TIME.fullmatch(value):
        return None
    try:
        parsed = datetime.fromisoformat(value[:-1] + '+00:00' if value.endswith('Z') else value)
        return parsed.astimezone(timezone.utc).timestamp()
    except ValueError:
        return None


def action_job_id(item):
    url = item.get('detailsUrl')
    if not isinstance(url, str):
        return None
    found = ACTION_JOB.fullmatch(url)
    return int(found.group(1)) if found else None


def check_completed(item):
    if not isinstance(item, dict) or check_kind(item) != 'CheckRun':
        return False
    if item.get('status') == 'COMPLETED':
        return True
    if iso_stamp(item.get('completedAt')) is None:
        return False
    conclusion = item.get('conclusion')
    if conclusion in FAILURE_CONCLUSIONS:
        return True
    if conclusion == 'SUCCESS':
        suite = item.get('checkSuite')
        return (isinstance(suite, dict)
                and suite.get('status') == 'COMPLETED'
                and suite.get('conclusion') == 'SUCCESS')
    return False


def group_checks(items):
    groups = {}
    for c in items:
        if isinstance(c, dict):
            name = c.get('name') or c.get('context')
            if isinstance(name, str) and name:
                groups.setdefault(name, []).append(c)
    return groups


def latest_check(group):
    if not group:
        return None
    if len(group) == 1:
        return group[0] if isinstance(group[0], dict) else None
    kinds = {check_kind(c) for c in group}
    if len(kinds) != 1 or None in kinds:
        return None
    kind = kinds.pop()
    if kind == 'CheckRun':
        if all(type(c.get('databaseId')) is int for c in group):
            keys = [c['databaseId'] for c in group]
        else:
            times = [iso_stamp(c.get('startedAt')) for c in group]
            jobs = [action_job_id(c) for c in group]
            if all(t is not None for t in times):
                keys = list(zip(times, jobs)) if all(j is not None for j in jobs) else times
            elif all(j is not None for j in jobs):
                keys = jobs
            else:
                return None
        top = max(keys)
        winners = [c for c, k in zip(group, keys) if k == top]
        outcomes = {(check_completed(c), c.get('conclusion') if check_completed(c) else None) for c in winners}
        return winners[0] if len(outcomes) == 1 else None
    times = [iso_stamp(c.get('createdAt') if isinstance(c.get('createdAt'), str) else c.get('startedAt'))
             for c in group]
    if any(t is None for t in times):
        return None
    top = max(times)
    winners = [c for c, t in zip(group, times) if t == top]
    outcomes = {c.get('state') for c in winners}
    return winners[0] if len(outcomes) == 1 else None
