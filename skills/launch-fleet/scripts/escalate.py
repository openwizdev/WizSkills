#!/usr/bin/env python3
import json
import os
from pathlib import Path
import re
import sys

sys.dont_write_bytecode = True
EVIDENCE = 'LAUNCH_FLEET_ESCALATION'
HEADER = ['Harness', 'Model', 'Effort', '`room-cli thread spawn` flags']
SEPARATOR = re.compile(r':?-{3,}:?')
HEADING = re.compile(r'(#{1,6})[ \t]+(.*?)(?:[ \t]+#+)?[ \t]*$')
ID = re.compile(r'[A-Za-z0-9._-]+')
MODEL_ID = re.compile(r'[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*')
FAMILY = {'claude-code': 'claude', 'codex': 'gpt', 'antigravity': 'gemini'}
ROLES = {'builder': 'Builder', 'small_builder': 'Small builder'}
ENDS = ('stopped', 'failed', 'replaced')
CHECKS = ('green', 'not_green', 'no_pr', 'unknown')
STATES = ('started', 'not_started', 'unconfirmed')
INVALID, INVALID_MODELS, UNCONFIRMED = 'invalid_escalation', 'invalid_models', 'unconfirmed_escalation'
RECORD = 'launch-fleet: escalated #%d after 2 failed attempts: %s %s %s\nAttempts: %d, %d'


class Unreadable(Exception):
    pass


class Refused(Exception):
    pass


def headings(text):
    found, fence = [], None
    lines = text.split('\n')
    for i, line in enumerate(lines):
        stripped = line.lstrip(' ')
        if stripped[:3] in ('```', '~~~') and len(line) - len(stripped) < 4:
            mark = stripped[:3]
            fence = None if fence == mark else (fence or mark)
            continue
        m = None if fence or len(line) - len(stripped) >= 4 else HEADING.fullmatch(stripped)
        if m:
            found.append((i, len(m.group(1)), m.group(2)))
    return lines, found


def sections(text, title):
    lines, found = headings(text)
    out = []
    for k, (i, level, name) in enumerate(found):
        if level == 2 and name == title:
            end = next((j for j, lv, _ in found[k + 1:] if lv <= 2), len(lines))
            out.append(lines[i + 1:end])
    return out


def first_table(body):
    rows, started = [], False
    for line in body:
        if line.strip().startswith('|'):
            started = True
            rows.append(cells(line))
        elif started:
            break
    return rows


def cells(line):
    line = line.strip()
    inner = line[1:-1] if line.endswith('|') and len(line) > 1 else line[1:]
    return [c.strip() for c in inner.split('|')]


def flags(cell, effort_required=True):
    if not (len(cell) > 2 and cell[0] == cell[-1] == '`' and '`' not in cell[1:-1]):
        return None
    words = cell[1:-1].split(' ')
    if len(words) == 4 and not effort_required:
        words += ['--reasoning-level', None]
    if len(words) != 6 or words[0::2] != ['--provider', '--model', '--reasoning-level']:
        return None
    provider, model, effort = words[1::2]
    if not (ID.fullmatch(provider) and MODEL_ID.fullmatch(model) and (effort is None or ID.fullmatch(effort))):
        return None
    return {'provider': provider, 'model': model, 'effort': effort}


def escalation_row(text):
    found = sections(text, 'Escalation')
    if not found:
        return None
    if len(found) > 1:
        raise Refused(INVALID)
    table = first_table(found[0])
    if (len(table) != 3 or table[0] != HEADER or len(table[1]) != 4
            or not all(SEPARATOR.fullmatch(c) for c in table[1]) or len(table[2]) != 4):
        raise Refused(INVALID)
    harness, model, effort, spawn = table[2]
    choice = flags(spawn)
    if not (harness and model and effort and choice):
        raise Refused(INVALID)
    return choice


def models(text):
    found = sections(text, 'Models')
    if len(found) != 1:
        raise Refused(INVALID_MODELS)
    table = first_table(found[0])
    if len(table) < 3 or table[0][:1] != ['Role'] or len(table[0]) != 5:
        raise Refused(INVALID_MODELS)
    out, follows = {}, []
    for row in table[2:]:
        if len(row) != 5:
            raise Refused(INVALID_MODELS)
        if row[1:] == ['follows Builder', '', '', '']:
            follows.append(row[0])
            continue
        choice = flags(row[4], effort_required=False)
        if choice is None:
            raise Refused(INVALID_MODELS)
        out.setdefault(row[0], choice)
    for role in follows:
        if role in ('Small builder', 'Fixer') and 'Builder' in out:
            out.setdefault(role, out['Builder'])
    return out


def failures(history):
    if not isinstance(history, list):
        raise Unreadable('history is not a list of builder runs')
    out = []
    for run in history:
        note = run.get('note') if isinstance(run, dict) else None
        if not (isinstance(note, int) and not isinstance(note, bool) and note > 0):
            raise Unreadable('a history entry has no public note id')
        if run.get('end') not in ENDS + (None,) or run.get('checks') not in CHECKS:
            raise Unreadable('history entry %d has an unknown end or checks value' % note)
        if run['end'] in ENDS and run['checks'] in ('not_green', 'no_pr') and note not in out:
            out.append(note)
    return out


def review(table, effective):
    family = FAMILY.get(effective['provider'])
    for role in ('Reviewer', 'Builder'):
        other = FAMILY.get((table.get(role) or {}).get('provider'))
        if family and other and other != family:
            return {'role': role.lower(), 'provider': table[role]['provider']}
    return {'role': 'waits'}


