#!/usr/bin/env python3
"""write-driver's mechanics, under contracts/write-driver.v1.md (openwiz.write-driver.v1).

    write_driver.py begin --state <dir>
    write_driver.py host --state <dir> --host <host> --costly yes|no
    write_driver.py copy --state <dir> --openwiz <checkout> --into <repository folder> --login machine|host
                        [--key-variable <NAME>]
    write_driver.py ticket --host <host> --account <login> --out <folder>
    write_driver.py ask --state <dir> --operation kit|expired-login|host [--step <host step>] --effect <effect>
    write_driver.py reply --state <dir> --file <the user's next message>
    write_driver.py sign-in --state <dir> --harness <harness>
    write_driver.py kit --state <dir> --openwiz <checkout> --driver <program> --repo <owner/name> --ticket <n>
                        --harness <h> --model <m> [--skill <s>] [--wait <seconds>] [--asked <ask id>]
    write_driver.py lesson live-shape --state <dir> --live <file> --fixture <file>
    write_driver.py lesson wake-after-turn --state <dir> --turn-ended yes|no --wake answered|error
                        --note-edited yes|no --second-note yes|no
    write_driver.py lesson expired-login --state <dir> --driver <program> --harness <h> [--asked <ask id>]
    write_driver.py started run --state <dir> --driver <program> --run <run id>
    write_driver.py started add --state <dir> --what <what> -- <its stop command...>
    write_driver.py stop-all --state <dir>
    write_driver.py report --state <dir> [--pr <pull request url>]
    write_driver.py share offer --state <dir>
    write_driver.py share reply --state <dir> --file <the user's next message>

Every exact text comes from the contract's one `write-driver-v1` block. The run's state is one owner-only
JSON file, <dir>/run.json. Exit 0: done; 1: refused (the last line says why), or a kit check failed;
2: the kit could not run; 3: skipped on the user's no. It never reads, asks for, prints or stores a login, token or key: GitHub is
reached only through the user's own signed-in `gh`. The kit reaches the driver through `proxy`, which
records each run its `start` answers, once the kit's own checks accept that answer, for stop-all. The
expired-login probe runs the driver under Landlock and seccomp, or not at all, so on macOS it alone is skipped.
Python 3.9+, standard library, Linux or macOS.
"""
import argparse
import ctypes
import errno
import fcntl
import importlib.util
import json
import math
import os
import random
import re
import select
import shlex
import signal
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time
from pathlib import Path

sys.dont_write_bytecode = True
CONTRACT = Path(__file__).resolve().parents[3] / 'contracts' / 'write-driver.v1.md'
REPOSITORY = 'openwizdev/OpenWiz'
DRIVER_TIMES = 1966  # the pinned "Driver times" issue on openwizdev/OpenWiz: checked, never searched for
# A credential word, even joined to others by `_`, `-` or digits (`EXAMPLE_API_TOKEN`): the contract's W1.
CREDENTIAL = re.compile(r'(?i)(?<![a-z])(?:logins?|tokens?|keys?|apikeys?|passwords?|passphrases?|secrets?'
                        r'|credentials?|cookies?|pats?|oauth|bearer)(?![a-z])')
YES = re.compile(r'(?i)\s*(?:yes|y|yeah|yep|yes please|go ahead)[.!]?\s*')
# The template's own names, each renamed for the host in a copy; a template without one is refused.
RENAMES = (("'driver': 'template'", "'driver': '{host}'"),
           ('OPENWIZ_TEMPLATE_STATE', 'OPENWIZ_{env}_STATE'),
           ('openwiz-template', 'openwiz-{host}'))


class Refused(Exception):
    pass


# --- the contract's forms -------------------------------------------------------------------------------

_FORMS = None


def forms():
    """The contract's `write-driver-v1` block."""
    global _FORMS
    if _FORMS is None:
        text = CONTRACT.read_text(encoding='utf-8')
        blocks = re.findall(r'^```write-driver-v1\n(.*?)^```$', text, re.M | re.S)
        if len(blocks) != 1:
            raise Refused('contracts/write-driver.v1.md has no single write-driver-v1 block')
        _FORMS = json.loads(blocks[0])
    return _FORMS


def pattern(name):
    """A form's regex: literal text, each `<field>` its field's pattern, a repeat the same value."""
    b = forms()
    out, seen = [], set()
    for i, part in enumerate(re.split(r'<([a-z]+)>', b[name])):
        if i % 2 == 0:
            out.append(re.escape(part))
        elif part in seen:
            out.append('(?P=%s)' % part)
        else:
            seen.add(part)
            out.append('(?P<%s>%s)' % (part, b['fields'][part]))
    return re.compile(''.join(out))


def render(name, **values):
    """A form with its values, refused unless it reads back whole as that form."""
    text = re.sub(r'<([a-z]+)>', lambda m: values[m[1]], forms()[name])
    if not pattern(name).fullmatch(text):
        raise Refused('a value does not fit the contract\'s %s form' % name)
    return text


def field(name, value):
    return bool(re.fullmatch(forms()['fields'][name], value))


class _Repeated(ValueError):
    pass


def strict(text):
    def pairs(items):
        if len({k for k, _ in items}) != len(items):
            raise _Repeated
        return dict(items)
    return json.loads(text, object_pairs_hook=pairs)


def minutes_of(time_text):
    return int(time_text.split(' ')[0])


def read_copy(text):
    return {'result': 'valid'} if text == forms()['copy_line'] else {'result': 'invalid', 'code': 'copy-line'}


def read_fleet(text):
    m = pattern('fleet_file').fullmatch(text)
    return {'result': 'valid', 'account': m['account']} if m else {'result': 'invalid', 'code': 'fleet-file'}


def read_ticket(text):
    try:
        t = strict(text)
    except ValueError:
        t = None
    if (not isinstance(t, dict) or set(t) != {'title', 'body', 'labels'} or not isinstance(t['title'], str)
            or not isinstance(t['body'], str) or not isinstance(t['labels'], list)
            or not all(isinstance(x, str) for x in t['labels'])):
        return {'result': 'invalid', 'code': 'ticket-fields'}
    title = pattern('ticket_title').fullmatch(t['title'])
    body = pattern('ticket_body').fullmatch(t['body'])
    if not title or not body or title['host'] != body['host']:
        return {'result': 'invalid', 'code': 'ticket-text'}
    if sorted(t['labels']) != sorted(forms()['ticket_labels']):
        return {'result': 'invalid', 'code': 'ticket-labels'}
    return {'result': 'valid', 'host': title['host']}


def read_start(text):
    m = pattern('start_record').fullmatch(text)
    return {'result': 'valid', 'host': m['host']} if m else {'result': 'invalid', 'code': 'start-record'}


def read_ask(text):
    for kind in ('ask', 'sign_in'):
        m = pattern(kind).fullmatch(text)
        if m:
            if kind == 'ask' and CREDENTIAL.search(m['step']):
                return {'result': 'invalid', 'code': 'credential'}
            if kind == 'ask':
                return {'result': 'valid', 'kind': 'cost-or-machine', 'effect': m['effect']}
            return {'result': 'valid', 'kind': 'sign-in'}
    return {'result': 'invalid', 'code': 'ask-form'}


def shape(value, at=()):
    """A JSON reply's leaves, each its path (keys and items kept apart) and type, never its value."""
    if isinstance(value, dict):
        if not value:
            return [json.dumps([list(at), 'empty object'])]
        return sorted(p for k, v in value.items() for p in shape(v, at + (('key', k),)))
    if isinstance(value, list):
        if not value:
            return [json.dumps([list(at), 'empty array'])]
        return sorted({p for v in value for p in shape(v, at + (('item',),))})
    kind = {bool: 'bool', int: 'number', float: 'number', str: 'string', type(None): 'null'}[type(value)]
    return [json.dumps([list(at), kind])]


def skeleton(text):
    return [re.sub(r'[A-Za-z0-9._-]+', 'w', line) for line in text.split('\n')]


def read_lesson(text):
    try:
        r = strict(text)
    except ValueError:
        r = None
    name = r.get('lesson') if isinstance(r, dict) else None
    text_or_json = lambda v: isinstance(v, (str, dict, list))  # noqa: E731
    flag = lambda v: isinstance(v, bool)  # noqa: E731
    fields = {'live-shape': {'lesson': str, 'live': text_or_json, 'fixture': text_or_json},
              'wake-after-turn': {'lesson': str, 'turn_ended': flag, 'wake': lambda v: v in ('answered', 'error'),
                                  'note_edited': flag, 'second_note': flag},
              'expired-login': {'lesson': str, 'exit': lambda v: type(v) is int, 'left_running': flag,
                                'answer': lambda v: isinstance(v, dict) and all(isinstance(x, str)
                                                                                for x in v.values())}}
    want = fields.get(name) if name in forms()['lessons'] else None
    if not want or set(r) != set(want) or not all(
            (isinstance(r[k], t) if isinstance(t, type) else t(r[k])) for k, t in want.items()):
        return {'result': 'invalid', 'code': 'lesson-fields'}
    fail = lambda code: {'result': 'fail', 'code': code}  # noqa: E731
    if name == 'live-shape':
        if isinstance(r['live'], str) != isinstance(r['fixture'], str):
            return fail('shape-differs')
        same = (skeleton(r['live']) == skeleton(r['fixture']) if isinstance(r['live'], str)
                else shape(r['live']) == shape(r['fixture']))
        return {'result': 'pass'} if same else fail('shape-differs')
    if name == 'wake-after-turn':
        if not r['turn_ended']:
            return fail('turn-still-running')
        if r['wake'] != 'answered' or not r['note_edited']:
            return fail('not-woken')
        return fail('second-note') if r['second_note'] else {'result': 'pass'}
    answer = r['answer']
    if r['exit'] == 0:
        return fail('silent-start')
    if (r['exit'] != 1 or set(answer) != {'error', 'next'} or not field('error', answer['error'])
            or not pattern('sign_in_next').fullmatch(answer['next'])):
        return fail('no-sign-in-next')
    return fail('left-running') if r['left_running'] else {'result': 'pass'}


