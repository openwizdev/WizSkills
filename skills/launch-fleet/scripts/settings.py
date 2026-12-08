#!/usr/bin/env python3
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
CONTRACT = HERE.parents[2] / 'contracts/settings.v1.schema.json'
ROLES = ('orchestrator', 'builder', 'fixer', 'reviewer', 'small_builder')
FOLLOWING_ROLES = ('fixer', 'small_builder')
ROW_TO_ROLE = {
    'Orchestrator': 'orchestrator',
    'Builder': 'builder',
    'Small builder': 'small_builder',
    'Fixer': 'fixer',
    'Reviewer': 'reviewer',
}
UTC = re.compile(r'^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$')
TIMEOUT = 30
_SCHEMA = None


class Unreadable(Exception):
    pass


class Refused(Exception):
    pass


def _schema():
    global _SCHEMA
    if _SCHEMA is None:
        try:
            _SCHEMA = strict_json(CONTRACT.read_text(encoding='utf-8'))
        except (OSError, UnicodeDecodeError, ValueError) as e:
            raise Unreadable('packaged settings schema is unreadable (%s)' % type(e).__name__)
        if not isinstance(_SCHEMA, dict):
            raise Unreadable('packaged settings schema is invalid')
    return _SCHEMA


def strict_json(text):
    def once(pairs):
        seen = {}
        for key, value in pairs:
            if key in seen:
                raise ValueError('repeated key')
            seen[key] = value
        return seen
    return json.loads(text, object_pairs_hook=once)


def _kind_ok(value, kind):
    return {
        'object': isinstance(value, dict),
        'array': isinstance(value, list),
        'string': isinstance(value, str),
        'boolean': type(value) is bool,
        'integer': type(value) is int,
        'null': value is None,
        'number': type(value) in (int, float) and math.isfinite(value),
    }[kind]


def _schema_errors(value, schema, root, at='$'):
    if '$ref' in schema:
        return _schema_errors(value, root['$defs'][schema['$ref'].rsplit('/', 1)[-1]], root, at)
    found = []
    for sub in schema.get('allOf', []):
        found += _schema_errors(value, sub, root, at)
    if 'oneOf' in schema:
        reports = [_schema_errors(value, sub, root, at) for sub in schema['oneOf']]
        if sum(not report for report in reports) != 1:
            found.append(at)
    if 'not' in schema and not _schema_errors(value, schema['not'], root, at):
        found.append(at)
    if 'if' in schema:
        branch = 'then' if not _schema_errors(value, schema['if'], root, at) else 'else'
        if branch in schema:
            found += _schema_errors(value, schema[branch], root, at)
    kinds = schema.get('type', [])
    kinds = kinds if isinstance(kinds, list) else [kinds]
    if kinds and not any(_kind_ok(value, kind) for kind in kinds):
        return found + [at]
    if 'const' in schema and value != schema['const']:
        found.append(at)
    if 'enum' in schema and value not in schema['enum']:
        found.append(at)
    if isinstance(value, str):
        if not schema.get('minLength', 0) <= len(value) <= schema.get('maxLength', math.inf):
            found.append(at)
        if 'pattern' in schema and re.search(schema['pattern'], value) is None:
            found.append(at)
    if type(value) in (int, float):
        if value < schema.get('minimum', -math.inf) or value > schema.get('maximum', math.inf):
            found.append(at)
        if 'exclusiveMinimum' in schema and not value > schema['exclusiveMinimum']:
            found.append(at)
    if isinstance(value, list):
        if not schema.get('minItems', 0) <= len(value) <= schema.get('maxItems', math.inf):
            found.append(at)
        if schema.get('uniqueItems') and len({json.dumps(v, sort_keys=True) for v in value}) != len(value):
            found.append(at)
        for index, item in enumerate(value):
            found += _schema_errors(item, schema.get('items', {}), root, '%s[%d]' % (at, index))
    if isinstance(value, dict):
        for key in schema.get('required', []):
            if key not in value:
                found.append('%s.%s' % (at, key))
        properties, extra = schema.get('properties', {}), schema.get('additionalProperties', True)
        for key, item in value.items():
            if 'propertyNames' in schema and _schema_errors(key, schema['propertyNames'], root, at):
                found.append('%s.<key>' % at)
            if key in properties:
                found += _schema_errors(item, properties[key], root, '%s.%s' % (at, key))
            elif extra is False:
                found.append('%s.%s' % (at, key))
            elif isinstance(extra, dict):
                found += _schema_errors(item, extra, root, '%s.<key>' % at)
    return found