def prior_of(case):
    prior = case.get('prior_escalation')
    if prior is None:
        return None
    if not (isinstance(prior, dict) and prior.get('state') in STATES and isinstance(prior.get('body'), str)):
        raise Unreadable('prior_escalation needs a body and a state of %s' % ', '.join(STATES))
    return prior


def decide(text, case):
    role = case.get('role', 'builder')
    if role not in ROLES:
        raise Unreadable('role %r is not builder or small_builder' % (role,))
    try:
        row = escalation_row(text)
        table = models(text)
        normal = table.get(ROLES[role])
        if normal is None:
            raise Refused(INVALID_MODELS)
    except Refused as e:
        return {'choice': 'refused', 'reason': str(e)}
    out = {}
    choice, requested, record = 'models', normal, None
    if row is not None:
        failed = failures(case.get('history'))
        prior = prior_of(case)
        out['failed'] = failed
        if prior and prior['state'] == 'unconfirmed':
            return {'choice': 'wait', 'failed': failed, 'reason': UNCONFIRMED}
        if len(failed) >= 2 and not (prior and prior['state'] == 'started'):
            choice, requested = 'escalation', row
            body = RECORD % (int(case['ticket']), row['provider'], row['model'], row['effort'], failed[0], failed[1])
            record = None if prior and prior['body'] == body else body
    quota = case.get('quota')
    if quota is not None and not (isinstance(quota, dict) and quota.get('state') in ('fallback', 'wait')):
        raise Unreadable('quota needs a state of fallback or wait')
    if quota and quota['state'] == 'wait':
        effective, record = None, None
    elif quota:
        effective = quota.get('choice')
        if not (isinstance(effective, dict) and all(isinstance(effective.get(k), str)
                                                    for k in ('provider', 'model', 'effort'))):
            raise Unreadable('a quota fallback needs a provider, model and effort')
    else:
        effective = requested
    out.update({'choice': choice, 'requested': requested, 'effective': effective, 'record': record,
                'review': review(table, effective) if effective else None})
    return out


def unique(pairs):
    seen = {}
    for k, v in pairs:
        if k in seen:
            raise ValueError('duplicate key %s' % k)
        seen[k] = v
    return seen


def read_evidence(path):
    try:
        value = json.loads(Path(path).read_text(), object_pairs_hook=unique)
    except (OSError, ValueError, RecursionError) as e:
        raise Unreadable('the evidence file is unreadable (%s)' % type(e).__name__)
    if not isinstance(value, dict):
        raise Unreadable('the evidence file is not one JSON object')
    return value


def before_start(text, n, skill, row, given):
    if skill != 'build-ticket' or row not in (None, 'Builder', 'Small builder') or text is None:
        return None
    try:
        if escalation_row(text) is None:
            return None
    except Refused as e:
        raise Refused('refused: the Escalation section of docs/agents/fleet.md is malformed (%s); '
                      'nothing was started' % e)
    path = os.environ.get(EVIDENCE, '')
    if path and not os.path.isabs(path):
        raise Unreadable('set %s to an absolute private JSON file, outside the checkout' % EVIDENCE)
    case = dict(read_evidence(path) if path else {'history': []}, ticket=int(n),
                role='small_builder' if row == 'Small builder' else 'builder')
    case.pop('quota', None)
    got = decide(text, case)
    if got['choice'] == 'refused':
        raise Refused('refused: %s in docs/agents/fleet.md; nothing was started' % got['reason'])
    if got['choice'] == 'wait':
        raise Refused('waits (escalation): #%s has an escalation reservation whose start is unconfirmed; '
                      'nothing was started' % n)
    if got['choice'] != 'escalation':
        return None
    pick = got['requested']
    given.update({'harness': 'claude' if pick['provider'] == 'claude-code' else pick['provider'],
                  'model': pick['model'], 'effort': pick['effort']})
    prior = case.get('prior_escalation') or {}
    return {'record': got['record'], 'edit': prior.get('id') if got['record'] and prior else None}


def posted(post, repo, n, escalated):
    if not escalated or not escalated['record']:
        return
    if escalated['edit']:
        post.edit(repo, escalated['edit'], escalated['record'])
    else:
        post.comment(repo, int(n), escalated['record'])


def main(argv):
    role = 'builder'
    if len(argv) == 6 and argv[4] == '--role':
        argv, role = argv[:4], argv[5]
    if len(argv) != 4 or argv[0] != 'choose' or not re.fullmatch(r'[1-9][0-9]{0,8}', argv[2]):
        raise Unreadable('usage: choose FLEET_FILE TICKET EVIDENCE_JSON [--role builder|small_builder]')
    try:
        text = Path(argv[1]).read_text()
    except (OSError, UnicodeDecodeError) as e:
        raise Unreadable('the fleet file is unreadable (%s)' % type(e).__name__)
    case = dict(read_evidence(argv[3]), ticket=int(argv[2]), role=role)
    got = decide(text, case)
    if got['choice'] == 'refused':
        print('refused: %s' % got['reason'])
        return 1
    if got['choice'] == 'wait':
        print('waits: %s' % got['reason'])
        return 1
    print(json.dumps(got, sort_keys=True))
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main(sys.argv[1:]))
    except Unreadable as e:
        print('escalate.py: %s' % e, file=sys.stderr)
        sys.exit(2)
