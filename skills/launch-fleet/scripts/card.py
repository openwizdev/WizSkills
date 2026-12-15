#!/usr/bin/env python3
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import unicodedata

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
PHRASE = 'Orchestrated by OpenWiz'
MARK = 'openwiz:run-card v1'
DOCS = 'https://openwiz.dev/docs/run-card'
APP = 'openwiz.dev/app'
UNKNOWN = 'unknown'
REPO = re.compile(r'[A-Za-z0-9-]+/[A-Za-z0-9_.-]+')
NUMBER = re.compile(r'[1-9][0-9]{0,8}')
VERSION = re.compile(r'(?:0|[1-9][0-9]{0,5})\.(?:0|[1-9][0-9]{0,5})\.(?:0|[1-9][0-9]{0,5})')
WORDS = re.compile(r'[A-Za-z0-9][A-Za-z0-9 ._:@+()/,-]{0,59}')
NAME = re.compile(r'[a-z0-9]+(?:-[a-z0-9]+)*')
COMMIT = re.compile(r'[0-9a-f]{7,40}')
SKILL = r'[a-z0-9]+(?:-[a-z0-9]+)*@[0-9]+\.[0-9]+\.[0-9]+'
SKILLS = re.compile(r'%s(?:, %s)*' % (SKILL, SKILL))
ROW = re.compile(r'\| *Run card *\| *(on|off) *\|')
HEAD = ['', '| Setting | Value |', '| --- | --- |']
FENCE = re.compile(r'[ \t>]*(`{3,}|~{3,})')
CELLS = re.compile(r'\|[^|]*\|[^|]*\|')
STARTED = 'launch-fleet: review started '
FAMILY = re.compile(r'Driver review: (other|same)-family')
PRIVATE = re.compile(r'\b(?:thr|loop)_[A-Za-z0-9]|\b(?:gh[opsur]_|github_pat_)[A-Za-z0-9_]')
USAGE = ('usage: card.py line OWNER/NAME SPEC | card.py show OWNER/NAME PR TICKET SPEC | '
         'card.py post OWNER/NAME PR TICKET SPEC\n'
         'line prints the presence line; show prints the run card a pull request would carry; post writes it once '
         'or edits it in place, only with one visible | Run card | on | row (contracts/presence.v1.md).\n'
         'exits: 0 done; 1 refused or unreadable; 2 usage')


class Stop(Exception):
    pass