def _choices(part):
    for role in ROLES:
        choice = part['roles'][role]
        if isinstance(choice, dict):
            yield 'roles.%s' % role, choice, 'role'
            for index, entry in enumerate(choice['fallback']):
                yield 'roles.%s.fallback[%d]' % (role, index), entry, 'fallback'


def _rule_errors(doc, *, check_reserved=True):
    found = []
    for part in [doc] + doc.get('history', []):
        accounts = part['accounts']
        on = {name for name, turned_on in part['drivers'].items() if turned_on}
        for at, choice, _ in _choices(part):
            account = accounts.get(choice['account'])
            if account is None or account['harness'] != choice['harness']:
                found.append('%s.account' % at)
            elif check_reserved and account['reserved']:
                found.append('%s.account' % at)
        hosts = part['hosts']
        named = [('hosts.home.%s' % r, h) for r, h in hosts['home'].items()]
        if hosts['overflow']:
            named.append(('hosts.overflow.host', hosts['overflow']['host']))
        named += [('hosts.projects', h) for line in hosts['projects'].values() for h in line]
        for at, host in named:
            if host not in on:
                found.append(at)
    version, held = doc['version'], [entry['version'] for entry in doc['history']]
    if held != list(range(max(1, version - 10), version)):
        found.append('history')
    return found


def _strip_key_projection(settings):
    if not isinstance(settings, dict) or not isinstance(settings.get('keys'), dict):
        raise Unreadable('openwiz settings show --json returned an invalid settings object')
    stripped_keys = {}
    for name, row in settings['keys'].items():
        if not isinstance(row, dict) or 'last_used_at' not in row:
            raise Unreadable('openwiz settings show --json key row missing last_used_at')
        last_used = row['last_used_at']
        if not (last_used == 'never' or (isinstance(last_used, str) and UTC.fullmatch(last_used))):
            raise Unreadable('openwiz settings show --json key row has invalid last_used_at')
        stripped_keys[name] = {k: v for k, v in row.items() if k != 'last_used_at'}
    copy = dict(settings)
    copy['keys'] = stripped_keys
    return copy


def validate_profile(profile):
    if not isinstance(profile, dict):
        return False
    schema = _schema()
    prof_schema = schema['$defs']['accounts']['additionalProperties']['properties']['profile']
    return not _schema_errors(profile, prof_schema, schema, '$.profile')


def expand_profile(profile, env=None):
    if not validate_profile(profile):
        raise Unreadable('account profile is invalid')
    source = os.environ if env is None else env
    home = source.get('HOME', '')
    if not home or not os.path.isabs(home):
        raise Unreadable('HOME must be an absolute path to expand the account profile folder')
    root = os.path.normpath(home)
    prefix = root if root.endswith(os.sep) else root + os.sep
    expanded = os.path.normpath(os.path.join(root, profile['folder'][2:]))
    if not expanded.startswith(prefix):
        raise Unreadable('account profile folder leaves HOME')
    return profile['variable'], expanded


def resolve_role(skill, row=None):
    if skill == 'launch-fleet':
        if row not in (None, 'Orchestrator'):
            raise Refused('--row %s is not valid for launch-fleet' % row)
        return 'orchestrator'
    if skill == 'review-ticket':
        if row == 'Orchestrator':
            raise Refused('--row Orchestrator is not valid for review-ticket')
        return 'reviewer'
    if row is None:
        return 'builder'
    if row == 'Orchestrator':
        raise Refused('--row Orchestrator is not valid for %s' % skill)
    if row == 'Reviewer':
        return 'fixer'
    if row not in ROW_TO_ROLE:
        raise Unreadable('unknown --row value')
    return ROW_TO_ROLE[row]


