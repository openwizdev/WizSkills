#!/usr/bin/env python3
import fcntl
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_first_fleet import (CLAUDE, FAKE_GH, FIXTURES, GRILL, TICKET_FIELDS, Journey, SKILL_DIR,  # noqa: E402 -- it follows the sys.path line that finds it
                              demo_repository, fleet_md, github, setup_state, skill_steps)

ROAD = json.loads((FIXTURES / 'onboarding.json').read_text())
TEACH = (SKILL_DIR / 'teach.md').read_text()
IDEAS = (SKILL_DIR / 'ideas.md').read_text()
OTHER_GRILL = 'https://github.com/synthetic-owner/synthetic-private/issues/1#issuecomment-72'
MOMENTS = {'up-front': ('Up front', None), 'install-done': ('Install done', 0), 'where': ('Where agents run', 0),
           'missing': ('Where agents run', 1), 'grill-start': ('The grill', 0), 'grill-summary': ('The grill', 1),
           'spec': ('The spec and its video', 0), 'fleet-start': ('The fleet starting', 0),
           'pr-opened': ('A pull request opened', 0), 'reviewed': ('Reviewed', 0), 'merged': ('Merged', 0),
           'offer': ('The closing offer', 0)}
ORDER = ['up-front', 'up-front', 'up-front', 'install-done', 'where', 'grill-start', 'grill-summary', 'spec',
         'fleet-start', 'pr-opened', 'reviewed', 'merged', 'offer']


def fake_driver(path, folder, **values):
    values = dict(FAKE_DRIVER_LOG=str(folder / 'driver.log'), FAKE_DRIVER_SEEN=str(folder / 'driver-seen.log'),
                  **values)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('#!/bin/sh\nexec env %s "%s" -I "%s" "$@"\n' % (
        ' '.join('%s=%s' % (k, shlex.quote(v)) for k, v in values.items()), sys.executable,
        FIXTURES / 'fake_driver.py'))
    path.chmod(0o755)


def teach_lines():
    found = {}
    for section in TEACH.split('\n## ')[1:]:
        found[section.split('\n')[0]] = [line[2:] for line in section.split('\n') if line.startswith('> ')]
    return found


def pattern(template):
    out, at = '', 0
    for match in re.finditer(r'`?<([^>]+)>`?', template):
        out += re.escape(template[at:match.start()])
        options = match[1].split(' | ')
        out += '(?:%s)' % '|'.join(map(re.escape, options)) if len(options) > 1 else r'([^<>`]+?)'
        at = match.end()
    return re.compile(out + re.escape(template[at:]))


def says(line, moment, lines=None):
    heading, index = MOMENTS[moment]
    candidates = (lines or teach_lines())[heading]
    return any(pattern(t).fullmatch(line) for t in (candidates if index is None else [candidates[index]]))


def idea_group(choice):
    groups = {}
    for section in IDEAS.split('\n## ')[1:]:
        groups[section.split('\n')[0]] = re.findall(r'^- \*\*(.+?)\*\*', section, re.M)
    return {'A small change in a repository I have.': groups['A small change in a repository they have'],
            'A fresh project from my idea.': groups['A fresh project from an idea'],
            "Something I've always wanted to build.": groups["Something they've always wanted"]}[choice]


class Road(Journey):

    def __init__(self, case, journey):
        super().__init__(case)
        self.journey = journey
        self.repo = journey['repo']
        self.world['repo'] = self.repo
        self.world['files'] = {**self.world['files'], 'docs/agents/fleet.md': fleet_md(builder=CLAUDE, small=CLAUDE)}
        self.save_world()
        self.origin_write({'docs/agents/fleet.md': self.world['files']['docs/agents/fleet.md']})
        self.settings = {'harness': 'claude-code', 'model': 'syn-claude-model-01', 'effort': 'high'}
        repos = [demo_repository(self.repo)] if journey['existing'] else []
        self.repos.write_text(github(repos))
        fake_driver(self.dir / 'adapters/local/driver', self.dir)
        harness = self.dir / 'bin/claude'
        harness.write_text('#!/bin/sh\necho "$0 $*" >> "%s"\nexit 97\n' % (self.dir / 'harness.log'))
        harness.chmod(0o755)
        self.host_state = Path(tempfile.mkdtemp(prefix='host-state-'))
        case.addCleanup(shutil.rmtree, self.host_state, True)
        self.extra_env.update(OPENWIZ_ADAPTERS=str(self.dir / 'adapters'), OPENWIZ_LOCAL_STATE=str(self.host_state),
                              FAKE_DRIVER_LOG=str(self.dir / 'driver.log'), FAKE_GH_ARGV_LOG=str(self.dir / 'gh-argv.log'))
        self.ticket_views = self.dir / 'tickets.json'
        gh = self.dir / 'bin/gh'
        gh.write_text(
            '#!%s -I\nimport json, os, sys\nfrom pathlib import Path\na = sys.argv[1:]\n'
            "if a[:2] == ['issue', 'view'] and a[3:] == ['--json', '%s'] and Path(%r).exists():\n"
            "    print(json.dumps(json.loads(Path(%r).read_text())[a[2]]))\n    sys.exit(0)\n"
            "os.execv(%r, [%r, '-I', '-S', %r, *a])\n" % (
                sys.executable, TICKET_FIELDS, str(self.ticket_views), str(self.ticket_views), sys.executable,
                sys.executable, str(FAKE_GH)))
        gh.chmod(0o755)

    def tool(self, turn):
        if 'session' in turn:
            (self.dir / 'session.json').write_text(json.dumps(turn['session']))
        if 'progress' in turn:
            note = '<!-- openwiz:status v1 -->\nagent: builder\nstate: working\n'
            shapes = {'merged': ('CLOSED', 'COMPLETED', [1], [], []), 'in_review': ('OPEN', None, [1], [], []),
                      'building': ('OPEN', None, [], [], [note]), 'blocked': ('OPEN', None, [], [1], []),
                      'ready': ('OPEN', None, [], [], [])}
            views = {}
            for ticket, known in zip(self.tickets, turn['progress']):
                state, why, pulls, blockers, notes = shapes[known]
                views[str(ticket['number'])] = {
                    'number': ticket['number'], 'state': state, 'stateReason': why,
                    'closedByPullRequestsReferences': [{'number': 1900 + ticket['number'] % 100} for _ in pulls],
                    'blockedBy': {'nodes': [{'number': 1, 'state': 'OPEN'} for _ in blockers]},
                    'comments': [{'body': body, 'author': {'login': 'synthetic-factory[bot]'}} for body in notes]}
            self.ticket_views.write_text(json.dumps(views))
        return super().tool(turn)

    def helper(self, args):
        host = self.saved().get('host', {}).get('agents', 'cloud')
        if host == 'cloud' or args[0] not in ('launch', 'progress'):
            return super().helper(args)
        home = self.dir / 'skills'
        helper = home / 'install/scripts/first_fleet.py'
        if not helper.exists():
            helper.parent.mkdir(parents=True)
            (self.dir / 'contracts').symlink_to(SKILL_DIR.parents[1] / 'contracts', target_is_directory=True)
            shutil.copyfile(SKILL_DIR / 'scripts/first_fleet.py', helper)
            (home / 'install/teach.md').symlink_to(SKILL_DIR / 'teach.md')
            (home / 'setup').symlink_to(SKILL_DIR.parent / 'setup', target_is_directory=True)
            (home / 'to-tickets').symlink_to(SKILL_DIR.parent / 'to-tickets', target_is_directory=True)
            shutil.copytree(SKILL_DIR.parent / 'launch-fleet', home / 'launch-fleet')
            (home / 'launch-fleet/scripts/heartbeat.py').write_text(
                "from pathlib import Path\nimport sys\n"
                f"assert sys.argv[1:] == ['status', {self.repo!r}, '900'], sys.argv[1:]\n"
                "path = Path('heartbeat-status')\n"
                "print(path.read_text() if path.exists() else 'heartbeat: not installed')\n")
            (home / 'launch-fleet/scripts/session.py').write_text(
                "import json, os, sys\nfrom pathlib import Path\n"
                f"with open({str(self.dir / 'session.log')!r}, 'a') as log:\n"
                "    log.write(json.dumps({'argv': sys.argv[1:], 'adapters': os.environ.get('OPENWIZ_ADAPTERS')}) + '\\n')\n"
                f"script = json.loads(Path({str(self.dir / 'session.json')!r}).read_text())\n"
                "sys.stdout.write(script['stdout'])\nsys.exit(script['exit'])\n")
        with patch('test_first_fleet.HELPER', helper):
            return super().helper(args)

    def approvals(self):
        path = self.host_state / 'approvals.json'
        return json.loads(path.read_text()) if path.exists() else None

    def machine_approve(self, grill=GRILL, comment=90001):
        self.approve(comment=comment, grill=grill)

    def change(self, turn):
        self.world = json.loads(self.world_path.read_text())
        what = turn['world']
        if what in ('signed_out', 'signed_in'):
            repos = json.loads(self.repos.read_text())
            repos['signed_out'] = what == 'signed_out'
            self.repos.write_text(json.dumps(repos))
        elif what == 'merge_setting':
            merged = {path: self.world['branches']['openwiz/host-setting'][path]
                      for path in ('docs/agents/host.md', 'docs/agents/fleet.md')}
            self.origin_write(merged)
            self.world['files'].update(merged)
            self.world['host_pulls'][0]['state'] = 'MERGED'
            self.save_world()
        elif what == 'fleet_record':
            self.fleet_record()
        elif what == 'merged':
            pull = turn['pull']
            self.world.setdefault('onboard_pulls', []).append({
                'number': pull['number'], 'url': 'https://github.com/%s/pull/%d' % (self.repo, pull['number']),
                'title': pull['title'], 'state': 'MERGED', 'mergedAt': '2026-11-01T12:40:00Z',
                'closingIssuesReferences': [closing(self.repo, pull['closes'])]})
            self.save_world()

    def replay_road(self, stop=None, skip=None):
        results = []
        for turn in self.journey['turns']:
            if stop and stop(turn):
                break
            if skip and skip(turn):
                continue
            if 'world' in turn:
                self.change(turn)
            if 'plan' in turn:
                self.plan(turn['plan'])
            elif turn.get('approve') == 'machine':
                self.machine_approve()
            elif 'setup' in turn:
                state = setup_state(turn['setup'], repository=self.repo,
                                    settings=('claude-code', 'syn-claude-model-01', 'high'))
                host = self.saved().get('host', {}).get('agents', 'cloud')
                if host != 'cloud':
                    state['project'].update(host=host, project=None, answer_thread=None)
                    state['observations']['cloudroom']['code'] = 'cloudroom_not_needed'
                    self.options.write_text(json.dumps(dict(json.loads(self.options.read_text()), source='local')))
                self.write_setup(state)
            elif 'tool' in turn:
                results.append((turn, self.tool(turn)))
        return results

    def gh_calls(self):
        path = self.dir / 'gh-argv.log'
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def driver_seen(self):
        path = self.dir / 'driver-seen.log'
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def driver_calls(self):
        path = self.dir / 'driver.log'
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def saved(self):
        return json.loads(self.state.read_text()) if self.state.exists() else {}


def closing(repo, number):
    owner, name = repo.split('/')
    return {'number': number, 'repository': {'name': name, 'owner': {'login': owner}}}


def until(step):
    return lambda turn: turn['step'] == step


