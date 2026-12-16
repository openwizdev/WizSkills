from datetime import datetime
import importlib.util
from pathlib import Path
import re

_spec = importlib.util.spec_from_file_location('launch_fleet_post', Path(__file__).with_name('post.py'))
_post = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_post)

STANDING_CLASSES = frozenset({'reviewed-merge', 'dead-bot-reap', 'lock-sync'})
LOGIN = re.compile(r'[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*')
UTC = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z')


def parse(line):
    if not isinstance(line, str) or not line.isprintable() or line != line.strip():
        raise ValueError('expected one public record line')
    try:
        _post.check(line)
    except _post.Stop:
        raise ValueError('invalid or private fleet record') from None

    if line.startswith('launch-fleet: lease '):
        login, _, until = line.removeprefix('launch-fleet: lease ').partition(' until ')
        name = login.removesuffix('[bot]')
        if len(name) <= 39 and LOGIN.fullmatch(name) and UTC.fullmatch(until):
            datetime.strptime(until, '%Y-%m-%dT%H:%M:%SZ')
            return 'lease', login, until
    elif line.startswith('launch-fleet: reap '):
        reason = line.removeprefix('launch-fleet: reap ')
        if reason and reason == reason.strip():
            return 'reap', reason
    elif line.startswith('launch-fleet: standing '):
        category, _, evidence = line.removeprefix('launch-fleet: standing ').partition(': ')
        if category in STANDING_CLASSES and evidence and evidence == evidence.strip():
            return 'standing', category, evidence
    raise ValueError('expected a lease, reap or standing record')


def format_record(*fields):
    if not fields or not all(isinstance(value, str) for value in fields):
        raise ValueError('expected string record fields')
    kind = fields[0]
    if kind == 'lease' and len(fields) == 3:
        line = f'launch-fleet: lease {fields[1]} until {fields[2]}'
    elif kind == 'reap' and len(fields) == 2:
        line = f'launch-fleet: reap {fields[1]}'
    elif kind == 'standing' and len(fields) == 3:
        line = f'launch-fleet: standing {fields[1]}: {fields[2]}'
    else:
        raise ValueError('unknown record kind or wrong field count')
    if parse(line) != fields:
        raise ValueError('ambiguous record fields')
    return line