def results_line(lead, names, line):
    alt = '|'.join(map(re.escape, forms()['results']))
    m = re.fullmatch(re.escape(lead) + ': ' + ', '.join('%s (%s)' % (re.escape(n), alt) for n in names), line)
    return list(m.groups()) if m else None


def read_report(text):
    b, lines = forms(), text.split('\n')
    bad = {'result': 'invalid', 'code': 'report-form'}
    passed = pattern('report_passed').fullmatch(lines[0])
    reached = pattern('report_not_passing').fullmatch(lines[0])
    if not (passed or reached) or len(lines) != (5 if passed else 4):
        return bad
    kit = results_line('Kit', b['checks'], lines[1])
    lessons = results_line('Live lessons', b['lessons'], lines[2])
    stopped = pattern('stopped').fullmatch(lines[3])
    if kit is None or lessons is None or not (stopped or pattern('not_stopped').fullmatch(lines[3])):
        return bad
    if passed and not pattern('pull_request').fullmatch(lines[4]):
        return bad
    every = kit.count('pass') == len(kit) and lessons.count('pass') == len(lessons)
    if passed and not every:
        return {'result': 'invalid', 'code': 'report-not-passing'}
    if reached and (every or int(reached['k']) != kit.count('pass')):
        return {'result': 'invalid', 'code': 'report-count'}
    m = passed or reached
    return {'result': 'passed' if passed else 'not-passing', 'host': m['host'], 'minutes': minutes_of(m['time']),
            'stopped': bool(stopped), 'share_offer': bool(passed and stopped)}


def read_share(text):
    m = pattern('share_line').fullmatch(text)
    return {'result': 'valid', 'host': m['host'], 'minutes': minutes_of(m['time'])} if m else \
        {'result': 'refused', 'code': 'share-line'}


def read_preview(text):
    m = pattern('share_preview').fullmatch(text)
    if not m:
        return {'result': 'refused', 'code': 'share-preview'}
    return {'result': 'valid', 'issue': int(m['issue']), 'account': m['account'], 'host': m['host'],
            'minutes': minutes_of(m['time'])}


def explicit_yes(text):
    """The user's next message is an explicit yes: a plain yes and nothing else. Anything else is a no."""
    return bool(YES.fullmatch(text))


# --- the run's state ------------------------------------------------------------------------------------

def load(folder, host=True):
    path = Path(folder) / 'run.json'
    try:
        state = json.loads(path.read_text())
    except FileNotFoundError:
        raise Refused('no run in %s: run `begin` at paste first' % folder)
    if host and state['host'] is None:
        raise Refused('name the host first: `host --host <host> --costly yes|no`')
    return state


def save(folder, state):
    folder = Path(folder)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    new = folder / 'run.json.new'
    fd = os.open(new, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w') as f:
        json.dump(state, f, indent=1)
    os.replace(new, folder / 'run.json')


def passing(state):
    return (all(state['kit'].get(c) == 'pass' for c in forms()['checks'])
            and all(state['lessons'].get(n) == 'pass' for n in forms()['lessons']))


def changed(state):
    """Evidence or tracked resources changed: the report and any share waiting for its yes no longer hold."""
    state['report'] = None
    if state['share'] and state['share']['state'] == 'previewed':
        state['share'] = None


def mark_clock(state):
    """The clock stops when the last of the kit's five checks and three lessons passes."""
    changed(state)
    if passing(state):
        state['passed_at'] = state.get('passed_at') or time.time()
    else:
        state['passed_at'] = None


def elapsed(state):
    seconds = (state.get('passed_at') or time.time()) - state['paste']
    n = max(1, math.ceil(seconds / 60))
    return '1 minute' if n == 1 else '%d minutes' % n


def consent(state, ask_id, operation):
    """None to go ahead; 'skip' on the user's no. Refused when a costly step has no answered ask."""
    if not state['costly'] and ask_id is None:
        return None
    if ask_id is None:
        raise Refused('this step on %s may cost money or start a machine: ask first (`ask`), then pass --asked'
                      % state['host'])
    ask = next((a for a in state['asks'] if a['id'] == ask_id), None)
    if ask is None:
        raise Refused('no ask %s' % ask_id)
    if ask['operation'] != operation:
        raise Refused('ask %s is not an ask for this step: it asked to %s; ask for this one (`ask --operation %s`)'
                      % (ask_id, ask['step'], operation))
    if ask['answer'] is None:
        raise Refused('ask %s has no answer yet: wait for the user\'s next message, then run `reply`' % ask_id)
    if ask['used']:
        raise Refused('ask %s already covered one step: one ask covers one step, so ask again' % ask_id)
    ask['used'] = True
    return None if ask['answer'] == 'yes' else 'skip'


# --- commands -------------------------------------------------------------------------------------------

def cmd_begin(a):
    if (Path(a.state) / 'run.json').exists():
        print('resuming: the clock started at paste')
        return 0
    save(a.state, {'host': None, 'costly': None, 'paste': time.time(), 'passed_at': None, 'kit': {},
                   'lessons': {}, 'asks': [], 'started': [], 'stop_all': False, 'report': None, 'share': None})
    print('clock started at paste')
    return 0


def cmd_host(a):
    state = load(a.state, host=False)
    if not field('host', a.host):
        raise Refused('%s is not a host name: 1 to 40 lower-case letters, digits or -, starting with a letter '
                      'and not ending with -' % a.host)
    if state['host'] not in (None, a.host):
        raise Refused('this run is for %s: one run, one host' % state['host'])
    state['host'], state['costly'] = a.host, a.costly == 'yes'
    save(a.state, state)
    print('host %s: %s' % (a.host, 'every costly or machine-starting step asks first' if state['costly']
                           else 'no step costs money or starts a machine'))
    return 0


# Driver v1's login line: where the user's login lives, right under the README's title.
LOGIN = {'machine': 'Login: stays on your machine', 'host': 'Login: held by {host}'}


# A key variable's name, as SKILL.md documents it: 2 to 6 words of 1 to 16 capitals or digits joined by `_`, the
# first starting with a letter (`EXAMPLEHOST_API_KEY`). A long run like a key's own characters never fits.
KEY_VARIABLE = re.compile(r'[A-Z][A-Z0-9]{0,15}(?:_[A-Z0-9]{1,16}){1,5}')


REGISTRY = ('kernel', 'driver-kit', 'hosts.json')
REGISTRY_NAME = re.compile(r'[a-z0-9]+(?:-[a-z0-9]+)*')
REGISTRY_ORIGIN = re.compile(r'https://[a-z0-9]+(?:-[a-z0-9]+)*(?:\.[a-z0-9]+(?:-[a-z0-9]+)*)+')
REGISTRY_VARIABLE = re.compile(r'[A-Z][A-Z0-9_]{0,63}')
REGISTRY_KEYCHAIN = re.compile(r'[a-z0-9]+(?:[.-][a-z0-9]+)*')
KEY_HOST_FIELDS = ('origin', 'variable', 'keychain')
REGISTRY_LIMIT = 1 << 16
TEST_REGISTRY = 'OPENWIZ_HOSTKEY_TEST_REGISTRY'


def _no_constant(token):
    raise ValueError('not JSON: %s' % token)


def load_key_host_file(path, openwiz=None):
    # SECURITY: the refusal never echoes input path contents, which could hold a key.
    bad = Refused('the key-host entry file is not a valid standalone key-host registry: pass a non-empty closed '
                  'JSON object mapping each host name to origin, variable and keychain')
    if not isinstance(path, str) or not path:
        raise bad
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            meta = os.fstat(fd)
            if not stat.S_ISREG(meta.st_mode) or meta.st_size > REGISTRY_LIMIT:
                raise ValueError('not a regular file within limit')
            with os.fdopen(fd, 'rb', closefd=False) as f:
                raw = f.read(REGISTRY_LIMIT + 1)
        finally:
            os.close(fd)
        if len(raw) > REGISTRY_LIMIT:
            raise ValueError('exceeds limit')
        def pairs(items):
            if len({k for k, _ in items}) != len(items):
                raise _Repeated
            return dict(items)
        entries = json.loads(raw.decode('utf-8'), object_pairs_hook=pairs, parse_constant=_no_constant)
    except (OSError, ValueError):
        raise bad
    if not isinstance(entries, dict) or not entries:
        raise bad
    found = {}
    for name, entry in entries.items():
        if not (isinstance(name, str) and len(name) <= 40 and REGISTRY_NAME.fullmatch(name)
                and isinstance(entry, dict) and set(entry) == set(KEY_HOST_FIELDS)
                and all(isinstance(entry[k], str) for k in KEY_HOST_FIELDS)
                and REGISTRY_ORIGIN.fullmatch(entry['origin'])
                and REGISTRY_VARIABLE.fullmatch(entry['variable'])
                and REGISTRY_KEYCHAIN.fullmatch(entry['keychain'])):
            raise bad
        found[name] = entry
    existing = {}
    if openwiz is not None:
        reg_path = Path(openwiz).joinpath(*REGISTRY)
        if reg_path.is_file():
            try:
                loaded = json.loads(reg_path.read_text(encoding='utf-8'))
                if isinstance(loaded, dict):
                    existing = loaded
            except (OSError, ValueError):
                raise bad
    for name, entry in sorted(found.items()):
        others = [e for e in existing.values() if isinstance(e, dict)] + [e for n, e in found.items() if n != name]
        if name in existing or any(entry[k] == o.get(k) for o in others for k in ('variable', 'keychain')):
            raise Refused('the key-host entry file clashes with an existing or sibling host (name, variable or keychain)')
    return found


def key_host_line(openwiz, name, entry_file=None):
    # SECURITY: the refusal never says what it was given or read: either may be a key
    if entry_file is not None:
        hosts = load_key_host_file(entry_file, openwiz)
        entry = hosts.get(name) if isinstance(name, str) else None
        if entry is None:
            raise Refused('the key host is not in the key-host entry file, for a login the host holds')
        return ('API key: through the key helper for `%s`: set `%s` yourself, or keep it in your keychain as `%s`; '
                'the driver never sees it.' % (name, entry['variable'], entry['keychain']))
    bad = Refused('the key host is not registered in kernel/driver-kit/hosts.json of the OpenWiz checkout, for a '
                  'login the host holds: add it there through OpenWiz first')
    try:
        hosts = json.loads((Path(openwiz).joinpath(*REGISTRY)).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        raise bad
    entry = hosts.get(name) if isinstance(hosts, dict) and isinstance(name, str) else None
    if not (REGISTRY_NAME.fullmatch(name) and isinstance(entry, dict) and isinstance(entry.get('variable'), str)
            and isinstance(entry.get('keychain'), str) and REGISTRY_VARIABLE.fullmatch(entry['variable'])
            and REGISTRY_KEYCHAIN.fullmatch(entry['keychain'])):
        raise bad
    return ('API key: through the key helper for `%s`: set `%s` yourself, or keep it in your keychain as `%s`; '
            'the driver never sees it.' % (name, entry['variable'], entry['keychain']))


def login_line(readme, line, key_variable=None, key_line=None):
    """Open the README, right under its title, with exactly this login line, and no other; for a cloud host that
    takes an API key, the name of the variable the user sets for it under that line, never a value."""
    lines = readme.read_text(encoding='utf-8').split('\n') if readme.exists() else []
    if not lines or not lines[0].startswith('# '):
        raise Refused('the template README.md has no title to put the login line under: write it by hand')
    rest = [x for x in lines[1:] if not x.startswith(('Login:', 'API key:'))]
    while rest and not rest[0].strip():
        rest.pop(0)
    key = ['API key: set `%s` yourself; the driver never asks for it.' % key_variable, ''] if key_variable else []
    key = [key_line, ''] if key_line else key
    readme.write_text('\n'.join([lines[0], '', line, ''] + key + rest), encoding='utf-8')


def credential_shaped(openwiz, text):
    """True when the kit's own credential check flags text, or when the kit can't be read to check it."""
    try:
        return bool(kit_checks(openwiz).holds_credential(text))
    except Exception:
        return True


def cmd_copy(a):
    state = load(a.state)
    host = state['host']
    if a.key_variable is not None and (a.login != 'host' or not KEY_VARIABLE.fullmatch(a.key_variable)
                                       or credential_shaped(a.openwiz, a.key_variable)):
        # never says what it was given: it may be the key itself
        raise Refused('the key variable is a name only (2 to 6 words of capitals or digits joined by _, as '
                      'EXAMPLEHOST_API_KEY), for a login the host holds, and nothing the kit reads as a credential: '
                      'never a value')
    key_line = None
    if a.key_host_file is not None and a.key_host is None:
        raise Refused('--key-host-file requires --key-host')
    if a.key_host is not None:
        if a.login != 'host' or a.key_variable is not None:
            raise Refused('the key host is for a login the host holds, without --key-variable')
        key_line = key_host_line(a.openwiz, a.key_host, a.key_host_file)
    src = Path(a.openwiz) / 'adapters' / 'template'
    dest = Path(a.into) / 'adapters' / host
    if dest.exists():
        raise Refused('%s already exists: the copy never overwrites it' % dest)
    driver = (src / 'driver').read_text(encoding='utf-8')
    for old, _ in RENAMES:
        if old not in driver:
            raise Refused('the template no longer has %s: copy and rename it by hand' % old)
    values = {'host': host, 'env': host.upper().replace('-', '_')}
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix='.write-driver-', dir=dest.parent))
    try:
        shutil.copytree(src, tmp / host, ignore=shutil.ignore_patterns('evidence', '__pycache__'))
        for path in sorted((tmp / host).rglob('*')):
            if not path.is_file() or path.name == 'schema.json':
                continue  # schema.json stays byte for byte the kit's
            try:
                text = path.read_text(encoding='utf-8')
            except UnicodeDecodeError:
                continue
            new = text.replace('adapters/template/', 'adapters/%s/' % host)
            for old, to in RENAMES:
                new = new.replace(old, to.format(**values))
            if new != text:
                path.write_text(new, encoding='utf-8')
        login_line(tmp / host / 'README.md', LOGIN[a.login].format(host=host), a.key_variable, key_line)
        os.replace(tmp / host, dest)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print('copied adapters/template to %s, renamed for %s' % (dest, host))
    return 0


