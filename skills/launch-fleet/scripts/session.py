#!/usr/bin/env python3
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import signal
import shutil
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unicodedata

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
_checks_spec = importlib.util.spec_from_file_location('launch_fleet_checks', HERE / 'checks.py')
checks = importlib.util.module_from_spec(_checks_spec)
_checks_spec.loader.exec_module(checks)
ISO_TIME = checks.ISO_TIME
GH_CLI_ZERO_TIME = checks.GH_CLI_ZERO_TIME
ACTION_JOB = checks.ACTION_JOB
check_kind = checks.check_kind
check_completed = checks.check_completed
iso_stamp = checks.iso_stamp
action_job_id = checks.action_job_id
group_checks = checks.group_checks
latest_check = checks.latest_check
REPO = re.compile(r'[A-Za-z0-9-]+/[A-Za-z0-9_.-]+')
NUMBER = re.compile(r'[1-9][0-9]{0,8}')
WORD = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,119}')
START = re.compile(r'start #([1-9][0-9]*): ')
CHECKED = re.compile(r'check start #([1-9][0-9]*): thread run:\1, branch ([^ ,;]+)')
REVIEW = re.compile(r'review (?:([A-Za-z0-9-]+/[A-Za-z0-9_.-]+))?#([1-9][0-9]*) for #([1-9][0-9]*) at '
                    r'([0-9a-f]{40}): (?:first review|a fresh reviewer)(?: \(retry after .*\))?')
RECHECK = re.compile(r're-check (?:([A-Za-z0-9-]+/[A-Za-z0-9_.-]+))?#([1-9][0-9]*) for #([1-9][0-9]*) at '
                     r'([0-9a-f]{40}): .+')
MERGE = re.compile(
    r'merge #([1-9][0-9]*) for #([1-9][0-9]*) at ([0-9a-f]{40}): '
    r'(APPROVE and CI green|exact-head queue receipt; run merge\.py merge to read the drop, skipping merge\.py admit)'
)
LEFT = re.compile(r'archive #([1-9][0-9]*): ')
FINISHED = re.compile(r'(?:spec done|close spec) #([1-9][0-9]*): ')
LANDED = re.compile(r'merged ([0-9a-f]{40})\b')
PLAN_APPROVAL = ('**Machine plan approval, ', '**Plan graph approved by')
SPEC_DIGEST = re.compile(r'spec #([1-9][0-9]*) body sha256 ([0-9a-f]{64})')
HUMAN_FINGERPRINT = re.compile(r'\s*Fingerprint:\s*`?([0-9a-f]{64})`?\s*')
ASSIGNED = ('launch-fleet: review started ', 'launch-fleet: re-check sent ')
BUILT = ('launch-fleet: starting', 'launch-fleet: started', 'launch-fleet: start checked, branch ')
STARTED = ('launch-fleet: starting', 'launch-fleet: started')
STOPPED_START = ('launch-fleet: start refused:', 'launch-fleet: start withdrawn', 'launch-fleet: start failed',
                 'launch-fleet: old builder archived')
DRIVERS = {
    'claude code': 'claude', 'claude-code': 'claude', 'claude': 'claude',
    'codex': 'codex', 'openai codex': 'codex',
    'google antigravity': 'gemini', 'antigravity': 'gemini', 'gemini': 'gemini',
}
OTHER = {'claude': 'codex', 'codex': 'claude'}
PROVIDERS = {'claude-code': 'claude', 'codex': 'codex', 'antigravity': 'gemini'}
REVIEW_HARNESSES = ('claude', 'codex', 'gemini')


def cli_harness(harness, host_name=None):
    if harness == 'gemini':
        return 'agy' if host_name == 'local' else 'antigravity'
    return harness


def driver(harness):
    return DRIVERS.get(harness.strip().lower()) if isinstance(harness, str) else None
REVIEWS = {'claude': 'review_of_claude_built', 'codex': 'review_of_gpt_built', 'gemini': 'review_of_gemini_built'}
WORKERS = ('Builder', 'Small builder', 'Fixer', 'Reviewer')
FLAGS = re.compile(r'--provider (\S+) --model (\S+) --reasoning-level \S+')
PR = re.compile(r'https://github\.com/([A-Za-z0-9-]+/[A-Za-z0-9_.-]+)/pull/([1-9][0-9]*)')
STATE = Path.home() / '.local/state/openwiz-heartbeat'
TIMEOUT = 1000
VERDICT = re.compile(r'VERDICT: (APPROVE|CHANGES) at ([0-9a-f]{40})')
FAMILY = re.compile(r'Driver review: (other-family|same-family)')
USAGE_LIMIT = re.compile(r'\busage limit\b', re.I)
SETTINGS_VERSION = re.compile(r'settings: v([1-9][0-9]*)')


def settings_version(text):
    found = [m[0] for line in (text or '').splitlines()[1:] for m in [SETTINGS_VERSION.fullmatch(line)] if m]
    return found[0] if len(found) == 1 else None


GREEN = ('SUCCESS', 'NEUTRAL', 'SKIPPED')
RUNS = ('queued', 'in_progress', 'waiting', 'pending', 'requested')
BACKOFF = 'fleet.sh: backing off:'
ANSI = re.compile(r'\x1b(?:\[[0-?]*[ -/]*[@-~]|][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])')
SECRET = re.compile(r'(?:gh[pousr]_[A-Za-z0-9_]+|github_pat_[A-Za-z0-9_]+)')


def backoff_reason(stderr):
    for line in (stderr or '').splitlines():
        stripped = line.lstrip()
        if not stripped.startswith(BACKOFF):
            continue
        raw = SECRET.sub('<redacted>', ANSI.sub('', stripped[len(BACKOFF):]))
        safe = ''.join(' ' if unicodedata.category(ch)[0] == 'C' or ch in '\u2028\u2029' else ch for ch in raw)
        return ' '.join(safe.split())[:240].rstrip()
    return None


def check_running(c):
    kind = check_kind(c)
    if kind == 'CheckRun':
        return not check_completed(c)
    if kind == 'StatusContext':
        return c.get('state') in ('PENDING', 'EXPECTED')
    return c.get('status', 'COMPLETED') != 'COMPLETED' or c.get('state') in ('PENDING', 'EXPECTED')


def check_green(c):
    kind = check_kind(c)
    if kind == 'CheckRun':
        return check_completed(c) and c.get('conclusion') in GREEN
    if kind == 'StatusContext':
        return c.get('state') in GREEN
    done = c.get('conclusion') if 'conclusion' in c else c.get('state')
    return c.get('status', 'COMPLETED') == 'COMPLETED' and done in GREEN


def sibling(name):
    spec = importlib.util.spec_from_file_location('session_' + name, HERE / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


post, status, host, card = sibling('post'), sibling('status'), sibling('host'), sibling('card')
HOSTS_WAIT = re.compile(r'waits: every host is full \([a-z0-9]+(?:-[a-z0-9]+)*(?:, [a-z0-9]+(?:-[a-z0-9]+)*)*\); '
                        r'the start is tried again on the next wake')
ROSTER_WAIT = re.compile(r'roster: every entry for the (%s) role is full; the start waits'
                         % '|'.join(host.ROSTER_ROLES))


def capacity_wait(r):
    if r.returncode != 1:
        return False
    line = r.stdout.strip().split('\n')[0]
    return bool(HOSTS_WAIT.fullmatch(line) or ROSTER_WAIT.fullmatch(line))


class Refused(Exception):
    pass


class Unreadable(Exception):
    pass


class NeedsYou(Exception):
    pass


class Done(Exception):
    pass


def run(argv, env=None):
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=TIMEOUT, stdin=subprocess.DEVNULL, env=env)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Unreadable('%s did not run (%s)' % (Path(argv[2] if argv[0] == sys.executable else argv[0]).name,
                                                  type(e).__name__))
    return r


def script(name, *args):
    return run([sys.executable, '-I', str(HERE / name), *map(str, args)])


