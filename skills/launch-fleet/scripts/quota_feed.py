#!/usr/bin/env python3
from contextlib import contextmanager
from datetime import datetime
import fcntl
import importlib.util
import json
from pathlib import Path
import re
import sys

sys.dont_write_bytecode = True
_spec = importlib.util.spec_from_file_location('launch_fleet_post', Path(__file__).resolve().with_name('post.py'))
post = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(post)
Stop = post.Stop

MARKER = 'openwiz:quota-switch v1'
ROLES = ('orchestrator', 'builder', 'fixer', 'reviewer', 'small_builder')
KEYS = frozenset(('role', 'from', 'to', 'reason', 'observed_at', 'resets_at'))
CHOICE = re.compile(r'[A-Za-z0-9._-]+:[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*:[A-Za-z0-9._-]+:[A-Za-z0-9_-]{1,32}')
UTC = '%Y-%m-%dT%H:%M:%SZ'
PRIVATE = re.compile(
    r'sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{16,}|github_pat_|glpat-|xox[abprs]-|AKIA[0-9A-Z]{16}'
    r'|AIza[0-9A-Za-z_-]{20,}|eyJ[A-Za-z0-9_-]{8,}\.|-----BEGIN|/(Users|home)/'
    r'|\b(acct|usr|user|org|team|proj|prj|mch|auto|thr|cr)_[A-Za-z0-9_-]{3,}|[A-Za-z0-9+=_-]{40,}')
USAGE = ('  quota_feed.py OWNER/NAME NUMBER TRANSITION   one scroll-only quota-switch card on an open issue or\n'
         '                                              pull request; TRANSITION is a JSON object with role, from,\n'
         '                                              to and, when known, resets_at (reason and observed_at are\n'
         '                                              taken and not written)')


def utc(value):
    if type(value) is not str or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z', value):
        return False
    try:
        return bool(datetime.strptime(value, UTC))
    except ValueError:
        return False


def card_body(transition):
    if not isinstance(transition, dict) or not set(transition) <= KEYS:
        raise Stop('refused: a transition is an object with role, from and to, and optionally reason, observed_at '
                   'and resets_at')
    role, source, target, reset = (transition.get(key) for key in ('role', 'from', 'to', 'resets_at'))
    if type(role) is not str or role not in ROLES:
        raise Stop("refused: the transition's role is not a feed v1 role")
    for name, choice in (('from', source), ('to', target)):
        if type(choice) is not str or not CHOICE.fullmatch(choice) or PRIVATE.search(choice):
            raise Stop(f"refused: the transition's {name} is not a public <harness>:<model>:<effort>:<account-label> "
                       'choice')
    if source == target:
        raise Stop("refused: the transition's to equals its from, so nothing switched")
    if reset is None:
        return None
    if not utc(reset):
        raise Stop("refused: the transition's resets_at is not a UTC time such as 2026-11-28T16:00:00Z")
    return '\n'.join((MARKER, f'role: {role}', f'from: {source}', f'to: {target}', f'resets_at: {reset}'))


def as_read(body):
    text = body.replace('\r\n', '\n') if type(body) is str else ''
    return text[:-1] if text.endswith('\n') else text


@contextmanager
def locked():
    path = post.state_path().with_name('quota-feed.lock')
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        lock = open(path, 'a')
    except OSError:
        raise Stop('refused: the quota card lock cannot be opened; nothing was written')
    with lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Stop('refused: another quota card write is running on this machine; nothing was written')
        yield


def thread(repo, number):
    comments = post.thread(repo, number)
    if comments is None or not all(isinstance(c, dict) and type(c.get('id')) is int for c in comments):
        return None
    return comments


def write_card(repo, number, transition, authors_repo=None):
    if type(repo) is not str or not post.REPO.fullmatch(repo) or type(number) is not int or number < 1:
        raise Stop('refused: a card goes on OWNER/NAME and a positive issue or pull request number')
    body = card_body(transition)
    if body is None:
        return 'skipped: unknown reset, which feed v1 cannot carry; no card was written'
    with locked():
        auth = post.authors(authors_repo or repo)
        before = thread(repo, number)
        if before is None:
            raise Stop(f'unknown: #{number} could not be read before writing; nothing was written')
        same = sorted(c['id'] for c in before if post.ours(c, auth) and as_read(c.get('body')) == body)
        if same:
            return f'kept {same[0]}'
        issue = post.read_json('api', f'repos/{repo}/issues/{number}')
        if not isinstance(issue, dict) or issue.get('state') not in ('open', 'closed'):
            raise Stop(f'unknown: #{number} could not be read before writing; nothing was written')
        if issue['state'] != 'open':
            raise Stop(f'refused: #{number} is not open, so the feed would show no card; nothing was written')
        text = post.write(f'#{number}', '--method', 'POST', f'repos/{repo}/issues/{number}/comments',
                          '-f', f'body={body}')
        try:
            made = None if text is None else json.loads(text)
        except ValueError:
            made = None
        if not isinstance(made, dict) or type(made.get('id')) is not int:
            raise Stop(f'unknown: the write on #{number} returned no receipt; a retry reads #{number} first and '
                       'keeps a card that landed')
        seen = {c['id'] for c in before}
        found = [c for c in thread(repo, number) or [] if c['id'] == made['id'] and c['id'] not in seen
                 and as_read(c.get('body')) == body and post.ours(c, auth)]
        if len(found) != 1:
            raise Stop(f'unknown: the card on #{number} could not be read back as a record author\'s; read '
                       f'#{number} before any retry')
        return f'posted {made["id"]}'


def main(argv):
    try:
        if len(argv) != 3 or not post.REPO.fullmatch(argv[0]) or not re.fullmatch(r'[1-9][0-9]{0,11}', argv[1]):
            raise ValueError('arguments')
        transition = json.loads(argv[2], object_pairs_hook=post.unique)
    except (ValueError, RecursionError):
        print(USAGE, file=sys.stderr)
        return 2
    try:
        print(write_card(argv[0], int(argv[1]), transition))
    except Stop as outcome:
        print(outcome)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