def cmd_ticket(a):
    if not field('host', a.host) or not field('account', a.account):
        raise Refused('the host or account is not a valid name')
    out = Path(a.out)
    (out / 'docs' / 'agents').mkdir(parents=True, exist_ok=True)
    (out / 'docs' / 'agents' / 'fleet.md').write_text(render('fleet_file', account=a.account))
    (out / 'ticket.json').write_text(json.dumps({'title': render('ticket_title', host=a.host),
                                                 'body': render('ticket_body', host=a.host),
                                                 'labels': forms()['ticket_labels']}, indent=1) + '\n')
    (out / 'start-record.md').write_text(render('start_record', host=a.host))
    print('wrote %s, %s and %s' % (out / 'docs/agents/fleet.md', out / 'ticket.json', out / 'start-record.md'))
    return 0


# The steps this script runs itself, each asked for in these exact words; any other host step is `host`.
OPERATIONS = {'kit': 'run the driver kit', 'expired-login': 'run the expired sign-in check with your driver'}


def cmd_ask(a):
    state = load(a.state)
    if a.operation in OPERATIONS:
        if a.step:
            raise Refused('the %s step is asked for in its own words: drop --step' % a.operation)
        step = OPERATIONS[a.operation]
    elif not a.step:
        raise Refused('name the one host step in plain words: --step')
    else:
        step = a.step
    if CREDENTIAL.search(step):
        raise Refused('refused (credential): an ask never names a login, token or key, so it is never shown')
    text = render('ask', step=step, host=state['host'], effect=a.effect)
    if read_ask(text)['result'] != 'valid':
        raise Refused('refused (ask-form): that ask does not fit the contract')
    ask_id = 'ask-%d' % (len(state['asks']) + 1)
    state['asks'].append({'id': ask_id, 'operation': a.operation, 'step': step, 'effect': a.effect,
                          'answer': None, 'used': False})
    save(a.state, state)
    print(text)
    return 0


def cmd_reply(a):
    state = load(a.state)
    pending = [x for x in state['asks'] if x['answer'] is None]
    if not pending:
        raise Refused('no ask is waiting for an answer')
    pending[-1]['answer'] = 'yes' if explicit_yes(Path(a.file).read_text(encoding='utf-8')) else 'no'
    for older in pending[:-1]:
        older['answer'] = 'no'  # an answer goes to the latest ask only; an older one never gets a later yes
    save(a.state, state)
    print('%s: %s' % (pending[-1]['id'], pending[-1]['answer']))
    return 0


def cmd_sign_in(a):
    state = load(a.state)
    print(render('sign_in', harness=a.harness, host=state['host']))
    return 0


KIT_LINE = re.compile(r'(pass|fail) (version|start|wake|stop|token): .*')


def cmd_kit(a):
    state = load(a.state)
    checks = forms()['checks']
    if consent(state, a.asked, 'kit') == 'skip':
        state['kit'] = {c: 'not run' for c in checks}
        mark_clock(state)
        save(a.state, state)
        print('skipped on your no: Kit: ' + ', '.join('%s not run' % c for c in checks))
        return 3
    state['kit'] = {}  # a rerun proves nothing until it reads: no earlier result survives it
    mark_clock(state)
    save(a.state, state)
    # The kit calls the driver through this proxy, so every run its `start` answers is recorded for stop-all,
    # even when the kit's start check then fails and it never stops that run itself.
    stage = Path(a.state) / 'kit'
    shutil.rmtree(stage, ignore_errors=True)
    try:
        return kit_in_stage(a, stage)
    finally:
        shutil.rmtree(stage, ignore_errors=True)


PROXY = '.write-driver-proxy'
TEST_ORIGIN = 'OPENWIZ_HOSTKEY_TEST_ORIGIN'