def read(*, allow_reserved=False):
    exe = shutil.which('openwiz')
    if exe is None:
        return None
    try:
        r = subprocess.run([exe, 'settings', 'show', '--json'], stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Unreadable('openwiz settings show --json did not run (%s)' % type(e).__name__)
    try:
        envelope = strict_json(r.stdout)
    except ValueError:
        if r.returncode == 0:
            raise Unreadable('openwiz settings show --json returned invalid JSON')
        raise Unreadable('openwiz settings show --json failed (exit %d)' % r.returncode)
    if r.returncode == 3:
        if isinstance(envelope, dict) and set(envelope) == {'schema', 'kind'} \
                and envelope['schema'] == 'openwiz.settings-cli.v1' and envelope['kind'] == 'missing':
            return None
        raise Unreadable('openwiz settings show --json returned an unexpected missing-file answer')
    if r.returncode != 0:
        raise Unreadable('openwiz settings show --json failed (exit %d)' % r.returncode)
    if not (isinstance(envelope, dict) and set(envelope) == {'schema', 'kind', 'settings'}
            and envelope['schema'] == 'openwiz.settings-cli.v1' and envelope['kind'] == 'show'
            and isinstance(envelope['settings'], dict)):
        raise Unreadable('openwiz settings show --json returned an unexpected answer shape')
    doc = _strip_key_projection(envelope['settings'])
    schema = _schema()
    bad_schema = _schema_errors(doc, schema, schema, '$')
    if bad_schema:
        raise Unreadable('openwiz settings show --json failed settings.v1 schema at %s' % bad_schema[0])
    bad_rules = _rule_errors(doc, check_reserved=not allow_reserved)
    if bad_rules:
        raise Unreadable('openwiz settings show --json failed settings.v1 rule at %s' % bad_rules[0])
    return doc


def for_role(doc, role):
    if role not in ROLES:
        raise Unreadable('unknown settings role')
    raw = doc['roles'][role]
    followed = False
    if raw == 'follows builder':
        if role not in FOLLOWING_ROLES:
            raise Unreadable('roles.%s cannot follow builder' % role)
        followed = True
        raw = doc['roles']['builder']
    if isinstance(raw, str):
        leftover = _rule_errors(doc, check_reserved=True)
        if leftover:
            raise Unreadable('openwiz settings show --json failed settings.v1 rule at %s' % leftover[0])
        if followed:
            raise Refused('roles.%s follows builder, and roles.builder is %s' % (role, raw))
        raise Refused('roles.%s is %s' % (role, raw))
    accounts = doc['accounts']
    label = raw['account']
    account = accounts.get(label)
    if account is None or account['harness'] != raw['harness']:
        raise Unreadable('roles.%s.account does not match an account of its harness' % role)
    if account['reserved']:
        setting = 'roles.%s (follows builder; roles.builder.account)' % role if followed else 'roles.%s.account' % role
        raise Refused('%s names reserved account %r (accounts.%s.reserved is true)' % (setting, label, label))
    for index, fb in enumerate(raw['fallback']):
        fb_label = fb['account']
        fb_account = accounts.get(fb_label)
        if fb_account is None or fb_account['harness'] != fb['harness']:
            raise Unreadable('roles.%s.fallback[%d].account does not match an account of its harness' % (role, index))
        if fb_account['reserved']:
            origin = 'builder' if followed else role
            raise Refused('roles.%s.fallback[%d].account names reserved account %r (accounts.%s.reserved is true)'
                          % (origin, index, fb_label, fb_label))
    leftover = _rule_errors(doc, check_reserved=True)
    if leftover:
        raise Unreadable('openwiz settings show --json failed settings.v1 rule at %s' % leftover[0])
    harness = raw['harness']
    driver_harness = 'claude' if harness == 'claude-code' else harness
    return {
        'role': role,
        'version': doc['version'],
        'harness': harness,
        'driver_harness': driver_harness,
        'model': raw['model'],
        'effort': raw['effort'],
        'account': label,
        'profile': dict(account['profile']) if 'profile' in account else None,
        'fallback': [dict(entry) for entry in raw['fallback']],
    }


def read_role(role):
    doc = read(allow_reserved=True)
    if doc is None:
        return None
    return for_role(doc, role)


def main(argv):
    if len(argv) != 2 or argv[0] != 'role' or argv[1] not in ROLES:
        print('settings.py: usage: role <%s>' % '|'.join(ROLES), file=sys.stderr)
        return 2
    try:
        choice = read_role(argv[1])
    except Refused as e:
        print('refused: %s' % e)
        return 1
    except Unreadable as e:
        print('settings.py: %s' % e, file=sys.stderr)
        return 2
    if choice is None:
        return 3
    print(json.dumps(choice, sort_keys=True))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