class Conversation(unittest.TestCase):

    def test_the_first_reply_explains_where_work_and_logins_stay(self):
        skill = (SKILL_DIR / 'SKILL.md').read_text()
        start = skill.split('## Where your agents run\n', 1)[1]
        self.assertRegex(start.split('For a new install', 1)[0], r'opening.*before offering a host')
        opening = ' '.join(teach_lines()['Up front'])
        with self.subTest('opening'):
            self.assertTrue(opening.startswith("OpenWiz isn't another app"))
            for fact in ('open-source', 'your computer', 'logins', 'your own GitHub', 'no OpenWiz server'):
                self.assertIn(fact, opening)
        up_front = TEACH.split('## Up front\n', 1)[1].split('\n## ', 1)[0]
        with self.subTest('picture'):
            self.assertRegex(up_front, r'(?i)you → your AI tools → your project.*conductor')

    def test_the_comparison_is_for_under_the_hood_and_results_first_uses_plain_words(self):
        pacing = TEACH.split('## One step at a time\n', 1)[1].split('\n## ', 1)[0]
        with self.subTest('optional comparison'):
            self.assertRegex(pacing, r'(?m)^For under-the-hood, .*show \*\*Under the hood\*\*')
            self.assertIn('## Under the hood\n', TEACH)
            table = TEACH.split('## Under the hood\n', 1)[1].split('\n## ', 1)[0]
            rows = [tuple(cell.strip() for cell in line.split('|')[1:-1])
                    for line in table.splitlines() if line.startswith('|')]
            self.assertEqual(rows[0], ('', 'Agent platforms', 'OpenWiz'))
            self.assertEqual([row[0] for row in rows[2:]],
                             ['Where it runs', 'Your logins', 'Your work', 'Server', 'Who owns it'])
            self.assertIn('Apache-2.0', rows[-1][2])
        with self.subTest('default vocabulary'):
            self.assertRegex(pacing, r'(?m)^For results-first, .*Never use `kernel` or `ADE`')
            for journey in ROAD['journeys']:
                for turn in journey['turns']:
                    self.assertNotRegex(turn.get('agent', ''), r'(?i)\b(kernel|ade)\b')

    def test_terms_are_taught_at_the_choices_where_they_matter(self):
        skill = (SKILL_DIR / 'SKILL.md').read_text()
        plain = TEACH.split('## Plain words\n', 1)[1].split('\n## ', 1)[0]
        for term in ('orchestrator', 'config', 'issue', 'branch', 'CI', 'commit'):
            with self.subTest(term=term):
                self.assertRegex(plain, rf'(?m)^  \| {term} \| [^|]+\|$')
        connect = skill.split('### 3. Connect\n', 1)[1].split('\n### ', 1)[0]
        with self.subTest('project settings'):
            self.assertIn('**Project settings**', connect)
            self.assertRegex(TEACH, r'(?m)^Show .*agents.*in use')
        grill = skill.split('### 4. Grill\n', 1)[1].split('\n### ', 1)[0]
        with self.subTest('business vocabulary'):
            self.assertIn('**Your business**', grill)
            self.assertRegex(teach_lines().get('Your business', [''])[0], r'(?i)your business.*\(ontologies\).*\?')
        watch = skill.split('### 9. Watch\n', 1)[1].split('\n## ', 1)[0]
        with self.subTest('second tool on a cloud host'):
            self.assertRegex(watch, r'(?m)^After the first verified merge, .*\*\*Another AI tool\*\*')
            self.assertRegex(teach_lines().get('Another AI tool', [''])[0], r'(?i)one AI tool.*\(driver\)')

    def test_a_restart_recovers_detail_before_asking_and_saves_it_on_entering_the_road(self):
        skill = (SKILL_DIR / 'SKILL.md').read_text()
        resume = skill.split('## Resume\n', 1)[1].split('\n## 1. ', 1)[0]
        teach = skill.split('## 5. Teach\n', 1)[1].split('\n## 6. ', 1)[0]
        road = skill.split('## 6. The onboarding road\n', 1)[1].split('\n### 1. ', 1)[0]
        with self.subTest('continuation before state exists'):
            self.assertIn('`with detail <results-first|under-the-hood>`', resume)
            self.assertIn('recovered detail choice before asking', teach)
        with self.subTest('saved choice and failed read'):
            self.assertRegex(resume, r'`Detail:`[^\n]*takes precedence')
            self.assertRegex(resume, r'read fails[^\n]*before (?:asking|saving)')
        with self.subTest('handoff to first-fleet state'):
            self.assertRegex(road, r'On entering this step[^\n]*save[^\n]*`first_fleet.py detail --level')

    def test_cli_usage_documents_the_detail_query_and_setter(self):
        result = subprocess.run([sys.executable, '-I', str(SKILL_DIR / 'scripts/first_fleet.py')],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn('first_fleet.py detail --state FILE [--level LEVEL]',
                      [line.strip() for line in result.stdout.splitlines()])

    def test_the_skill_says_each_moment_in_order_and_asks_no_plan_approval(self):
        text = (SKILL_DIR / 'SKILL.md').read_text()
        headings = ['Up front', 'Install done', 'Where agents run', 'The grill', 'The spec and its video',
                    'The fleet starting', 'A pull request opened', 'Reviewed', 'Merged', 'The closing offer']
        at = [text.find('**%s**' % h) for h in headings]
        self.assertNotIn(-1, at, dict(zip(headings, at)))
        self.assertEqual(at, sorted(at))
        for words in ('ideas.md', 'teach.md', 'grill --confirmed', 'first-merge'):
            self.assertIn(words, text)
        self.assertNotRegex(text, r'(?i)exact-plan approval|approve the plan|demo repository \(recommended\)')

    def test_setup_preferences_do_not_authorize_the_next_effect(self):
        skill = (SKILL_DIR / 'SKILL.md').read_text()
        connect = skill.split('### 3. Connect\n', 1)[1].split('\n### ', 1)[0]
        self.assertNotRegex(connect, r"(?i)one yes accepts all|without asking again|on the block's yes")
        self.assertIn('fresh yes for each effect', connect)
        self.assertIn('Only the user', connect)
        self.assertNotRegex(TEACH, r'(?i)helpers start planning and building')

    def test_the_owner_steers_through_the_orchestrator_never_by_video_comment(self):
        text = (SKILL_DIR / 'SKILL.md').read_text()
        plan = text.split('### 7. Plan\n', 1)[1].split('\n### ', 1)[0]
        self.assertIn('steers through the orchestrator', plan)
        for name, words in (('SKILL.md', text), ('teach.md', TEACH)):
            self.assertNotRegex(words, r'(?i)comment[^.\n]*\bto steer\b|\bsteer[^.\n]*\bby comment|stop, reset, or anything else',
                                name)
        for journey in ROAD['journeys']:
            said = ' '.join(t.get('agent', '') for t in journey['turns'])
            self.assertNotRegex(said, r'(?i)comment[^.]*\bsteer|\bsteer[^.]*comment', journey['name'])

    def test_each_road_follows_the_skills_steps_in_order(self):
        steps = skill_steps()
        for journey in ROAD['journeys']:
            with self.subTest(journey['name']):
                seen = [turn['step'] for turn in journey['turns']]
                self.assertEqual(sorted(set(seen), key=steps.index), steps)
                self.assertEqual(seen, sorted(seen, key=steps.index))

    def test_every_moment_says_its_teach_line_in_order(self):
        lines = teach_lines()
        for journey in ROAD['journeys']:
            with self.subTest(journey['name']):
                said = [t for t in journey['turns'] if 'say' in t]
                spoken = [t['say'] for t in said if t['say'] != 'missing']
                self.assertEqual(spoken, ORDER)
                for turn in said:
                    if journey['host'] == 'local' and turn['say'] == 'fleet-start':
                        self.assertTrue(pattern(lines['The fleet starting'][1]).fullmatch(turn['agent']), turn['agent'])
                    else:
                        self.assertTrue(says(turn['agent'], turn['say'], lines), (turn['say'], turn['agent']))
                    self.assertNotRegex(turn['agent'], r'<[^>]+>')
                self.assertEqual([t['agent'] for t in said[:3]], lines['Up front'])
        self.assertTrue(any(t.get('say') == 'missing' for j in ROAD['journeys'] for t in j['turns']))

    def test_teach_has_plain_words_section_with_help_line(self):
        self.assertIn('\n## Plain words\n', TEACH)
        plain = TEACH.split('\n## Plain words\n', 1)[1].split('\n## ', 1)[0]
        self.assertIn("Stuck? I'll set it up with you, free 15 min: https://openwiz.dev/help/", plain)

    def test_the_idea_yes_is_separate_from_planning_and_launch(self):
        for journey in ROAD['journeys']:
            with self.subTest(journey['name']):
                turns = journey['turns']
                yes = next(i for i, t in enumerate(turns) if t.get('say') == 'grill-summary') + 1
                self.assertEqual(turns[yes].get('user'), 'Yes.')
                offer = next(i for i, t in enumerate(turns) if t.get('say') == 'offer')
                asked = [t for t in turns[yes + 1:offer] if '?' in t.get('agent', '')]
                local = journey['host'] == 'local'
                self.assertEqual([t.get('gate') or t.get('asks') for t in asked if 'gate' in t or 'asks' in t],
                                 ['permission_mode', 'write', 'write_plan', 'start_fleet'] if local
                                 else ['write_plan', 'start_fleet'])
                plan = next(i for i, t in enumerate(turns) if 'plan' in t)
                self.assertEqual(turns[plan - 1].get('permits'), ['write_plan'])
                self.assertEqual(turns[plan - 2].get('gate'), 'write_plan')
                where = 'on this machine' if local else 'in Cloudroom'
                self.assertTrue(asked[-1]['agent'].startswith('Start the fleet %s now? It can cost money: ' % where))
                self.assertFalse([t for t in turns if re.search(r'(?i)\bapprove\b', t.get('agent', ''))])
                launch = [t['tool'] for t in turns if t.get('tool', [''])[0] == 'launch']
                self.assertEqual(launch, [['launch', '--spec', '900'],
                                          ['launch', '--spec', '900', '--yes', '--confirm', '@preview']]
                                 + ([] if local else [['launch', '--spec', '900']]))

    def test_every_gate_is_asked_before_its_effect(self):
        for journey in ROAD['journeys']:
            with self.subTest(journey['name']):
                turns, granted = journey['turns'], set()
                connects = [t['gate'] for t in turns if t['step'] == 'connect' and 'gate' in t]
                self.assertEqual(connects, ['service_issue', 'prepare', 'identity', 'setup'])
                for i, turn in enumerate(turns):
                    granted.update(turn.get('permits', []))
                    args = turn.get('tool', [])
                    if args[:1] == ['create-repo'] and '--yes' in args:
                        self.assertIn('create_repository', granted)
                    if args[:1] == ['setting'] and '--yes' in args:
                        self.assertIn('write', granted)
                    if args[:1] == ['launch'] and '--yes' in args:
                        self.assertEqual(turns[i - 1].get('permits'), ['start_fleet'])
                    if args[:1] == ['continue']:
                        self.assertIn('setup', granted)
                    if 'gate' in turn:
                        self.assertIn('?', turn['agent'])
                        self.assertEqual(turns[i + 1].get('permits'), [turn['gate']])

    def test_ideas_come_from_the_chosen_group_and_the_user_picks(self):
        for journey in ROAD['journeys']:
            with self.subTest(journey['name']):
                offer = next(t for t in journey['turns'] if 'ideas' in t)
                self.assertTrue(set(offer['ideas']) <= set(idea_group(journey['choice'])))
                self.assertTrue(2 <= len(offer['ideas']) <= 3)


class Replay(unittest.TestCase):

    def test_each_choice_reaches_its_first_merge_and_the_closing_offer(self):
        for journey in ROAD['journeys']:
            with self.subTest(journey['name']):
                road = Road(self, journey)
                if journey['host'] == 'local':
                    (road.dir / 'bin/room-cli').unlink()
                    self.assertIsNone(shutil.which('room-cli', path=road.env()['PATH']))
                for turn, result in road.replay_road():
                    self.assertEqual(result.returncode, turn['exit'], (turn['tool'], result.stdout, result.stderr))
                self.assertEqual(road.spawns(), [], "the start is launch-fleet's own path, never a one-off thread")
                outputs = {tuple(args): result.stdout for args, result in road.calls}
                launches = [result.stdout for args, result in road.calls if args == ['launch', '--spec', '900']]
                ask = next(t['agent'] for t in journey['turns'] if t.get('gate') == 'start_fleet')
                self.assertIn(ask, launches[0].splitlines())
                yes = next(result.stdout for args, result in road.calls if args[:4] == ['launch', '--spec', '900', '--yes'])
                fleet = next(t['agent'] for t in journey['turns'] if t.get('say') == 'fleet-start')
                if journey['host'] == 'local':
                    self.assertIn(fleet, yes.splitlines(), 'the session in this chat is the start')
                    sessions = [json.loads(line) for line in (road.dir / 'session.log').read_text().splitlines()]
                    self.assertEqual(sessions, [{'argv': ['run', road.repo, '--spec', '900', '--harness', 'claude',
                                                          '--model', 'syn-claude-model-01'],
                                                 'adapters': str(road.dir / 'adapters')}])
                    self.assertNotIn("launch-fleet's Launch section", yes)
                    self.assertNotIn('Starting one', yes)
                else:
                    self.assertNotIn(fleet, yes.splitlines(), 'not before the activation record reads back')
                    self.assertIn(fleet, launches[-1].splitlines())
                if journey['host'] == 'local':
                    self.assertEqual(sum(args == ['mode'] for args, _ in road.calls), 1)
                    self.assertEqual(road.saved()['mode']['mode'], 'acceptEdits')
                    self.assertIn('Host: local', road.world['files']['docs/agents/host.md'])
                    self.assertEqual([c for c in road.logged() if c['form'] == 'fleet'], [],
                                     'a local fleet reads progress from GitHub, never through CloudRoom')
                    watched = [r.stdout for args, r in road.calls if args[:1] == ['progress']]
                    self.assertIn('#%d merged' % road.tickets[0]['number'], watched[-1].splitlines())
                adapters = 'OPENWIZ_ADAPTERS=%s' % (road.dir / 'adapters')
                self.assertNotIn(adapters, yes, 'the session gets the local driver itself; no loop to give it to')
                update = next(t['agent'] for t in journey['turns'] if t.get('agent', '').startswith(
                    'The helpers are working.'))
                plan_link = update.rsplit(' ', 1)[1].removesuffix('.')
                first_progress = next(r for args, r in road.calls if args[0] == 'progress')
                self.assertIn('Plan: ' + plan_link, first_progress.stdout.splitlines())
                merged = outputs[('first-merge', '--pr', '911')].splitlines()
                for moment in ('merged', 'offer'):
                    said = next(t['agent'] for t in journey['turns'] if t.get('say') == moment)
                    self.assertIn(said, merged)
                self.assertEqual(road.saved()['grill'], GRILL)
                self.assertFalse((road.dir / 'harness.log').exists())
                self.assertTrue(road.driver_calls())
                self.assertEqual({tuple(c) for c in road.driver_calls()}, {('version',)})


class Where(unittest.TestCase):
    def road(self, name='small-change'):
        return Road(self, next(j for j in ROAD['journeys'] if j['name'] == name))

    def test_a_missing_github_sign_in_is_walked_through_and_no_login_is_touched(self):
        road = self.road()
        road.change({'world': 'signed_out'})
        result = road.helper(['where', '--agents', 'local', '--yes'])
        self.assertEqual(result.returncode, 5, result.stdout)
        missing = [line for line in result.stdout.splitlines() if says(line, 'missing')]
        self.assertEqual(len(missing), 1, result.stdout)
        self.assertIn('https://github.com/login', missing[0])
        self.assertNotIn('host', road.saved())
        self.assertFalse([c for c in road.gh_calls() if c[:1] == ['auth']])

    def test_this_machine_needs_the_local_driver_and_a_harness_here(self):
        road = self.road()
        (road.dir / 'bin/claude').unlink()
        result = road.helper(['where', '--agents', 'local', '--yes'])
        self.assertEqual(result.returncode, 5, result.stdout)
        self.assertTrue([line for line in result.stdout.splitlines() if says(line, 'missing')], result.stdout)
        self.assertNotIn('host', road.saved())
        road = self.road()
        (road.dir / 'adapters/local/driver').unlink()
        result = road.helper(['where', '--agents', 'local', '--yes'])
        self.assertEqual(result.returncode, 5, result.stdout)
        self.assertIn('local driver', result.stdout)
        self.assertNotIn('host', road.saved())

    def test_the_answer_is_recorded_only_on_yes_with_its_cost(self):
        road = self.road()
        preview = road.helper(['where', '--agents', 'cloud'])
        self.assertEqual(preview.returncode, 12, preview.stdout)
        self.assertIn('Cloud Credits', preview.stdout)
        self.assertNotIn('host', road.saved())
        local = road.helper(['where', '--agents', 'local', '--yes'])
        self.assertEqual(local.returncode, 0, local.stdout)
        self.assertEqual(road.saved()['host'], {'agents': 'local', 'harnesses': ['claude-code'],
                                                'adapters': str(road.dir / 'adapters')})
        self.assertEqual(road.driver_calls(), [['version'], ['version']])


class Setting(unittest.TestCase):
    def connected(self, name='small-change'):
        road = Road(self, next(j for j in ROAD['journeys'] if j['name'] == name))
        road.replay_road(stop=lambda t: t.get('tool', [''])[0] == 'setting')
        return road

    def test_this_machine_opens_one_host_setting_pull_request_only_on_yes(self):
        road = self.connected()
        preview = road.helper(['setting'])
        self.assertEqual(preview.returncode, 12, preview.stdout)
        self.assertEqual(json.loads(road.world_path.read_text()).get('host_pulls', []), [])
        for _ in range(2):
            result = road.helper(['setting', '--yes'])
            self.assertEqual(result.returncode, 0, result.stdout)
        world = json.loads(road.world_path.read_text())
        self.assertEqual(len(world['host_pulls']), 1)
        text = world['branches']['openwiz/host-setting']['docs/agents/host.md']
        self.assertEqual(re.findall(r'(?m)^Host:.*$', text), ['Host: local'])
        self.assertEqual(road.saved()['setting']['state'], 'opened')

    def test_cloudroom_writes_no_host_file_and_a_conflicting_one_is_never_overwritten(self):
        road = self.connected('fresh-project')
        result = road.helper(['setting'])
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertNotIn('branches', json.loads(road.world_path.read_text()))
        road = self.connected('fresh-project')
        road.origin_write({'docs/agents/host.md': '# Host\n\nHost: local\n'})
        result = road.helper(['setting', '--yes'])
        self.assertEqual(result.returncode, 5, result.stdout)
        self.assertIn('Host: local', result.stdout)
        self.assertNotIn('host_pulls', json.loads(road.world_path.read_text()))


class Launch(unittest.TestCase):
    def planned(self, name='fresh-project', grill=GRILL):
        road = Road(self, next(j for j in ROAD['journeys'] if j['name'] == name))
        road.replay_road(stop=lambda t: t.get('approve'))
        road.machine_approve(grill=grill)
        self.assertEqual(road.helper(['spec', '--spec', '900', '--repo', road.repo]).returncode, 0)
        return road

    def test_only_the_machine_approval_of_this_grill_starts_the_fleet(self):
        road = self.planned(grill=OTHER_GRILL)
        road.room_script.write_text(json.dumps({'spawn': [{'exit': 0, 'stdout': ''}]}))
        result = road.helper(['launch', '--spec', '900'])
        self.assertEqual(result.returncode, 5, result.stdout)
        self.assertIn('grill', result.stdout)
        road.approve(comment=90003, human=True)
        result = road.helper(['launch', '--spec', '900'])
        self.assertEqual(result.returncode, 5, result.stdout)
        self.assertEqual(road.spawns(), [])

    def test_no_launch_without_the_grills_yes_or_the_hosts_answer(self):
        road = self.planned()
        saved = road.saved()
        self.assertEqual(saved.pop('grill', None), GRILL)
        road.state.write_text(json.dumps(saved))
        result = road.helper(['launch', '--spec', '900'])
        self.assertEqual(result.returncode, 5, result.stdout)
        saved.pop('host')
        saved['grill'] = GRILL
        road.state.write_text(json.dumps(saved))
        result = road.helper(['launch', '--spec', '900'])
        self.assertEqual(result.returncode, 5, result.stdout)
        self.assertEqual(road.spawns(), [])

    def test_this_machine_waits_for_the_merged_host_setting(self):
        road = Road(self, next(j for j in ROAD['journeys'] if j['name'] == 'always-wanted'))
        road.replay_road(stop=lambda t: t.get('tool', [''])[0] == 'launch', skip=lambda t: t.get('world') == 'merge_setting')
        road.room_script.write_text(json.dumps({'spawn': [{'exit': 0, 'stdout': ''}]}))
        result = road.helper(['launch', '--spec', '900'])
        self.assertEqual(result.returncode, 5, result.stdout)
        self.assertIn('host setting', result.stdout)
        road.origin_write({'docs/agents/host.md': 'Host: local\nHost: boat\n'})
        result = road.helper(['launch', '--spec', '900'])
        self.assertEqual(result.returncode, 5, result.stdout)
        self.assertIn('exactly one `Host: <name>` line', result.stdout)
        self.assertEqual(road.spawns(), [])


class SteeringOff(unittest.TestCase):

    def test_a_spec_with_its_video_and_the_one_time_notice_still_launches(self):
        road = Road(self, next(j for j in ROAD['journeys'] if j['name'] == 'fresh-project'))
        road.replay_road(stop=lambda t: t.get('tool', [''])[0] == 'launch')
        road.world = json.loads(road.world_path.read_text())
        road.world['issues'][0]['comments'] += [
            {'id': 90010, 'at': '2026-11-01T10:30:00Z', 'body': '[Watch the narrated spec](https://openwiz.dev/app/'
             'videos/syn-900)\n\nComment here to steer: stop, reset, or anything else.'},
            {'id': 90011, 'at': '2026-11-01T10:40:00Z', 'body': 'stop'}]
        road.save_world()
        notice = subprocess.run(['sh', str(SKILL_DIR.parent / 'launch-fleet/scripts/fleet.sh'), 'spec', '900'],
                                env=road.env(), cwd=road.dir, capture_output=True, text=True, timeout=300)
        self.assertEqual([line for line in notice.stdout.splitlines() if 'steer' in line],
                         ['look #900: comments on the video steer nothing until the identity separation of OpenWiz '
                          '#1402 is verified; the owner steers through the orchestrator'], notice.stdout + notice.stderr)
        road.room_script.write_text(json.dumps({'spawn': [{'exit': 0, 'stdout': ''}]}))
        preview = road.helper(['launch', '--spec', '900'])
        self.assertEqual(preview.returncode, 12, preview.stdout)
        yes = road.helper(['launch', '--spec', '900', '--yes', '--confirm',
                           re.findall(r'(?m)^Confirmation: ([0-9a-f]{64})$', preview.stdout)[0]])
        self.assertEqual(yes.returncode, 0, yes.stdout)
        road.change({'world': 'fleet_record'})
        started = road.helper(['launch', '--spec', '900'])
        self.assertEqual(started.returncode, 0, started.stdout)
        self.assertEqual(road.saved()['launch']['state'], 'started')
        self.assertEqual(road.spawns(), [])


class LaunchYes(unittest.TestCase):

    def test_no_fleet_starts_without_the_yes_that_names_the_host_and_its_cost(self):
        for name, where in (('fresh-project', 'in Cloudroom'), ('always-wanted', 'on this machine')):
            with self.subTest(name):
                road = Road(self, next(j for j in ROAD['journeys'] if j['name'] == name))
                road.replay_road(stop=lambda t: t.get('tool', [''])[0] == 'launch')
                road.room_script.write_text(json.dumps({'spawn': [{'exit': 0, 'stdout': ''}]}))
                (road.dir / 'session.json').write_text(json.dumps({'exit': 130, 'stdout': ''}))
                preview = road.helper(['launch', '--spec', '900'])
                self.assertEqual(preview.returncode, 12, preview.stdout)
                self.assertEqual(road.spawns(), [])
                ask = [line for line in preview.stdout.splitlines() if '?' in line]
                self.assertEqual(len(ask), 1, preview.stdout)
                self.assertIn(where, ask[0])
                self.assertIn('can cost money', ask[0])
                digest = re.findall(r'(?m)^Confirmation: ([0-9a-f]{64})$', preview.stdout)
                self.assertEqual(len(digest), 1, preview.stdout)
                bare = road.helper(['launch', '--spec', '900', '--yes'])
                self.assertEqual(bare.returncode, 2, bare.stdout)
                other = road.helper(['launch', '--spec', '900', '--yes', '--confirm', '0' * 64])
                self.assertEqual(other.returncode, 5, other.stdout)
                self.assertEqual(road.spawns(), [], 'no fleet starts without the yes to this preview')
                said_yes = road.helper(['launch', '--spec', '900', '--yes', '--confirm', digest[0]])
                self.assertEqual(said_yes.returncode, 0, said_yes.stdout)
                self.assertEqual(road.saved()['launch']['state'], 'started' if where == 'on this machine'
                                 else 'authorized', 'only that yes hands the start over')
                self.assertEqual((road.dir / 'session.log').exists(), where == 'on this machine')
                self.assertEqual(road.spawns(), [])


class Drivers(unittest.TestCase):

    def road(self, name='fresh-project', boat=None):
        road = Road(self, next(j for j in ROAD['journeys'] if j['name'] == name))
        fake_driver(road.dir / 'adapters/cloudroom/driver', road.dir, FAKE_DRIVER_NAME='cloudroom')
        fake_driver(road.dir / 'adapters/boat/driver', road.dir, **(boat or {'FAKE_DRIVER_NAME': 'boat'}))
        boat = road.dir / 'bin/boat'
        boat.write_text('#!/bin/sh\necho "$0 $*" >> "%s"\nexit 97\n' % (road.dir / 'boat.log'))
        boat.chmod(0o755)
        return road

    def test_a_build_with_the_local_cloudroom_and_boat_drivers_offers_all_three(self):
        road = self.road()
        offer = road.helper(['where'])
        self.assertEqual(offer.returncode, 12, offer.stdout)
        offered = re.findall(r'(?m)^- (\S+): (.+)$', offer.stdout)
        self.assertEqual([name for name, _ in offered], ['local', 'cloud', 'boat'], offer.stdout)
        self.assertIn('boat.dev', dict(offered)['boat'])
        self.assertNotIn('Not offered', offer.stdout)
        self.assertNotIn('host', road.saved())
        self.assertFalse((road.dir / 'boat.log').exists(), 'only version is called: nothing starts on boat.dev')

    def test_a_driver_whose_version_fails_is_not_offered_and_the_road_says_why(self):
        for boat, why in (({'FAKE_DRIVER_NAME': 'boat', 'FAKE_DRIVER_FAIL': '1'}, 'failed (exit 1)'),
                          ({'FAKE_DRIVER_NAME': 'local'}, 'names another driver')):
            with self.subTest(why):
                road = self.road(boat=boat)
                offer = road.helper(['where'])
                self.assertEqual(offer.returncode, 12, offer.stdout)
                self.assertEqual(re.findall(r'(?m)^- (\S+):', offer.stdout), ['local', 'cloud'], offer.stdout)
                refused = [line for line in offer.stdout.splitlines() if line.startswith('Not offered: ')]
                self.assertEqual(len(refused), 1, offer.stdout)
                self.assertTrue(refused[0].startswith('Not offered: boat: '), refused[0])
                self.assertIn(why, refused[0])
                self.assertNotIn('synthetic: not signed in', offer.stdout, "the driver's own words stay off the road")
                picked = road.helper(['where', '--agents', 'boat', '--yes'])
                self.assertEqual(picked.returncode, 5, picked.stdout)
                self.assertNotIn('host', road.saved())

    def test_picking_boat_writes_the_host_line_launch_fleet_reads_after_the_same_preview_and_yes(self):
        road = self.road()
        preview = road.helper(['where', '--agents', 'boat'])
        self.assertEqual(preview.returncode, 12, preview.stdout)
        self.assertIn('boat.dev', preview.stdout)
        self.assertIn('bills', preview.stdout)
        self.assertNotIn('host', road.saved())
        self.assertEqual(road.helper(['where', '--agents', 'boat', '--yes']).returncode, 0)
        self.assertEqual(road.saved()['host'], {'agents': 'boat', 'harnesses': [],
                                                'adapters': str(road.dir / 'adapters')})
        road.replay_road(stop=lambda t: t.get('tool', [''])[0] == 'setting',
                         skip=lambda t: t.get('tool', [''])[0] == 'where')
        self.assertEqual(road.saved()['choices']['agents'], 'boat')
        self.assertEqual(road.helper(['mode']).returncode, 5, 'a permission mode is for this machine only')
        preview = road.helper(['setting'])
        self.assertEqual(preview.returncode, 12, preview.stdout)
        self.assertIn('`Host: boat`', preview.stdout)
        self.assertNotIn('host_pulls', json.loads(road.world_path.read_text()))
        wrote = road.helper(['setting', '--yes'])
        self.assertEqual(wrote.returncode, 0, wrote.stdout + wrote.stderr)
        world = json.loads(road.world_path.read_text())
        self.assertEqual(len(world['host_pulls']), 1)
        branch = world['branches']['openwiz/host-setting']
        changed = sorted(p for p in set(branch) | set(world['files']) if branch.get(p) != world['files'].get(p))
        self.assertEqual(changed, ['docs/agents/host.md'], 'only the host line; no permission mode row')
        self.assertEqual(re.findall(r'(?m)^Host:.*$', branch['docs/agents/host.md']), ['Host: boat'])
        road.origin_write({'docs/agents/host.md': branch['docs/agents/host.md']})
        world['host_pulls'][0]['state'] = 'MERGED'
        road.world = world
        road.save_world()
        which = subprocess.run([sys.executable, '-I', str(SKILL_DIR.parent / 'launch-fleet/scripts/host.py'), 'which'],
                               env=road.env(), capture_output=True, text=True, cwd=road.dir, timeout=60)
        self.assertEqual(which.stdout.strip(), 'host: boat', which.stderr)
        road.replay_road(stop=lambda t: t.get('tool', [''])[0] == 'launch',
                         skip=lambda t: 'world' in t or t.get('tool', [''])[0] != 'spec' and 'tool' in t
                         or 'setup' in t)
        road.room_script.write_text(json.dumps({'spawn': [{'exit': 0, 'stdout': ''}]}))
        launch = road.helper(['launch', '--spec', '900'])
        self.assertEqual(launch.returncode, 12, launch.stdout)
        ask = [line for line in launch.stdout.splitlines() if '?' in line]
        self.assertEqual(len(ask), 1, launch.stdout)
        self.assertIn('on boat.dev', ask[0])
        self.assertIn('can cost money', ask[0])
        self.assertIn('bills', ask[0])
        digest = re.findall(r'(?m)^Confirmation: ([0-9a-f]{64})$', launch.stdout)[0]
        said_yes = road.helper(['launch', '--spec', '900', '--yes', '--confirm', digest])
        self.assertEqual(said_yes.returncode, 0, said_yes.stdout)
        self.assertIn('OPENWIZ_ADAPTERS=%s' % (road.dir / 'adapters'), said_yes.stdout)
        self.assertIn('local heartbeat', said_yes.stdout)
        self.assertNotIn('Starting one', said_yes.stdout)
        self.assertEqual(road.spawns(), [])
        self.assertFalse((road.dir / 'boat.log').exists(), 'the road itself never runs boat')


    def test_r1_a_version_probe_gets_no_caller_variable_and_no_stdin(self):
        road = self.road()
        road.extra_env.update(SYNTHETIC_ONBOARD_TOKEN='synthetic-marker-not-a-credential',
                              SYNTHETIC_CALLER_MARKER='synthetic-marker')
        argv = [sys.executable, '-I', str(SKILL_DIR / 'scripts/first_fleet.py'), 'where', '--state', str(road.state)]
        offer = subprocess.run(argv, env=road.env(), input='', capture_output=True, text=True, cwd=road.dir,
                               timeout=120)
        self.assertEqual(offer.returncode, 12, offer.stdout)
        seen = road.driver_seen()
        self.assertEqual(sorted(s['name'] for s in seen), ['boat', 'local'], 'cloudroom is offered as cloud, unprobed')
        for call in seen:
            self.assertEqual(call['argv'], ['version'])
            self.assertNotIn('SYNTHETIC_ONBOARD_TOKEN', call['env'])
            self.assertNotIn('SYNTHETIC_CALLER_MARKER', call['env'])
            self.assertIn('PATH', call['env'])
            self.assertTrue(call['stdin_null'], call)

    def test_r2_a_version_answer_outside_driver_v1s_schema_is_not_offered(self):
        good = {'driver': 'boat', 'records': ['openwiz:records v1'], 'can': ['start', 'wake', 'stop', 'own-sandbox']}
        bad = [dict(good, records=[1]), dict(good, records=[]), dict(good, records=['openwiz:records v2']),
               dict(good, records=['openwiz:records v1', 'openwiz:records v1']),
               dict(good, can=['start', 'wake', 'stop', 'fly']), dict(good, can=['start', 'start', 'wake', 'stop']),
               dict(good, can=['start', 'wake']), dict(good, extra=True), dict(good, driver=7), ['boat']]
        for answer in [good] + bad:
            with self.subTest(answer=answer):
                road = self.road(boat={'FAKE_DRIVER_NAME': 'boat', 'FAKE_DRIVER_ANSWER': json.dumps(answer)})
                offer = road.helper(['where'])
                self.assertEqual(offer.returncode, 12, offer.stdout)
                offered = re.findall(r'(?m)^- (\S+):', offer.stdout)
                if answer is good:
                    self.assertEqual(offered, ['local', 'cloud', 'boat'], offer.stdout)
                    continue
                self.assertEqual(offered, ['local', 'cloud'], offer.stdout)
                self.assertEqual(re.findall(r'(?m)^Not offered: (\S+): ', offer.stdout), ['boat'], offer.stdout)

    def test_r3_each_driver_host_says_where_its_login_lives_even_with_its_cli_installed(self):
        road = self.road()
        fake_driver(road.dir / 'adapters/acme/driver', road.dir, FAKE_DRIVER_NAME='acme')
        boat = road.helper(['where', '--agents', 'boat'])
        self.assertEqual(boat.returncode, 12, boat.stdout)
        self.assertIn('Login: held by boat.dev', boat.stdout)
        self.assertIn('dashboard', boat.stdout)
        ask = [line for line in boat.stdout.splitlines() if line.endswith('?')]
        self.assertEqual(len(ask), 1, boat.stdout)
        self.assertIn('signed in', ask[0])
        self.assertFalse((road.dir / 'boat.log').exists(), 'the user signs in; the road never runs boat')
        acme = road.helper(['where', '--agents', 'acme'])
        self.assertEqual(acme.returncode, 12, acme.stdout)
        self.assertIn('https://github.com/openwizdev/OpenWiz/blob/main/adapters/acme/README.md', acme.stdout)
        self.assertIn('Login:', acme.stdout)

    def test_r4_resuming_before_the_host_lists_from_the_build_and_previews_before_the_yes(self):
        road = self.road()
        out = road.helper(['next']).stdout
        self.assertIn('where --build <build>', out)
        preview = 'where --agents <the pick> --build <build>'
        self.assertIn(preview, out)
        self.assertLess(out.index(preview), out.index('--yes'), out)
        self.assertNotRegex(out, r'<the pick>[^.;]*--yes')


class PermissionMode(unittest.TestCase):

    def road(self, name):
        return Road(self, next(j for j in ROAD['journeys'] if j['name'] == name))

    def test_the_question_explains_each_mode_and_picks_none_for_the_owner(self):
        road = self.road('small-change')
        road.replay_road(stop=lambda t: t.get('tool') == ['mode'])
        asked = road.helper(['mode'])
        self.assertEqual(asked.returncode, 12, asked.stdout)
        listed = re.findall(r'(?m)^- (\S+): (.+)$', asked.stdout)
        self.assertEqual([m for m, _ in listed], ['default', 'acceptEdits', 'bypassPermissions'], asked.stdout)
        self.assertTrue(all(len(why.split()) >= 5 for _, why in listed), 'each mode explained in plain words')
        self.assertNotRegex(asked.stdout, r'(?i)recommend|default choice|\(suggested\)')
        self.assertNotIn('mode', road.saved())
        wider = road.helper(['mode', '--mode', 'danger-full-access'])
        self.assertEqual(wider.returncode, 5, wider.stdout)
        self.assertNotIn('mode', road.saved())
        picked = road.helper(['mode', '--mode', 'acceptEdits'])
        self.assertEqual(picked.returncode, 0, picked.stdout)
        self.assertEqual(road.saved()['mode'], {'harness': 'claude-code', 'mode': 'acceptEdits'})
        self.assertFalse([c for c in road.gh_calls() if c[:1] == ['auth']])
        road = self.road('fresh-project')
        road.replay_road(stop=until('setting'))
        self.assertEqual(road.helper(['mode']).returncode, 5, 'Cloudroom asks no local permission mode')

    def test_no_fleet_starts_on_this_machine_before_the_mode_is_saved(self):
        road = self.road('always-wanted')
        road.replay_road(stop=lambda t: t.get('tool') == ['mode'])
        unpicked = road.helper(['setting', '--yes'])
        self.assertEqual(unpicked.returncode, 5, unpicked.stdout)
        self.assertNotIn('host_pulls', json.loads(road.world_path.read_text()))
        road = self.road('always-wanted')
        road.replay_road(stop=lambda t: t.get('tool', [''])[0] == 'launch')
        road.origin_write({'docs/agents/host.md': '# Where agents run\n\nHost: local\n\nPermission mode: acceptEdits\n',
                           'docs/agents/fleet.md': fleet_md(builder=CLAUDE, small=CLAUDE)})
        road.room_script.write_text(json.dumps({'spawn': [{'exit': 0, 'stdout': ''}]}))
        result = road.helper(['launch', '--spec', '900'])
        self.assertEqual(result.returncode, 5, result.stdout)
        self.assertIn('| Harness permission mode | `acceptEdits` |', result.stdout, 'names the exact row to save')
        self.assertIn('docs/agents/fleet.md', result.stdout)
        self.assertIn('run mode, then setting, and merge it', result.stdout, 'and how the owner saves it')
        self.assertEqual(road.spawns(), [])

    def test_the_mode_is_one_fleet_md_row_and_an_owners_row_is_never_overwritten(self):
        road = self.road('small-change')
        road.replay_road(stop=lambda t: t.get('tool', [''])[0] == 'setting')
        before = road.world['files']['docs/agents/fleet.md']
        for _ in range(2):
            result = road.helper(['setting', '--yes'])
            self.assertEqual(result.returncode, 0, result.stdout)
        world = json.loads(road.world_path.read_text())
        self.assertEqual(len(world['host_pulls']), 1)
        fleet = world['branches']['openwiz/host-setting'].get('docs/agents/fleet.md', '')
        self.assertEqual(re.findall(r'(?m)^\| Harness permission mode \|.*$', fleet),
                         ['| Harness permission mode | `acceptEdits` |'])
        self.assertTrue(fleet.startswith(before.rstrip('\n')), 'every other line of fleet.md stays')
        road = self.road('small-change')
        road.replay_road(stop=lambda t: t.get('tool', [''])[0] == 'setting')
        owned = road.world['files']['docs/agents/fleet.md'] + '\n| Harness permission mode | `default` |\n'
        road.world['files']['docs/agents/fleet.md'] = owned
        road.save_world()
        road.origin_write({'docs/agents/fleet.md': owned})
        refused = road.helper(['setting', '--yes'])
        self.assertEqual(refused.returncode, 5, refused.stdout)
        self.assertIn('`default`', refused.stdout)
        self.assertNotIn('host_pulls', json.loads(road.world_path.read_text()))


class HostApproval(unittest.TestCase):

    def road(self, name='always-wanted'):
        return Road(self, next(j for j in ROAD['journeys'] if j['name'] == name))

    def test_the_pick_writes_this_machines_approval_once_and_never_widens_it(self):
        road = self.road()
        road.replay_road(stop=lambda t: t.get('tool') == ['mode'])
        self.assertIsNone(road.approvals())
        self.assertEqual(road.helper(['mode', '--mode', 'acceptEdits']).returncode, 0)
        self.assertEqual(road.approvals(), {road.repo: {'claude': 'acceptEdits'}})
        path = road.host_state / 'approvals.json'
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertFalse(str(path.resolve()).startswith(str(road.dir.resolve())), 'outside the repository')
        wider = road.helper(['mode', '--mode', 'bypassPermissions'])
        self.assertEqual(wider.returncode, 5, wider.stdout)
        self.assertEqual(road.approvals(), {road.repo: {'claude': 'acceptEdits'}}, 'never widened')
        self.assertFalse([c for c in road.gh_calls() if c[:1] == ['auth']])

    def test_with_both_harnesses_one_ask_saves_each_harness_mode_and_its_own_row(self):
        road = self.road('small-change')
        road.replay_road(stop=lambda t: t.get('tool') == ['mode'])
        state = road.saved()
        state['host']['harnesses'] = ['claude-code', 'codex']
        road.state.write_text(json.dumps(state))
        asked = road.helper(['mode'])
        self.assertEqual(asked.returncode, 12, asked.stdout)
        listed = [m for m, _ in re.findall(r'(?m)^- (\S+): (.+)$', asked.stdout)]
        self.assertEqual(listed, ['default', 'acceptEdits', 'bypassPermissions', 'read-only', 'workspace-write',
                                  'danger-full-access'], 'one ask covers the builder and the other-family reviewer')
        half = road.helper(['mode', '--mode', 'acceptEdits'])
        self.assertEqual(half.returncode, 5, half.stdout)
        self.assertIsNone(road.approvals(), 'a pick for only one harness saves nothing')
        picked = road.helper(['mode', '--claude-mode', 'acceptEdits', '--codex-mode', 'workspace-write'])
        self.assertEqual(picked.returncode, 0, picked.stdout)
        self.assertEqual(road.approvals(), {road.repo: {'claude': 'acceptEdits', 'codex': 'workspace-write'}})
        wrote = road.helper(['setting', '--yes'])
        self.assertEqual(wrote.returncode, 0, wrote.stdout)
        fleet = json.loads(road.world_path.read_text())['branches']['openwiz/host-setting']['docs/agents/fleet.md']
        self.assertEqual(re.findall(r'(?m)^\| Harness permission mode.*$', fleet),
                         ['| Harness permission mode (claude) | `acceptEdits` |',
                          '| Harness permission mode (codex) | `workspace-write` |'])

    def test_the_approval_adds_only_this_entry_keeps_every_other_byte_and_is_owner_only_600(self):
        road = self.road()
        road.replay_road(stop=lambda t: t.get('tool') == ['mode'])
        others = ('{\n  "synthetic-owner/other": {\n    "codex": "read-only"\n  },\n  "%s": {\n    "codex": '
                  '"workspace-write"\n  }\n}\n' % road.repo)
        path = road.host_state / 'approvals.json'
        path.write_text(others)
        path.chmod(0o600)
        picked = road.helper(['mode', '--mode', 'acceptEdits'])
        self.assertEqual(picked.returncode, 0, picked.stdout)
        text = path.read_text()
        for kept in ('"synthetic-owner/other": {\n    "codex": "read-only"\n  }', '"codex": "workspace-write"\n  }'):
            self.assertIn(kept, text, 'every other entry byte for byte')
        self.assertEqual(json.loads(text), {'synthetic-owner/other': {'codex': 'read-only'},
                                            road.repo: {'codex': 'workspace-write', 'claude': 'acceptEdits'}})
        info = path.stat()
        self.assertEqual(info.st_uid, os.getuid())
        self.assertEqual(stat.S_IMODE(info.st_mode), 0o600)
        self.assertEqual(sorted(p.name for p in road.host_state.iterdir()), ['approvals.json', 'approvals.json.lock'],
                         'no temporary file left; the lock every onboarding session shares stays')

    def test_an_approvals_file_others_can_change_is_refused_never_fixed(self):
        road = self.road()
        road.replay_road(stop=lambda t: t.get('tool') == ['mode'])
        path = road.host_state / 'approvals.json'
        path.write_text('{"synthetic-owner/other": {"codex": "read-only"}}\n')
        path.chmod(0o622)
        refused = road.helper(['mode', '--mode', 'acceptEdits'])
        self.assertEqual(refused.returncode, 5, refused.stdout)
        self.assertIn('chmod 600', refused.stdout)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o622, 'never fixed silently')
        self.assertEqual(path.read_text(), '{"synthetic-owner/other": {"codex": "read-only"}}\n')
        self.assertNotIn('mode', road.saved())

    def test_neither_a_row_nor_an_approval_alone_launches_on_this_machine(self):
        cases = {'a row, no approval': None, 'a row, another approval': 'bypassPermissions'}
        for name, approval in cases.items():
            with self.subTest(name):
                road = self.road()
                road.replay_road(stop=lambda t: t.get('tool', [''])[0] == 'launch')
                path = road.host_state / 'approvals.json'
                if approval is None:
                    path.unlink(missing_ok=True)
                else:
                    path.write_text(json.dumps({road.repo: {'claude': approval}}))
                road.room_script.write_text(json.dumps({'spawn': [{'exit': 0, 'stdout': ''}]}))
                result = road.helper(['launch', '--spec', '900'])
                self.assertEqual(result.returncode, 5, result.stdout)
                self.assertIn('host-side approval', result.stdout)
                self.assertIn('mode --mode acceptEdits', result.stdout, 'says what to do')
                self.assertEqual(road.spawns(), [])
        road = self.road()
        road.replay_road(stop=lambda t: t.get('tool', [''])[0] == 'launch')
        road.origin_write({'docs/agents/fleet.md': fleet_md(builder=CLAUDE, small=CLAUDE)})
        road.room_script.write_text(json.dumps({'spawn': [{'exit': 0, 'stdout': ''}]}))
        result = road.helper(['launch', '--spec', '900'])
        self.assertEqual(result.returncode, 5, result.stdout)
        self.assertIn('| Harness permission mode | `acceptEdits` |', result.stdout)
        self.assertIn('run mode, then setting, and merge it', result.stdout)
        self.assertEqual(road.spawns(), [])

    def test_with_both_harnesses_the_reviewers_own_row_and_approval_gate_the_launch(self):
        road = self.road()
        road.replay_road(stop=lambda t: t.get('tool', [''])[0] == 'launch')
        codex = road.dir / 'bin/codex'
        codex.write_text('#!/bin/sh\nexit 97\n')
        codex.chmod(0o755)
        state = road.saved()
        state['host']['harnesses'] = ['claude-code', 'codex']
        state['mode'] = {'harness': 'claude-code', 'mode': 'acceptEdits',
                         'modes': {'claude': 'acceptEdits', 'codex': 'workspace-write'}}
        road.state.write_text(json.dumps(state))
        rows = ('\n## Harness permission mode\n\n| Setting | Value |\n| --- | --- |\n'
                '| Harness permission mode (claude) | `acceptEdits` |\n'
                '| Harness permission mode (codex) | `workspace-write` |\n')
        road.origin_write({'docs/agents/fleet.md': fleet_md(builder=CLAUDE, small=CLAUDE) + rows})
        path = road.host_state / 'approvals.json'
        path.write_text(json.dumps({road.repo: {'claude': 'acceptEdits'}}))
        path.chmod(0o600)
        refused = road.helper(['launch', '--spec', '900'])
        self.assertEqual(refused.returncode, 5, refused.stdout)
        self.assertIn('codex', refused.stdout, 'names the reviewer harness with no approval')
        self.assertNotIn('Confirmation:', refused.stdout)
        path.write_text(json.dumps({road.repo: {'claude': 'acceptEdits', 'codex': 'workspace-write'}}))
        preview = road.helper(['launch', '--spec', '900'])
        self.assertEqual(preview.returncode, 12, preview.stdout)
        self.assertIn('claude-code with the acceptEdits permission mode and codex with the workspace-write '
                      'permission mode', preview.stdout)