def kit_view(folder, view, state):
    for name in sorted(os.listdir(folder)):
        source = os.path.realpath(os.path.join(folder, name))
        if name == '__pycache__' or source == state:
            continue
        if state.startswith(source + os.sep) and os.path.isdir(source):
            os.mkdir(os.path.join(view, name), 0o700)
            kit_view(source, os.path.join(view, name), state)
        else:
            os.symlink(source, os.path.join(view, name))


def kit_in_stage(a, stage):
    checks = forms()['checks']
    folder = os.path.dirname(os.path.abspath(a.driver))
    if os.path.lexists(os.path.join(folder, PROXY)):
        print("the kit could not run: the driver's folder holds %s, the name its proxy takes: rename it" % PROXY)
        return 2
    view, synthetic = stage / 'view', stage / 'synthetic'
    # SECURITY: a start under a test origin the kit sets itself, its key check's fake host, is recorded only in
    # throwaway state, so stop-all never replays it on the live route.
    launch = shlex.quote('x' + os.environ[TEST_ORIGIN]) if TEST_ORIGIN in os.environ else "''"
    proxy = ('#!/bin/sh\ncase "${%s+x}${%s-}" in %s) state=%s ;; *) state=%s ;; esac\n'
             'exec %s -I %s proxy --state "$state" --openwiz %s --driver %s "$@"\n' % (
                 TEST_ORIGIN, TEST_ORIGIN, launch, *(shlex.quote(os.path.abspath(x)) for x in (
                     a.state, synthetic, sys.executable, __file__, a.openwiz, a.driver))))
    try:
        os.mkdir(stage, 0o700)
        os.mkdir(view, 0o700)
        with os.fdopen(os.open(view / PROXY, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o700), 'w') as f:
            f.write(proxy)
        kit_view(folder, str(view), os.path.realpath(a.state))
        save(synthetic, load(a.state))
    except OSError as e:
        print("the kit could not run: the driver's folder could not be staged for it (%s)" % type(e).__name__)
        return 2
    key_host_arg = None
    if a.key_host is not None:
        try:
            load_key_host_file(a.key_host, a.openwiz)
        except Refused as e:
            print('the kit could not run, so nothing is recorded: %s' % e.args[0])
            return 2
        key_host_arg = os.path.abspath(a.key_host)
    for name in ('README.md', os.path.join('fixtures', 'kit-host.json')):
        if os.path.exists(os.path.join(folder, name)) != os.path.exists(view / name):
            print("the kit could not run: its view of the driver's folder does not read %s as the folder does" % name)
            return 2
    argv = [sys.executable, '-I', str(Path(a.openwiz) / 'kernel' / 'driver-kit' / 'kit.py'), '--driver',
            str(view / PROXY), '--repo', a.repo, '--ticket', str(a.ticket), '--harness', a.harness, '--model',
            a.model, '--skill', a.skill, '--wait', str(a.wait)]
    if key_host_arg is not None:
        argv.extend(['--key-host', key_host_arg])
    try:
        p = subprocess.run(argv, capture_output=True, text=True)
    except OSError as e:
        print('the kit could not run: %s' % e.strerror)
        return 2
    sys.stdout.write(p.stdout)
    state = load(a.state)  # the proxy recorded what the kit's runs started
    lines = p.stdout.rstrip('\n').split('\n') if p.stdout.strip() else []
    found = [KIT_LINE.fullmatch(line) for line in lines]
    names = [m[2] for m in found if m]
    results = {m[2]: m[1] for m in found if m}
    if (p.returncode not in (0, 1) or not all(found) or names != checks
            or (p.returncode == 0) != all(r == 'pass' for r in results.values())):
        why = (p.stderr.strip().split('\n') or [''])[-1]
        print('the kit could not run, so nothing is recorded%s' % (': ' + why if why else ''))
        return 2
    state['kit'] = results
    mark_clock(state)
    save(a.state, state)
    print('Kit: ' + ', '.join('%s %s' % (c, results[c]) for c in checks))
    return 0 if p.returncode == 0 else 1


def kit_checks(openwiz):
    """The kit's own credential and schema checks, imported from the kit it runs: nothing is copied to drift."""
    path = Path(openwiz) / 'kernel' / 'driver-kit' / 'kit.py'
    spec = importlib.util.spec_from_file_location('openwiz_driver_kit', str(path))
    kit = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(kit)
    return kit


def kit_run(openwiz, out, err):
    """The run a `start` answer names, only when the kit itself would read that answer: no credential in what
    the driver printed, in any decoded string or key, and the schema's start answer. Else None."""
    try:
        kit = kit_checks(openwiz)
        out, err = out.decode('utf-8'), err.decode('utf-8')
        if kit.holds_credential(out + err):
            return None
        value = kit.parse(out)
        if any(kit.holds_credential(text) for text in kit.texts(value)):
            return None
        if kit.invalid(value, kit.load_schema()['commands']['start']['output']) is not None:
            return None
        return value['run']
    except Exception:  # a kit or answer it can't read keeps nothing of the answer
        return None


def cmd_proxy(a):
    """The kit's view of the driver: the driver itself, byte for byte, recording each run `start` answers.
    Nothing of an answer enters state until the kit's own checks accept it; a run whose answer they refuse is
    kept without its id, as one the user must stop on the host."""
    request = sys.stdin.buffer.read()
    p = subprocess.run([a.driver, *a.args], input=request, capture_output=True)
    if a.args == ['start'] and p.returncode == 0:
        run = kit_run(a.openwiz, p.stdout, p.stderr)
        if run is None:
            item = {'what': 'a driver run the kit started, whose start answer the kit refuses, so its id is not '
                            'kept', 'argv': [], 'stdin': '', 'stopped': False}
        else:
            item = {'what': 'driver run %s (started by the kit)' % run, 'argv': [a.driver, 'stop'],
                    'stdin': json.dumps({'run': run}), 'stopped': False}
        state = load(a.state)
        state['started'].append(item)
        state['stop_all'] = False
        changed(state)
        save(a.state, state)
    sys.stdout.buffer.write(p.stdout)
    sys.stderr.buffer.write(p.stderr)
    return p.returncode


def record_lesson(folder, state, record, expect_next=None):
    reading = read_lesson(json.dumps(record))
    if reading['result'] == 'invalid':
        raise Refused('that lesson record does not fit the contract (lesson-fields)')
    if reading['result'] == 'pass' and expect_next is not None and record['answer']['next'] != expect_next:
        reading = {'result': 'fail', 'code': 'no-sign-in-next'}  # a sign-in step for another harness or host
    state['lessons'][record['lesson']] = reading['result']
    mark_clock(state)
    save(folder, state)
    print('%s %s%s' % (record['lesson'], reading['result'], ': ' + reading['code'] if 'code' in reading else ''))
    return 0


def reply_text(path):
    text = Path(path).read_text(encoding='utf-8')
    try:
        value = json.loads(text)
        if isinstance(value, (dict, list)):
            return value
    except ValueError:
        pass
    return text[:-1] if text.endswith('\n') else text


def descendants(skip=None, reap=True):
    """Live processes under this one: what the probe's driver started, wherever its session went, since this
    process is their subreaper. It reads only each process's parent from /proc/<pid>/stat, never an environment."""
    while reap:
        try:
            if os.waitpid(-1, os.WNOHANG)[0] == 0:
                break
        except ChildProcessError:
            break
    parents = {}
    for pid in filter(str.isdigit, os.listdir('/proc')):
        try:
            with open('/proc/%s/stat' % pid) as f:
                fields = f.read().rpartition(')')[2].split()
        except OSError:
            continue
        if fields[0] != 'Z':
            parents.setdefault(int(fields[1]), []).append(int(pid))
    found, todo = set(), [os.getpid()]
    while todo:
        for child in parents.get(todo.pop(), []):
            if child not in found and child != skip:
                found.add(child)
                todo.append(child)
    return found


# --- the expired-login probe's isolation ----------------------------------------------------------------
# The driver under test runs from its box, as a staged copy of only its executable and its fixtures, under Landlock
# (it reads and runs only the system's programs and libraries and its box, writes only its box, and traces no
# process outside it) and a seccomp filter (no socket of any kind, no
# io_uring): no network, no host socket, no user file, no other process's environment. Where the kernel can't
# apply both, the probe refuses and runs nothing.
# Per architecture: its seccomp audit value and the numbers of socket, socketpair and io_uring_setup.
SYSCALLS = {'x86_64': (0xC000003E, (41, 53, 425)), 'aarch64': (0xC00000B7, (198, 199, 425))}
LANDLOCK_CREATE, LANDLOCK_ADD, LANDLOCK_RESTRICT = 444, 445, 446
READ = 1 | 4 | 8  # execute, read a file, read a folder
# Only what running a program needs: the programs and their libraries, never the system's configuration.
SYSTEM = ('/usr/bin', '/bin', '/usr/local/bin', '/usr/lib', '/usr/lib32', '/usr/lib64', '/lib', '/lib32', '/lib64',
          '/usr/local/lib', '/usr/libexec')
SYSTEM_FILES = (('/etc/ld.so.cache', 4), ('/dev/urandom', 4))  # the loader's library index; randomness


def syscall(*args):
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    r = libc.syscall(*(a if isinstance(a, ctypes.c_char_p) else ctypes.c_long(a) for a in args))
    if r < 0:
        e = ctypes.get_errno()
        raise OSError(e, os.strerror(e))
    return r


def landlock_abi():
    """The kernel's Landlock version, or 0 when it has none."""
    try:
        return syscall(LANDLOCK_CREATE, 0, 0, 1)
    except OSError:
        return 0


