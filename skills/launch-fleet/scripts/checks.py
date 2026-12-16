from datetime import datetime, timezone
import re
import sys

sys.dont_write_bytecode = True

ISO_TIME = re.compile(
    r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}'
    r'(?:\.[0-9]+)?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])'
)
GH_CLI_ZERO_TIME = '0001-01-01T00:00:00Z'
ZERO_INSTANT = datetime(1, 1, 1, tzinfo=timezone.utc)
ACTION_JOB = re.compile(r'^https://github\.com/[^/]+/[^/]+/actions/runs/[1-9][0-9]*/job/([1-9][0-9]*)$')
NOT_COMPLETED_STATUS = frozenset((
    'IN_PROGRESS', 'QUEUED', 'WAITING', 'PENDING', 'REQUESTED',
))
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


def _parse_iso_utc(value):
    if not isinstance(value, str) or not ISO_TIME.fullmatch(value):
        return None
    try:
        parsed = datetime.fromisoformat(value[:-1] + '+00:00' if value.endswith('Z') else value)
        return parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None


def is_zero_time(value):
    return _parse_iso_utc(value) == ZERO_INSTANT


def iso_stamp(value):
    utc = _parse_iso_utc(value)
    if utc is None or utc == ZERO_INSTANT:
        return None
    return utc.timestamp()


def action_job_id(item):
    url = item.get('detailsUrl')
    if not isinstance(url, str):
        return None
    found = ACTION_JOB.fullmatch(url)
    return int(found.group(1)) if found else None


def check_completed(item):
    if not isinstance(item, dict) or check_kind(item) != 'CheckRun':
        return False
    status = item.get('status')
    if status == 'COMPLETED':
        return True
    if status not in NOT_COMPLETED_STATUS:
        return False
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


def check_source(item):
    kind = check_kind(item)
    if kind == 'StatusContext':
        login = (item.get('creator') or {}).get('login')
        return None if 'creator' in item and not login else (kind, login)
    suite = item.get('checkSuite') or {}
    app = suite.get('app') or {}
    workflow = (suite.get('workflowRun') or {}).get('workflow') or {}
    app_id = app.get('id') or app.get('slug')
    workflow_id = workflow.get('id') or workflow.get('name')
    if 'checkSuite' in item and not (app_id or workflow_id):
        return None
    return kind, app_id, workflow_id


def required_sources(groups, names):
    for name in names:
        sources = {}
        for index, item in enumerate(groups.get(name, [])):
            key = check_source(item)
            sources.setdefault(key if key is not None else index, []).append(item)
        for group in sources.values() or [[]]:
            yield name, group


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
            times = [iso_stamp(c.get('startedAt')) for c in group]
            newest = max(keys)
            if all(t is not None for t, i in zip(times, keys) if i == newest):
                keys = [(t is not None, t, i) for t, i in zip(times, keys)]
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
    if all(isinstance(c.get('id'), str) and c['id'] for c in winners):
        newest = max(c['id'] for c in winners)
        winners = [c for c in winners if c['id'] == newest]
    outcomes = {c.get('state') for c in winners}
    return winners[0] if len(outcomes) == 1 else None