class ReviewRound(unittest.TestCase):

    def road(self, name='always-wanted'):
        return Road(self, next(j for j in ROAD['journeys'] if j['name'] == name))

    def test_r1_the_road_starts_sign_in_only_after_a_clear_yes_and_never_reads_a_token(self):
        text = (SKILL_DIR / 'SKILL.md').read_text()
        guards = text[text.index('## Guards'):text.index('## Where your agents run')]
        yes_prompt = ("I'll open GitHub's sign-in page and give you a short code; "
                      "you type your password only on GitHub's own page. OK?")
        self.assertIn('Never touch a login without a clear yes, and never see it.', guards)
        self.assertIn(yes_prompt, guards)
        self.assertLess(guards.index(yes_prompt), guards.index('github_login.py sign-in --state-dir <state> --yes'))
        for words in ('in the background', 'https://github.com/login/device', 'never read, pass or store a token',
                      'cloudroom.py sign-in'):
            self.assertIn(words, guards)
        lines = [line for line in text.splitlines() if 'github_login.py sign-in' in line or 'auth login' in line]
        self.assertTrue(lines)
        for line in lines:
            self.assertRegex(line, r'clear yes|without.*yes', line)
            self.assertIn('in the background', line)
        self.assertIn('github_login.py status', text, "the agent's own step is the read-only check")
        self.assertIn('https://github.com/signup', text)
        self.assertIn("I'll add the setup to your project now. OK?", text)
        self.assertIn('gh pr merge <number> --merge', text)
        road = self.road('fresh-project')
        road.change({'world': 'signed_out'})
        result = road.helper(['where', '--agents', 'cloud', '--yes'])
        self.assertEqual(result.returncode, 5, result.stdout)
        self.assertFalse([c for c in road.gh_calls() if c[:2] == ['auth', 'login']])

    def test_r2_this_machine_finds_the_driver_in_the_verified_build(self):
        road = self.road()
        del road.extra_env['OPENWIZ_ADAPTERS']
        build = road.dir / 'build'
        (build / 'runtime/adapters').mkdir(parents=True)
        shutil.copytree(road.dir / 'adapters/local', build / 'runtime/adapters/local')
        result = road.helper(['where', '--agents', 'local', '--build', str(build), '--yes'])
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(road.saved()['host']['adapters'], str(build / 'runtime/adapters'))
        self.assertEqual(road.driver_calls(), [['version']])

    def test_r4_an_existing_branch_or_a_failed_write_never_opens_the_host_setting(self):
        road = self.road()
        road.replay_road(stop=lambda t: t.get('tool', [''])[0] == 'setting')
        world = json.loads(road.world_path.read_text())
        other = dict(world['files'])
        other['docs/agents/fleet.md'] += '\n| Harness permission mode | `default` |\n'
        other['docs/agents/host.md'] = '# Where agents run\n\nHost: boat\n'
        world.setdefault('branches', {})['openwiz/host-setting'] = other
        road.world_path.write_text(json.dumps(world))
        refused = road.helper(['setting', '--yes'])
        self.assertEqual(refused.returncode, 5, refused.stdout)
        after = json.loads(road.world_path.read_text())
        self.assertEqual(after.get('host_pulls', []), [])
        self.assertEqual(after['branches']['openwiz/host-setting'], other, 'the branch is left as it was')
        road = self.road()
        road.replay_road(stop=lambda t: t.get('tool', [''])[0] == 'setting')
        world = json.loads(road.world_path.read_text())
        world['put_fails'] = True
        road.world_path.write_text(json.dumps(world))
        failed = road.helper(['setting', '--yes'])
        self.assertNotEqual(failed.returncode, 0, failed.stdout)
        self.assertNotEqual((road.saved().get('setting') or {}).get('state'), 'opened')

    def test_r4_an_edit_after_the_check_is_never_overwritten(self):
        road = self.road()
        road.replay_road(stop=lambda t: t.get('tool', [''])[0] == 'setting')
        world = json.loads(road.world_path.read_text())
        world.setdefault('branches', {})['openwiz/host-setting'] = dict(world['files'])
        theirs = world['files']['docs/agents/fleet.md'] + '\n| Harness permission mode | `default` |\n'
        world['edit_after_read'] = {'openwiz/host-setting': {'docs/agents/fleet.md': theirs}}
        road.world_path.write_text(json.dumps(world))
        refused = road.helper(['setting', '--yes'])
        self.assertEqual(refused.returncode, 5, refused.stdout)
        self.assertIn('changed while', refused.stdout)
        after = json.loads(road.world_path.read_text())
        self.assertEqual(after['branches']['openwiz/host-setting']['docs/agents/fleet.md'], theirs, 'their edit kept')
        self.assertEqual(after.get('host_pulls', []), [])
        self.assertNotEqual((road.saved().get('setting') or {}).get('state'), 'opened')

    def test_r4_a_branch_deleting_another_file_opens_nothing(self):
        road = self.road()
        road.replay_road(stop=lambda t: t.get('tool', [''])[0] == 'setting')
        world = json.loads(road.world_path.read_text())
        branch = dict(world['files'])
        del branch['docs/agents/triage-labels.md']
        world.setdefault('branches', {})['openwiz/host-setting'] = branch
        road.world_path.write_text(json.dumps(world))
        refused = road.helper(['setting', '--yes'])
        self.assertEqual(refused.returncode, 5, refused.stdout)
        self.assertIn('docs/agents/triage-labels.md', refused.stdout)
        self.assertEqual(json.loads(road.world_path.read_text()).get('host_pulls', []), [])
        self.assertNotEqual((road.saved().get('setting') or {}).get('state'), 'opened')

    def test_r4_a_resumed_pull_request_with_an_extra_change_is_not_ready(self):
        road = self.road()
        road.replay_road(stop=lambda t: t.get('tool', [''])[0] == 'setting')
        self.assertEqual(road.helper(['setting', '--yes']).returncode, 0)
        world = json.loads(road.world_path.read_text())
        world['branches']['openwiz/host-setting']['docs/extra.md'] = 'another change\n'
        road.world_path.write_text(json.dumps(world))
        resumed = road.helper(['setting', '--yes'])
        self.assertEqual(resumed.returncode, 5, resumed.stdout)
        self.assertIn('docs/extra.md', resumed.stdout)
        self.assertNotIn('is open', resumed.stdout)

    def test_r5_line_endings_and_another_sessions_approval_survive(self):
        road = self.road()
        road.replay_road(stop=lambda t: t.get('tool') == ['mode'])
        path = road.host_state / 'approvals.json'
        path.write_bytes(b'{\r\n  "synthetic-owner/other": {"codex": "read-only"}\r\n}\r\n')
        path.chmod(0o600)
        self.assertEqual(road.helper(['mode', '--mode', 'acceptEdits']).returncode, 0)
        data = path.read_bytes()
        self.assertIn(b'"synthetic-owner/other": {"codex": "read-only"}\r\n', data)
        self.assertTrue(data.endswith(b'}\r\n'))
        road = self.road()
        road.replay_road(stop=lambda t: t.get('tool') == ['mode'])
        path = road.host_state / 'approvals.json'
        lock = open(road.host_state / 'approvals.json.lock', 'a+')
        self.addCleanup(lock.close)
        fcntl.flock(lock, fcntl.LOCK_EX)
        snapshot = {}
        proc = subprocess.Popen([sys.executable, '-I', str(SKILL_DIR / 'scripts/first_fleet.py'), 'mode', '--mode',
                                 'acceptEdits', '--state', str(road.state)], env=road.env(), cwd=road.dir,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        snapshot['synthetic-owner/other'] = {'codex': 'read-only'}
        path.write_text(json.dumps(snapshot))
        path.chmod(0o600)
        fcntl.flock(lock, fcntl.LOCK_UN)
        out, _ = proc.communicate(timeout=60)
        self.assertEqual(proc.returncode, 0, out)
        self.assertEqual(road.approvals(), {'synthetic-owner/other': {'codex': 'read-only'},
                                            road.repo: {'claude': 'acceptEdits'}})

    def test_r3_without_node_the_video_is_skipped_in_one_line_and_the_fleet_still_starts(self):
        text = (SKILL_DIR / 'SKILL.md').read_text()
        plan = text.split('### 7. Plan\n', 1)[1].split('\n### ', 1)[0]
        self.assertRegex(plan, r'Without Node[^.]*skip[^.]*video')
        self.assertIn('the fleet still starts', plan)
        self.assertRegex(text, r'(?m)^- \*\*Read JSON and exit codes.*\bNode\b')

    def test_r7_the_fleet_starts_through_launch_fleets_start_path_not_a_one_off_thread(self):
        road = self.road('fresh-project')
        road.replay_road(stop=lambda t: t.get('tool', [''])[0] == 'launch')
        road.room_script.write_text(json.dumps({'spawn': [{'exit': 0, 'stdout': ''}]}))
        preview = road.helper(['launch', '--spec', '900'])
        self.assertEqual(preview.returncode, 12, preview.stdout)
        digest = re.findall(r'(?m)^Confirmation: ([0-9a-f]{64})$', preview.stdout)[0]
        fleet = teach_lines()['The fleet starting'][0].split(':', 1)[0]
        yes = road.helper(['launch', '--spec', '900', '--yes', '--confirm', digest])
        self.assertEqual(yes.returncode, 0, yes.stdout)
        self.assertEqual(road.spawns(), [], 'no one-off thread')
        self.assertNotIn(fleet, yes.stdout, 'not started until its activation record reads back')
        self.assertIn('Starting one', yes.stdout, "it hands the start to launch-fleet's own path")
        pending = road.helper(['launch', '--spec', '900'])
        self.assertEqual(pending.returncode, 6, pending.stdout)
        self.assertNotIn(fleet, pending.stdout)
        road.change({'world': 'fleet_record'})
        started = road.helper(['launch', '--spec', '900'])
        self.assertEqual(started.returncode, 0, started.stdout)
        self.assertIn(fleet, started.stdout)
        self.assertEqual(road.saved()['launch']['state'], 'started')
        self.assertEqual(road.spawns(), [])

    def test_r6_a_merge_closing_another_repositorys_issue_is_not_the_first_merge(self):
        road = self.road('fresh-project')
        road.replay_road(stop=lambda t: t.get('tool', [''])[0] == 'launch')
        saved = road.saved()
        saved['launch'] = {'spec': 900, 'state': 'started', 'tickets': [901, 902, 903]}
        road.state.write_text(json.dumps(saved))
        world = json.loads(road.world_path.read_text())
        world['onboard_pulls'] = [{'number': 911, 'url': 'https://github.com/%s/pull/911' % road.repo,
                                   'title': '#901: T1', 'state': 'MERGED', 'mergedAt': '2026-11-01T12:40:00Z',
                                   'closingIssuesReferences': [closing('synthetic-owner/elsewhere', 901)]}]
        road.world_path.write_text(json.dumps(world))
        result = road.helper(['first-merge', '--pr', '911'])
        self.assertEqual(result.returncode, 5, result.stdout)
        self.assertNotIn(teach_lines()['The closing offer'][0][:20], result.stdout)


class FirstMerge(unittest.TestCase):
    def test_the_closing_offer_follows_only_a_merge_read_back_for_this_spec(self):
        road = Road(self, next(j for j in ROAD['journeys'] if j['name'] == 'fresh-project'))
        road.replay_road(stop=lambda t: t.get('tool', [''])[0] == 'launch')
        saved = road.saved()
        saved['launch'] = {'spec': 900, 'state': 'started', 'tickets': [901, 902, 903]}
        road.state.write_text(json.dumps(saved))
        offer = teach_lines()['The closing offer'][0][:20]
        pulls = [{'number': 911, 'url': 'https://github.com/%s/pull/911' % road.repo, 'title': '#901: T1',
                  'state': 'OPEN', 'mergedAt': None, 'closingIssuesReferences': [closing(road.repo, 901)]},
                 {'number': 912, 'url': 'https://github.com/%s/pull/912' % road.repo, 'title': '#77: other',
                  'state': 'MERGED', 'mergedAt': '2026-11-01T12:40:00Z', 'closingIssuesReferences': [closing(road.repo, 77)]}]
        road.world['onboard_pulls'] = pulls
        road.save_world()
        for number in (911, 912):
            result = road.helper(['first-merge', '--pr', str(number)])
            self.assertEqual(result.returncode, 5, result.stdout)
            self.assertNotIn(offer, result.stdout)
        pulls[0].update(state='MERGED', mergedAt='2026-11-01T12:41:00Z')
        road.save_world()
        result = road.helper(['first-merge', '--pr', '911'])
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertTrue(says(result.stdout.splitlines()[-2], 'merged'), result.stdout)
        self.assertTrue(says(result.stdout.splitlines()[-1], 'offer'), result.stdout)

    def test_the_first_verified_merge_survives_a_failed_read_and_a_second_candidate(self):
        road = Road(self, next(j for j in ROAD['journeys'] if j['name'] == 'fresh-project'))
        road.replay_road(stop=lambda t: t.get('tool', [''])[0] == 'launch')
        saved = road.saved()
        saved['launch'] = {'spec': 900, 'state': 'started', 'tickets': [901, 902, 903]}
        road.state.write_text(json.dumps(saved))
        pulls = [{'number': n, 'url': 'https://github.com/%s/pull/%d' % (road.repo, n),
                  'title': 'Add a task', 'state': 'MERGED', 'mergedAt': '2026-11-01T12:41:00Z',
                  'closingIssuesReferences': [closing(road.repo, 901)]} for n in (911, 912)]
        road.world['onboard_pulls'] = pulls
        road.save_world()
        self.assertEqual(road.helper(['first-merge', '--pr', '911']).returncode, 0)
        before = road.state.read_bytes()
        self.assertEqual(road.saved()['merge'], pulls[0]['url'])

        road.world['onboard_pulls'] = pulls[1:]
        road.save_world()
        failed = road.helper(['first-merge', '--pr', '911'])
        self.assertEqual(failed.returncode, 1, failed.stdout)
        self.assertNotIn(teach_lines()['The closing offer'][0][:20], failed.stdout)
        self.assertEqual(road.state.read_bytes(), before)
        other = road.helper(['first-merge', '--pr', '912'])
        self.assertEqual(other.returncode, 5, other.stdout)
        self.assertEqual(road.state.read_bytes(), before)

        road.world['onboard_pulls'] = pulls
        road.save_world()
        retried = road.helper(['first-merge', '--pr', '911'])
        self.assertEqual(retried.returncode, 0, retried.stdout)
        self.assertIn(pulls[0]['url'], retried.stdout)
        self.assertEqual(road.state.read_bytes(), before)


def step_block(heading, end, keep, listed=False):
    text = (SKILL_DIR / 'SKILL.md').read_text()
    part = text[text.index(heading):text.index(end, text.index(heading))]
    if listed:
        part = '\n'.join(l[3:] if l.startswith('   ') else l for l in part.split('\n'))
    return part, next(b for b in re.findall(r'```sh\n(.*?)```', part, re.S) if keep in b)


class StepFourReadsTheInstallerOutput(unittest.TestCase):

    def run_step(self, output, code):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        home = tmp / 'home'
        rows = json.loads(json.dumps(output).replace('HOME', str(home)))
        for row in rows['harnesses']:
            on_disk = row.pop('on_disk', [])
            for name in on_disk:
                (Path(row['path']) / name).mkdir(parents=True)
                source = on_disk[name] if isinstance(on_disk, dict) else rows['source']
                (Path(row['path']) / name / '.openwiz-skill').write_text('openwiz.skill-copy.v1\n%s\n' % source)
        fake = tmp / 'openwiz/tools/install/install'
        fake.parent.mkdir(parents=True)
        (tmp / 'output.json').write_text(json.dumps(rows))
        fake.write_text('import sys\nsys.stdout.write(open(%r).read())\nsys.exit(%d)\n' % (str(tmp / 'output.json'), code))
        step4, block = step_block('## 4. ', '## 5. ', 'install skills')
        block = (block.replace('"$openwiz"', shlex.quote(str(tmp / 'openwiz'))).replace('<root>', str(tmp / 'root'))
                 .replace('<private file>', str(tmp / 'skills.json')))
        out = subprocess.run(['sh', '-c', block], env={'HOME': str(home), 'PATH': os.environ['PATH']},
                             capture_output=True, text=True)
        return step4, [l.replace(str(home), '~') for l in out.stdout.split('\n') if l]

    def test_partial_counts_as_done_and_each_skip_and_missing_skill_is_named(self):
        skip = 'Move or rename your own grill, then run this again.'
        step4, lines = self.run_step({
            'schema': 'openwiz.skills-install.v1', 'version': '9.9.9', 'source': 'f' * 40, 'outcome': 'partial',
            'canonical': 'HOME/root/skills', 'skills': ['grill', 'install', 'write-driver'],
            'harnesses': [
                {'id': 'claude-code', 'path': 'HOME/.claude/skills', 'state': 'partial', 'next': 'see below',
                 'skipped': [{'skill': 'grill', 'path': 'HOME/.claude/skills/grill', 'next': skip}],
                 'on_disk': ['grill', 'install', 'write-driver']},
                {'id': 'codex', 'path': 'HOME/.codex/skills', 'state': 'installed', 'next': 'ok',
                 'on_disk': ['grill', 'install']},
                {'id': 'cursor', 'path': 'HOME/.cursor/skills', 'state': 'absent', 'next': 'Install Cursor first.'}]}, 0)
        self.assertEqual(lines, ['exit: 0',
                                 'partial: claude-code ~/.claude/skills (next: see below)',
                                 'skipped: grill in claude-code (next: %s)' % skip,
                                 'installed: codex ~/.codex/skills',
                                 'missing: write-driver in codex',
                                 'absent: cursor ~/.cursor/skills (next: Install Cursor first.)',
                                 'outcome: partial, 3 skills'])
        self.assertNotIn('refuses the whole step', step4)
        self.assertNotRegex(step4 + step_block('## Resume', '## 1. ', '')[0], r'\b1[0-9] skills|ask-wiz')
        for words in ('`installed` or `partial`', 'each `skipped:` line', 'never delete or overwrite it',
                      'A `missing:` line'):
            self.assertIn(words, step4)

    def test_an_older_copy_left_by_a_failed_write_is_not_done(self):
        failed = ('OpenWiz could not write HOME/.codex/skills (File too large), so Codex got 1 of 2 skills. '
                  'Make it writable, then run this again.')
        step4, lines = self.run_step({
            'schema': 'openwiz.skills-install.v1', 'version': '9.9.9', 'source': 'f' * 40, 'outcome': 'partial',
            'canonical': 'HOME/root/skills', 'skills': ['install', 'review-ticket'],
            'harnesses': [{'id': 'codex', 'path': 'HOME/.codex/skills', 'state': 'partial', 'next': failed,
                           'on_disk': {'install': 'f' * 40, 'review-ticket': 'e' * 40}}]}, 0)
        self.assertEqual(lines, ['exit: 0', 'partial: codex ~/.codex/skills (next: %s)' % failed.replace('HOME', '~'),
                                 "missing: review-ticket in codex (not this release's copy)",
                                 'outcome: partial, 2 skills'])

    def test_refused_means_nothing_was_installed(self):
        step4, lines = self.run_step({
            'schema': 'openwiz.skills-install.v1', 'version': '9.9.9', 'source': 'f' * 40, 'outcome': 'refused',
            'canonical': 'HOME/root/skills', 'skills': ['install'],
            'harnesses': [{'id': 'claude-code', 'path': 'HOME/.claude/skills', 'state': 'absent', 'next': 'No ~/.claude.'},
                          {'id': 'codex', 'path': 'HOME/.codex/skills', 'state': 'absent', 'next': 'No ~/.codex.'}]}, 5)
        self.assertEqual(lines, ['exit: 5', 'absent: claude-code ~/.claude/skills (next: No ~/.claude.)',
                                 'absent: codex ~/.codex/skills (next: No ~/.codex.)', 'outcome: refused, 1 skills'])
        self.assertIn('`outcome: refused` (exit 5) means nothing was installed', step4)


class UninstallListsEveryHeartbeatJob(unittest.TestCase):

    def test_a_nested_second_install_is_listed_like_any_job_and_nothing_is_touched(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        jobs = tmp / 'home/.local/state/openwiz-heartbeat'
        first = tmp / ('first/state/service/builds/%s/runtime/adapters' % ('a' * 40))
        nested = tmp / ('first/state/second/state/service/builds/%s/runtime/adapters' % ('b' * 40))
        for name, repo, spec, adapters in (('openwiz-heartbeat-a', 'synthetic-owner/first', '7', first),
                                           ('openwiz-heartbeat-b', 'synthetic-owner/second', '8', nested),
                                           ('openwiz-heartbeat-c', 'synthetic-owner/third', '9', None)):
            (jobs / name).mkdir(parents=True)
            (jobs / name / 'config.json').write_text(json.dumps({
                'backend': 'cron', 'argv': ['python3', '-I', '/shared/heartbeat.py', 'run', repo, spec],
                'environment': {'OPENWIZ_ADAPTERS': str(adapters)} if adapters else {}}))
        before = sorted(str(p) for p in tmp.rglob('*'))
        removal, block = step_block('## Recovery and removal', '\nRemoval revokes', 'openwiz-heartbeat', listed=True)
        block = block.replace('<state>', str(tmp / 'first/state')).replace('<root>', str(tmp / 'first'))
        out = subprocess.run(['sh', '-c', block], env={'HOME': str(tmp / 'home'), 'PATH': '/usr/bin:/bin'},
                             capture_output=True, text=True).stdout.split('\n')
        self.assertEqual(sorted(str(p) for p in tmp.rglob('*')), before)
        self.assertEqual([l for l in out if l], ['job: synthetic-owner/first 7 (adapters: %s)' % first,
                                                 'job: synthetic-owner/second 8 (adapters: %s)' % nested,
                                                 'job: synthetic-owner/third 9 (adapters: none)'])
        self.assertNotIn('this install:', removal)
        self.assertIn('remove only the jobs the user names', removal)
        self.assertIn('Never decide which jobs are this install\'s', removal)


class ExpressFirstFleet(unittest.TestCase):

    def section(self, text, heading):
        return text.split(heading + '\n', 1)[1].split('\n#', 1)[0]

    def test_the_first_fleet_is_one_grill_round_of_about_three_parallel_tickets_and_no_video(self):
        skill = (SKILL_DIR / 'SKILL.md').read_text()
        with self.subTest('6.4 Grill'):
            grill = self.section(skill, '### 4. Grill')
            self.assertRegex(grill, r'\bone short round\b')
            self.assertRegex(grill, r'about three small tickets[^.]*no blockers between them[^.]*no shared owned paths'
                                    r'[^.]*all three build in parallel')
            self.assertNotRegex(grill, r'(?i)\btwo rounds\b|\b4 to 7\b')
            start = teach_lines()['The grill'][0]
            self.assertRegex(start, r'\bfew quick questions\b')
            self.assertRegex(start, r'\bfirst version is small enough to build quickly\b')
        with self.subTest('6.7 Plan'):
            plan = self.section(skill, '### 7. Plan')
            self.assertIn('Ask before writing the plan.', plan)
            self.assertRegex(plan, r"install's first fleet[^.]*stop before launch with no video")
            self.assertRegex(plan, r'for this fleet only; a later spec[^.]*gets its video')
            self.assertRegex(plan, r'reset or change of this spec or plan[^.]*no video')
            self.assertNotIn('video link', plan)
        with self.subTest('The spec and its video'):
            spec = teach_lines()['The spec and its video']
            self.assertEqual(len(spec), 1)
            self.assertNotIn('<video link>', spec[0])
            self.assertNotRegex(spec[0], r'(?i)\bvideo\b')
            self.assertNotRegex(spec[0], r'(?i)starts as soon as|nothing for you to do')
            self.assertRegex(spec[0], r'ask for your yes')
        with self.subTest('to-spec step 4'):
            step = self.section((SKILL_DIR.parent / 'to-spec' / 'SKILL.md').read_text(),
                                '## 4. Make the steering video')
            first = step.strip().split('\n\n', 1)[0].replace('\n', ' ')
            self.assertRegex(first, r"^Skip this step for the install's first fleet, and only for it:")
            self.assertRegex(first, r'reset or change of that spec or plan[^.]*new machine approval[^.]*no video'
                                    r"[^.]*step 5's new video")
            self.assertRegex(first, r'Every other spec gets its video\.$')


class WatchPagesOffer(unittest.TestCase):

    def section(self, text, heading):
        return text.split(heading + '\n', 1)[1].split('\n#', 1)[0]

    def test_watch_offers_github_pages_between_merged_and_closing_offer(self):
        watch = self.section((SKILL_DIR / 'SKILL.md').read_text(), '### 9. Watch')
        offer = '"I can put it online for free with GitHub Pages, so you get a link you can open on your phone. Shall I?"'
        enable = ("`gh api -X POST repos/<owner>/<name>/pages -f 'source[branch]=<default branch>' "
                  "-f 'source[path]=</ or /docs>'`")
        readback = '`gh api repos/<owner>/<name>/pages --jq .html_url`'
        live = ('"It\'s online: <link>. Open it on your phone; it updates by itself each time the helpers '
                'add a change."')
        private_line = "A private repository on a free GitHub plan can't use Pages:"

        for snippet in (offer, '`index.html`', '`docs/`', enable, 'an existing Pages site is read, not changed',
                        readback, '20 seconds', '5 minutes', live, private_line,
                        'offer nothing that costs money', 'help line from [teach.md](teach.md)',
                        'No yes, nothing changes.', 'not a gate for the merge or the closing offer'):
            self.assertIn(snippet, watch)

        merged_at = watch.index('**Merged**')
        offer_at = watch.index(offer)
        readback_at = watch.index(readback)
        private_at = watch.index(private_line)
        closing_at = watch.index('**The closing offer**')
        self.assertLess(merged_at, offer_at)
        self.assertLess(offer_at, readback_at)
        self.assertLess(readback_at, private_at)
        self.assertLess(private_at, closing_at)


HEARTBEAT = SKILL_DIR.parent / 'launch-fleet/scripts/heartbeat.py'
LOOP_MANAGER = r"""
from pathlib import Path
import sys

name, *args = sys.argv[1:]
home = Path.home()
if name == 'systemctl':
    sys.exit(0 if args == ['--user', 'show-environment'] and (home / 'systemd').exists() else 1)
table = home / 'crontab'
if args == ['-l']:
    print(table.read_text(), end='')
elif args == ['-'] and not (home / 'crontab-failure').exists():
    table.write_text(sys.stdin.read())
else:
    sys.exit(2)
"""
UNRELATED_CRON = '15 3 * * * /bin/true\n'


def wake_loop(cron, timezone='"UTC"', extra=''):
    return ('---\nid: "fleet-wake"\nname: "Fleet wake-up"\n'
            'trigger: {"cron": "%s", "timezone": %s}\nthread: "new"\nsecrets: []\npriority: 2\n%s---\n'
            'Check this project\'s active fleet.\n' % (cron, timezone, extra))


class UserOwnedLoops(unittest.TestCase):
    """UL1b: the loops are the user's: onboarding says so once, and the heartbeat follows loops/fleet-wake.md."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='user loops ')
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.checkout = self.home / 'checkout'
        (self.checkout / 'loops').mkdir(parents=True)
        self.loop = self.checkout / 'loops/fleet-wake.md'
        bin_dir = self.home / 'bin'
        bin_dir.mkdir()
        for name in ('systemctl', 'crontab'):
            (bin_dir / name).write_text('#!/bin/sh\nexec %s -I -c %s %s "$@"\n' % (
                shlex.quote(sys.executable), shlex.quote(LOOP_MANAGER), name))
            (bin_dir / name).chmod(0o700)
        (self.home / 'crontab').write_text(UNRELATED_CRON)
        self.env = {'HOME': str(self.home), 'PATH': '%s%s%s' % (bin_dir, os.pathsep, os.defpath), 'LC_ALL': 'C'}
        self.platform = 'linux'

    def heartbeat(self, action, *args, expected=0):
        code = ('import runpy, sys; sys.platform = sys.argv[1]; sys.argv = sys.argv[2:]; '
                'runpy.run_path(sys.argv[0], run_name="__main__")')
        extra = ('codex', 'synthetic-model', *args) if action == 'install' else args
        result = subprocess.run([sys.executable, '-I', '-c', code, self.platform, str(HEARTBEAT), action,
                                 'synthetic-owner/synthetic-repo', '7', *extra],
                                cwd=self.checkout, env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return result.stdout

    def state(self):
        found = sorted((self.home / '.local/state/openwiz-heartbeat').glob('openwiz-heartbeat-*'))
        return found[0] if found else None

    def schedule(self):
        lines = (self.home / 'crontab').read_text().splitlines()
        self.assertEqual(lines[0], UNRELATED_CRON.strip())
        return [line.split(' ', 5)[:5] for line in lines[1:]]

    def test_fleet_starting_says_once_that_the_loops_are_theirs(self):
        lines = teach_lines()['The fleet starting']
        said = [line for line in lines if 'loops/fleet-wake.md' in line]
        self.assertEqual(len(said), 1, lines)
        self.assertRegex(said[0], r'(?i)\byours\b')
        for words in ('how often', 'turn it off', 'add your own'):
            self.assertIn(words, said[0])
        self.assertNotRegex(said[0], r'<[^>]+>')
        self.assertTrue(lines[:2] and all('loops/fleet-wake.md' not in line for line in lines[:2]))

    def test_heartbeat_schedules_the_cadence_of_the_users_loop_file(self):
        self.loop.write_text(wake_loop('*/15 * * * *'))
        before = self.loop.read_bytes()
        preview = self.heartbeat('install')
        self.assertIn('every 15 minutes, from loops/fleet-wake.md', preview)
        self.assertIsNone(self.state())
        self.assertEqual(self.heartbeat('install', '--yes'), preview)
        self.assertEqual(self.schedule(), [['*/15', '*', '*', '*', '*']])
        self.assertEqual(json.loads((self.state() / 'config.json').read_text())['interval'], 15)
        self.assertEqual(self.loop.read_bytes(), before)

    def test_systemd_and_launchd_previews_use_the_loop_file_cadence(self):
        self.loop.write_text(wake_loop('*/20 * * * *'))
        (self.home / 'systemd').touch()
        self.assertIn('OnCalendar=*:0/20\n', self.heartbeat('install'))
        self.platform = 'darwin'
        self.assertIn('<integer>1200</integer>', self.heartbeat('install'))

    def test_no_loop_file_keeps_the_built_in_ten_minutes(self):
        self.loop.parent.rmdir()
        self.assertIn('every 10 minutes (the default: no loops/fleet-wake.md)', self.heartbeat('install', '--yes'))
        self.assertEqual(self.schedule(), [['*/10', '*', '*', '*', '*']])

    def test_a_loop_file_it_cannot_follow_installs_nothing(self):
        cases = {
            'daily': wake_loop('0 8 * * *'),
            'zero step': wake_loop('*/0 * * * *'),
            'step past the hour': wake_loop('*/60 * * * *'),
            'duplicate key': wake_loop('*/5 * * * *", "cron": "*/30 * * * *'),
            'second trigger line': wake_loop('*/5 * * * *', extra='trigger: {"cron": "*/30 * * * *", '
                                                                   '"timezone": "UTC"}\n'),
            'no trigger': '---\nid: "fleet-wake"\n---\nbody\n',
            'webhook': wake_loop('*/5 * * * *').replace('{"cron": "*/5 * * * *", "timezone": "UTC"}',
                                                        '{"webhook": true}'),
            'unquoted value': wake_loop('*/5 * * * *').replace('{"cron"', '{cron'),
            'no frontmatter': 'trigger: {"cron": "*/5 * * * *", "timezone": "UTC"}\n',
            'unclosed frontmatter': '---\ntrigger: {"cron": "*/5 * * * *", "timezone": "UTC"}\n',
            'carriage returns': wake_loop('*/5 * * * *').replace('\n', '\r\n'),
            'nul byte': wake_loop('*/5 * * * *').replace('Check', 'Ch\x00eck'),
            'not utf-8': wake_loop('*/5 * * * *').replace('Check', 'Ch\udce9eck'),
            'empty file': '',
        }
        for case, text in cases.items():
            with self.subTest(case):
                self.loop.write_bytes(text.encode('utf-8', 'surrogateescape'))
                said = self.heartbeat('install', '--yes', expected=1)
                self.assertTrue(said.startswith('heartbeat: loops/fleet-wake.md '), said)
                self.assertIn('nothing changed', said)
                self.assertEqual((self.home / 'crontab').read_text(), UNRELATED_CRON)
                self.assertIsNone(self.state())
                self.assertEqual(self.loop.read_bytes(), text.encode('utf-8', 'surrogateescape'))

    def test_an_unreadable_loop_file_installs_nothing(self):
        self.loop.mkdir()
        said = self.heartbeat('install', '--yes', expected=1)
        self.assertRegex(said, r'^heartbeat: loops/fleet-wake.md could not be read \(.+\); nothing changed\n$')
        self.assertEqual((self.home / 'crontab').read_text(), UNRELATED_CRON)
        self.assertIsNone(self.state())

    def test_resume_reads_an_edited_loop_file_into_an_existing_heartbeat(self):
        self.loop.parent.rmdir()
        self.heartbeat('install', '--yes')
        config_path = self.state() / 'config.json'
        old = json.loads(config_path.read_text())
        old.pop('interval', None)
        config_path.write_text(json.dumps(old) + '\n')
        self.heartbeat('pause')
        self.assertEqual(self.schedule(), [])
        self.loop.parent.mkdir()
        self.loop.write_text(wake_loop('*/45 * * * *'))
        self.heartbeat('resume')
        self.assertEqual(self.schedule(), [['*/45', '*', '*', '*', '*']])
        self.assertEqual(json.loads(config_path.read_text()), dict(old, interval=45))
        self.assertEqual(self.heartbeat('status'), 'heartbeat: active (cron)\n')

    def test_a_resume_that_fails_keeps_the_heartbeat_paused_and_a_retry_succeeds(self):
        self.loop.write_text(wake_loop('*/15 * * * *'))
        self.heartbeat('install', '--yes')
        config_path = self.state() / 'config.json'
        saved = config_path.read_bytes()
        self.heartbeat('pause')
        for broken, expected in ((lambda: self.loop.write_text(wake_loop('0 8 * * *'))), 1), \
                                ((lambda: (self.home / 'crontab-failure').touch()), 1):
            with self.subTest(broken=expected):
                broken()
                self.heartbeat('resume', expected=expected)
                self.assertEqual(self.schedule(), [])
                self.assertEqual(config_path.read_bytes(), saved)
                self.assertIn('paused', self.heartbeat('status'))
                self.loop.write_text(wake_loop('*/30 * * * *'))
        (self.home / 'crontab-failure').unlink()
        self.heartbeat('resume')
        self.assertEqual(self.schedule(), [['*/30', '*', '*', '*', '*']])
        self.assertEqual(json.loads(config_path.read_text())['interval'], 30)
        self.assertEqual(json.loads(config_path.read_text())['environment'], json.loads(saved)['environment'])


if __name__ == '__main__':
    unittest.main()