def stage(driver, into, openwiz=None, relay=None):
    """Copy only the driver's executable and the files of its `fixtures/` folder into the probe's box, so nothing
    else beside it is in reach; a link or any other kind of file there is refused, never followed."""
    def copy(src, dest):
        try:
            fd = os.open(src, os.O_RDONLY | os.O_NOFOLLOW)
        except OSError:
            raise Refused('the probe copies only plain files: %s is a link or unreadable' % src)
        with os.fdopen(fd, 'rb') as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                raise Refused('the probe copies only plain files: %s is not one' % src)
            mode = os.fstat(f.fileno()).st_mode & 0o700
            out = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode or 0o600)
            with os.fdopen(out, 'wb') as g:
                shutil.copyfileobj(f, g)
    if openwiz is not None:
        kit = into / 'kernel' / 'driver-kit'
        kit.mkdir(mode=0o700, parents=True)
        copy(str(Path(openwiz) / 'kernel' / 'driver-kit' / 'hosts.json'), kit / 'hosts.json')
        fd = os.open(kit / 'hostkey.py', os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o700)
        with os.fdopen(fd, 'w') as f:
            f.write(RELAY % str(relay))
        into = into / 'adapters'
        into.mkdir(mode=0o700)
        into = into / os.path.basename(os.path.dirname(driver))
    into.mkdir(mode=0o700)
    staged = into / os.path.basename(driver)
    copy(driver, staged)
    fixtures = Path(os.path.dirname(driver)) / 'fixtures'
    if fixtures.is_symlink():
        raise Refused('the probe copies only plain files: %s is a link' % fixtures)
    if fixtures.is_dir():
        for root, dirs, files in os.walk(fixtures):
            here = into / 'fixtures' / os.path.relpath(root, fixtures)
            here.mkdir(mode=0o700, parents=True, exist_ok=True)
            for name in dirs:
                if os.path.islink(os.path.join(root, name)):
                    raise Refused('the probe copies only plain files: %s is a link' % os.path.join(root, name))
            for name in files:
                copy(os.path.join(root, name), here / name)
    return str(staged)


def isolation(box, *more, script=False):
    """What runs in the probe's child before it becomes the driver, or Refused when this system can't isolate it."""
    abi, arch = landlock_abi(), SYSCALLS.get(os.uname().machine)
    if abi < 6 or arch is None:
        # SECURITY: below ABI 6 Landlock has no signal scope, so a boxed process could kill the probe before its
        # cleanup runs, or signal any other process of the user's
        raise Refused('this system cannot isolate the expired-login probe (it needs Linux Landlock ABI 6 or later, '
                      'whose signal scope keeps the driver from signalling anything outside its box, on x86_64 or '
                      'aarch64), so it runs nothing: check that lesson on a machine that can')
    # Each right this kernel's Landlock knows: refer (2), truncate (3), device ioctl (5); TCP (4) and the
    # abstract-socket and signal scopes (6) on top of the seccomp filter's ban on every socket.
    fs = (1 << 16) - 1
    attr = struct.pack('=QQQ', fs, 3, 3)
    python = [os.path.join(sys.base_prefix, x) for x in ('bin', 'lib', 'lib64')]
    python.append(os.path.dirname(os.path.realpath(sys.executable)))
    reads = sorted({str(Path(x).resolve()) for x in SYSTEM + tuple(python) + ('/proc',) if os.path.isdir(x)})
    rules = [(x, READ) for x in reads] + [(x, access) for x, access in SYSTEM_FILES if os.path.isfile(x)]
    rules += [('/dev/null', (2 | 4 | 1 << 14) & fs)] + [(str(x), fs) for x in (box,) + more]
    if script:
        rules.append((str(Path(__file__).resolve()), 4))
    audit, (socket, pair, uring) = arch
    ld, jeq, jge, ret = 0x20, 0x15, 0x35, 0x06
    allow, refuse, kill = 0x7fff0000, 0x00050000 | 1, 0x80000000  # 1: EPERM
    program = [(ld, 0, 0, 4), (jeq, 0, 7, audit), (ld, 0, 0, 0), (jge, 5, 0, 0x40000000), (jeq, 3, 0, socket),
               (jeq, 2, 0, pair), (jeq, 1, 0, uring), (ret, 0, 0, allow), (ret, 0, 0, refuse), (ret, 0, 0, kill)]
    filters = ctypes.create_string_buffer(b''.join(struct.pack('=HBBI', *i) for i in program))
    fprog = ctypes.create_string_buffer(struct.pack('=HxxxxxxQ', len(program), ctypes.addressof(filters)))
    keep = (filters, fprog)  # fprog points into filters: both live as long as enter

    def enter():
        libc = ctypes.CDLL(None, use_errno=True)
        ruleset = syscall(LANDLOCK_CREATE, ctypes.c_char_p(attr), len(attr), 0)
        for path, access in rules:
            fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
            syscall(LANDLOCK_ADD, ruleset, 1, ctypes.c_char_p(struct.pack('=Qi', access, fd)), 0)
            os.close(fd)
        if libc.prctl(38, 1, 0, 0, 0) != 0:  # PR_SET_NO_NEW_PRIVS
            raise OSError(ctypes.get_errno(), 'no_new_privs')
        syscall(LANDLOCK_RESTRICT, ruleset, 0)
        # PR_SET_SECCOMP, SECCOMP_MODE_FILTER
        if libc.prctl(22, 2, ctypes.c_void_p(ctypes.addressof(keep[1])), 0, 0) != 0:
            raise OSError(ctypes.get_errno(), 'seccomp')
    return enter




def subreaper():
    # SECURITY: what the driver starts in a session of its own stays this process's child only while it is the
    # subreaper; the kernel must confirm that (PR_GET_CHILD_SUBREAPER), or the cleanup could miss a worker
    libc, flag = ctypes.CDLL(None, use_errno=True), ctypes.c_int(0)
    if libc.prctl(36, 1, 0, 0, 0) != 0 or libc.prctl(37, ctypes.byref(flag), 0, 0, 0) != 0 or flag.value != 1:
        raise Refused('the expired-login probe could not become the subreaper of what the driver starts, so it '
                      'could not stop all of it: it runs nothing')


def key_route(a):
    if a.key_host is None and a.openwiz is None and a.key_host_file is None:
        return None
    if a.key_host is None or a.openwiz is None:
        raise Refused('the key-host route needs both --key-host and --openwiz: the host and the OpenWiz checkout '
                      'whose key helper the probe runs')
    key_host_line(a.openwiz, a.key_host, a.key_host_file)
    for name in ('hostkey.py', 'hosts.json'):
        if not (Path(a.openwiz) / 'kernel' / 'driver-kit' / name).is_file():
            raise Refused('the OpenWiz checkout has no kernel/driver-kit/%s, so the key-host route cannot run: '
                          'use a checkout with the key helper' % name)
    return a.openwiz


STAND_IN = """#!/bin/sh
# write-driver's stand-in harness: its first turn ends at once on an expired sign-in. It is not the user's harness.
: > %s
echo "Your sign-in has expired. Please sign in again to continue."
echo "Your sign-in has expired. Please sign in again to continue." >&2
exit 1
"""


def cmd_lesson(a):
    state = load(a.state)
    if a.lesson == 'live-shape':
        return record_lesson(a.state, state, {'lesson': 'live-shape', 'live': reply_text(a.live),
                                              'fixture': reply_text(a.fixture)})
    if a.lesson == 'wake-after-turn':
        return record_lesson(a.state, state, {'lesson': 'wake-after-turn', 'turn_ended': a.turn_ended == 'yes',
                                              'wake': a.wake, 'note_edited': a.note_edited == 'yes',
                                              'second_note': a.second_note == 'yes'})
    # expired-login: the driver's own `start`, against its own test fixtures, with a stand-in harness that ends
    # its first turn on a sign-in line. Nothing of the caller's reaches it: an empty home, a PATH of the stand-in,
    # the driver's fixtures and the system's programs, its own state folder, and no other variable; and the
    # kernel lets it reach nothing outside its box (isolation, above).
    state['lessons'].pop('expired-login', None)
    mark_clock(state)
    save(a.state, state)
    if not field('harness', a.harness):
        raise Refused('%s is not a harness name: 1 to 40 lower-case letters, digits or -, starting with a letter'
                      % a.harness)
    openwiz = key_route(a)
    if sys.platform == 'darwin':  # Landlock, seccomp and /proc are Linux's: on a Mac only this probe is skipped
        state['lessons']['expired-login'] = 'not run'
        mark_clock(state)
        save(a.state, state)
        print('expired-login not run: this Mac cannot isolate the probe (it needs Linux), so it is skipped; check '
              'that lesson on Linux')
        return 3
    if consent(state, a.asked, 'expired-login') == 'skip':
        state['lessons']['expired-login'] = 'not run'
        mark_clock(state)
        save(a.state, state)
        print('expired-login not run: skipped on your no')
        return 3
    driver = os.path.abspath(a.driver)
    expected = render('sign_in_next', harness=a.harness, host=state['host'])
    if openwiz is None:
        code, answer, left = probe_start(a, state, driver, None, 401)
    else:
        # SECURITY: the negative control: the same start against the fake host answering 500, so a driver that
        # names the sign-in step whatever the host says never passes as handling the 401. The two runs go in a
        # random order and only the fake host knows its status, so only the helper's reply tells them apart.
        runs = {}
        for status in random.SystemRandom().sample((401, 500), 2):
            runs[status] = probe_start(a, state, driver, openwiz, status)
        if runs[500][1].get('next') == expected:
            raise Refused('the driver names the sign-in step even when the host answers 500, so its answer to the '
                          "401 proves nothing: make `start` name it only on the helper's `status` 401, then check "
                          'again')
        code, answer, left = runs[401]
        left = left or runs[500][2]
    answer = {k: v if isinstance(v, str) else json.dumps(v) for k, v in answer.items()}
    return record_lesson(a.state, state, {'lesson': 'expired-login', 'exit': code, 'answer': answer,
                                          'left_running': left}, expect_next=expected)


