#!/usr/bin/env python3
"""Start, wake and stop builders through the project's chosen host driver (#1371).

  host.py which                              the host docs/agents/host.md chooses, or `host: none`
  host.py start OWNER/NAME N HARNESS MODEL   start #N's builder through that host's driver
  host.py wake OWNER/NAME N                  wake #N's run, on the host that started it
  host.py stop OWNER/NAME N                  stop #N's run, on the host that started it

Run from the project checkout. The setting is the one `Host: <name>` line of
`docs/agents/host.md` on origin's default branch, read at its current tip and
never from the checkout's copy (records v1, section 6); the driver is
`$OPENWIZ_ADAPTERS/<name>/driver` (driver v1). Each run is saved privately in
$LAUNCH_FLEET_RUNS, {"repo": "owner/name", "runs": {"N": {"host", "run"}}},
before success is printed, so a wake or stop always reaches the driver that
started the run, even after the setting changes. A start first checks that the
runs file's folder is writable. A ticket has one live run: a
new start replaces only a run its driver stopped (`"stopped": true`). Each
save re-reads the file under the lock file beside it, so starts at once keep
every run. A driver answer is taken only in exactly its v1 shape.

A refused start or wake (#1446) is tried twice more, 1 then 2 seconds later. If
the third try is refused too, the fleet's status note on #N says
`stopped (driver start failed)` and #N gets one `launch-fleet: driver start
failed` comment; a refusal while both are there writes neither again. The
comment never carries the driver's own words: it gives a fixed reason, the exit
category (`exit 1: refused`) and a pointer to an entry of the owner-only (0600)
log `driver-failures.log` beside $LAUNCH_FLEET_RUNS, which alone keeps the
driver's raw `error` and `next` (the orchestrator's decision on R3, as KN3's
driver did for its R5). The next start or wake that succeeds marks that comment
cleared and posts a `done` fleet note. The fleet note is written as the fleet
agent: $LAUNCH_FLEET_HARNESS, $LAUNCH_FLEET_MODEL and $LAUNCH_FLEET_SKILLS, as
status.py's --harness, --model and --skills; with any unset, only the fleet
note is skipped, with a warning on stderr naming them. On stdout the driver's
text appears only when it holds no credential, private id or machine path
(status.py's and post.py's rules, any URL with user info, with or without a
scheme, and any value of an environment variable named as a secret, as the
driver kit checks); otherwise it is withheld whole.
A stop or an unknown answer is never retried: a run may exist.

Exit 0: `host: <name>`, `host: none`, `started #N on <host>`, `woke ...` or
`stopped ...`; after a start or wake, a second line `unknown: ...` when #N's
failure report could not be cleared (the next success clears it). Exit 1, one
line: `stopped (driver start failed): the <host> driver refused #N's <start|wake>
3 times; next: <its next>`, ending `; unknown: the ticket's report is incomplete (<why>)`
when the note or the comment failed (each is tried; the next refusal writes what
is missing); `refused: <driver's
error>; next: <its next>` for a stop, or another refusal (nothing was started
or saved); `no run: ...` (use today's room-cli route); `unknown: ...` (a run
may exist: reconcile before any retry).
Exit 2, `host.py: <why>` on stderr: an unreadable setting, driver or runs file,
or unwritable run state; nothing was started.
The driver gets the caller's environment unchanged; this script reads no login.
"""
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import time

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent


def sibling(name):
    spec = importlib.util.spec_from_file_location('launch_fleet_' + name, HERE / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


status, post, ops = sibling('status'), sibling('post'), sibling('ops-starts')
fallback = sibling('fallback')
home_settings = sibling('settings')
SETTING = Path('docs/agents/host.md')
FLEET_SETTINGS = Path('docs/agents/fleet.md')
NAME = re.compile(r'[a-z0-9]+(-[a-z0-9]+)*')     # a driver's name, as driver v1's schema has it
RUN = re.compile(r'[A-Za-z0-9._:-]{1,100}')       # D2
REPO = re.compile(r'[A-Za-z0-9-]+/[A-Za-z0-9_.-]+')
TICKET = re.compile(r'[1-9][0-9]{0,8}')
TIMEOUT = 300
BACKOFF = (1, 2)                                  # #1446: seconds before the second and third tries
BUDGET = TIMEOUT * 3 + sum(BACKOFF)
RETRIED = ('start', 'wake')
FAILED = 'driver start failed'                    # the fleet note's stopped reason
MARK = 'launch-fleet: driver start failed'        # the failure comment's first line
CLEARED = ', cleared'
CANT = "driver can't set effort"
CANT_MARK = 'launch-fleet: ' + CANT
REASONS = {FAILED: MARK, CANT: CANT_MARK}
EFFORT = re.compile(r'[a-z][a-z0-9-]{0,19}')
EFFORT_NEXT = ("this host can't set effort: remove the effort for this harness in your Models table or Roster to "
               "run it at the host's default")
CAN = ('start', 'wake', 'stop', 'many-at-once', 'own-sandbox', 'effort')
WORKER_ROWS = ('Builder', 'Small builder', 'Fixer', 'Reviewer')
ROLE_ROWS = {'builder': WORKER_ROWS, 'reviewer': WORKER_ROWS, 'orchestrator': ('Orchestrator',)}
RECORDS = re.compile(r'openwiz:records v[1-9][0-9]{0,2}')
MODELS_ROWS = WORKER_ROWS + ('Orchestrator',)
FALLBACK_ROW = re.compile(r'Reviewer fall-back [1-9][0-9]*')
USAGE_LIMIT = re.compile(r'\busage limit\b', re.I)
ROWLESS = 'refused: a Roster start needs --row, naming the Models row its harness and model were picked from'
FLEET = ('LAUNCH_FLEET_HARNESS', 'LAUNCH_FLEET_MODEL', 'LAUNCH_FLEET_SKILLS')
WITHHELD = 'withheld, as it held a credential, a private id or a machine path; run the driver by hand'
SECRET_NAME = re.compile(r'TOKEN|SECRET|PASSWORD|CREDENTIAL|_KEY$|^KEY')  # the driver kit's rule
# R3: any URL with user info (`user@` or `user:password@` before its host), with or without a scheme;
# stdout only, as the ticket never carries the driver's words (the decision on R3 at 90aed73).
USERINFO = re.compile(r'(?:[a-z][a-z0-9+.-]*:)?//[^\s/?#@]*@|(?<![\w.%+-])[^\s/?#@:]+:[^\s/?#@]*@[a-z0-9]', re.I)
LOG = 'driver-failures.log'                       # owner-only, beside LAUNCH_FLEET_RUNS: the driver's own words
ROSTER_HEADER = ['Name', 'Kind', 'Driver', 'Roles', 'Writes as']
KINDS = ('harness', 'host', 'bot')
ROSTER_ROLES = ('orchestrator', 'builder', 'reviewer', 'helper')
SKILL_ROLES = {'build-ticket': 'builder', 'review-ticket': 'reviewer', 'launch-fleet': 'orchestrator'}
NO_ROSTER_REQUESTERS = {'review-ticket': 'reviewer', 'launch-fleet': 'fleet'}
HARNESS_NAMES = {'claude-code': 'Claude Code', 'codex': 'Codex', 'antigravity': 'Antigravity'}
ENTRY = re.compile(r'(?=.{1,40}$)[A-Za-z0-9](?:[A-Za-z0-9._-]| (?! ))*(?<=[A-Za-z0-9])')
LOGIN = re.compile(r'[A-Za-z0-9]+(-[A-Za-z0-9]+)*')
DRIVER_HARNESS = re.compile(r'[a-z0-9][a-z0-9._-]{0,59}')
DRIVER_MODEL = re.compile(r'[A-Za-z0-9][A-Za-z0-9 ._:@+-]{0,59}')
WHICH_ROSTER = "roster: each start goes to its picked entry's driver"
ROLES = {'review-ticket': ('reviewer', 'pull request', "pull request's reviewer")}
FULL = 'this host is full: start on the next host, or wait for a free place'
HOSTS = 8
WAITS = 'waits: every host is full (%s); the start is tried again on the next wake'
ROSTER_FULL = 'roster: every entry for the %s role is full; the start waits'
LATE = ("refused: %s answered full and the start's %d seconds ran out before %s was tried; nothing was started, and "
        "it is tried again on the next wake")


class Unreadable(Exception):
    """Exit 2."""


class Outcome(Exception):
    """Exit 1 with this line."""


class Full(Exception):
    def __init__(self, host, refusal):
        super().__init__(host)
        self.host, self.refusal = host, refusal


class Refused(Outcome):
    """The driver refused, in v1's shape. Its raw words go only to the owner-only driver log; the line is public()."""

    def __init__(self, error, next_):
        super().__init__('refused: %s; next: %s' % (public(error), public(next_)))
        self.error, self.next = error, next_


def public(text):
    """The driver's own text, or WITHHELD when any part of it could be private (#1446)."""
    secrets = [v for k, v in os.environ.items() if SECRET_NAME.search(k.upper()) and len(v) >= 8]
    if any(p.search(text) for _, p in status.PRIVATE) or post.PRIVATE.search(text) or USERINFO.search(text) \
            or any(v in text for v in secrets):
        return WITHHELD
    return text


def git(*args):
    try:
        r = subprocess.run(['git', *args], capture_output=True, text=True, timeout=TIMEOUT, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Unreadable('git %s did not run: %s' % (args[0], type(e).__name__))
    return r.returncode, r.stdout


def setting_text(setting=None):
    """The setting file on origin's default branch at its current tip, or None when that tip has no file.

    Never the checkout's copy: a fleet's checkout can be older than the default branch (records v1, section 6)."""
    setting = setting or SETTING
    code, out = git('ls-remote', '--symref', 'origin', 'HEAD')
    branch = re.search(r'(?m)^ref: refs/heads/(\S+)\tHEAD$', out) if code == 0 else None
    tip = re.search(r'(?m)^([0-9a-f]{40})\tHEAD$', out) if code == 0 else None
    if not (branch and tip):
        raise Unreadable("origin's default branch is unreadable: run from the project checkout, with origin reachable")
    code, _ = git('fetch', '--quiet', '--no-tags', '--no-write-fetch-head', 'origin', 'refs/heads/' + branch[1])
    if code != 0 or git('cat-file', '-e', tip[1] + '^{commit}')[0] != 0:
        raise Unreadable("origin's default branch %s could not be fetched at %s" % (branch[1], tip[1]))
    if git('cat-file', '-e', '%s:%s' % (tip[1], setting))[0] != 0:
        return None
    code, text = git('show', '%s:%s' % (tip[1], setting))
    if code != 0:
        raise Unreadable('%s is unreadable on %s' % (setting, branch[1]))
    return text


def chosen():
    """The default branch's setting's host name, or None when the project has no setting file."""
    text = setting_text()
    if text is None:
        return None
    lines = re.findall(r'(?m)^Host:[ \t]*(.*?)[ \t]*$', text)
    names = [name.strip(' \t') for name in lines[0].split(',')] if len(lines) == 1 else []
    if not 1 <= len(names) <= HOSTS or len(set(names)) != len(names) \
            or not all(NAME.fullmatch(name) and len(name) <= 40 for name in names):
        raise Unreadable('%s needs exactly one `Host: <name>` line, or `Host: <name>, <name>` with 1 to %d hosts, none '
                         'twice, each in lowercase letters, digits and hyphens' % (SETTING, HOSTS))
    return names


def driver(host):
    adapters = os.environ.get('OPENWIZ_ADAPTERS', '')
    if not adapters or not os.path.isabs(adapters):
        raise Unreadable('set OPENWIZ_ADAPTERS to the absolute path of an OpenWiz adapters/ folder')
    path = Path(adapters, host, 'driver')
    if not (path.is_file() and os.access(path, os.X_OK)):
        raise Unreadable('no driver for host %s: %s is not an executable file' % (host, path))
    return path


def roster_cells(line):
    line = line.strip()
    if len(line) < 2 or line[0] != '|' or line[-1] != '|':
        return None
    return [c.strip() for c in line[1:-1].split('|')]


def names_roster(line):
    line = line.strip()
    level = len(line) - len(line.lstrip('#'))
    rest = line[level:]
    word = rest.strip().rstrip('#').strip()
    return 1 <= level <= 6 and (rest == '' or rest[0] in ' \t') and word.isascii() and word.lower() == 'roster'


def roster(text):
    lines = [line.rstrip() for line in text.split('\n')]
    if lines and lines[-1] == '':
        lines.pop()

    def underlined(i):
        below = lines[i + 1].strip() if i + 1 < len(lines) else ''
        word = lines[i].strip()
        return word.isascii() and word.lower() == 'roster' and below != '' and set(below) in ({'='}, {'-'})
    odd = next((line for i, line in enumerate(lines) if (line != '## Roster' and names_roster(line)) or underlined(i)),
               None)
    if odd is not None:
        raise Outcome('Roster refused: the Roster heading must be exactly ## Roster: %s' % odd)
    at = [i for i, line in enumerate(lines) if line == '## Roster']
    if len(at) > 1:
        raise Outcome('Roster refused: more than one ## Roster heading')
    if not at:
        return None
    section = []
    for line in lines[at[0] + 1:]:
        if line.startswith('# ') or line.startswith('## '):
            break
        section.append(line)
    first = next((i for i, line in enumerate(section) if line.lstrip().startswith('|')), None)
    if first is None:
        raise Outcome('Roster refused: the Roster section has no table')
    table = []
    for line in section[first:]:
        if not line.lstrip().startswith('|'):
            break
        table.append(line)
    rule = roster_cells(table[1]) if len(table) > 1 else None
    if roster_cells(table[0]) != ROSTER_HEADER or not rule or len(rule) != 5 or not all(
            len(c) >= 3 and set(c) == {'-'} for c in rule):
        raise Outcome('Roster refused: the header is not Name, Kind, Driver, Roles, Writes as')
    if len(table) == 2:
        raise Outcome('Roster refused: the table has no entries')
    entries = []
    for n, line in enumerate(table[2:], 1):
        row = roster_cells(line) or []
        if len(row) != 5:
            raise Outcome('Roster refused: row %d has %d cells, not 5' % (n, len(row)))
        name, kind, host, roles, writes = row
        if not ENTRY.fullmatch(name):
            raise Outcome('Roster refused: row %d: bad name: %s' % (n, name))
        if any(e['name'].lower() == name.lower() for e in entries):
            raise Outcome('Roster refused: row %d: %s is already an entry' % (n, name))
        at = 'Roster refused: row %d (%s)' % (n, name)
        if kind not in KINDS:
            raise Outcome('%s: unknown kind: %s' % (at, kind))
        if not (len(host) <= 40 and NAME.fullmatch(host)):
            raise Outcome('%s: bad driver: %s' % (at, host))
        if roles == '':
            raise Outcome('%s: no roles' % at)
        taken = []
        for role in (r.strip() for r in roles.split(',')):
            if role not in ROSTER_ROLES:
                raise Outcome('%s: unknown role: %s' % (at, role))
            if role in taken:
                raise Outcome('%s: role listed twice: %s' % (at, role))
            taken.append(role)
        person = writes[:-len("'s App")] if writes.endswith("'s App") else ''
        if not (len(person) <= 39 and LOGIN.fullmatch(person)):
            raise Outcome("%s: writes as %s, not <person>'s App" % (at, writes))
        if entries and entries[0]['writes_as'] != writes:
            raise Outcome("%s: writes as %s, not %s like row 1" % (at, writes, entries[0]['writes_as']))
        label = '%s via %s' % (name, person)
        if len(label) > 60:
            raise Outcome('%s: %s is longer than 60 characters' % (at, label))
        entries.append({'name': name, 'kind': kind, 'driver': host, 'roles': taken, 'writes_as': writes,
                        'label': label})
    return entries


def note_model(name):
    return '%s default effort' % (name[:42].rstrip() + '...' if len(name) > 45 else name)


def pick(entries, repo, ticket, role, choice, full=()):
    if choice is None:
        return {'pick': None, 'waits': 'models', 'look': None}
    provider, model = choice['provider'], choice['model']
    harness = 'claude' if provider == 'claude-code' else provider
    if not (DRIVER_HARNESS.fullmatch(harness) and DRIVER_MODEL.fullmatch(model)):
        return {'pick': None, 'waits': 'driver', 'look': "roster: driver v1 can't start %s %s; choose another model "
                                                         "in the Models table" % (harness, model)}
    named = HARNESS_NAMES.get(provider, provider)
    matches = (named, provider) if provider == 'antigravity' else (named,)
    allowed = [e for e in entries if role in e['roles'] and (e['kind'] != 'harness' or e['name'] in matches)]
    if not allowed:
        return {'pick': None, 'waits': 'roster',
                'look': 'roster: no entry may take the %s role with %s' % (role, named)}
    entry = next((e for e in allowed if e['name'] not in full), None)
    if entry is None:
        return {'pick': None, 'waits': 'roster', 'look': ROSTER_FULL % role}
    person = entry['writes_as'][:-len("'s App")]
    return {'pick': {'name': entry['name'], 'kind': entry['kind'], 'driver': entry['driver'],
                     'start': {'harness': harness, 'model': model},
                     'note': {'harness': entry['label'], 'model': note_model(choice['model_name'])},
                     'writes_as': entry['writes_as'],
                     'token': {'service': person, 'requester': '%s-%s' % (role, ticket), 'repositories': [repo]}},
            'waits': None, 'look': None}


def roster_picks(entries, repo, ticket, role, choice):
    found, skipped = [], []
    while True:
        matched = pick(entries, repo, ticket, role, choice, skipped)
        if matched['pick'] is None:
            if not found and matched['look']:
                raise Outcome(matched['look'])
            return found
        found.append(matched['pick'])
        skipped.append(matched['pick']['name'])


def valid_row(row):
    return row in MODELS_ROWS or bool(FALLBACK_ROW.fullmatch(row))


def allowed_row(taking, picked):
    return picked in ROLE_ROWS.get(taking, ()) or (taking == 'reviewer' and bool(FALLBACK_ROW.fullmatch(picked)))


def models_row(text, provider, model, taking, picked):
    rows = [row for row in (roster_cells(line) for line in ops._section(text, 'Models') or []) if row]
    header = rows[0] if rows else []
    own = ROLE_ROWS.get(taking, ())
    if not allowed_row(taking, picked):
        raise Outcome("refused: --row %s is not one of the %s role's Models rows: %s" % (picked, taking, ', '.join(own)))
    if not ('Role' in header and 'Model' in header and len(rows) > 2):
        return None
    found, next_fb = {}, 1
    for row in rows[2:]:
        if len(row) != len(header):
            continue
        role = row[header.index('Role')]
        if FALLBACK_ROW.fullmatch(role):
            if role != 'Reviewer fall-back %d' % next_fb:
                found.pop(role, None)
                next_fb = 0
                continue
            next_fb += 1
        elif role in ('Small builder', 'Fixer') and [
                c for i, c in enumerate(row) if c and i != header.index('Role')] == ['follows Builder']:
            found.setdefault(role, 'Builder')
            continue
        words = row[-1][1:-1].split(' ') if len(row[-1]) > 1 and row[-1][0] == row[-1][-1] == '`' else []
        starts = words[:4] == ['--provider', provider, '--model', model] and (
            len(words) == 4 or (len(words) == 6 and words[4] == '--reasoning-level'))
        effort = row[header.index('Effort')].lower() if 'Effort' in header else ''
        found.setdefault(role, (starts, row[header.index('Model')], effort or None))
    chosen = found.get(picked, 'Builder' if picked in ('Small builder', 'Fixer') else None)
    chosen = found.get(chosen) if isinstance(chosen, str) else chosen
    return chosen[1:] if chosen and chosen[0] else None


def roster_start_picks(text, entries, repo, n, harness, model, skill, picked):
    taking = SKILL_ROLES.get(skill)
    if taking is None:
        raise Outcome('refused: the Roster gives no role to the %s skill' % skill)
    if picked is None:
        raise Outcome(ROWLESS)
    provider = 'claude-code' if harness == 'claude' else harness
    row = models_row(text, provider, model, taking, picked)
    picks = roster_picks(entries, repo, int(n), taking, {'provider': provider, 'model': model,
                                                         'model_name': row[0] if row else model})
    if row is None:
        raise Outcome("refused: the Models table's %s row does not start %s %s" % (picked, provider, model))
    if row[1] is not None and not EFFORT.fullmatch(row[1]):
        raise Outcome("refused: the Models table's Effort for %s %s is not one plain word driver v1 takes: %s"
                      % (provider, model, row[1]))
    return taking, picks, row[1]


def roster_start(text, entries, repo, n, harness, model, skill, picked):
    taking, picks, effort = roster_start_picks(text, entries, repo, n, harness, model, skill, picked)
    return taking, picks[0], effort


def settings_start(skill, row):
    try:
        doc = home_settings.read(allow_reserved=True)
        if doc is None:
            return None
        role_name = home_settings.resolve_role(skill, row)
        choice = home_settings.for_role(doc, role_name)
    except home_settings.Refused as e:
        raise Outcome('refused: %s' % e)
    except home_settings.Unreadable as e:
        raise Unreadable(str(e))
    if not DRIVER_HARNESS.fullmatch(choice['driver_harness']):
        raise Outcome('refused: home settings harness %s is not one driver v1 takes' % choice['driver_harness'])
    if not EFFORT.fullmatch(choice['effort']):
        raise Outcome('refused: home settings effort for roles.%s is not one plain word driver v1 takes: %s'
                      % (role_name, choice['effort']))
    return choice


def quota_start(repo, n, skill, row, given):
    try:
        found = fallback.before_start(repo, n, skill, row)
    except fallback.Wait as wait:
        raise Outcome(str(wait))
    except fallback.Unreadable as e:
        raise Unreadable(str(e))
    for line in ([found['line']] if found and found['line'] else []) + (found['notes'] if found else []):
        print('host.py: %s' % line, file=sys.stderr)
    start = (found or {}).get('start') or {}
    return {k: v for k, v in start.items() if k != 'effort' or 'effort' in given}


def can(host):
    try:
        r = subprocess.run([str(driver(host)), 'version'], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           timeout=TIMEOUT, env=DRIVER_ENV)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Unreadable('the %s driver did not answer version (%s); nothing was started' % (host, type(e).__name__))
    answer = strict(r.stdout)
    if not isinstance(answer, dict):
        answer = {}
    listed, records = answer.get('can'), answer.get('records')
    if r.returncode != 0 or set(answer) != {'driver', 'records', 'can'} \
            or not (isinstance(answer['driver'], str) and len(answer['driver']) <= 40
                    and NAME.fullmatch(answer['driver'])) \
            or not (isinstance(records, list) and records and all(isinstance(v, str) and RECORDS.fullmatch(v)
                                                                  for v in records)
                    and len(set(records)) == len(records)) \
            or not (isinstance(listed, list) and all(isinstance(v, str) and v in CAN for v in listed)
                    and len(set(listed)) == len(listed) and {'start', 'wake', 'stop'} <= set(listed)):
        raise Unreadable("the %s driver's version answer is not driver v1's; nothing was started" % host)
    return listed


ANSWERS = {'start': {'run'}, 'wake': {'run', 'woke'}, 'stop': {'run', 'stopped'}}


def strict(text):
    """JSON with each key once; None for anything else."""
    def once(pairs):
        if len({k for k, _ in pairs}) != len(pairs):
            raise ValueError('repeated key')
        return dict(pairs)
    try:
        return json.loads(text, object_pairs_hook=once)
    except ValueError:
        return None


def token_step(repo, n, requester):
    if not configured():
        return
    try:
        r = subprocess.run([sys.executable, '-I', str(HERE / 'github-app/agent-token.py'), 'start', '--requester',
                            requester, '--repository', repo], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, timeout=TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as e:
        print('host.py: the agent helper did not run (%s); #%s starts as the owner\'s login' % (type(e).__name__, n),
              file=sys.stderr)
        return
    if r.stderr:
        sys.stderr.write(r.stderr)


LEGACY_KEY = 'OPENWIZ_GITHUB_APP_KEY'
SHIM = """#!/bin/sh
set -f
rest=
IFS=:
for part in $PATH; do [ "$part" = {folder} ] || rest=${{rest:+$rest:}}$part; done
unset IFS
PATH=$rest
export PATH
command -v {name} > /dev/null || {{ echo "openwiz: no {name} on PATH" >&2; exit 127; }}
unset {key}
exec {python} -I {helper} run --requester {requester} --repository {repo} -- {name} "$@"
"""
DRIVER_ENV = None


def configured():
    return bool(os.environ.get('OPENWIZ_TOKEN_SERVICE'))


def builder_env(repo, n, requester):
    role, owner, name = requester.rsplit('-', 1)[0], *repo.split('/')
    top = runs_path().parent / 'agent-token-bin'
    folder = top / role / owner / ('%s-%s' % (name, n))
    try:
        for level in (top, top / role, top / role / owner, folder):
            level.mkdir(mode=0o700, exist_ok=True)
            os.chmod(level, 0o700)
        for name in ('gh', 'git'):
            fd, tmp = tempfile.mkstemp(dir=folder, prefix='.shim-')
            with os.fdopen(fd, 'w') as f:
                f.write(SHIM.format(requester=requester, name=name, folder=shlex.quote(str(folder)), key=LEGACY_KEY,
                                    repo=repo,
                                    python=shlex.quote(sys.executable),
                                    helper=shlex.quote(str(HERE / 'github-app/agent-token.py'))))
            os.chmod(tmp, 0o700)
            os.replace(tmp, folder / name)
    except OSError as e:
        raise Unreadable("can't write #%s's gh and git shims in %s (%s)" % (n, folder, type(e).__name__))
    env = dict(os.environ)
    env['PATH'] = '%s%s%s' % (folder, os.pathsep, env.get('PATH', os.defpath))
    return env


def profile_env(profile, base=None):
    if profile is None:
        return base
    try:
        variable, folder = home_settings.expand_profile(profile, base)
    except home_settings.Unreadable as e:
        raise Unreadable(str(e))
    env = dict(os.environ if base is None else base)
    env[variable] = folder
    return env


def limit(deadline):
    return TIMEOUT if deadline is None else max(1, min(TIMEOUT, deadline - time.monotonic()))


def call(host, command, given, deadline=None):
    """The driver's run id, or Outcome on a refusal or any answer that isn't exactly v1's."""
    TIMEOUT = limit(deadline)
    try:
        r = subprocess.run([str(driver(host)), command], input=json.dumps(given), capture_output=True, text=True,
                           timeout=TIMEOUT, env=DRIVER_ENV)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Outcome('unknown: the %s driver did not answer %s (%s); a run may exist, so reconcile before any '
                      'retry' % (host, command, type(e).__name__))
    answer = strict(r.stdout)
    if r.returncode == 1 and isinstance(answer, dict) and set(answer) == {'error', 'next'} \
            and all(isinstance(v, str) and 0 < len(v) <= 300 and '\n' not in v for v in answer.values()):
        raise Refused(answer['error'], answer['next'])
    if r.returncode != 0 or not isinstance(answer, dict) or set(answer) != ANSWERS[command] \
            or not isinstance(answer['run'], str) or not RUN.fullmatch(answer['run']) \
            or any(answer[k] is not True for k in ANSWERS[command] - {'run'}) \
            or (command != 'start' and answer['run'] != given['run']):
        raise Outcome('unknown: the %s driver answered no run; a run may exist, so reconcile before any retry' % host)
    return answer['run']


def tried(host, command, given, spill=False, deadline=None):
    """call(), with a refused start or wake tried twice more after BACKOFF (#1446)."""
    waits = BACKOFF if command in RETRIED else ()
    for i, wait in enumerate(waits):
        try:
            return call(host, command, given, deadline)
        except Refused as refusal:
            if cant_set(given, refusal):
                raise
            if i == 0 and spill and full(refusal):
                raise Full(host, refusal)
            time.sleep(wait)
    try:
        return call(host, command, given, deadline)
    except Refused as refusal:
        if not waits and spill and full(refusal):
            raise Full(host, refusal)
        raise


def cant_set(given, refusal):
    return 'effort' in given and refusal.next == EFFORT_NEXT


def full(refusal):
    return refusal.next == FULL


def fleet():
    """The fleet agent's harness, model and skills for its status note, or None, with a warning on stderr, when
    any is unset: then only the fleet note is skipped (the J87 planner's ruling; requiring them waits for 0.1.1)."""
    values = [os.environ.get(name, '') for name in FLEET]
    missing = [name for name, value in zip(FLEET, values) if not value]
    if missing:
        print('host.py: warning: %s unset, so the fleet status note was not written' % ', '.join(missing),
              file=sys.stderr)
        return None
    return values


def reports(repo, n):
    stopped, comments = stops(repo, n)
    return stopped is not None, comments


def stops(repo, n):
    authors = post.authors(repo)
    items = post.thread(repo, int(n))
    if items is None:
        raise post.Stop('#%s could not be read' % n)
    ours = [c for c in items if post.ours(c, authors) and isinstance(c.get('body'), str)]
    notes = [f for f in (status.parse(c['body']) for c in sorted(ours, key=lambda c: c.get('id', 0)))
             if f and f['agent'] == 'fleet']
    stopped = next((r for r in REASONS if notes and notes[-1]['state'] == 'stopped (%s)' % r), None)
    return stopped, [c for c in ours if c['body'].split('\n', 1)[0] in REASONS.values()]


def note(repo, n, state, step, reason=FAILED):
    identity = fleet()
    if identity is None:
        return
    harness, model, skills = identity
    why = ['--why', reason] if state == 'stopped' else []
    r = subprocess.run([sys.executable, '-I', str(HERE / 'status.py'), 'write', '--repo', repo, '--ticket', n,
                        '--agent', 'fleet', '--state', state, *why, '--harness', harness, '--model', model,
                        '--skills', skills, '--step', step], capture_output=True, text=True, timeout=TIMEOUT)
    if r.returncode != 0:
        raise post.Stop('the fleet note was not written: %s' % (r.stderr.strip() or 'status.py exit %d' % r.returncode))


def logged(repo, n, host, command, refusal):
    """Append the driver's raw refusal to the owner-only log beside the runs file; its entry's time, or None."""
    stamp = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
    entry = {'time': stamp, 'repo': repo, 'ticket': int(n), 'host': host, 'command': command, 'exit': 1,
             'error': refusal.error, 'next': refusal.next}
    try:
        fd = os.open(str(runs_path().with_name(LOG)), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.fchmod(fd, 0o600)
            os.write(fd, (json.dumps(entry, sort_keys=True) + '\n').encode())
        finally:
            os.close(fd)
    except (OSError, Unreadable):
        return None
    return stamp


def role(skill):
    return ROLES.get(skill, ('builder', 'ticket', 'builder'))


def where(n, entry):
    return ("the fleet's owner can read them in the private driver log, `%s` beside `LAUNCH_FLEET_RUNS`, entry "
            "%s for #%s." % (LOG, entry, n)) if entry else \
        "they could not be saved to the fleet owner's private driver log, so run the driver by hand to read them."


def report(repo, n, host, command, entry, skill='build-ticket', effort=None):
    agent, item, named = role(skill)
    reason = CANT if effort else FAILED
    stopped, comments = stops(repo, n)
    failed = [] if entry is not None else ['the driver log %s could not be written' % LOG]
    if stopped != reason:
        try:
            note(repo, n, 'stopped', "the %s driver can't run %s at %s effort; nothing was started" % (host, *effort)
                 if effort else "the %s driver refused this %s's %s 3 times; the reason is in a comment here"
                 % (host, named, command), reason)
        except Exception as e:
            failed.append(why(e))
    if not any(c['body'].split('\n', 1)[0] == REASONS[reason] for c in comments):
        if effort:
            said = (" (exit 1: refused, with driver v1's effort refusal). Its own words are kept off this public "
                    "%s: %s" % (item, where(n, entry))) if entry is not False else \
                " (its version leaves effort out of what it can do)."
            body = ("%s\n\nThe %s driver can't run %s at %s effort, so this %s's %s was not started%s Nothing "
                    "starts it without that effort: remove the Effort for this role in the Models table to run it "
                    "at the host's default, or give the role a Roster entry whose driver can set it."
                    % (CANT_MARK, host, effort[0], effort[1], item, agent, said))
        else:
            body = ("%s\n\nThe %s driver refused to %s this %s's %s 3 times (exit 1: refused). Its own words are "
                    "kept off this public %s: %s" % (MARK, host, command, item, agent, item, where(n, entry)))
        try:
            post.comment(repo, int(n), body)
        except Exception as e:
            failed.append(why(e))
    if failed:
        raise post.Stop('; '.join(failed))


def clear(repo, n, host, done, skill='build-ticket'):
    """After a success: mark #N's failure comments cleared and follow a stopped fleet note with a done one.

    Each write is tried even when another failed, as report()'s are; post.Stop names every failure."""
    stopped, comments = reports(repo, n)
    failed = []
    for c in comments:
        first, rest = (c['body'].split('\n', 1) + [''])[:2]
        try:
            post.edit(repo, c['id'], first + CLEARED + ('\n' + rest if '\n' in c['body'] else '')
                      + '\n\nCleared: the %s driver %s it later.' % (host, done))
        except Exception as e:
            failed.append(why(e))
    if stopped:
        try:
            note(repo, n, 'done', 'the %s driver %s this %s on a later try' % (host, done, role(skill)[2]))
        except Exception as e:
            failed.append(why(e))
    if failed:
        raise post.Stop('; '.join(failed))


def attempt(repo, n, host, command, given, spill=False, deadline=None):
    """tried(); after its last refusal, the Outcome line, with #N told (#1446). The driver's run id."""
    try:
        return tried(host, command, given, spill, deadline)
    except Full as stopped:
        logged(repo, n, host, command, stopped.refusal)
        raise
    except Refused as refusal:
        if cant_set(given, refusal):
            told(repo, n, host, given, logged(repo, n, host, command, refusal))
        next_text = public(refusal.next)
        why_usage = ' (usage limit)' if USAGE_LIMIT.search(refusal.error) and not USAGE_LIMIT.search(next_text) else ''
        line = "stopped (%s): the %s driver refused #%s's %s 3 times%s; next: %s" % (
            FAILED, host, n, command, why_usage, next_text)
        try:
            report(repo, n, host, command, logged(repo, n, host, command, refusal), given.get('skill', 'build-ticket'))
        except Exception as e:  # nothing started: the next refusal writes what is missing
            line += "; unknown: the ticket's report is incomplete (%s)" % why(e)
        raise Outcome(line)


def told(repo, n, host, given, entry):
    line = "stopped (%s): the %s driver can't run %s at %s effort" % (CANT, host, given['harness'], given['effort'])
    try:
        report(repo, n, host, 'start', entry, given['skill'], (given['harness'], given['effort']))
    except Exception as e:
        line += "; unknown: the ticket's report is incomplete (%s)" % why(e)
    raise Outcome(line)


def cleared(repo, n, host, done, skill='build-ticket'):
    """clear() after a success is saved: an `unknown: ...` line when it could not, or None."""
    try:
        clear(repo, n, host, done, skill)
    except Exception as e:  # the run is saved: any failure here only delays the clearing
        return 'unknown: the failure report on #%s was not cleared (%s); the next success clears it' % (n, why(e))
    return None


def why(e):
    """A GitHub step's failure, for a line: its reason without post.py's outcome word, or only the error's kind."""
    return re.sub(r'^(?:unknown|refused): ', '', str(e)) if isinstance(e, post.Stop) else type(e).__name__


def runs_path():
    path = os.environ.get('LAUNCH_FLEET_RUNS', '')
    if not path or not os.path.isabs(path):
        raise Unreadable('set LAUNCH_FLEET_RUNS to an absolute private JSON file, outside the checkout')
    return Path(path)


def load(repo):
    path = runs_path()
    try:
        value = strict(path.read_text())
    except FileNotFoundError:
        return {'repo': repo, 'runs': {}}
    except (OSError, UnicodeDecodeError) as e:
        raise Unreadable('%s is unreadable: %s' % (path, e))
    if not (isinstance(value, dict) and set(value) == {'repo', 'runs'} and value['repo'] == repo
            and isinstance(value['runs'], dict)
            and all(TICKET.fullmatch(k) and isinstance(v, dict)
                    and {'host', 'run'} <= set(v) <= {'host', 'profile', 'role', 'run', 'settings', 'stopped'}
                    and v.get('stopped', True) is True
                    and v.get('role', 'builder') in ROSTER_ROLES
                    and ('settings' not in v or (type(v['settings']) is int and v['settings'] >= 1))
                    and ('profile' not in v or home_settings.validate_profile(v['profile']))
                    and isinstance(v['host'], str) and NAME.fullmatch(v['host'])
                    and isinstance(v['run'], str) and RUN.fullmatch(v['run']) for k, v in value['runs'].items())):
        raise Unreadable('%s is not a runs file for %s' % (path, repo))
    return value


def requesters_path():
    return Path(str(runs_path()) + '.requesters')


def requesters(repo):
    path = requesters_path()
    try:
        value = strict(path.read_text())
    except FileNotFoundError:
        return {'repo': repo, 'requesters': {}}
    except (OSError, UnicodeDecodeError) as e:
        raise Unreadable('%s is unreadable: %s' % (path, e))
    if not (isinstance(value, dict) and set(value) == {'repo', 'requesters'} and value['repo'] == repo
            and isinstance(value['requesters'], dict)
            and all(TICKET.fullmatch(k) and isinstance(v, dict) and set(v) == {'host', 'requester', 'run'}
                    and v['requester'] in ['%s-%s' % (label, k) for label in NO_ROSTER_REQUESTERS.values()]
                    and isinstance(v['host'], str) and NAME.fullmatch(v['host'])
                    and isinstance(v['run'], str) and RUN.fullmatch(v['run'])
                    for k, v in value['requesters'].items())):
        raise Unreadable('%s is not a requesters file for %s' % (path, repo))
    return value


def save(path, value):
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.runs-')
    with os.fdopen(fd, 'w') as f:
        json.dump(value, f, sort_keys=True)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def ready(repo):
    """Before a driver runs: the runs file's folder is writable and its lock opens, so a start can be saved."""
    path = runs_path()
    if not (path.parent.is_dir() and os.access(path.parent, os.W_OK | os.X_OK)):
        raise Unreadable('%s is not a writable folder: create it, owner-only, before a start' % path.parent)
    try:
        with open(str(path) + '.lock', 'a'):
            pass
    except OSError as e:
        raise Unreadable('the lock beside %s does not open: %s' % (path, e))
    load(repo)


def record(repo, change, label=None):
    """Under the runs file's lock, re-read it, apply change(runs) and save it owner-only, read back.

    False when the save or its read-back failed. Starts at once each keep their run."""
    path = runs_path()
    try:
        with open(str(path) + '.lock', 'a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            value = load(repo)
            change(value['runs'])
            side = requesters(repo) if label else None
            if label and label(side['requesters']):
                save(requesters_path(), side)
            save(path, value)
            return load(repo) == value and (side is None or requesters(repo) == side)
    except (OSError, Unreadable):
        return False


def main(argv):
    global DRIVER_ENV
    DRIVER_ENV = None
    if configured():
        os.environ.pop(LEGACY_KEY, None)
    kind = argv[0] if argv else ''
    if kind == 'which' and len(argv) == 1:
        print('host: %s' % ', '.join(chosen() or ['none']))
        return 0
    if kind == 'roster' and len(argv) == 1:
        text = setting_text(FLEET_SETTINGS)
        print(WHICH_ROSTER if text is not None and roster(text) is not None else 'roster: none')
        return 0
    row = None
    if kind == 'start' and len(argv) in (7, 8) and argv[-2] == '--row':
        argv, row = argv[:-2], argv[-1]
    shapes = {'start': (5, 6), 'wake': (3,), 'stop': (3,)}
    skill = argv[5] if kind == 'start' and len(argv) == 6 else 'build-ticket'
    if (len(argv) not in shapes.get(kind, ()) or not REPO.fullmatch(argv[1]) or not TICKET.fullmatch(argv[2])
            or not NAME.fullmatch(skill) or len(skill) > 60 or (row is not None and not valid_row(row))):
        raise Unreadable('usage: which | roster | start OWNER/NAME N HARNESS MODEL [SKILL] [--row ROW] | '
                         'wake OWNER/NAME N | stop OWNER/NAME N')
    repo, n = argv[1], argv[2]
    run = load(repo)['runs'].get(n)
    taking = picked = picks = effort = chosen_settings = profile = settings_version = None
    start_harness, start_model = (argv[3], argv[4]) if kind == 'start' else (None, None)
    if kind == 'start':
        chosen_settings = settings_start(skill, row)
        if chosen_settings is not None:
            start_harness = chosen_settings['driver_harness']
            start_model = chosen_settings['model']
            effort = chosen_settings['effort']
            profile = chosen_settings['profile']
            settings_version = chosen_settings['version']
            if profile is not None:
                profile_env(profile)
        text = setting_text(FLEET_SETTINGS)
        entries = roster(text) if text is not None else None
        if entries is not None:
            if chosen_settings is not None:
                taking = SKILL_ROLES.get(skill)
                if taking is None:
                    raise Outcome('refused: the Roster gives no role to the %s skill' % skill)
                picks = roster_picks(entries, repo, int(n), taking, {'provider': chosen_settings['harness'],
                                                                     'model': start_model, 'model_name': start_model})
                picked = picks[0]
            else:
                taking, picks, effort = roster_start_picks(text, entries, repo, n, argv[3], argv[4], skill, row)
                picked = picks[0]
    elif run:
        taking = run.get('role')
    if kind == 'start':
        requester = '%s-%s' % (taking or NO_ROSTER_REQUESTERS.get(skill, 'builder'), n)
    else:
        saved = requesters(repo)['requesters'].get(n)
        same = run and saved and [saved['host'], saved['run']] == [run['host'], run['run']]
        requester = saved['requester'] if same else '%s-%s' % (taking or 'builder', n)
    if configured() and kind != 'start':
        DRIVER_ENV = builder_env(repo, n, requester)
    live = 'refused: #%s already has a run on %s; wake or stop it instead'
    if kind == 'start':
        hosts = [entry['driver'] for entry in picks] if picks else chosen()
        if hosts is None:
            raise Outcome('refused: no host is chosen in %s' % SETTING)
        for host in hosts:
            driver(host)
        ready(repo)
        if run and not run.get('stopped'):
            raise Outcome(live % (n, run['host']))
        given = dict({'repository': repo, 'ticket': int(n), 'skill': skill, 'harness': start_harness,
                      'model': start_model}, **({'effort': effort} if effort else {}))
        given.update(quota_start(repo, n, skill, row, given))
        started, deadline, prepared = time.monotonic(), None, False
        for i, host in enumerate(hosts):
            if deadline is not None and time.monotonic() >= deadline:
                raise Outcome(LATE % (', '.join(hosts[:i]), BUDGET, host))
            sent = dict(given, harness='agy') if host == 'local' and given['harness'] == 'antigravity' else given
            if effort and 'effort' not in can(host):
                told(repo, n, host, sent, False)
            if not prepared:
                if configured():
                    DRIVER_ENV = builder_env(repo, n, requester)
                if profile is not None:
                    DRIVER_ENV = profile_env(profile, DRIVER_ENV)
                token_step(repo, n, requester)
                prepared = True
            try:
                new = attempt(repo, n, host, 'start', sent, True, deadline)
                if picks:
                    picked = picks[i]
                break
            except Full:
                deadline = started + BUDGET
                continue
        else:
            raise Outcome((ROSTER_FULL % taking) if picks else (WAITS % ', '.join(hosts)))

        def add(runs):
            if runs.get(n) != run:  # another start saved a run for #N meanwhile
                raise Outcome('unknown: #%s got a second run, %s on %s; stop one of them' % (n, new, host))
            entry = dict({'host': host, 'run': new}, **({'role': taking} if picked else {}))
            if settings_version is not None:
                entry['settings'] = settings_version
            if profile is not None:
                entry['profile'] = profile
            runs[n] = entry

        def label(saved):
            old = saved.pop(n, None)
            if requester != 'builder-%s' % n and not picked:
                saved[n] = {'host': host, 'requester': requester, 'run': new}
            return saved.get(n) != old
        if not record(repo, add, label):
            raise Outcome('unknown: #%s started on %s but its run was not saved; save run %s on host %s for #%s '
                          'privately before anything else' % (n, host, new, host, n))
        print('started #%s on %s%s' % (n, host, ' as %s, %s' % (
            picked['note']['harness'], picked['note']['model'][:-len('default effort')] + effort + ' effort'
            if effort else picked['note']['model']) if picked else ''))
        if settings_version is not None:
            print('settings: v%d' % settings_version)
        unclear = cleared(repo, n, host, 'started', skill)
        if unclear:
            print(unclear)
        return 0
    if not run:
        raise Outcome('no run: #%s was not started through a driver' % n)
    unclear = None
    if kind == 'wake':
        if run.get('profile') is not None:
            DRIVER_ENV = profile_env(run['profile'], DRIVER_ENV)
        token_step(repo, n, requester)
        attempt(repo, n, run['host'], kind, {'run': run['run']})
        unclear = cleared(repo, n, run['host'], 'woke')
    else:
        call(run['host'], kind, {'run': run['run']})
    if kind == 'stop' and not run.get('stopped'):
        def stopped(runs):
            if runs.get(n, {}).get('run') == run['run']:
                runs[n]['stopped'] = True
        if not record(repo, stopped):
            raise Outcome('unknown: #%s stopped on %s but that was not saved' % (n, run['host']))
    print('%s #%s on %s' % ({'wake': 'woke', 'stop': 'stopped'}[kind], n, run['host']))
    if unclear:
        print(unclear)
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main(sys.argv[1:]))
    except Outcome as e:
        print(e)
        sys.exit(1)
    except Unreadable as e:
        print('host.py: %s' % e, file=sys.stderr)
        sys.exit(2)