def sibling(name):
    spec = importlib.util.spec_from_file_location('card_' + name.replace('-', '_'), HERE / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def word(value, shape=WORDS):
    return value if isinstance(value, str) and shape.fullmatch(value) and value == value.strip() else UNKNOWN


def version(adapters=None):
    adapters = os.environ.get('OPENWIZ_ADAPTERS', '') if adapters is None else adapters
    if not adapters or not os.path.isabs(adapters):
        return UNKNOWN
    program = Path(adapters).parent.parent / 'openwiz'
    if not (program.is_file() and os.access(program, os.X_OK)):
        return UNKNOWN
    try:
        r = subprocess.run([str(program), '--build-identity'], capture_output=True, text=True, timeout=30,
                           stdin=subprocess.DEVNULL)
        said = json.loads(r.stdout) if r.returncode == 0 else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return UNKNOWN
    if not isinstance(said, dict) or said.get('schema') != 'openwiz.product.v1':
        return UNKNOWN
    return word(said.get('version'), VERSION)


def harnesses(fleet_md):
    found, inside = {}, False
    for line in (fleet_md or '').replace('\r\n', '\n').split('\n'):
        if line.startswith('## '):
            inside = line == '## Models'
            continue
        cells = [c.strip() for c in line.strip()[1:-1].split('|')] if inside and line.startswith('|') else []
        if len(cells) == 5 and cells[0] in ('Builder', 'Reviewer'):
            found.setdefault(cells[0], []).append(cells[1])
    return tuple(word(found[role][0]) if len(found.get(role, [])) == 1 else UNKNOWN for role in ('Builder', 'Reviewer'))


def line(build, repo, spec, driver, builder, reviewer):
    return 'OpenWiz %s · fleet #%s in %s · driver %s · %s builds, %s reviews' % (
        word(build, VERSION), spec, repo, word(driver, NAME), word(builder), word(reviewer))


def closing(build, started, reviewed, merged):
    return 'OpenWiz %s ran this session: %d started, %d review starts, %d merged. See %s' % (
        word(build, VERSION), started, reviewed, merged, APP)


def hidden(lines, at):
    fence, comment = None, False
    for text in lines[:at]:
        mark = FENCE.match(text)
        if fence:
            if mark and mark.group(1)[0] == fence[0] and len(mark.group(1)) >= len(fence):
                fence = None
            continue
        if mark and not comment:
            fence = mark.group(1)
            continue
        rest = text
        while rest:
            pos = rest.find('-->' if comment else '<!--')
            if pos < 0:
                break
            comment, rest = not comment, rest[pos + (3 if comment else 4):]
    return bool(fence) or comment


def consent(text):
    lines = (text or '').replace('\r\n', '\n').replace('\r', '\n').split('\n')
    rows = [n for n, row in enumerate(lines)
            if re.sub(r'[`*_~\\]', '', row.strip().lstrip('|>-+ \t')).casefold().startswith('run card')
            and '|' in row]
    if not rows:
        return 'none', 'no Run card row'
    if len(rows) > 1:
        return 'refused', 'more than one Run card row'
    found = ROW.fullmatch(lines[rows[0]])
    if not found:
        return 'refused', 'Run card must be exactly on or off: ' + lines[rows[0]].strip()
    at = [n for n, row in enumerate(lines) if row == '## Presence']
    if len(at) != 1 or lines[at[0] + 1:at[0] + 4] != HEAD:
        return 'refused', 'Run card needs one ## Presence table: | Setting | Value | then | --- | --- |'
    if not (at[0] + 4 <= rows[0] and all(CELLS.fullmatch(row) for row in lines[at[0] + 4:rows[0] + 1])) \
            or hidden(lines, rows[0]):
        return 'refused', 'the Run card row is not a visible row of the ## Presence table'
    if found[1] == 'off':
        return 'off', 'the Run card row is off'
    return 'on', 'one Run card on row in the ## Presence table'


def check(body):
    if '<!--' in body or '-->' in body:
        raise Stop('refused: a run card carries no HTML comment')
    if any(unicodedata.category(c) in ('Cf', 'Cc', 'Co', 'Cs', 'Zl', 'Zp') and c != '\n' for c in body):
        raise Stop('refused: a run card carries no invisible or control character')
    if PRIVATE.search(body):
        raise Stop('refused: the body carries a private identity')
    lines = body.split('\n')
    if not lines[0].startswith('**%s ' % PHRASE) or lines.count(MARK) != 1:
        raise Stop('refused: not a run card')


def build(facts):
    driver = 'driver `%s`' % word(facts.get('driver'), NAME)

    def through(skills):
        return driver + (' · ' + skills if isinstance(skills, str) and SKILLS.fullmatch(skills) else '')

    built, reviewed = facts.get('built'), facts.get('reviewed')
    family = {'other': ' · other family', 'same': ' · same family'}.get(facts.get('family'), '')
    rows = ['| Built | %s | %s |' % (
        '%s · %s' % (word(built['harness']), word(built['model'])) if built else UNKNOWN,
        through(built['skills']) if built else driver)]
    if reviewed:
        rows.append('| Reviewed | %s · %s%s | %s |' % (word(reviewed['harness']), word(reviewed['model']), family,
                                                    through(reviewed['skills'])))
    else:
        rows.append('| Reviewed | in review%s | %s |' % (family, driver))
    merged = facts.get('merged')
    rows.append('| Merged | %s | |' % (
        'by the fleet at ' + merged[:7] if isinstance(merged, str) and COMMIT.fullmatch(merged)
        else {'left': 'left to you: this fleet run merges nothing', 'outside': 'outside this fleet session',
              'fleet': 'by the fleet'}.get(merged, 'waiting')))
    body = '\n'.join([
        '**%s %s** · ticket #%s of spec #%s · [what is this?](%s)' % (
            PHRASE, word(facts.get('version'), VERSION), facts['ticket'], facts['spec'], DOCS),
        '', '<details><summary>Run card</summary>', '',
        '| Step | Agent | Through |', '| --- | --- | --- |', *rows, '',
        "Written by OpenWiz's fleet step, not by a model. The repository's owner turns it off with the `Run card` "
        'row in `docs/agents/fleet.md`.',
        MARK, '</details>'])
    check(body)
    return body


def is_card(body):
    return isinstance(body, str) and body.startswith('**%s ' % PHRASE) and MARK in body.split('\n')


def read(repo, pr, ticket, spec, build_version, driver, merged=None):
    post, status = sibling('post'), sibling('status')
    try:
        auth = post.authors(repo)
    except post.Stop as e:
        raise Stop(str(e))
    threads = {n: post.thread(repo, n) for n in dict.fromkeys((pr, ticket))}
    if any(items is None for items in threads.values()):
        raise Stop('unknown: #%s or #%s could not be read; nothing was written' % (pr, ticket))
    ours = {n: sorted((c for c in items if post.ours(c, auth) and isinstance(c.get('body'), str)
                       and type(c.get('id')) is int), key=lambda c: c['id']) for n, items in threads.items()}
    notes = [(c['id'], f) for c in ours[ticket] for f in [status.parse(c['body'])] if f]
    url = ('https://github.com/%s/pull/%s' % (repo, pr)).lower()
    claims = [c for c in ours[pr] if c['body'].split('\n')[0].startswith(STARTED)]
    family = FAMILY.search(claims[-1]['body']) if claims else None
    built = [f for _, f in notes if f['agent'] == 'builder']
    reviewed = [f for at, f in notes if f['agent'] == 'reviewer' and claims and at > claims[-1]['id']
                and f.get('pr', '').lower() == url]
    cards = [c for c in ours[pr] if is_card(c['body'])]
    before = cards[0]['body'].split('\n') if cards else []
    kept = next((m[1] for row in before for m in [re.fullmatch(r'\| Merged \| by the fleet at ([0-9a-f]{7}) \| \|',
                                                                row)] if m), None)
    if kept and not (isinstance(merged, str) and COMMIT.fullmatch(merged)):
        merged = kept
    facts = {'version': build_version, 'driver': driver, 'ticket': ticket, 'spec': spec,
             'built': built[-1] if built else None, 'reviewed': reviewed[-1] if len(reviewed) == 1 else None,
             'family': family[1] if family else None, 'merged': merged}
    return facts, cards


def post_card(repo, pr, ticket, spec, build_version, driver, merged=None):
    post, gitread = sibling('post'), sibling('gitread')
    try:
        said, why = consent(gitread.show(repo, 'docs/agents/fleet.md', max_age=0))
    except gitread.Error:
        raise Stop('unknown: docs/agents/fleet.md could not be read; nothing was written')
    if said != 'on':
        return 'none (%s)' % why
    facts, cards = read(repo, pr, ticket, spec, build_version, driver, merged)
    body = build(facts)
    try:
        if cards:
            if cards[0]['body'] == body:
                return 'unchanged %d' % cards[0]['id']
            path = 'repos/%s/issues/comments/%d' % (repo, cards[0]['id'])
            post.write('comment %d' % cards[0]['id'], '--method', 'PATCH', path, '-f', 'body=' + body, paced=False)
            back = post.read_json('api', path)
            if not (isinstance(back, dict) and back.get('body') == body):
                raise Stop('unknown: run card %d does not read back as the edit' % cards[0]['id'])
            return 'edited %d' % cards[0]['id']
        text = post.write('#%s' % pr, '--method', 'POST', 'repos/%s/issues/%s/comments' % (repo, pr),
                          '-f', 'body=' + body)
    except post.Stop as e:
        raise Stop(str(e))
    try:
        made = json.loads(text or '')
    except ValueError:
        made = None
    if not isinstance(made, dict) or type(made.get('id')) is not int:
        raise Stop('unknown: the run card write on #%s returned no receipt; the next step reads #%s before any '
                   'retry' % (pr, pr))
    return 'posted %d' % made['id']


def main(argv):
    if len(argv) == 3 and argv[0] == 'line' and REPO.fullmatch(argv[1]) and NUMBER.fullmatch(argv[2]):
        post = sibling('post')
        text = post.gh('api', 'repos/%s/contents/docs/agents/fleet.md' % argv[1],
                       '-H', 'Accept: application/vnd.github.raw+json')
        print(line(version(), argv[1], argv[2], driver_name(text), *harnesses(text)))
        return 0
    if len(argv) == 5 and argv[0] in ('show', 'post') and REPO.fullmatch(argv[1]) \
            and all(NUMBER.fullmatch(n) for n in argv[2:]):
        try:
            if argv[0] == 'post':
                print('run card: ' + post_card(*argv[1:], version(), driver_name(repo=argv[1])))
            else:
                print(build(read(*argv[1:], version(), driver_name(repo=argv[1]))[0]))
        except Stop as e:
            print('card.py: %s' % e, file=sys.stderr)
            return 1
        return 0
    print(USAGE, file=sys.stderr)
    return 2


def driver_name(fleet_md=None, repo=None):
    try:
        r = subprocess.run([sys.executable, '-I', str(HERE / 'host.py'), 'which'], capture_output=True, text=True,
                           timeout=60, stdin=subprocess.DEVNULL)
        said = r.stdout.strip() if r.returncode == 0 else ''
    except (OSError, subprocess.TimeoutExpired):
        said = ''
    if said.startswith('host: ') and said != 'host: none':
        return word(said[len('host: '):], NAME)
    if fleet_md is None:
        try:
            fleet_md = sibling('gitread').show(repo, 'docs/agents/fleet.md')
        except Exception:
            return UNKNOWN
    drivers, inside = set(), False
    for row in (fleet_md or '').replace('\r\n', '\n').split('\n'):
        if row.startswith('## '):
            inside = row == '## Roster'
            continue
        cells = [c.strip() for c in row.strip()[1:-1].split('|')] if inside and row.startswith('|') else []
        if len(cells) == 5 and cells[0] != 'Name' and set(cells[0]) != {'-'}:
            drivers.add(cells[2])
    return word(drivers.pop(), NAME) if len(drivers) == 1 else UNKNOWN


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