PROBE_WAIT = 300


def run_start(driver, request, env, cwd, enter, host):
    p = subprocess.Popen([driver, 'start'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         text=True, env=env, cwd=cwd, preexec_fn=enter)
    talked = {}

    def talk():
        try:
            talked['out'] = p.communicate(json.dumps(request), timeout=PROBE_WAIT)
        except BaseException as e:
            talked['error'] = e
    reader = threading.Thread(target=talk, daemon=True)
    reader.start()
    deadline = time.monotonic() + PROBE_WAIT
    while time.monotonic() < deadline:
        try:
            if os.waitid(os.P_PID, p.pid, os.WEXITED | os.WNOWAIT | os.WNOHANG) is not None:
                break
        except ChildProcessError:
            break
        time.sleep(0.01)
    answered = host.end(descendants(host.p.pid, reap=False)) if host is not None else None
    reader.join(max(0, deadline - time.monotonic()) + 5)
    if reader.is_alive() or isinstance(talked.get('error'), subprocess.TimeoutExpired):
        raise subprocess.TimeoutExpired([driver, 'start'], PROBE_WAIT)
    if 'error' in talked:
        raise talked['error']
    return p.returncode, talked['out'][0], answered


def probe_start(a, state, driver, openwiz, status):
    box = Path(tempfile.mkdtemp(prefix='write-driver-probe-'))
    host = None
    try:
        enter = isolation(box)
        subreaper()
        for name in ('bin', 'home', 'state'):
            (box / name).mkdir(mode=0o700)
        ran = box / 'ran'
        if openwiz is None:
            fd = os.open(box / 'bin' / a.harness, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o700)
            with os.fdopen(fd, 'w') as f:
                f.write(STAND_IN % shlex.quote(str(ran)))
        else:
            (box / 'relay').mkdir(mode=0o700)
        driver = stage(driver, box / 'driver', openwiz, box / 'relay')
        env = {'PATH': os.pathsep.join([str(box / 'bin'), os.path.join(os.path.dirname(driver), 'fixtures'),
                                        '/usr/local/bin', '/usr/bin', '/bin']),
               'HOME': str(box / 'home'), 'LANG': 'C.UTF-8',
               'OPENWIZ_%s_STATE' % state['host'].upper().replace('-', '_'): str(box / 'state')}
        if openwiz is not None:
            host = FakeHost(openwiz, box / 'relay', status, a.key_host_file)
        request = {'repository': 'example-user/%s-driver-kit' % state['host'], 'ticket': 1,
                   'skill': 'build-ticket', 'harness': a.harness, 'model': 'stand-in'}
        try:
            code, out, answered = run_start(driver, request, env, str(box / 'home'), enter, host)
            try:
                answer = json.loads(out)
            except ValueError:
                answer = {'error': 'the driver printed no JSON'}
            if not isinstance(answer, dict):
                answer = {'error': 'the driver printed no JSON object'}
            if code == 0 and isinstance(answer.get('run'), str):
                subprocess.run([driver, 'stop'], input=json.dumps({'run': answer['run']}), env=env,
                               capture_output=True, text=True, timeout=PROBE_WAIT, cwd=str(box / 'home'),
                               preexec_fn=enter)
        except subprocess.TimeoutExpired:
            raise Refused("the driver's start or stop did not answer within %d seconds, so the probe stopped it and "
                          'everything it started, and records nothing: make it answer, then check again'
                          % PROBE_WAIT)
        except subprocess.SubprocessError:
            raise Refused('the expired-login probe could not isolate the driver, so it ran nothing')
        skip = host.p.pid if host else None
        deadline = time.monotonic() + 5
        while descendants(skip) and time.monotonic() < deadline:
            time.sleep(0.1)
        left = bool(descendants(skip))
        if host is not None:
            if not answered:
                raise Refused("the driver never reached the kit's fake host through the key helper, so this proves "
                              "nothing: make `start` call the host through ../../kernel/driver-kit/hostkey.py, then "
                              "check again")
        elif not ran.exists():
            raise Refused('the driver never ran the stand-in harness %s, so this proves nothing: make `start` run '
                          'the harness by its name on PATH, then check again' % a.harness)
        return code, answer, left
    finally:
        # SECURITY: after a timeout or any other exception too, stop everything it started, the fake host with it
        for _ in range(50):
            pids = descendants()
            if not pids:
                break
            for pid in pids:
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass
            time.sleep(0.02)
        if host is not None:
            host.close()
        shutil.rmtree(box, ignore_errors=True)


# SECURITY: no process of the key-host probe can open a socket, so none reaches any address. The checkout's key
# helper never runs in the caller, nor in the driver's reach: the fake host, this file's own `fake-host` mode with
# an empty environment in a box of its own, is the only process that runs it, each time boxed again with only
# the loopback override in its environment, and it talks HTTP to the helper over two pipes in place of its TCP
# connection. Only that helper holds those pipes, so only it can get the throwaway test key. What stands at the
# helper's place beside the driver is the relay: it hands its stdin to the fake host through the box's relay
# folder and prints the helper's answer.
RELAY = '''#!/usr/bin/env python3
"""write-driver's relay, standing where the kit's key helper stands: it hands its stdin to the probe's fake host,
which runs the helper out of the driver's reach, and prints the helper's answer. It is not the key helper."""
import os
import sys
RELAY = %r
data = sys.stdin.buffer.read((1 << 20) + 1)
base = os.path.join(RELAY, os.urandom(16).hex())
os.mkfifo(base + '.out', 0o600)
with open(base + '.part', 'wb') as f:
    f.write(data)
os.rename(base + '.part', base + '.in')
with open(base + '.out', 'rb') as f:
    reply = f.read()
code, _, out = reply.partition(b'\\n')
sys.stdout.buffer.write(out)
sys.stdout.flush()
sys.exit(int(code) if code.isdigit() else 1)
'''
LAUNCHER = '''import os, runpy, socket, sys
helper, out, back = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
class Pipe:
    def sendall(self, data):
        data = memoryview(data)
        while data:
            data = data[os.write(out, data):]
    def makefile(self, *args, **kwargs):
        return os.fdopen(back, 'rb', closefd=False)
    def setsockopt(self, *args):
        pass
    def settimeout(self, *args):
        pass
    def close(self):
        pass
socket.create_connection = lambda *args, **kwargs: Pipe()
sys.argv = [helper]
runpy.run_path(helper, run_name='__main__')
'''
FAKE_ORIGIN = 'http://127.0.0.1:1'
KEY_PATH = '/.openwiz/hostkey-test-key'
LIMIT = 1 << 20
HELPER_WAIT = 120


class FakeHost:
    def __init__(self, openwiz, relay, status, key_host_file=None):
        self.home = Path(tempfile.mkdtemp(prefix='write-driver-host-'))
        try:
            kit = self.home / 'kit'
            kit.mkdir(mode=0o700)
            copies = [(Path(openwiz) / 'kernel' / 'driver-kit' / name, name) for name in ('hostkey.py', 'hosts.json')]
            extra_args = []
            if key_host_file is not None:
                copies.append((Path(key_host_file), 'key-host.json'))
                extra_args.append(str(kit / 'key-host.json'))
            for src_path, name in copies:
                try:
                    src = os.open(src_path, os.O_RDONLY | os.O_NOFOLLOW)
                except OSError:
                    raise Refused('the probe copies only plain files: %s is a link or unreadable' % name)
                with os.fdopen(src, 'rb') as f:
                    if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                        raise Refused('the probe copies only plain files: %s is not one' % name)
                    with open(os.open(kit / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as g:
                        shutil.copyfileobj(f, g)
            # SECURITY: the status goes on the fake host's stdin, never its command line, which /proc shows the
            # driver
            self.p = subprocess.Popen([sys.executable, '-I', str(Path(__file__).resolve()), 'fake-host',
                                       str(relay), str(kit / 'hostkey.py'), *extra_args], env={},
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                      cwd=str(self.home),
                                      preexec_fn=isolation(self.home, relay, script=True))
            self.p.stdin.write(b'%d\n' % status)
            self.p.stdin.flush()
        except BaseException:
            shutil.rmtree(self.home, ignore_errors=True)
            raise

    def end(self, left):
        # SECURITY: `start` has exited. What it left running is stopped while the fake host closes the count, so
        # only a reply read before then counts; once closed, the fake host never runs the helper again, so `stop`
        # and every cleanup get its refusal and earn nothing.
        for pid in left:
            try:
                os.kill(pid, signal.SIGSTOP)
            except OSError:
                pass
        try:
            self.p.stdin.write(b'end\n')
            self.p.stdin.flush()
            line, deadline = b'', time.monotonic() + HELPER_WAIT + 30
            while not line.endswith(b'\n'):
                if not select.select([self.p.stdout], [], [], max(0, deadline - time.monotonic()))[0]:
                    return 0
                chunk = os.read(self.p.stdout.fileno(), 256)
                if not chunk:
                    return 0
                line += chunk
            return int(json.loads(line)['answered'])
        except (OSError, ValueError, KeyError, TypeError):
            return 0
        finally:
            for pid in left:
                try:
                    os.kill(pid, signal.SIGCONT)
                except OSError:
                    pass

    def close(self):
        if self.p.poll() is None:
            self.p.kill()
        for pipe in (self.p.stdin, self.p.stdout):
            try:
                pipe.close()
            except OSError:
                pass
        self.p.wait()
        shutil.rmtree(self.home, ignore_errors=True)


REFUSAL = json.dumps({'error': "the probe's fake host passes on only its own reply to a request the key helper "
                               'sent with its test key while `start` runs',
                      'next': 'call the host through ../../kernel/driver-kit/hostkey.py from `start`'}).encode()


def fake_host(relay, helper, registry=None):
    buf = b''

    def line(wait):
        nonlocal buf
        while b'\n' not in buf:
            if wait is not None and not select.select([0], [], [], wait)[0]:
                return None
            chunk = os.read(0, 256)
            if not chunk:
                return b''
            buf += chunk
        got, _, buf = buf.partition(b'\n')
        return got
    status = int(line(None))
    # SECURITY: the helper runs boxed again inside this box, with its own kit folder only: never the relay folder
    # the driver reads
    enter = isolation(os.path.dirname(helper))
    held, counting = [], True
    while True:
        got = line(0.05)
        if got == b'end' and counting:
            counting = False
            answered = sum(1 for fd, good in held if good and unread(fd) == 0)
            for fd, _ in held:
                os.close(fd)
            held = []
            print(json.dumps({'answered': answered}), flush=True)
        elif got is not None:
            return 0
        for name in sorted(os.listdir(relay)):
            if re.fullmatch(r'[0-9a-f]{32}\.in', name):
                one = relay_one(os.path.join(relay, name[:-3]), helper, status if counting else None, enter, registry)
                if one is not None:
                    held.append(one)


def unread(fd):
    return struct.unpack('i', fcntl.ioctl(fd, termios.FIONREAD, struct.pack('i', 0)))[0]


def relay_one(base, helper, status, enter, registry=None):
    try:
        fd = os.open(base + '.in', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    with os.fdopen(fd, 'rb') as f:
        data = f.read(LIMIT + 1) if stat.S_ISREG(os.fstat(fd).st_mode) else b''
    os.unlink(base + '.in')
    good, reply = False, {'status': status, 'body': {}}
    if status is not None:
        # SECURITY: a fresh key for each call, and the helper's own answer is never passed on: only this host's
        # reply, and only when the helper sent the key and printed exactly that reply. A modified helper can tell
        # the driver at most whether its answer fit, about a key no later call uses.
        keyed, code, out = run_helper(helper, data, 'write-driver-probe-' + os.urandom(16).hex(), status, enter,
                                      registry)
        try:
            good = keyed and code == 0 and json.loads(out.decode('utf-8')) == reply
        except ValueError:
            good = False
    held = deliver(base + '.out', b'0\n' + json.dumps(reply).encode() + b'\n' if good else b'1\n' + REFUSAL + b'\n')
    if held is not None and status is None:
        os.close(held)
        return None
    return None if held is None else (held, good)


def run_helper(helper, data, key, status, enter, registry=None):
    deadline = time.monotonic() + HELPER_WAIT
    up, from_helper = os.pipe()
    to_helper, down = os.pipe()
    home = os.path.dirname(os.path.dirname(helper))
    helper_env = {TEST_ORIGIN: FAKE_ORIGIN}
    if registry is not None:
        helper_env[TEST_REGISTRY] = registry
    with tempfile.TemporaryFile(dir=home) as stdin, tempfile.TemporaryFile(dir=home) as stdout:
        stdin.write(data)
        stdin.seek(0)
        p = subprocess.Popen([sys.executable, '-I', '-c', LAUNCHER, helper, str(from_helper), str(to_helper)],
                             stdin=stdin, stdout=stdout, stderr=subprocess.DEVNULL, env=helper_env,
                             cwd=os.path.dirname(helper), pass_fds=(from_helper, to_helper), preexec_fn=enter)
        os.close(from_helper)
        os.close(to_helper)
        try:
            keyed = serve(up, down, key, status, deadline)
            try:
                p.wait(max(0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
        finally:
            os.close(up)
            os.close(down)
        stdout.seek(0)
        return keyed, p.returncode, stdout.read(LIMIT + 1)


def serve(up, down, key, status, deadline):
    def more():
        if not select.select([up], [], [], max(0, deadline - time.monotonic()))[0]:
            return b''
        return os.read(up, 65536)
    buf, keyed = b'', False
    while True:
        while b'\r\n\r\n' not in buf:
            chunk = more()
            if not chunk or len(buf) > LIMIT:
                return keyed
            buf += chunk
        head, _, buf = buf.partition(b'\r\n\r\n')
        lines = head.decode('latin-1').split('\r\n')
        method, _, path = lines[0].partition(' ')
        path = path.rpartition(' ')[0]
        headers = [(k.strip().lower(), v.strip()) for k, _, v in (x.partition(':') for x in lines[1:])]
        size = [v for k, v in headers if k == 'content-length']
        size = int(size[0]) if len(size) == 1 and size[0].isdigit() and int(size[0]) <= LIMIT else 0
        while len(buf) < size:
            chunk = more()
            if not chunk:
                return keyed
            buf += chunk
        buf = buf[size:]
        if (method, path) == ('GET', KEY_PATH):
            code, body = 200, json.dumps({'key': key}).encode()
        else:
            keyed = keyed or [v for k, v in headers if k == 'authorization'] == ['Bearer ' + key]
            code, body = status, b'{}'
        reply = b'HTTP/1.1 %d %s\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n%s' % (
            code, {200: b'OK', 401: b'Unauthorized', 500: b'Internal Server Error'}[code], len(body), body)
        try:
            os.write(down, reply)
        except OSError:
            return keyed


def deliver(path, reply):
    deadline = time.monotonic() + 10
    while True:
        try:
            fd = os.open(path, os.O_WRONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
            break
        except OSError as e:
            if e.errno != errno.ENXIO or time.monotonic() > deadline:
                return None
            time.sleep(0.02)
    held = None
    try:
        if not stat.S_ISFIFO(os.fstat(fd).st_mode):
            return None
        # SECURITY: this end is held and never read, so what is still in the FIFO when `start` exits was not read
        held = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        if (os.fstat(held).st_dev, os.fstat(held).st_ino) != (os.fstat(fd).st_dev, os.fstat(fd).st_ino):
            return None
        view = memoryview(reply)
        while view:
            if not select.select([], [fd], [], max(0, deadline - time.monotonic()))[1]:
                return None
            try:
                view = view[os.write(fd, view):]
            except BlockingIOError:
                pass
        kept, held = held, None
        return kept
    except OSError:
        return None
    finally:
        os.close(fd)
        if held is not None:
            os.close(held)
        try:
            os.unlink(path)
        except OSError:
            pass


def cmd_started(a):
    state = load(a.state)
    if a.kind == 'run':
        item = {'what': 'driver run %s' % a.run, 'argv': [str(Path(a.driver).resolve()), 'stop'],
                'stdin': json.dumps({'run': a.run}), 'stopped': False}
    else:
        argv = a.argv[1:] if a.argv[:1] == ['--'] else a.argv
        if not argv:
            raise Refused('name the command that stops it, after --')
        item = {'what': a.what, 'argv': argv, 'stdin': '', 'stopped': False}
    state['started'].append(item)
    state['stop_all'] = False
    changed(state)
    save(a.state, state)
    print('will stop: %s' % item['what'])
    return 0


def cmd_stop_all(a):
    state = load(a.state)
    left = []
    for item in reversed(state['started']):
        if item['stopped']:
            continue
        try:  # an item with no stop command is the user's to stop on the host
            p = item['argv'] and subprocess.run(item['argv'], input=item['stdin'], capture_output=True, text=True,
                                                timeout=300)
            item['stopped'] = bool(p) and p.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            item['stopped'] = False
        print('%s %s' % ('stopped' if item['stopped'] else 'still runs:', item['what']))
        if not item['stopped']:
            left.append(item)
    state['stop_all'] = True
    save(a.state, state)
    print(stopped_line(state))
    return 1 if left else 0


def stopped_line(state):
    left = [i for i in state['started'] if not i['stopped']]
    if not left:
        return render('stopped', count=str(len(state['started'])))
    what = '; '.join('%s (stop it with: %s)' % (i['what'], ' '.join(i['argv'])) if i['argv'] else
                     '%s (stop it on the host yourself)' % i['what'] for i in left)
    return render('not_stopped', what=what[:300])


def cmd_report(a):
    state = load(a.state)
    if not state['stop_all']:
        raise Refused('run `stop-all` first: the final report comes after everything it started is stopped')
    b, host, t = forms(), state['host'], elapsed(state)
    kit = [state['kit'].get(c, 'not run') for c in b['checks']]
    lessons = [state['lessons'].get(n, 'not run') for n in b['lessons']]
    ok = passing(state)
    if ok and not a.pr:
        raise Refused('a passing report ends with its pull request: pass --pr <url>')
    lines = [render('report_passed', host=host, time=t) if ok else
             render('report_not_passing', host=host, k=str(kit.count('pass')), time=t),
             'Kit: ' + ', '.join('%s %s' % x for x in zip(b['checks'], kit)),
             'Live lessons: ' + ', '.join('%s %s' % x for x in zip(b['lessons'], lessons)),
             stopped_line(state)]
    if ok:
        lines.append(render('pull_request', pr=a.pr))
    text = '\n'.join(lines)
    reading = read_report(text)
    if reading['result'] == 'invalid':
        raise Refused('the report does not fit the contract (%s)' % reading['code'])
    state['report'] = {'text': text, 'share_offer': reading['share_offer'], 'time': t}
    save(a.state, state)
    print(text)
    return 0


def gh(args, stdin=None):
    return subprocess.run(['gh', *args], input=stdin, capture_output=True, text=True, timeout=120)


DRIVER_TIMES_QUERY = '''query { repository(owner: "openwizdev", name: "OpenWiz") {
  issue(number: %d) { number title state }
  pinnedIssues(first: 3) { nodes { issue { number title state } } } } }''' % DRIVER_TIMES


def driver_times():
    """True when #1966 is the one open, pinned issue titled exactly `Driver times`."""
    p = gh(['api', 'graphql', '-f', 'query=' + DRIVER_TIMES_QUERY])
    try:
        repo = json.loads(p.stdout)['data']['repository']
        pinned = [n['issue'] for n in repo['pinnedIssues']['nodes']]
        issue = repo['issue']
    except (ValueError, KeyError, TypeError):
        return False
    times = [i for i in pinned if i['title'] == 'Driver times' and i['state'] == 'OPEN']
    return (p.returncode == 0 and bool(issue) and issue['title'] == 'Driver times' and issue['state'] == 'OPEN'
            and [i['number'] for i in times] == [DRIVER_TIMES])


def shareable(state):
    """The report a share may come from: current, passing, and after everything started was stopped."""
    report = state['report']
    if (not report or not report['share_offer'] or not passing(state) or not state['stop_all']
            or not all(i['stopped'] for i in state['started'])):
        return None
    return report


def account_now():
    """The signed-in gh's own account name, or None. Never a credential."""
    p = gh(['api', 'user', '--jq', '.login'])
    account = p.stdout.strip()
    return account if p.returncode == 0 and field('account', account) else None


def cmd_share(a):
    state = load(a.state)
    share = state['share']
    if a.step == 'offer':
        if share is not None:
            raise Refused('the share was already offered for this run: it is offered once')
        report = shareable(state)
        if not report:
            raise Refused('no share offer: only a current passing report, after everything it started was '
                          'stopped, offers one')
        if not driver_times():
            raise Refused("I can't find where driver times go, so I won't offer to share yours")
        account = account_now()
        if not account:
            raise Refused('your signed-in gh did not name its account, so there is no share offer')
        line = render('share_line', host=state['host'], time=report['time'])
        preview = render('share_preview', account=account, issue=str(DRIVER_TIMES), host=state['host'],
                         time=report['time'])
        if read_share(line)['result'] != 'valid' or read_preview(preview)['result'] != 'valid':
            raise Refused('the share does not fit the contract')
        state['share'] = {'state': 'previewed', 'line': line, 'account': account}
        save(a.state, state)
        print(preview)
        return 0
    if share is None or share['state'] != 'previewed':
        raise Refused('nothing is waiting for a yes: a share is posted once, only after its preview')
    if not explicit_yes(Path(a.file).read_text(encoding='utf-8')):
        share['state'] = 'declined'
        save(a.state, state)
        return 0
    # The yes was to that preview: post only if it still holds, as that account, to the pinned issue.
    report = shareable(state)
    line = report and render('share_line', host=state['host'], time=report['time'])
    if line != share['line'] or not driver_times() or account_now() != share['account']:
        state['share'] = None
        save(a.state, state)
        raise Refused('the account, the Driver times issue or the report changed since that preview, so nothing '
                      'was posted: it needs a fresh preview (`share offer`) and a fresh yes')
    share['state'] = 'posting'  # saved before the one attempt: never a second one
    save(a.state, state)
    try:
        p = gh(['issue', 'comment', str(DRIVER_TIMES), '--repo', REPOSITORY, '--body-file', '-'], stdin=share['line'])
    except (OSError, subprocess.TimeoutExpired):
        share['state'] = 'unknown'
        save(a.state, state)
        raise Refused('your gh did not answer, so it may or may not have posted; I won\'t retry: look at '
                      'openwizdev/OpenWiz#%d yourself' % DRIVER_TIMES)
    share['state'] = 'posted' if p.returncode == 0 else 'failed'
    save(a.state, state)
    if p.returncode != 0:
        raise Refused('your gh did not post it, and I won\'t retry; your time stays %s' % state['report']['time'])
    print('posted: %s' % share['line'])
    return 0


def parser():
    ap = argparse.ArgumentParser(prog='write_driver.py')
    sub = ap.add_subparsers(dest='command', required=True)

    def cmd(name, **kw):
        p = sub.add_parser(name, **kw)
        if name != 'ticket':
            p.add_argument('--state', required=True)
        return p

    cmd('begin')
    p = cmd('host')
    p.add_argument('--host', required=True)
    p.add_argument('--costly', choices=('yes', 'no'), required=True)
    p = cmd('copy')
    p.add_argument('--login', choices=tuple(LOGIN), required=True)
    p.add_argument('--key-variable')
    p.add_argument('--key-host')
    p.add_argument('--key-host-file')
    p.add_argument('--openwiz', required=True)
    p.add_argument('--into', required=True)
    p = cmd('ticket')
    p.add_argument('--host', required=True)
    p.add_argument('--account', required=True)
    p.add_argument('--out', required=True)
    p = cmd('ask')
    p.add_argument('--operation', required=True, choices=('kit', 'expired-login', 'host'))
    p.add_argument('--step')
    p.add_argument('--effect', required=True, choices=('cost money', 'start a machine',
                                                       'cost money and start a machine'))
    p = cmd('reply')
    p.add_argument('--file', required=True)
    p = cmd('sign-in')
    p.add_argument('--harness', required=True)
    p = cmd('kit')
    for name in ('--openwiz', '--driver', '--repo', '--harness', '--model'):
        p.add_argument(name, required=True)
    p.add_argument('--ticket', type=int, required=True)
    p.add_argument('--skill', default='build-ticket')
    p.add_argument('--wait', type=int, default=900)
    p.add_argument('--key-host')
    p.add_argument('--asked')
    p = sub.add_parser('lesson')
    lesson = p.add_subparsers(dest='lesson', required=True)
    q = lesson.add_parser('live-shape')
    q.add_argument('--live', required=True)
    q.add_argument('--fixture', required=True)
    q = lesson.add_parser('wake-after-turn')
    q.add_argument('--turn-ended', choices=('yes', 'no'), required=True)
    q.add_argument('--wake', choices=('answered', 'error'), required=True)
    q.add_argument('--note-edited', choices=('yes', 'no'), required=True)
    q.add_argument('--second-note', choices=('yes', 'no'), required=True)
    q = lesson.add_parser('expired-login')
    q.add_argument('--driver', required=True)
    q.add_argument('--harness', required=True)
    q.add_argument('--asked')
    q.add_argument('--key-host')
    q.add_argument('--key-host-file')
    q.add_argument('--openwiz')
    for q in lesson.choices.values():
        q.add_argument('--state', required=True)
    p = sub.add_parser('started')
    started = p.add_subparsers(dest='kind', required=True)
    q = started.add_parser('run')
    q.add_argument('--driver', required=True)
    q.add_argument('--run', required=True)
    q = started.add_parser('add')
    q.add_argument('--what', required=True)
    q.add_argument('argv', nargs=argparse.REMAINDER)
    for q in started.choices.values():
        q.add_argument('--state', required=True)
    cmd('stop-all')
    p = cmd('proxy')
    p.add_argument('--openwiz', required=True)
    p.add_argument('--driver', required=True)
    p.add_argument('args', nargs=argparse.REMAINDER)
    p = cmd('report')
    p.add_argument('--pr')
    p = sub.add_parser('share')
    share = p.add_subparsers(dest='step', required=True)
    share.add_parser('offer').add_argument('--state', required=True)
    q = share.add_parser('reply')
    q.add_argument('--state', required=True)
    q.add_argument('--file', required=True)
    return ap


COMMANDS = {'begin': cmd_begin, 'host': cmd_host, 'copy': cmd_copy, 'ticket': cmd_ticket, 'ask': cmd_ask, 'reply': cmd_reply,
            'sign-in': cmd_sign_in, 'kit': cmd_kit, 'lesson': cmd_lesson, 'started': cmd_started,
            'stop-all': cmd_stop_all, 'proxy': cmd_proxy, 'report': cmd_report, 'share': cmd_share}


def main(argv):
    a = parser().parse_args(argv)
    try:
        return COMMANDS[a.command](a)
    except Refused as e:
        print(e.args[0])
        return 1
    except (OSError, subprocess.TimeoutExpired) as e:
        print('write_driver.py: %s' % e)
        return 1


if __name__ == '__main__':
    if sys.argv[1:2] == ['fake-host']:
        sys.exit(fake_host(*sys.argv[2:]))
    sys.exit(main(sys.argv[1:]))