@contextmanager
def lock(repo, spec):
    key = hashlib.sha256(('%s#%s' % (repo.lower(), spec)).encode()).hexdigest()[:20]
    folder = STATE / ('openwiz-heartbeat-' + key)
    for _ in range(10):
        made = False
        try:
            STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
            folder.mkdir(mode=0o700)
            made = True
        except FileExistsError:
            pass
        except OSError as e:
            raise Unreadable("can't make the lock folder (%s)" % type(e).__name__)
        try:
            fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
        except FileNotFoundError:
            continue
        except OSError as e:
            raise Unreadable("can't open the lock folder (%s)" % type(e).__name__)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Refused('a session or heartbeat tick already runs spec #%s' % spec) from None
            try:
                current = os.path.samestat(os.fstat(fd), folder.stat())
            except FileNotFoundError:
                current = False
            if not current:
                continue
            try:
                yield
            finally:
                if made:
                    try:
                        folder.rmdir()
                    except OSError:
                        pass
            return
        finally:
            os.close(fd)
    raise Refused('the lock folder of spec #%s kept changing' % spec)


def stamp(text):
    try:
        return datetime.strptime(text or '', '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        raise Unreadable('a record has no readable time')


def comment_order(comment):
    try:
        created = stamp(comment.get('created_at'))
        updated = stamp(comment.get('updated_at'))
    except (TypeError, Unreadable):
        return None, None
    if updated < created:
        return None, None
    number = comment['id']
    return (created, number), (updated, number if updated == created else None)


def precedes(earlier, later):
    if earlier is None or later is None:
        return False
    first_time, first_id = earlier
    last_time, last_id = later
    return first_time < last_time or (
        first_time == last_time and first_id is not None and last_id is not None and first_id < last_id)


def first(comment):
    return comment['body'].split('\n')[0]


class Session:
    def __init__(self, args, command):
        self.a, self.command = args, command
        self.repo, self.spec = args.repo, args.spec
        self.live = {}
        self.prs = {}
        self.acted = set()
        self.withdrawn = {}
        self.pending = []
        self.tick_no = 0
        self.authors = None
        self.queued = {}
        self.landed = []
        self.held = set()
        self.again = False
        self.ci = None
        self.shut = set()
        self.next_ci = 0
        self.reconciled = []
        self.watch = {}
        self.build = self.host = card.UNKNOWN
        self.shown = False
        self.counts = {'started': 0, 'reviewed': 0}
        self.carded, self.readied = set(), set()

    def presence(self):
        try:
            text = self.fleet()
            self.build, self.host = card.version(), card.driver_name(text)
            said = card.line(self.build, self.repo, self.spec, self.host, *card.harnesses(text))
        except Exception:
            said = card.line(self.build, self.repo, self.spec, self.host, card.UNKNOWN, card.UNKNOWN)
        self.shown = True
        return said

    def closing(self):
        return card.closing(self.build, self.counts['started'], self.counts['reviewed'], len(self.landed))

    def run_card(self, p, n, merged=None):
        if merged is None and self.a.no_merge:
            merged = 'left'
        if merged not in (None, 'left'):
            self.carded.add(p)
        try:
            said = card.post_card(self.repo, p, n, self.spec, self.build, self.host, merged)
        except card.Stop as e:
            said = 'not written: %s' % e
        except Exception as e:
            said = 'not written (%s)' % type(e).__name__
        if not said.startswith(('none', 'unchanged')):
            print('OpenWiz run card: #%s %s' % (p, said), flush=True)

    def valid_repo(self, repo):
        return not repo or (bool(REPO.fullmatch(repo)) and repo.split('/')[1] not in ('.', '..'))

    def pr_key(self, url):
        found = PR.fullmatch(url or '')
        return found[2] if found and found[1].lower() == self.repo.lower() else None

    def thread(self, number):
        if self.authors is None:
            try:
                self.authors = post.authors(self.repo)
            except post.Stop as e:
                raise Unreadable(str(e))
        items = post.thread(self.repo, number)
        if items is None:
            raise Unreadable('#%s could not be read' % number)
        return [c for c in items if post.ours(c, self.authors) and isinstance(c.get('body'), str)]

    def due(self):
        r = run(['sh', str(HERE / 'fleet.sh'), 'spec', self.spec])
        reason = backoff_reason(r.stderr)
        if reason is not None:
            raise NeedsYou('fleet.sh spec %s backed off%s' % (self.spec, ': ' + reason if reason else ''))
        if r.returncode:
            raise Unreadable('fleet.sh spec %s failed (exit %d)' % (self.spec, r.returncode))
        return [line for line in r.stdout.splitlines() if line.strip()]

    def tickets(self):
        pages = post.read_json('api', '--paginate', '--slurp',
                               'repos/%s/issues/%s/sub_issues?per_page=100' % (self.repo, self.spec))
        if not isinstance(pages, list) or not all(isinstance(p, list) for p in pages):
            raise Unreadable("spec #%s's tickets could not be read" % self.spec)
        items = [i for p in pages for i in p]
        if not all(isinstance(i, dict) and isinstance(i.get('number'), int) for i in items):
            raise Unreadable("spec #%s's tickets could not be read" % self.spec)
        return items

    def closed(self):
        items = self.tickets()
        return bool(items) and all(i.get('state') == 'closed' for i in items)

    def notes(self, agent, number, since):
        found = [f for f in (status.parse(c['body']) for c in self.thread(number)) if f and f['agent'] == agent]
        return [f for f in found if stamp(f['time']) >= since]

    def ended(self, agent, target, since, number):
        watched = self.watch.get((agent, target))
        if watched is not None:
            found = [status.parse(c['body']) for c in self.thread(number) if c['id'] == watched]
            note = found[0] if found and found[0] and found[0]['agent'] == agent else None
            if not note or note['state'] == 'working':
                return False
            key = self.pr_key(note.get('pr', ''))
            if key:
                self.prs[key] = number
            self.watch.pop((agent, target), None)
            return True
        notes = self.notes(agent, number, since)
        if not notes or notes[-1]['state'] == 'working':
            return False
        key = self.pr_key(notes[-1].get('pr', ''))
        if key:
            self.prs[key] = number
        return True

    def release(self, number, pr=None):
        self.live.pop(('builder', number), None)
        if pr is not None:
            self.live.pop(('reviewer', pr), None)
        else:
            for key in [k for k, (_, n) in self.live.items() if k[0] == 'reviewer' and n == number]:
                del self.live[key]

    def reap(self, agent=None):
        done = [key for key, (since, number) in sorted(self.live.items())
                if (agent is None or key[0] == agent) and self.ended(*key, since, number)]
        for key in done:
            _, number = self.live.pop(key)
            if key[0] == 'reviewer':
                self.run_card(key[1], number)
        return bool(done)

    def attempt_start(self, comments):
        ordered = sorted(comments, key=lambda c: c['id'])
        starts = [c for c in ordered if first(c).startswith(BUILT)]
        if not starts:
            return None
        latest = starts[-1]
        if any(c['id'] > latest['id'] and (first(c) == 'launch-fleet: archived'
                                           or first(c).startswith('launch-fleet: old builder archived'))
               for c in ordered):
            return None
        if first(latest).startswith('launch-fleet: start checked, branch '):
            earlier = [c for c in ordered if c['id'] < latest['id'] and first(c).startswith(STARTED)]
            if earlier and not any(earlier[-1]['id'] < c['id'] < latest['id']
                                   and first(c).startswith(STOPPED_START) for c in ordered):
                return earlier[-1]
        return latest

    def restore(self):
        for item in self.tickets():
            if item.get('state') == 'closed':
                continue
            n = str(item['number'])
            comments = self.thread(n)
            for f in (status.parse(c['body']) for c in comments):
                key = self.pr_key(f.get('pr', '')) if f and f['agent'] == 'builder' else None
                if key:
                    self.prs[key] = n
            started = self.attempt_start(comments)
            if started is not None:
                since = stamp(started.get('created_at'))
                notes = self.notes('builder', n, since)
                if not notes or notes[-1]['state'] == 'working':
                    self.live[('builder', n)] = (since, n)
        for p, n in sorted(self.prs.items()):
            comments = self.thread(p)
            assigned = [c for c in comments if first(c).startswith(ASSIGNED)]
            if assigned:
                since = stamp(max(assigned, key=lambda c: c['id']).get('created_at'))
                notes = self.notes('reviewer', n, since)
                if not notes or notes[-1]['state'] == 'working':
                    self.live[('reviewer', p)] = (since, n)

    def state(self, p):
        text = post.gh('pr', 'view', p, '--repo', self.repo, '--json', 'state,statusCheckRollup')
        try:
            pr = json.loads(text or '')
        except ValueError:
            raise Unreadable('pull request #%s could not be read' % p)
        if not isinstance(pr, dict):
            raise Unreadable('pull request #%s could not be read' % p)
        self.rollup = pr.get('statusCheckRollup') or []
        return pr.get('state')

    def checks_running(self):
        for p in sorted(self.prs):
            if self.state(p) != 'OPEN':
                continue
            if not self.rollup:
                return True
            groups = group_checks(self.rollup)
            if not groups:
                return True
            for group in groups.values():
                latest = latest_check(group)
                if check_running(latest) if latest is not None else any(check_running(c) for c in group):
                    return True
        return False

    def detached(self, label, name, *args):
        out, err = tempfile.TemporaryFile('w+'), tempfile.TemporaryFile('w+')
        try:
            child = subprocess.Popen([sys.executable, '-I', str(HERE / name), *map(str, args)], stdin=subprocess.DEVNULL,
                                     stdout=out, stderr=err, text=True, start_new_session=True)
        except OSError as e:
            raise Unreadable('%s did not run (%s)' % (name, type(e).__name__))
        self.pending.append(label)
        return label, child, out, err

    def answers(self, jobs):
        end = time.monotonic() + TIMEOUT
        while any(child.poll() is None for _, child, _, _ in jobs):
            if time.monotonic() > end:
                raise Unreadable('%s did not answer in %d seconds' % (', '.join(self.pending), TIMEOUT))
            time.sleep(0.05)
        results = []
        for label, child, out, err in jobs:
            out.seek(0)
            err.seek(0)
            results.append(SimpleNamespace(returncode=child.returncode, stdout=out.read(), stderr=err.read()))
            self.pending.remove(label)
        return results

    def claim(self, number, body, withdrawn, line=None):
        try:
            made = post.comment(self.repo, int(number), body)
        except post.Stop as e:
            raise NeedsYou('the claim on #%s was not written: %s' % (number, e))
        claim = made.split()[-1]
        r = run(['sh', str(HERE / 'fleet.sh'), 'claim', number, claim])
        reason = backoff_reason(r.stderr)
        if reason is not None:
            raise NeedsYou('fleet.sh claim #%s backed off%s%s'
                           % (number, ': ' + reason if reason else '', self.withdraw(number, claim, withdrawn)))
        reply = r.stdout.strip()
        if r.returncode:
            detail = (reply or r.stderr.strip()).split('\n')[0]
            raise Unreadable('fleet.sh claim #%s failed (exit %d)%s%s'
                             % (number, r.returncode, ': ' + detail if detail else '',
                                self.withdraw(number, claim, withdrawn)))
        if reply == 'go #%s' % number:
            return claim
        if not reply.startswith('withdraw #%s:' % number):
            detail = reply.split('\n')[0]
            raise Unreadable('fleet.sh claim #%s gave an unexpected answer%s%s'
                             % (number, ': ' + detail if detail else '', self.withdraw(number, claim, withdrawn)))
        self.edit(claim, withdrawn)
        if line is not None:
            self.withdrawn[line] = reply
        return None

    def withdraw(self, number, claim, body):
        try:
            self.edit(claim, body)
        except NeedsYou as e:
            return '; the claim on #%s was not withdrawn: %s' % (number, e)
        return ''

    def edit(self, claim, body):
        try:
            post.edit(self.repo, int(claim), body)
        except post.Stop as e:
            raise NeedsYou('comment %s was not edited to "%s": %s' % (claim, body.split('\n')[0], e))

    def refusal(self, claim, kind, number, r, usage_family=None):
        line = r.stdout.strip().split('\n')[0] or r.stderr.strip() or 'host.py exit %d' % r.returncode
        refused_start = r.returncode == 1 and (
            line.startswith('stopped (driver start failed)')
            or line.startswith('refused:')
            or line.startswith('Roster refused:')
        )
        if refused_start and usage_family and USAGE_LIMIT.search(line):
            self.edit(claim, kind % ('%s usage limit' % usage_family))
        elif r.returncode == 1 and line.startswith('stopped (driver start failed)'):
            self.edit(claim, kind % 'driver start failed')
        elif r.returncode == 1 and line.startswith("stopped (driver can't run)"):
            self.edit(claim, kind % "driver can't run")
        elif r.returncode == 1 and (line.startswith('refused:') or line.startswith('Roster refused:')):
            self.edit(claim, kind % 'the host refused it')
        return line if line.startswith('stopped') else '#%s did not start: %s' % (number, line)


    def builders(self):
        return sum(agent == 'builder' for agent, _ in self.live)

    def rostered(self):
        return script('host.py', 'roster').stdout.strip() != 'roster: none'

    def start(self, numbers, lines=None):
        started, stops = [], []
        row = ['--row', 'Builder'] if self.rostered() else []
        for batch in (numbers[:1], numbers[1:]):
            since = int(time.time())
            claims = []
            try:
                for n in batch:
                    c = self.claim(n, 'launch-fleet: starting', 'launch-fleet: start withdrawn',
                                   line=(lines or {}).get(n))
                    if c:
                        claims.append((n, c))
            except (NeedsYou, Unreadable) as e:
                left = ''.join(self.withdraw(n, c, 'launch-fleet: start withdrawn') for n, c in claims)
                if left:
                    raise type(e)(str(e) + left) from e
                raise
            jobs = [self.detached("#%s's start" % n, 'host.py', 'start', self.repo, n, self.a.harness, self.a.model,
                                  *row)
                    for n, _ in claims]
            waited = False
            for (n, claim), r in zip(claims, self.answers(jobs)):
                if capacity_wait(r):
                    self.edit(claim, 'launch-fleet: start withdrawn')
                    waited = True
                    self.again = True
                    continue
                if r.returncode:
                    stops.append(self.refusal(claim, 'launch-fleet: start refused: %s', n, r))
                    continue
                self.live[('builder', n)] = (since, n)
                ver = settings_version(r.stdout)
                self.edit(claim, 'launch-fleet: started' + ('\n' + ver if ver else ''))
                started.append(n)
            if stops:
                raise NeedsYou('; '.join(stops))
            if waited:
                break
        return started

    def checked(self, n, branch):
        records = [c for c in self.thread(n) if c['body'].split('\n')[0] == 'launch-fleet: started']
        if not records:
            raise NeedsYou('#%s has a branch but no started record to check' % n)
        latest = max(records, key=lambda c: c['id'])
        ver = settings_version(latest['body'])
        self.edit(latest['id'], 'launch-fleet: start checked, branch %s' % branch + ('\n' + ver if ver else ''))

    def built(self, n):
        notes = self.builder_notes(n)
        harnesses = {note['harness'] for note in notes}
        roster = self.roster_settings() if any(driver(h) is None for h in harnesses) else None
        families = set()
        for note in notes:
            family = driver(note['harness'])
            if family:
                families.add(family)
                continue
            matches = {harness for harness, _, _ in self.roster_builder_models(n, note, roster)}
            families.add(matches.pop() if len(matches) == 1 else None)
        if len(families) != 1 or None in families:
            raise NeedsYou("#%s's builder family is unknown or conflicting (%s), so its review waits"
                           % (n, ', '.join(sorted(harnesses)) or 'no builder status note'))
        return next(iter(families))

    def rule(self):
        r = script('ops-starts.py', 'flags', '--repo', self.repo)
        try:
            flags = json.loads(r.stdout) if r.returncode == 0 else None
        except ValueError:
            flags = None
        if not isinstance(flags, dict):
            raise NeedsYou('the models rule could not be read: %s'
                           % ((r.stderr.strip().split('\n') or [''])[-1] or 'ops-starts.py exit %d' % r.returncode))
        rows = {}
        for start, cell in flags.items():
            found = FLAGS.fullmatch(cell) if isinstance(cell, str) else None
            rows[start] = (PROVIDERS.get(found[1]), found[2]) if found else None
        return rows

    def review_choice(self, built):
        if built in OTHER:
            return self.rule().get(REVIEWS[built])
        r = script('ops-starts.py', 'flags', '--repo', self.repo, REVIEWS[built])
        if r.returncode == 1:
            return None
        if r.returncode != 0:
            raise NeedsYou('the models rule could not be read: %s'
                           % ((r.stderr.strip().split('\n') or [''])[-1] or 'ops-starts.py exit %d' % r.returncode))
        found = FLAGS.fullmatch(r.stdout.strip())
        return (PROVIDERS.get(found[1]), found[2]) if found else None

    def refused_families(self, p, head):
        comments = [c['body'] for c in sorted(self.thread(p), key=lambda c: c['id'])]
        return host.ops.refused_families_for_commit(comments, head)

    def review_order_choice(self, built, refused):
        argv = ['ops-starts.py', 'reviewer-order', '--repo', self.repo, '--built', built]
        for family in refused:
            argv.extend(['--refused', family])
        r = script(*argv)
        if r.returncode == 1:
            return None
        if r.returncode != 0:
            raise NeedsYou('the models rule could not be read: %s'
                           % ((r.stderr.strip().split('\n') or [''])[-1] or 'ops-starts.py exit %d' % r.returncode))
        lines = [line.strip() for line in r.stdout.splitlines() if line.strip()]
        found = FLAGS.fullmatch(lines[0]) if lines else None
        return (PROVIDERS.get(found[1]), found[2]) if found else None

    def other_family_ok(self, built, harness):
        return harness in REVIEW_HARNESSES and harness != built

    def roster_settings(self):
        try:
            text = host.setting_text(host.FLEET_SETTINGS)
            entries = host.roster(text) if text is not None else None
        except (host.Unreadable, host.Outcome) as e:
            raise NeedsYou(str(e)) from e
        return (text, entries) if entries else None

    def saved_run(self, number, role):
        if not os.environ.get('LAUNCH_FLEET_RUNS'):
            return None
        try:
            saved = host.load(self.repo)['runs'].get(str(number))
        except host.Unreadable as e:
            raise NeedsYou(str(e)) from e
        return saved if saved and saved.get('role') == role else None

    def roster_candidates(self, roster, number, skill, harness, model, row):
        if roster is None or row is None:
            return None, [], None
        text, entries = roster
        try:
            return host.roster_start_picks(text, entries, self.repo, number, harness, model, skill, row)
        except host.Outcome:
            return None, [], None

    def roster_assignment(self, roster, number, skill, harness, model, row):
        taking, picks, effort = self.roster_candidates(roster, number, skill, harness, model, row)
        if not picks:
            return None, None
        saved = self.saved_run(number, taking)
        if saved is not None:
            entry = next((item for item in picks if item['driver'] == saved['host']), None)
            return (entry, effort) if entry else (None, None)
        return picks[0], effort

    def roster_note_matches(self, note, entry, effort):
        if not entry or note['harness'] != entry['note']['harness']:
            return False
        default = entry['note']['model']
        return note['model'] == default or (
            effort is not None and note['model'] == default[:-len('default effort')] + effort + ' effort')

    def builder_notes(self, n):
        comments = sorted(self.thread(n), key=lambda c: c['id'])
        resets = re.compile(r'launch-fleet: (?:start (?:withdrawn|failed|refused|not tried)|archived)(?:$|[ :,])')
        checked = [comment_order(c)[0] for c in comments if first(c).startswith('launch-fleet: start checked, branch ')]
        reset_times = [comment_order(c)[1] for c in comments if resets.match(first(c))]
        pre_branch_resets = [r for r in reset_times if all(precedes(r, branch) for branch in checked)]
        notes = []
        for c in comments:
            f = status.parse(c['body'])
            if not (f and f['agent'] == 'builder'):
                continue
            if (f['state'] != 'done' and not f.get('pr')
                    and any(precedes(comment_order(c)[1], reset) for reset in pre_branch_resets)):
                continue
            notes.append(f)
        return notes

    def roster_builder_models(self, n, note, roster):
        if roster is None:
            return []
        matches = []
        for harness, _, model, row in self.identities(roster[0]):
            if harness is None or row not in WORKERS:
                continue
            cli = cli_harness(harness)
            entry, effort = self.roster_assignment(roster, n, 'build-ticket', cli, model, row)
            if self.roster_note_matches(note, entry, effort):
                matches.append((harness, model, row))
        return matches

    def driver_has_own_sandbox(self, host_name):
        if not (host_name and len(host_name) <= 40 and host.NAME.fullmatch(host_name)):
            return False
        try:
            return 'own-sandbox' in host.can(host_name)
        except host.Unreadable:
            return False

    def review_host_names(self, p, row, roster, picked):
        if roster is not None:
            _, entries, _ = (self.roster_candidates(roster, p, 'review-ticket', cli_harness(row[0]), row[1], picked)
                             if row else (None, [], None))
            return [entry['driver'] for entry in entries]
        r = script('host.py', 'which')
        out = r.stdout.strip() if r.returncode == 0 else ''
        if not out.startswith('host: ') or out == 'host: none':
            return []
        return [part.strip() for part in out[len('host: '):].split(',') if part.strip()]

    def review_host_name(self, p, row, roster, picked):
        names = self.review_host_names(p, row, roster, picked)
        return names[0] if names else ''

    def remote_review_host(self, p, row, roster, picked):
        return self.driver_has_own_sandbox(self.review_host_name(p, row, roster, picked))

    def review_row(self, built, choice, fallback_text=None):
        if choice is None or not self.other_family_ok(built, choice[0]):
            return None
        if fallback_text is not None:
            for harness, _, cli, row in self.identities(fallback_text):
                if (harness, cli) == choice and row and (
                        row.startswith('Reviewer fall-back ') or row in ('Reviewer', 'Builder')):
                    return row
            return None
        r = script('ops-starts.py', 'host', '--repo', self.repo, REVIEWS[built])
        parts = r.stdout.strip().split(' ', 2)
        return (parts[2] if r.returncode == 0 and len(parts) == 3
                and tuple(parts[:2]) == (cli_harness(choice[0]), choice[1]) else None)

    def reviewer(self, p, n, head=None):
        built = self.built(n)
        refused = self.refused_families(p, head) if head else ()
        row = self.review_order_choice(built, refused) if refused else self.review_choice(built)
        roster = self.roster_settings()
        if refused:
            if row is None:
                raise NeedsYou('the review of #%s waits: ops-starts: reviewer-order waits: '
                               'no independent-family reviewer available' % p)
            if not self.other_family_ok(built, row[0]):
                raise NeedsYou('the review of #%s waits: the models rule names no other-family reviewer' % p)
            picked = self.review_row(built, row, roster[0]) if roster is not None else None
            host_names = self.review_host_names(p, row, roster, picked)
            host_name = host_names[0] if host_names else ''
            remote = self.driver_has_own_sandbox(host_name)
            local_cli = cli_harness(row[0], host_name)
            start_cli = cli_harness(row[0], host_name if len(host_names) == 1 else None)
            local_other = bool(row[0] in REVIEW_HARNESSES and shutil.which(local_cli))
            if remote or local_other:
                if roster is None:
                    return start_cli, row[1], 'other-family', []
                if picked is None:
                    raise NeedsYou('the review of #%s waits: the models rule names no Models row for its %s reviewer'
                                   % (p, row[0]))
                return cli_harness(row[0]), row[1], 'other-family', ['--row', picked]
            raise NeedsYou("#%s's reviewer harness %s is not installed, so its review waits"
                           % (n, row[0] or 'other-family'))
        picked = self.review_row(built, row) if roster is not None else None
        host_names = self.review_host_names(p, row, roster, picked)
        host_name = host_names[0] if host_names else ''
        remote = self.driver_has_own_sandbox(host_name)
        local_cli = cli_harness(row[0], host_name) if row is not None else None
        start_cli = cli_harness(row[0], host_name if len(host_names) == 1 else None) if row is not None else None
        local_other = bool(
            (row is not None and self.other_family_ok(built, row[0]) and shutil.which(local_cli))
            or (built in OTHER and shutil.which('claude') and shutil.which('codex'))
        )
        if remote or local_other:
            if row is None:
                raise NeedsYou('the review of #%s waits: ops-starts: %s waits: no other-family choice'
                               % (p, REVIEWS[built]))
            if not self.other_family_ok(built, row[0]):
                raise NeedsYou('the review of #%s waits: the models rule names no other-family reviewer' % p)
            if roster is None:
                return start_cli, row[1], 'other-family', []
            if picked is None:
                raise NeedsYou('the review of #%s waits: the models rule names no Models row for its %s reviewer'
                               % (p, row[0]))
            return cli_harness(row[0]), row[1], 'other-family', ['--row', picked]
        if built not in OTHER:
            if row is None:
                raise NeedsYou('the review of #%s waits: ops-starts: %s waits: no other-family choice'
                               % (p, REVIEWS[built]))
            raise NeedsYou("#%s's reviewer harness %s is not installed, so its review waits"
                           % (n, row[0] or 'other-family'))
        if not shutil.which(built):
            raise NeedsYou("#%s's builder harness %s is not installed, so its review waits" % (n, built))
        model, picked = self.builder_model(p, n, built, roster)
        return built, model, 'same-family', ['--row', picked] if picked else []

    def builder_model(self, p, n, built, roster):
        notes = self.builder_notes(n)
        note = notes[-1] if notes else {'harness': '', 'model': '(none)'}
        recorded = note['model']
        if driver(note['harness']):
            matched = [(cli, row) for harness, names, cli, row in self.identities()
                       if harness == built and recorded in names]
        else:
            matched = [(cli, row) for harness, cli, row in self.roster_builder_models(n, note, roster)
                       if harness == built]
        models = {cli for cli, _ in matched}
        if len(models) != 1:
            raise NeedsYou("the review of #%s waits: the builder's recorded model %s is %s a %s model in the "
                           "models rule" % (p, recorded, 'not' if not models else 'more than', built))
        if roster is None:
            return models.pop(), None
        rows = [row for _, row in matched if row in WORKERS]
        if not rows:
            raise NeedsYou("the review of #%s waits: the builder's recorded model %s is on no builder, fixer or "
                           "reviewer row of the Models table" % (p, recorded))
        return models.pop(), rows[0]

    def reviewer_note_matches(self, p, n, note, built, selected, same, refused=()):
        if driver(note['harness']) is not None:
            return driver(note['harness']) == selected
        roster = self.roster_settings()
        if roster is None:
            return False
        if same:
            model, row = self.builder_model(p, n, built, roster)
        else:
            choice = self.review_order_choice(built, refused) if refused else self.review_choice(built)
            if not choice or choice[0] != selected:
                return False
            model, row = choice[1], self.review_row(built, choice, roster[0] if refused else None)
        entry, effort = self.roster_assignment(roster, p, 'review-ticket', cli_harness(selected), model, row)
        return self.roster_note_matches(note, entry, effort)

    def identities(self, text=None):
        found, section, setting = [], None, {}
        for row in (self.fleet() if text is None else text).splitlines() + ['## end']:
            if row.startswith('## '):
                if {'Harness', 'Model', 'Effort'} <= set(setting):
                    harness, model, effort = (setting[k] for k in ('Harness', 'Model', 'Effort'))
                    if harness[1] and model[1]:
                        found.append((PROVIDERS.get(harness[1]), {model[0], model[1], '%s %s' % (model[0], effort[0])},
                                      model[1], None))
                section, setting = row[3:], {}
                continue
            cells = [c.strip() for c in row.strip().strip('|').split('|')] if row.startswith('|') else []
            flags = FLAGS.search(cells[-1]) if cells else None
            if section == 'Models' and len(cells) == 5 and flags:
                found.append((PROVIDERS.get(flags[1]), {flags[2], cells[2], '%s %s' % (cells[2], cells[3])}, flags[2],
                              cells[0]))
            elif len(cells) == 3 and cells[0] in ('Harness', 'Model', 'Effort'):
                value = re.fullmatch(r'`--(?:provider|model|reasoning-level) (\S+)`', cells[2])
                setting[cells[0]] = (cells[1], value[1] if value else None)
        return found

    def approved_spec(self):
        approvals = [c for c in self.thread(self.spec) if c['body'].lstrip().startswith(PLAN_APPROVAL)]
        if not approvals or not all(type(c.get('id')) is int for c in approvals):
            raise NeedsYou('spec #%s has no readable plan approval to take the approved spec from' % self.spec)
        latest = max(approvals, key=lambda c: c['id'])
        digests = sorted({m[2] for m in map(SPEC_DIGEST.fullmatch, latest['body'].splitlines())
                          if m and m[1] == self.spec})
        if not digests and latest['body'].lstrip().startswith(PLAN_APPROVAL[1]):
            digests = self.fingerprinted_digest(latest)
        if len(digests) != 1:
            raise NeedsYou('the latest plan approval of spec #%s (comment %s) records %s spec #%s digest%s, so no '
                           'brief can carry its goal' % (self.spec, latest['id'], len(digests) or 'no', self.spec,
                                                         '' if len(digests) < 2 else 's'))
        issue = post.read_json('api', 'repos/%s/issues/%s' % (self.repo, self.spec))
        if not isinstance(issue, dict) or not isinstance(issue.get('body'), str):
            raise Unreadable("spec #%s's body could not be read" % self.spec)
        return issue['body'], digests[0]

    def fingerprinted_digest(self, approval):
        prints = {m[1] for m in map(HUMAN_FINGERPRINT.fullmatch, approval['body'].splitlines()) if m}
        if len(prints) != 1:
            return []
        revision = os.environ.get('LAUNCH_FLEET_REVISION') or str(HERE.parent.parent / 'to-tickets' / 'revision.sh')
        try:
            r = subprocess.run(['sh', revision, self.spec], capture_output=True, timeout=TIMEOUT,
                               stdin=subprocess.DEVNULL, env=dict(os.environ, GH_REPO=self.repo))
        except (OSError, subprocess.TimeoutExpired) as e:
            raise Unreadable("revision.sh could not print spec #%s's plan (%s)" % (self.spec, type(e).__name__))
        if r.returncode or not r.stdout:
            raise Unreadable("revision.sh could not print spec #%s's plan" % self.spec)
        [fingerprint] = prints
        if hashlib.sha256(r.stdout).hexdigest() != fingerprint:
            raise NeedsYou('the fingerprint of the latest plan approval of spec #%s (comment %s) is not the plan now, '
                           'so no brief can carry its goal' % (self.spec, approval['id']))
        lines = r.stdout.split(b'\n')
        found = SPEC_DIGEST.fullmatch(lines[1].decode('ascii', 'replace')) if len(lines) > 2 else None
        if lines[0] != b'plan-graph revision v2' or not found or found[1] != self.spec:
            raise NeedsYou("revision.sh printed no spec #%s digest for the latest plan approval's fingerprint"
                           % self.spec)
        return [found[2]]

    def review(self, p, n, head, line=None):
        harness, model, family, row = self.reviewer(p, n, head)
        target = '%s#%s' % (self.repo, p)
        body, digest = self.approved_spec()
        with tempfile.TemporaryDirectory(prefix='openwiz-spec-') as folder:
            spec = Path(folder) / 'spec.json'
            spec.write_text(json.dumps({'body': body}), encoding='utf-8')
            brief = script('brief.py', 'reviewer', target, head, *(['same-family'] if family == 'same-family' else []),
                           '--spec', spec, '--spec-hash', digest)
        if brief.returncode:
            said = (brief.stderr.strip().splitlines() or [''])[-1]
            raise NeedsYou('brief.py made no reviewer brief for %s%s' % (target, ': ' + said if said else ''))
        claim = self.claim(p, 'launch-fleet: review starting %s' % head, 'launch-fleet: review withdrawn %s' % head,
                           line=line)
        if not claim:
            return False
        rest = '\nDriver review: %s\n\n%s' % (family, brief.stdout.strip())
        self.edit(claim, 'launch-fleet: review starting %s%s' % (head, rest))
        since = int(time.time())
        r, = self.answers([self.detached("#%s's review start" % p, 'host.py', 'start', self.repo, p, harness, model,
                                         'review-ticket', *row)])
        if capacity_wait(r):
            self.edit(claim, 'launch-fleet: review withdrawn %s' % head)
            self.again = True
            return False
        if r.returncode:
            usage_family = 'antigravity' if harness == 'agy' else harness
            raise NeedsYou(self.refusal(claim, 'launch-fleet: review refused %s: %%s%s' % (head, rest.replace('%', '%%')),
                                        p, r, usage_family=usage_family))
        self.live[('reviewer', p)] = (since, n)
        self.prs[p] = n
        ver = settings_version(r.stdout)
        started_rest = '\nDriver review: %s%s\n\n%s' % (family, '\n' + ver if ver else '', brief.stdout.strip())
        self.edit(claim, 'launch-fleet: review started %s%s' % (head, started_rest))
        self.counts['reviewed'] += 1
        self.run_card(p, n)
        return True

    def fleet(self):
        return post.gh('api', 'repos/%s/contents/docs/agents/fleet.md' % self.repo,
                       '-H', 'Accept: application/vnd.github.raw+json') or ''

    def tick(self):
        self.tick_no += 1
        did = []
        try:
            return self.steps(did)
        finally:
            if did:
                print('session: tick %d: %s' % (self.tick_no, '; '.join(did)), flush=True)

    def steps(self, did):
        did.extend(self.reconciled)
        self.reconciled = []
        self.landings(did)
        lines = self.due()
        if lines and lines[0].startswith('fleet done #%s:' % self.spec):
            if self.closed():
                raise Done('every ticket of spec #%s is closed' % self.spec)
            raise NeedsYou('spec #%s is not an open spec, but its tickets are not all closed: %s'
                           % (self.spec, lines[0]))
        finished = [line for line in lines if FINISHED.match(line) and FINISHED.match(line)[1] == self.spec]
        for line in lines:
            closed = LEFT.match(line)
            if closed:
                self.release(closed[1])
        todo = [line for line in lines if not LEFT.match(line) and line not in finished]
        if finished and not todo:
            raise Done(finished[0])
        todo_set = set(todo)
        self.withdrawn = {line: why for line, why in self.withdrawn.items() if line in todo_set}
        for line in todo:
            review = REVIEW.fullmatch(line)
            recheck = RECHECK.fullmatch(line)
            if not (START.match(line) or CHECKED.fullmatch(line)
                    or (review and self.valid_repo(review[1]))
                    or (recheck and self.valid_repo(recheck[1]))
                    or MERGE.fullmatch(line)):
                raise NeedsYou(line)
            if line in self.acted:
                raise NeedsYou('still due after this session did it: %s' % line)
            if line in self.withdrawn:
                raise NeedsYou('still due after claim was withdrawn (%s): %s' % (self.withdrawn[line], line))
        acted = bool(did)
        for line in todo:
            found = CHECKED.fullmatch(line)
            if found:
                self.checked(*found.groups())
                self.acted.add(line)
                did.append('checked #%s' % found[1])
        starts = {START.match(line)[1]: line for line in todo if START.match(line)}
        ready = list(starts)
        if len(ready) > max(0, self.a.max - self.builders()):
            self.reap('builder')
        room = max(0, self.a.max - self.builders())
        if ready[:room]:
            started = self.start(ready[:room], starts)
            self.acted.update(starts[n] for n in started)
            if started:
                self.counts['started'] += len(started)
                did.append('started ' + ', '.join('#' + n for n in started))
        acted = acted or bool(did)
        if ready[room:]:
            did.append('%s wait%s for the cap (%d)' % (', '.join('#' + n for n in ready[room:]),
                                                       's' if len(ready) - room == 1 else '', self.a.max))
        stops = []
        for line in todo:
            if RECHECK.fullmatch(line) and line not in stops:
                stops.append(line)
        for line in todo:
            review = REVIEW.fullmatch(line)
            if not review:
                continue
            pr_repo, p, n, head = review.groups()
            cross = bool(pr_repo and pr_repo.lower() != self.repo.lower())
            try:
                if cross:
                    raise NeedsYou('the review of %s#%s waits: the fleet run map only supports %s'
                                   % (pr_repo, p, self.repo))
                if self.review(p, n, head, line=line):
                    self.acted.add(line)
                    did.append('review of #%s started' % p)
                    acted = True
            except NeedsYou as e:
                if str(e) not in stops:
                    stops.append(str(e))
        merges = [MERGE.fullmatch(line) for line in todo if MERGE.fullmatch(line)]
        try:
            acted = self.merge(merges, did) or acted
        except NeedsYou as e:
            if str(e) not in stops:
                stops.append(str(e))
        if stops:
            raise NeedsYou('; '.join(stops))
        if not acted and self.withdrawn:
            self.again = True
        return acted

    def checks(self):
        text = self.fleet()
        found, on = [], False
        for row in text.splitlines():
            if row.startswith('## '):
                on = row == '## CI checks'
            elif on:
                cell = re.match(r'\| *`([^`]+)` *\|', row)
                if cell:
                    found.append(cell[1])
        if not found:
            raise NeedsYou('docs/agents/fleet.md lists no CI checks, so nothing is merged')
        return found

    def green(self, p, checks):
        if self.state(p) != 'OPEN':
            return False
        groups = group_checks(self.rollup)
        for name in checks:
            latest = latest_check(groups.get(name, []))
            if latest is None or not check_green(latest):
                return False
        return True

    def approval(self, p, n, head):
        comments = sorted(self.thread(p), key=lambda c: c['id'])
        assigned = [c for c in comments if first(c).startswith(ASSIGNED)]
        started = [c for c in assigned if first(c).startswith(ASSIGNED[0])]
        if not assigned or not started:
            return 'block', 'it has no review assignment'
        if first(assigned[-1]).split(' ')[3:4] != [head]:
            return 'block', 'its current review assignment is not for ' + head
        verdicts = [(c, VERDICT.fullmatch(first(c))) for c in comments if first(c).startswith('VERDICT: ')]
        since = [(c, v) for c, v in verdicts if c['id'] > assigned[-1]['id']]
        if not since:
            return 'block', ('its newest VERDICT is older than its current review assignment' if verdicts
                             else 'it has no VERDICT')
        approve, ok = since[-1]
        if not (ok and ok.groups() == ('APPROVE', head)):
            return 'block', 'its newest VERDICT is not an APPROVE at ' + head
        others = [c for c, v in since[:-1] if not (v and v.groups() == ('APPROVE', head))]
        if others and not any(others[-1]['id'] < c['id'] < approve['id'] and
                              c['body'].startswith('**Orchestrator decision:** log and merge') and head in c['body']
                              for c in comments):
            return 'block', ('a VERDICT since its review assignment is not an APPROVE at %s, and no log and merge '
                             'decision for that head follows it' % head)
        if 'Driver review:' in started[-1]['body']:
            family = FAMILY.search(started[-1]['body'])
            if not family:
                return 'block', 'its review assignment names no reviewer family'
            same = family[1] == 'same-family'
        else:
            same = False
        built = self.built(n)
        refused = host.ops.refused_families_for_commit([c['body'] for c in comments], head)
        if same:
            if built not in OTHER:
                return 'block', 'same-family review is not supported for %s-built pull requests' % built
            selected = built
        else:
            row = self.review_order_choice(built, refused) if refused else self.review_choice(built)
            if not (row and self.other_family_ok(built, row[0])):
                return 'block', 'the models rule names no other-family reviewer for %s-built pull requests' % built
            selected = row[0]
        url = 'https://github.com/%s/pull/%s' % (self.repo, p)
        reviewers = [(c, f) for c in self.thread(n) for f in [status.parse(c['body'])]
                     if f and f['agent'] == 'reviewer']
        for claim, after in zip(started, started[1:]):
            if not any(claim['id'] < c['id'] < after['id'] and f.get('pr', '').lower() == url.lower()
                       for c, f in reviewers):
                return 'block', ("a reviewer of #%s started in comment %d and posted no status note before the next "
                                 "reviewer started, so a late note from it can't be told from the current reviewer's"
                                 % (p, claim['id']))
        notes = [(c, f) for c, f in reviewers if c['id'] > started[-1]['id']]
        if len(notes) > 1:
            return 'block', ("%d reviewer notes were posted on #%s since its reviewer started, so its selected "
                             "reviewer can't be told apart" % (len(notes), n))
        pr_url = notes[0][1].get('pr', '').lower() if notes else ''
        harness_ok = bool(notes) and self.reviewer_note_matches(p, n, notes[0][1], built, selected, same, refused)
        if harness_ok and (not pr_url or pr_url == url.lower()):
            if notes[0][1]['state'] == 'working':
                return 'wait', stamp(started[-1].get('created_at')), notes[0][0]['id']
            if notes[0][1]['state'] == 'asking':
                return 'stop', 'its selected %s reviewer is asking, so it has not finished' % selected
        if not (harness_ok and pr_url == url.lower() and notes[0][1]['state'] == 'done'
                and stamp(notes[0][0].get('updated_at')) >= stamp(approve.get('created_at'))):
            return 'block', ('no done note from its selected %s reviewer for #%s, posted since that reviewer started '
                             'and edited at or after its APPROVE' % (selected, p))
        return None

    def block(self, p, head, why):
        body = 'launch-fleet: merge blocked %s: %s' % (head, why)
        if not any(first(c) == body for c in self.thread(p)):
            try:
                post.comment(self.repo, int(p), body)
            except post.Stop as e:
                return 'the merge blocked record was not written: %s' % e
            if not any(first(c) == body for c in self.thread(p)):
                return 'the merge blocked record does not read back'
        return 'recorded merge blocked ' + head

    def observe(self, checks):
        def probe(pool, *args):
            text = post.gh('api', '-i', *args)
            if text is None:
                return None
            top, _, body = text.replace('\r\n', '\n').partition('\n\n')
            lines = top.split('\n')
            if not re.fullmatch(r'HTTP/[0-9.]+ 200( .*)?', lines[0]):
                return None
            heads = {k.strip().lower(): v.strip() for k, _, v in (h.partition(':') for h in lines[1:])}
            try:
                found = {'remaining': int(heads['x-ratelimit-remaining']), 'limit': int(heads['x-ratelimit-limit']),
                         'reset_at': int(heads['x-ratelimit-reset']), 'retry_after': 0}
                answer = json.loads(body)
            except (KeyError, ValueError):
                return None
            if heads.get('x-ratelimit-resource') != pool or found['reset_at'] <= time.time() or \
                    not isinstance(answer, dict) or 'errors' in answer:
                return None
            return found

        budgets = {'rest': probe('core', 'repos/%s/actions/runs?per_page=1' % self.repo),
                   'graphql': probe('graphql', 'graphql', '-f', 'query=query{rateLimit{remaining}}')}
        jobs, complete = {}, all(budgets.values())
        try:
            for wanted in RUNS:
                pages = post.read_json('api', '--paginate', '--slurp',
                                       'repos/%s/actions/runs?status=%s&per_page=100' % (self.repo, wanted))
                for run in [r for page in pages for r in page['workflow_runs']]:
                    for page in post.read_json('api', '--paginate', '--slurp',
                                               'repos/%s/actions/runs/%d/jobs?per_page=100' % (self.repo, run['id'])):
                        for job in page['jobs']:
                            queued = job['status'] not in ('in_progress', 'completed')
                            jobs[str(job['id'])] = {
                                'id': str(job['id']), 'required': job['name'] in checks,
                                'status': 'queued' if queued else job['status'],
                                'queued_at': int(stamp(job['created_at'])),
                                'started_at': None if queued or not job.get('started_at') else
                                int(stamp(job['started_at']))}
        except (TypeError, KeyError, ValueError, Unreadable):
            complete = False
        return {'repository': self.repo, 'observed_at': int(time.time()), 'complete': complete,
                'queue': {'complete': complete, 'jobs': list(jobs.values())},
                'budgets': {k: v for k, v in budgets.items() if v}}

    def batch(self, checks=None):
        supply = os.environ.get('LAUNCH_FLEET_OVERLOAD_SUPPLY')
        state = os.environ.get('LAUNCH_FLEET_OVERLOAD_STATE')
        given = os.environ.get('LAUNCH_FLEET_OVERLOAD_INPUT')
        if not state:
            if supply or given:
                which = 'LAUNCH_FLEET_OVERLOAD_SUPPLY' if supply else 'LAUNCH_FLEET_OVERLOAD_INPUT'
                raise NeedsYou("no merge batch: %s is set but LAUNCH_FLEET_OVERLOAD_STATE is not, so this session "
                               "would not share the repository's one overload pause; set it to the state path the "
                               "fleet uses" % which)
            return
        if supply:
            return self.guarded(dict(os.environ, LAUNCH_FLEET_OVERLOAD_INPUT='/nonexistent-overload-observation'))
        seen = self.observe(checks if checks is not None else self.checks())
        try:
            STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd, path = tempfile.mkstemp(prefix='overload-', suffix='.json', dir=STATE)
        except OSError as e:
            raise Unreadable("can't write the overload observation (%s)" % type(e).__name__)
        try:
            with os.fdopen(fd, 'w') as out:
                json.dump(seen, out)
            return self.guarded(dict(os.environ, LAUNCH_FLEET_OVERLOAD_INPUT=path))
        finally:
            os.unlink(path)

    def guarded(self, env):
        r = run(['sh', str(HERE / 'fleet.sh'), 'overload', 'merge-batch'], env=env)
        try:
            said = json.loads(r.stdout)
        except ValueError:
            said = None
        if r.returncode == 0 and isinstance(said, dict) and said.get('allowed') is True:
            return
        why = 'exit %d' % r.returncode
        if isinstance(said, dict):
            pause = said.get('pause') or said
            why = 'paused: %s (%s)' % (pause.get('level'), ', '.join(map(str, pause.get('causes') or [])))
        raise NeedsYou('fleet.sh overload merge-batch did not admit a merge batch: ' + why)

    def landings(self, did):
        moved = False
        for p, (n, head) in sorted(self.queued.items()):
            line = script('merge.py', 'read', self.repo, p, head).stdout.strip().split('\n')[0]
            if line.startswith('merged '):
                del self.queued[p]
                self.release(n, p)
                self.landed.append('merged: #%s for #%s at %s' % (p, n, head))
                self.run_card(p, n, (LANDED.match(line) or ['', 'fleet'])[1])
                did.append('#%s merged' % p)
                moved = True
            elif line.startswith('open'):
                del self.queued[p]
                did.append('#%s left the queue' % p)
                moved = True
            elif line != 'queued' and not line.startswith('pending: '):
                raise NeedsYou('#%s did not merge: %s' % (p, line or 'merge.py read gave no answer'))
        return moved

    def merge(self, merges, did):
        moved, self.held = False, set()
        merges = [m for m in merges if self.queued.get(m[1]) != (m[2], m[3])]
        if not merges:
            return moved
        checks = self.checks()
        ready, stops = [], []
        for found in merges:
            p, n, head, mode = found.groups()
            receipt_drop = mode != 'APPROVE and CI green'
            found_why = self.approval(p, n, head)
            if found_why and found_why[0] == 'wait':
                self.live[('reviewer', p)] = (found_why[1], n)
                self.watch[('reviewer', p)] = found_why[2]
                self.prs[p] = n
                did.append('#%s waits for its reviewer to finish' % p)
                continue
            if found_why and found_why[0] == 'stop':
                stops.append('#%s was not merged: %s' % (p, found_why[1]))
                continue
            if found_why:
                stops.append('#%s was not merged: %s; %s' % (p, found_why[1], self.block(p, head, found_why[1])))
                continue
            if receipt_drop or self.green(p, checks):
                ready.append((found, receipt_drop))
                if (p, head) not in self.readied:
                    self.readied.add((p, head))
                    self.run_card(p, n)
            else:
                self.held.add(p)
        if not ready:
            if stops:
                raise NeedsYou('; '.join(stops))
            return moved
        if self.a.no_merge:
            items = ', '.join('#%s for #%s at %s' % found.groups()[:3] for found, _ in ready)
            label = 'pull requests' if len(ready) > 1 else 'pull request'
            stops.append('build-and-review-only (--no-merge): merge-ready %s %s; merge %s yourself, then carry on'
                         % (label, items, 'them' if len(ready) > 1 else 'it'))
            raise NeedsYou('; '.join(stops))
        try:
            self.batch(checks)
        except NeedsYou as e:
            stops.append(str(e))
            raise NeedsYou('; '.join(stops))
        encoded_checks = json.dumps(checks) if any(',' in c or c.startswith('[') for c in checks) else ','.join(checks)
        for found, receipt_drop in ready:
            p, n, head = found.groups()[:3]
            extra = []
            if not receipt_drop:
                admit = script('merge.py', 'admit', self.repo, p, head, encoded_checks).stdout.strip().split('\n')[0]
                if admit.startswith('base rule: '):
                    every = run(['sh', str(HERE / 'fleet.sh'), 'every'])
                    reason = backoff_reason(every.stderr)
                    if reason is not None:
                        stops.append('#%s was not merged: fleet.sh every backed off%s'
                                     % (p, ': ' + reason if reason else ''))
                        raise NeedsYou('; '.join(stops))
                    if every.returncode or found[0] not in every.stdout.splitlines():
                        stops.append('#%s was not merged: fleet.sh every no longer prints its merge line' % p)
                        continue
                    extra = ['--base-rule-checked']
                elif not admit.startswith('admit: '):
                    stops.append('#%s was not merged: %s' % (p, admit or 'merge.py admit gave no answer'))
                    continue
            body = 'VERDICT: APPROVE at %s from the selected reviewer, after the plan approval of spec #%s' % (
                head, self.spec)
            r = script('merge.py', 'merge', self.repo, p, head, encoded_checks, body, '--ticket', n, *extra)
            line = r.stdout.strip().split('\n')[0]
            if r.returncode == 0 and line.startswith('merged '):
                self.release(n, p)
                self.landed.append('merged: #%s for #%s at %s' % (p, n, head))
                self.run_card(p, n, (LANDED.match(line) or ['', 'fleet'])[1])
                self.acted.add(found[0])
                did.append('#%s merged' % p)
                moved = True
            elif r.returncode == 0 and line.startswith(('queued', 're-queued')):
                self.queued[p] = (n, head)
                did.append('#%s %s' % (p, line.split(';')[0]))
            elif r.returncode == 0 and line.startswith(('pending: ', 'waiting: ', 'dropped; ')):
                self.again = True
                did.append('#%s merge %s' % (p, line.split(':')[0].split(';')[0]))
            else:
                stops.append('#%s did not merge: %s' % (p, line or 'merge.py exit %d' % r.returncode))
        if stops:
            raise NeedsYou('; '.join(stops))
        return moved

    def ci_moved(self):
        now = {}
        for p in sorted(set(self.prs) | set(self.queued) | self.held):
            if p in self.shut:
                continue
            state = self.state(p)
            if state != 'OPEN':
                self.shut.add(p)
                if state == 'MERGED' and p in self.prs and p not in self.carded:
                    self.run_card(p, self.prs[p], 'outside')
            now[p] = (state, sorted(json.dumps(c, sort_keys=True) for c in self.rollup))
        before, self.ci = self.ci, now
        if before is None:
            return bool(self.held) or any(self.ready(p) for p in now)
        return before != now

    def ready(self, p):
        state, rollup = self.ci[p]
        if state != 'OPEN' or not rollup:
            return False
        groups = group_checks([json.loads(c) for c in rollup])
        if not groups:
            return False
        for group in groups.values():
            latest = latest_check(group)
            if latest is None or not check_green(latest):
                return False
        return True

    def wait(self):
        while time.monotonic() - self.moved < self.a.idle:
            if self.again:
                self.again = False
                time.sleep(self.a.ci_poll)
                return
            if self.live or self.queued or self.held:
                if self.reap():
                    self.moved = time.monotonic()
                    return
                if time.monotonic() >= self.next_ci:
                    self.next_ci = time.monotonic() + self.a.ci_poll
                    if self.landings(self.reconciled) or self.ci_moved():
                        return
                time.sleep(max(0.01, min(self.a.poll, self.next_ci - time.monotonic())))
                continue
            if not (self.closed() or self.checks_running()):
                raise NeedsYou('nothing is due on spec #%s and no run or check is going' % self.spec)
            time.sleep(self.a.ci_poll)
            return
        raise NeedsYou('nothing moved on spec #%s for %g seconds' % (self.spec, self.a.idle))

    def loop(self):
        self.moved = time.monotonic()
        self.restore()
        while True:
            if self.tick():
                self.moved = time.monotonic()
            else:
                self.wait()


def arguments(argv):
    parser = argparse.ArgumentParser(prog='session.py', description="Run a spec's fleet in this chat.")
    sub = parser.add_subparsers(dest='action', required=True)
    entry = sub.add_parser('run')
    entry.add_argument('repo', metavar='OWNER/NAME')
    entry.add_argument('--spec', required=True)
    for name in ('--harness', '--model'):
        entry.add_argument(name, required=True)
    entry.add_argument('--max', type=int, default=3)
    entry.add_argument('--poll', type=float, default=10)
    entry.add_argument('--ci-poll', type=float, default=30)
    entry.add_argument('--idle', type=float, default=1800)
    entry.add_argument('--no-merge', action='store_true')
    args = parser.parse_args(argv)
    if not REPO.fullmatch(args.repo) or args.repo.split('/')[1] in ('.', '..') or not NUMBER.fullmatch(args.spec):
        parser.error('expected OWNER/NAME and a positive spec number')
    if not all(WORD.fullmatch(v) for v in (args.harness, args.model)):
        parser.error('the harness and model must be driver identifiers')
    if args.max < 1 or min(args.poll, args.ci_poll, args.idle) <= 0:
        parser.error('--max must be at least 1, and --poll, --ci-poll and --idle above 0')
    return args


def main(argv):
    args = arguments(argv)
    command = shlex.join(['python3', '-I', str(Path(__file__).resolve()), *argv])
    os.environ.setdefault('GH_REPO', args.repo)
    key = hashlib.sha256(args.repo.lower().encode()).hexdigest()[:20]
    os.environ.setdefault('LAUNCH_FLEET_RUNS', str(STATE / ('runs-%s.json' % key)))
    signal.signal(signal.SIGINT, signal.default_int_handler)
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    session = Session(args, command)
    try:
        with lock(args.repo, args.spec):
            print(session.presence(), flush=True)
            try:
                session.loop()
            except Done as e:
                print('session: done: %s' % e)
                print(''.join(line + '\n' for line in session.landed), end='')
                print(session.closing())
                return 0
            except NeedsYou as e:
                print('session: stopped at tick %d: needs you: %s' % (session.tick_no, e))
                print(''.join(line + '\n' for line in session.landed), end='')
                print('carry on: ' + command)
                print(session.closing())
                return 3
            except KeyboardInterrupt:
                left = ''.join('; %s had not answered, so its record stays for launch-fleet to reconcile' % job
                               for job in session.pending)
                print('session: stopped on interrupt at tick %d; the runs it started keep going%s'
                      % (session.tick_no, left))
                print(''.join(line + '\n' for line in session.landed), end='')
                print('carry on: ' + command)
                print(session.closing())
                return 130
    except Refused as e:
        print('session: refused: %s' % e)
        return 1
    except Unreadable as e:
        print('session.py: %s' % e, file=sys.stderr)
        print(''.join(line + '\n' for line in session.landed), end='', file=sys.stderr)
        print('carry on: ' + command, file=sys.stderr)
        if session.shown:
            print(session.closing())
        return 2


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
