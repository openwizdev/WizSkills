import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest


SKILL_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = SKILL_DIR.parents[1]
SHIP_PY = SKILL_DIR / 'scripts' / 'ship.py'
TO_TICKETS_LINKS = REPO_ROOT / 'skills' / 'to-tickets' / 'test' / 'links'
NOW = '1797400800'

FLEET_CLAUDE_CODEX = (
    '# Fleet settings\n\n'
    '## Models\n\n'
    '| Role | Harness | Model | Effort | `room-cli thread spawn` flags |\n'
    '| --- | --- | --- | --- | --- |\n'
    '| Orchestrator | Claude Code | Opus 5.5 | Medium | `--provider claude-code --model claude-opus-5-5 --reasoning-level medium` |\n'
    '| Builder | Claude Code | Opus 5.5 | Medium | `--provider claude-code --model claude-opus-5-5 --reasoning-level medium` |\n'
    '| Reviewer | Codex | Sol 6.2 | Medium | `--provider codex --model gpt-6.2-sol --reasoning-level medium` |\n'
    '| Small builder | follows Builder | | | |\n'
    '| Fixer | follows Builder | | | |\n'
)

FLEET_SAME_FAMILY = (
    '# Fleet settings\n\n'
    '## Models\n\n'
    '| Role | Harness | Model | Effort | `room-cli thread spawn` flags |\n'
    '| --- | --- | --- | --- | --- |\n'
    '| Orchestrator | Claude Code | Opus 5.5 | Medium | `--provider claude-code --model claude-opus-5-5 --reasoning-level medium` |\n'
    '| Builder | Claude Code | Opus 5.5 | Medium | `--provider claude-code --model claude-opus-5-5 --reasoning-level medium` |\n'
    '| Reviewer | Claude Code | Sonnet 5.5 | Medium | `--provider claude-code --model claude-sonnet-5-5 --reasoning-level medium` |\n'
    '| Small builder | follows Builder | | | |\n'
    '| Fixer | follows Builder | | | |\n'
)


def write_exec(path, text):
    path.write_text(text, encoding='utf-8')
    path.chmod(0o755)


def run_ship(args, cwd, env=None, stdin_text=None):
    base_env = {
        'PATH': os.environ.get('PATH', ''),
        'HOME': str(cwd),
    }
    if env:
        base_env.update(env)
    return subprocess.run(
        [sys.executable, '-I', str(SHIP_PY), *args],
        cwd=str(cwd),
        env=base_env,
        input=stdin_text,
        capture_output=True,
        text=True,
        timeout=30,
    )


def sample_graph(spec=42, tickets=None):
    if tickets is None:
        tickets = [
            {'number': 101, 'title': 'T1: schema', 'state': 'OPEN', 'blocked_by': []},
            {'number': 102, 'title': 'T2: parser', 'state': 'OPEN', 'blocked_by': []},
            {'number': 103, 'title': 'T3: cli', 'state': 'OPEN', 'blocked_by': [{'number': 101, 'state': 'OPEN'}]},
            {'number': 104, 'title': 'T4: docs', 'state': 'OPEN', 'blocked_by': [{'number': 102, 'state': 'OPEN'}, {'number': 103, 'state': 'OPEN'}]},
        ]
    return {'source': {'kind': 'spec', 'spec': spec}, 'tickets': tickets}


def snapshot_tree(root):
    result = {}
    for p in sorted(root.rglob('*')):
        rel = p.relative_to(root).as_posix()
        if p.is_file():
            result[rel] = p.read_bytes()
    return result


class WizShipTests(unittest.TestCase):
    def test_card_counts_equal_tickets_made_and_surfaces_exact_card_format(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fleet = root / 'docs' / 'agents' / 'fleet.md'
            fleet.parent.mkdir(parents=True)
            fleet.write_text(FLEET_CLAUDE_CODEX, encoding='utf-8')
            tickets_file = root / 'graph.json'
            tickets_file.write_text(json.dumps(sample_graph()), encoding='utf-8')
            state_file = root / 'state.json'
            state_file.write_text(
                json.dumps({
                    'schema': 'openwiz.setup-state.v1',
                    'project': {'host': 'local', 'repository': 'example/demo'},
                }),
                encoding='utf-8',
            )

            proc = run_ship(
                ['card', '--tickets', str(tickets_file), '--state-file', str(state_file), '--json'],
                cwd=root,
            )
            self.assertEqual(proc.returncode, 0, f'catches: card failing on valid graph: {proc.stderr}')
            data = json.loads(proc.stdout)
            self.assertEqual(data['schema'], 'openwiz.wiz-ship.v1')
            self.assertEqual(data['spec'], 42)
            self.assertEqual(data['ticket_count'], 4, 'catches: card ticket count disagreeing with tickets made')
            self.assertEqual(data['agent_count'], 2, 'catches: card agent count ignoring ready frontier')
            self.assertEqual(data['host'], 'local')
            self.assertEqual(data['review_family'], 'gpt')
            self.assertEqual(
                data['card'],
                '4 tickets, 2 agents, on local, review by gpt: yes/no',
                'catches: consent card deviating from required N tickets, M agents, on <host>, review by <family>: yes/no format',
            )
            self.assertEqual(len(data['plan_digest']), 64, 'catches: R3 preview missing plan_digest')
            self.assertFalse(data['admitted'], 'catches: read-only card admitting a launch')
            self.assertFalse(data['tempo_held'])
            self.assertEqual(data['loop'], 'fleet-check')
            self.assertFalse(data['creates_loop'], 'catches: wiz-ship creating a new loop instead of using fleet-check')
            self.assertNotIn('error', data, 'catches: zero-exit output carrying an error envelope')

            fleet.write_text(FLEET_SAME_FAMILY, encoding='utf-8')
            same = run_ship(
                ['card', '--tickets', str(tickets_file), '--host', 'boat', '--json'],
                cwd=root,
            )
            self.assertEqual(same.returncode, 0, same.stderr)
            same_data = json.loads(same.stdout)
            self.assertEqual(
                same_data['review_family'],
                'waits (same family)',
                'catches: same-family builder and reviewer claiming independent review',
            )
            self.assertEqual(
                same_data['card'],
                '4 tickets, 2 agents, on boat, review by waits (same family): yes/no',
            )

    def test_consumes_to_tickets_linked_graph_fixtures_and_preserves_external_holds(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fleet = root / 'docs' / 'agents' / 'fleet.md'
            fleet.parent.mkdir(parents=True)
            fleet.write_text(FLEET_CLAUDE_CODEX, encoding='utf-8')

            ext = run_ship(
                ['card', '--host', 'local', '--tickets', str(TO_TICKETS_LINKS / 'external-blockers' / 'graph.json'), '--json'],
                cwd=root,
            )
            self.assertEqual(ext.returncode, 0, f'catches: R2 rejecting to-tickets external-blockers graph: {ext.stderr}')
            ext_data = json.loads(ext.stdout)
            self.assertEqual(ext_data['spec'], 9000, 'catches: R2 missing source.spec from to-tickets graph')
            self.assertEqual(ext_data['ticket_count'], 3)
            self.assertEqual(
                ext_data['ready_tickets'],
                [9001],
                'catches: R2 dropping external OPEN blocker holds on tickets 9002 and 9003',
            )
            self.assertEqual(ext_data['agent_count'], 1)

            closed = run_ship(
                ['card', '--host', 'local', '--tickets', str(TO_TICKETS_LINKS / 'closed-blocker' / 'graph.json'), '--json'],
                cwd=root,
            )
            self.assertEqual(closed.returncode, 0, f'catches: R2 rejecting to-tickets closed-blocker graph: {closed.stderr}')
            closed_data = json.loads(closed.stdout)
            self.assertEqual(closed_data['spec'], 9000)
            self.assertEqual(
                closed_data['ready_tickets'],
                [9002],
                'catches: R2 treating CLOSED blocker object as an open hold',
            )

            wide = run_ship(
                ['card', '--host', 'local', '--tickets', str(TO_TICKETS_LINKS / 'clean-wide' / 'graph.json'), '--json'],
                cwd=root,
            )
            self.assertEqual(wide.returncode, 0, f'catches: R2 rejecting to-tickets clean-wide graph: {wide.stderr}')
            self.assertEqual(json.loads(wide.stdout)['spec'], 9000)

    def test_no_start_without_exact_verbatim_yes_and_no_gh_calls_on_decline(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_bin = root / 'bin'
            fake_bin.mkdir()
            gh_log = root / 'gh.log'
            write_exec(fake_bin / 'gh', f'#!/bin/sh\nprintf "%s\\n" "$*" >> "{gh_log}"\nexit 99\n')
            fleet = root / 'docs' / 'agents' / 'fleet.md'
            fleet.parent.mkdir(parents=True)
            fleet.write_text(FLEET_CLAUDE_CODEX, encoding='utf-8')
            tickets_file = root / 'graph.json'
            tickets_file.write_text(json.dumps(sample_graph()), encoding='utf-8')
            record_file = root / 'launch.json'
            env = {'PATH': f'{fake_bin}{os.pathsep}{os.environ.get("PATH", "")}'}

            for bad_answer in (
                'no', 'n', 'y', 'Y', 'YES', 'Yes', 'yeah', 'yes please',
                ' yes ', 'yes ', ' yes', 'yes\n', '\tyes', '', '   ',
            ):
                with self.subTest(source='arg', answer=bad_answer):
                    proc = run_ship(
                        [
                            'consent',
                            '--tickets', str(tickets_file),
                            '--host', 'local',
                            '--answer', bad_answer,
                            '--record', str(record_file),
                            '--json',
                        ],
                        cwd=root,
                        env=env,
                    )
                    self.assertEqual(
                        proc.returncode,
                        3,
                        f'catches: R4 non-verbatim answer {bad_answer!r} admitting start',
                    )
                    data = json.loads(proc.stdout)
                    self.assertEqual(data['outcome'], 'declined')
                    self.assertFalse(data['admitted'])
                    self.assertTrue(data['receipt'].startswith('wiz-ship: '))
                    self.assertFalse(record_file.exists(), f'catches: declined answer {bad_answer!r} writing record')
                    self.assertFalse(gh_log.exists(), 'catches: R1 decline invoking gh issue calls')

            padded_file = root / 'padded.txt'
            padded_file.write_text(' yes \n', encoding='utf-8')
            pad_proc = run_ship(
                [
                    'consent',
                    '--tickets', str(tickets_file),
                    '--host', 'local',
                    '--answer-file', str(padded_file),
                    '--record', str(record_file),
                    '--json',
                ],
                cwd=root,
                env=env,
            )
            self.assertEqual(pad_proc.returncode, 3, 'catches: R4 padded --answer-file admitting start')
            self.assertFalse(record_file.exists())

            exact_file = root / 'exact.txt'
            exact_file.write_text('yes', encoding='utf-8')
            preview = run_ship(
                ['card', '--tickets', str(tickets_file), '--host', 'local', '--json'],
                cwd=root,
                env=env,
            )
            self.assertEqual(preview.returncode, 0, preview.stderr)
            digest = json.loads(preview.stdout)['plan_digest']
            ok = run_ship(
                [
                    'consent',
                    '--tickets', str(tickets_file),
                    '--host', 'local',
                    '--plan-digest', digest,
                    '--answer-file', str(exact_file),
                    '--record', str(record_file),
                    '--json',
                ],
                cwd=root,
                env=env,
            )
            self.assertEqual(ok.returncode, 0, f'catches: exact verbatim yes failing to admit start: {ok.stderr}')
            ok_data = json.loads(ok.stdout)
            self.assertEqual(ok_data['outcome'], 'admitted')
            self.assertTrue(ok_data['admitted'])
            self.assertNotIn('error', ok_data)
            self.assertTrue(record_file.is_file(), 'catches: exact yes failing to record admitted launch')

    def test_consent_binds_to_previewed_plan_digest_and_reconfirms_on_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fleet = root / 'docs' / 'agents' / 'fleet.md'
            fleet.parent.mkdir(parents=True)
            fleet.write_text(FLEET_CLAUDE_CODEX, encoding='utf-8')
            tickets_file = root / 'graph.json'
            tickets_file.write_text(json.dumps(sample_graph()), encoding='utf-8')
            record_file = root / 'launch.json'

            card = run_ship(['card', '--tickets', str(tickets_file), '--host', 'local', '--json'], cwd=root)
            self.assertEqual(card.returncode, 0, card.stderr)
            digest = json.loads(card.stdout)['plan_digest']

            no_digest = run_ship(
                ['consent', '--tickets', str(tickets_file), '--host', 'local', '--fleet', str(fleet),
                 '--answer', 'yes', '--record', str(record_file), '--json'],
                cwd=root,
            )
            self.assertEqual(no_digest.returncode, 3, 'catches: R3 consent admitting start when --plan-digest is omitted')
            self.assertEqual(json.loads(no_digest.stdout)['outcome'], 'reconfirm')
            self.assertFalse(record_file.exists())

            title_changed = root / 'title-changed.json'
            g_title = sample_graph()
            g_title['tickets'][0]['title'] = 'Different task'
            title_changed.write_text(json.dumps(g_title), encoding='utf-8')

            body_changed = root / 'body-changed.json'
            g_body = sample_graph()
            g_body['tickets'][0]['body'] = 'Different issue body'
            body_changed.write_text(json.dumps(g_body), encoding='utf-8')

            deps_changed = root / 'deps-changed.json'
            g_deps = sample_graph()
            g_deps['tickets'][2]['blocked_by'] = [{'number': 102, 'state': 'OPEN'}]
            deps_changed.write_text(json.dumps(g_deps), encoding='utf-8')

            drifted_tickets = root / 'drifted.json'
            drifted_tickets.write_text(
                json.dumps(sample_graph(42, [{'number': 101, 'state': 'OPEN', 'blocked_by': []}])),
                encoding='utf-8',
            )
            drift_cases = [
                ('tickets-changed', ['--tickets', str(drifted_tickets), '--host', 'local', '--fleet', str(fleet)]),
                ('title-changed', ['--tickets', str(title_changed), '--host', 'local', '--fleet', str(fleet)]),
                ('body-changed', ['--tickets', str(body_changed), '--host', 'local', '--fleet', str(fleet)]),
                ('deps-changed', ['--tickets', str(deps_changed), '--host', 'local', '--fleet', str(fleet)]),
                ('host-changed', ['--tickets', str(tickets_file), '--host', 'boat', '--fleet', str(fleet)]),
                ('agents-changed', ['--tickets', str(tickets_file), '--host', 'local', '--fleet', str(fleet), '--agents', '1']),
            ]
            for label, extra_args in drift_cases:
                with self.subTest(drift=label):
                    proc = run_ship(
                        ['consent', *extra_args, '--plan-digest', digest, '--answer', 'yes', '--record', str(record_file), '--json'],
                        cwd=root,
                    )
                    self.assertEqual(proc.returncode, 3, f'catches: R3 {label} admitted under stale consent digest')
                    data = json.loads(proc.stdout)
                    self.assertEqual(data['outcome'], 'reconfirm')
                    self.assertFalse(data['admitted'])
                    self.assertFalse(record_file.exists())

            fleet.write_text(FLEET_SAME_FAMILY, encoding='utf-8')
            fam_drift = run_ship(
                ['consent', '--tickets', str(tickets_file), '--host', 'local', '--fleet', str(fleet),
                 '--plan-digest', digest, '--answer', 'yes', '--record', str(record_file), '--json'],
                cwd=root,
            )
            self.assertEqual(fam_drift.returncode, 3, 'catches: R3 review family change admitted under stale consent digest')
            self.assertEqual(json.loads(fam_drift.stdout)['outcome'], 'reconfirm')

            fleet.write_text(FLEET_CLAUDE_CODEX, encoding='utf-8')
            matched = run_ship(
                ['consent', '--tickets', str(tickets_file), '--host', 'local', '--fleet', str(fleet),
                 '--plan-digest', digest, '--answer', 'yes', '--record', str(record_file), '--json'],
                cwd=root,
            )
            self.assertEqual(matched.returncode, 0, f'catches: R3 matching plan digest failing to admit: {matched.stderr}')
            self.assertTrue(json.loads(matched.stdout)['admitted'])

    def test_tempo_gate_hold_is_surfaced_preview_is_read_only_and_agents_cap_bounds_handoff(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / 'state'
            state_dir.mkdir()
            runs_file = state_dir / 'runs.json'
            runs_file.write_text(
                json.dumps({
                    'repo': 'example/demo',
                    'runs': {
                        '10': {'host': 'local', 'run': 'run-10'},
                        '11': {'host': 'local', 'run': 'run-11'},
                    },
                }),
                encoding='utf-8',
            )
            fleet = root / 'docs' / 'agents' / 'fleet.md'
            fleet.parent.mkdir(parents=True)
            fleet.write_text(
                FLEET_CLAUDE_CODEX
                + '\n## Tempo\n\n| Setting | Value |\n| --- | --- |\n| Max agents | 2 |\n',
                encoding='utf-8',
            )
            tickets_file = root / 'graph.json'
            tickets_file.write_text(json.dumps(sample_graph()), encoding='utf-8')
            record_file = root / 'launch.json'
            tempo_env = {
                'LAUNCH_FLEET_STATE_DIR': str(state_dir),
                'LAUNCH_FLEET_RUNS': str(runs_file),
                'LAUNCH_FLEET_NOW': NOW,
            }

            before_state = snapshot_tree(state_dir)
            card_proc = run_ship(
                ['card', '--tickets', str(tickets_file), '--host', 'local', '--json'],
                cwd=root,
                env=tempo_env,
            )
            self.assertEqual(card_proc.returncode, 0, card_proc.stderr)
            self.assertEqual(
                snapshot_tree(state_dir),
                before_state,
                'catches: R6 card preview mutating real fleet tempo state directory before consent',
            )
            card_data = json.loads(card_proc.stdout)
            self.assertTrue(card_data['tempo_held'], 'catches: card failing to surface tempo gate hold')
            self.assertEqual(card_data['agent_count'], 0, 'catches: R7 full tempo hold reporting nonzero agents on card')
            self.assertEqual(len(card_data['tempo_holds']), 2)
            self.assertIn('2 of 2 agents running', card_data['tempo_holds'][0])

            declined_proc = run_ship(
                ['consent', '--tickets', str(tickets_file), '--host', 'local', '--answer', 'no', '--json'],
                cwd=root,
                env=tempo_env,
            )
            self.assertEqual(declined_proc.returncode, 3)
            self.assertEqual(
                snapshot_tree(state_dir),
                before_state,
                'catches: R6 declined consent mutating real fleet tempo state directory',
            )

            consent_proc = run_ship(
                [
                    'consent',
                    '--tickets', str(tickets_file),
                    '--host', 'local',
                    '--plan-digest', card_data['plan_digest'],
                    '--answer', 'yes',
                    '--record', str(record_file),
                ],
                cwd=root,
                env=tempo_env,
            )
            self.assertEqual(consent_proc.returncode, 3, 'catches: exact yes bypassing an active tempo gate hold')
            self.assertIn('Tempo hold:', consent_proc.stdout)
            self.assertIn('2 of 2 agents running', consent_proc.stdout)
            self.assertFalse(record_file.exists(), 'catches: tempo-held consent writing a launch record')

            runs_file.write_text(
                json.dumps({'repo': 'example/demo', 'runs': {'10': {'host': 'local', 'run': 'run-10'}}}),
                encoding='utf-8',
            )
            partial_before = snapshot_tree(state_dir)
            partial_proc = run_ship(
                ['card', '--tickets', str(tickets_file), '--host', 'local', '--json'],
                cwd=root,
                env={**tempo_env, 'LAUNCH_FLEET_NOW': str(int(NOW) + 60)},
            )
            self.assertEqual(partial_proc.returncode, 0, partial_proc.stderr)
            self.assertEqual(snapshot_tree(state_dir), partial_before, 'catches: R6 partial card mutating state dir')
            partial_data = json.loads(partial_proc.stdout)
            self.assertEqual(partial_data['admitted_tickets'], [101])
            self.assertEqual(partial_data['agent_count'], 1, 'catches: R7 partial tempo hold card count disagreeing with admitted set')
            self.assertEqual(partial_data['card'], '4 tickets, 1 agents, on local, review by gpt: yes/no')
            self.assertEqual(len(partial_data['tempo_holds']), 1)

            runs_file.write_text(json.dumps({'repo': 'example/demo', 'runs': {}}), encoding='utf-8')
            capped_card = run_ship(
                ['card', '--tickets', str(tickets_file), '--host', 'local', '--agents', '1', '--json'],
                cwd=root,
                env={**tempo_env, 'LAUNCH_FLEET_NOW': str(int(NOW) + 120)},
            )
            self.assertEqual(capped_card.returncode, 0, capped_card.stderr)
            capped_digest = json.loads(capped_card.stdout)['plan_digest']
            capped_proc = run_ship(
                [
                    'consent',
                    '--tickets', str(tickets_file),
                    '--host', 'local',
                    '--agents', '1',
                    '--plan-digest', capped_digest,
                    '--answer', 'yes',
                    '--record', str(record_file),
                    '--json',
                ],
                cwd=root,
                env={**tempo_env, 'LAUNCH_FLEET_NOW': str(int(NOW) + 120)},
            )
            self.assertEqual(capped_proc.returncode, 0, capped_proc.stderr)
            capped_data = json.loads(capped_proc.stdout)
            self.assertEqual(capped_data['agent_count'], 1)
            self.assertEqual(
                capped_data['admitted_tickets'],
                [101],
                'catches: R7 --agents 1 admitting 2 tickets instead of capping handoff to 1',
            )

            hang_gate = root / 'hang_gate.py'
            hang_gate.write_text('import time\ntime.sleep(10)\n', encoding='utf-8')
            hang_card = run_ship(
                ['card', '--tickets', str(tickets_file), '--host', 'local', '--gate-script', str(hang_gate), '--timeout', '0.2', '--json'],
                cwd=root,
            )
            self.assertEqual(hang_card.returncode, 0, hang_card.stderr)
            hang_digest = json.loads(hang_card.stdout)['plan_digest']
            timed_out = run_ship(
                [
                    'consent',
                    '--tickets', str(tickets_file),
                    '--host', 'local',
                    '--plan-digest', hang_digest,
                    '--answer', 'yes',
                    '--gate-script', str(hang_gate),
                    '--timeout', '0.2',
                    '--json',
                ],
                cwd=root,
            )
            self.assertEqual(timed_out.returncode, 3, 'catches: timed-out tempo gate failing open instead of holding')
            self.assertTrue(json.loads(timed_out.stdout)['tempo_held'])

    def test_secret_files_env_variants_and_symlinks_are_excluded_without_reading(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            safe_spec = root / 'spec.md'
            safe_spec.write_text('# Spec\n\nBuild feature.\n', encoding='utf-8')
            nested_dir = root / 'config'
            nested_dir.mkdir()
            secrets = [
                root / '.env',
                root / '.env.local',
                root / '.envrc',
                root / '.env-local',
                nested_dir / '.envrc',
                nested_dir / 'credentials.json',
                nested_dir / 'api_token.txt',
                nested_dir / 'auth.json',
                nested_dir / 'deploy.pem',
                nested_dir / 'signing.key',
                root / '.apptoken',
            ]
            for path in secrets:
                path.write_text('SYNTHETIC_SECRET_VALUE\n', encoding='utf-8')
                path.chmod(0o000)
            link = root / 'innocent-spec.md'
            link.symlink_to(root / '.envrc')

            try:
                scan_dir = run_ship(['scan', '--path', str(root), '--json'], cwd=root)
                self.assertEqual(scan_dir.returncode, 0, f'catches: directory scan failing on unreadable secrets: {scan_dir.stderr}')
                data = json.loads(scan_dir.stdout)
                self.assertEqual(data['readable'], ['spec.md'], 'catches: R5 .env* variant or symlink leaking into readable scan')
                self.assertEqual(len(data['excluded']), len(secrets) + 1)
                self.assertNotIn('SYNTHETIC_SECRET_VALUE', scan_dir.stdout)

                for forbidden in (root / '.env', root / '.envrc', root / '.env-local', nested_dir / '.envrc', nested_dir / 'credentials.json', link):
                    with self.subTest(target=str(forbidden.relative_to(root))):
                        direct = run_ship(['scan', '--path', str(forbidden), '--json'], cwd=root)
                        self.assertEqual(direct.returncode, 2, f'catches: R5 direct scan reading {forbidden.name}')
                        as_tickets = run_ship(['card', '--tickets', str(forbidden), '--host', 'local'], cwd=root)
                        self.assertEqual(as_tickets.returncode, 2, f'catches: R5 card reading {forbidden.name} as --tickets')
                        self.assertNotIn('SYNTHETIC_SECRET_VALUE', direct.stdout + direct.stderr + as_tickets.stdout + as_tickets.stderr)
            finally:
                for path in secrets:
                    path.chmod(0o600)

    def test_tempo_env_and_state_secret_paths_are_refused_without_reading(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fleet = root / 'docs' / 'agents' / 'fleet.md'
            fleet.parent.mkdir(parents=True)
            fleet.write_text(
                FLEET_CLAUDE_CODEX
                + '\n## Tempo\n\n| Setting | Value |\n| --- | --- |\n| Max agents | 2 |\n',
                encoding='utf-8',
            )
            tickets_file = root / 'graph.json'
            tickets_file.write_text(json.dumps(sample_graph()), encoding='utf-8')
            secret_runs = root / '.envrc'
            secret_runs.write_text('{"repo":"example/demo","runs":{}}\n', encoding='utf-8')
            os.utime(secret_runs, (946684800, 946684800))

            for env_key in ('LAUNCH_FLEET_RUNS', 'LAUNCH_FLEET_COSTS', 'LAUNCH_FLEET_FLEET_MD', 'LAUNCH_FLEET_STATE_DIR'):
                with self.subTest(env_key=env_key):
                    proc = run_ship(
                        ['card', '--tickets', str(tickets_file), '--host', 'local', '--fleet', str(fleet)],
                        cwd=root,
                        env={env_key: str(secret_runs), 'LAUNCH_FLEET_NOW': NOW},
                    )
                    self.assertEqual(proc.returncode, 2, f'catches: R5 {env_key} secret path not refused with exit 2')
                    self.assertEqual(
                        int(secret_runs.stat().st_atime),
                        946684800,
                        f'catches: R5 {env_key} secret file read before refusal',
                    )

            state_dir = root / 'state-with-symlink'
            state_dir.mkdir()
            (state_dir / 'runs.json').symlink_to(secret_runs)
            sym_proc = run_ship(
                ['card', '--tickets', str(tickets_file), '--host', 'local', '--fleet', str(fleet)],
                cwd=root,
                env={'LAUNCH_FLEET_STATE_DIR': str(state_dir), 'LAUNCH_FLEET_NOW': NOW},
            )
            self.assertEqual(sym_proc.returncode, 2, 'catches: R5 state-dir symlink to .envrc not refused with exit 2')
            self.assertEqual(int(secret_runs.stat().st_atime), 946684800, 'catches: R5 symlink target read before refusal')

    def test_every_tempo_state_file_is_guarded_and_the_nested_cost_file_can_launch(self):
        policy = FLEET_CLAUDE_CODEX + '\n## Tempo\n\n| Setting | Value |\n| --- | --- |\n| Max spend per hour | 10 |\n'
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fleet = root / 'docs' / 'agents' / 'fleet.md'
            fleet.parent.mkdir(parents=True)
            fleet.write_text(policy, encoding='utf-8')
            tickets_file = root / 'graph.json'
            tickets_file.write_text(json.dumps(sample_graph()), encoding='utf-8')
            secret = root / '.envrc'
            secret.write_text('{}\n', encoding='utf-8')
            plain = root / 'elsewhere.jsonl'
            plain.write_text('{}\n', encoding='utf-8')

            tempo_source = (REPO_ROOT / 'skills' / 'launch-fleet' / 'scripts' / 'gates' / 'tempo.py').read_text(encoding='utf-8')
            read_by_gate = {
                '/'.join(re.findall(r"'([^']+)'", chain))
                for chain in re.findall(r"\bsdir((?: / '[^']+')+)", tempo_source)
            } - {'tempo'}
            self.assertIn('tempo/costs.jsonl', read_by_gate, 'catches: this test no longer finding the files the gate reads')
            for index, name in enumerate(sorted(read_by_gate)):
                for target in (secret, plain):
                    with self.subTest(state_file=name, target=target.name):
                        state_dir = root / f'state-{index}-{target.name}'
                        (state_dir / 'tempo').mkdir(parents=True)
                        (state_dir / name).symlink_to(target)
                        os.utime(target, (946684800, 946684800))
                        env = {'LAUNCH_FLEET_STATE_DIR': str(state_dir), 'LAUNCH_FLEET_NOW': NOW}
                        inputs = ['--tickets', str(tickets_file), '--host', 'local', '--json']
                        card = run_ship(['card', *inputs], cwd=root, env=env)
                        digest = json.loads(card.stdout)['plan_digest'] if card.returncode == 0 else '0' * 64
                        launch = run_ship(['consent', *inputs, '--answer', 'yes', '--plan-digest', digest], cwd=root, env=env)
                        self.assertEqual(int(target.stat().st_atime), 946684800, f'catches: R5 a linked {name} opened')
                        self.assertEqual((card.returncode, launch.returncode), (2, 2), f'catches: R5 a linked {name} not refused')

            state_dir = root / 'state-regular'
            (state_dir / 'tempo').mkdir(parents=True)
            rows = [{'time': int(NOW) - 3600, 'credits': 1}, {'time': int(NOW) - 60, 'credits': 1}]
            (state_dir / 'tempo' / 'costs.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in rows), encoding='utf-8')
            env = {'LAUNCH_FLEET_STATE_DIR': str(state_dir), 'LAUNCH_FLEET_NOW': NOW}
            card = run_ship(['card', '--tickets', str(tickets_file), '--host', 'local', '--json'], cwd=root, env=env)
            self.assertEqual(card.returncode, 0, card.stderr)
            card_data = json.loads(card.stdout)
            self.assertEqual(card_data['tempo_holds'], [], 'catches: the preview calling a readable nested cost file unknown spend')
            self.assertEqual(card_data['agent_count'], 2)
            launch = run_ship(
                ['consent', '--tickets', str(tickets_file), '--host', 'local',
                 '--plan-digest', card_data['plan_digest'], '--answer', 'yes', '--json'],
                cwd=root, env=env,
            )
            self.assertEqual(launch.returncode, 0, f'catches: endless reconfirm with a nested cost file: {launch.stdout}')

    def test_yes_is_refused_when_the_plan_can_start_nothing(self):
        def ticket(number, *blockers, **extra):
            return {'number': number, 'blocked_by': list(blockers), **extra}

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tickets_file = root / 'graph.json'
            record_file = root / 'launch.json'
            cycles = {
                'pair': [ticket(1, 2), ticket(2, 1)],
                'self': [ticket(1, 1)],
                'beside a ready ticket': [ticket(1), ticket(2, 4), ticket(3, 2), ticket(4, 3)],
                'blocker objects': [
                    ticket(1, {'number': 2, 'state': 'OPEN'}), ticket(2, {'number': 1, 'state': 'OPEN'}), ticket(3),
                ],
                'closed state in the arrow': [ticket(1, {'number': 2, 'state': 'CLOSED'}), ticket(2, 1)],
            }
            for label, rows in cycles.items():
                with self.subTest(cycle=label):
                    tickets_file.write_text(json.dumps({'spec': 42, 'tickets': rows}), encoding='utf-8')
                    for command in (['card'], ['consent', '--answer', 'yes', '--plan-digest', '0' * 64]):
                        proc = run_ship([*command, '--tickets', str(tickets_file), '--host', 'local'], cwd=root)
                        self.assertEqual(proc.returncode, 1, f'catches: {command[0]} accepting a dependency cycle')
                        self.assertIn('can never start', proc.stderr)

            nothing = [
                ('outside blocker', [ticket(1, 900), ticket(2, 1)], [], 'waiting on #900'),
                ('all closed', [ticket(1, state='CLOSED')], [], 'every ticket is closed'),
                ('no agents', [ticket(1)], ['--agents', '0'], 'agent limit is 0'),
            ]
            for label, rows, extra, why in nothing:
                with self.subTest(nothing=label):
                    tickets_file.write_text(json.dumps({'spec': 42, 'tickets': rows}), encoding='utf-8')
                    args = ['--tickets', str(tickets_file), '--host', 'local', *extra]
                    card = run_ship(['card', *args], cwd=root)
                    self.assertEqual(card.returncode, 0, card.stderr)
                    self.assertIn(why, card.stdout, 'catches: a card that hides why nothing can start')
                    digest = json.loads(run_ship(['card', *args, '--json'], cwd=root).stdout)['plan_digest']
                    yes = ['consent', *args, '--plan-digest', digest, '--answer', 'yes', '--record', str(record_file)]
                    proc = run_ship(yes, cwd=root)
                    self.assertEqual(proc.returncode, 3, 'catches: exit 0, which permits issue creation, with nothing to start')
                    self.assertIn(why, proc.stdout)
                    data = json.loads(run_ship([*yes, '--json'], cwd=root).stdout)
                    self.assertEqual((data['outcome'], data['admitted']), ('nothing-to-start', False))
                    self.assertFalse(record_file.exists(), 'catches: a launch record for a launch that starts nothing')

    def test_tempo_policy_and_reviewer_come_from_the_settings_the_fleet_uses(self):
        tempo = '\n## Tempo\n\n| Setting | Value |\n| --- | --- |\n| Max agents | 1 |\n'
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / 'project'
            (project / 'docs' / 'agents').mkdir(parents=True)
            tickets_file = project / 'graph.json'
            tickets_file.write_text(json.dumps(sample_graph()), encoding='utf-8')
            state_dir = root / 'state'
            state_dir.mkdir()
            (state_dir / 'runs.json').write_text(
                json.dumps({'repo': 'example/demo', 'runs': {'10': {'host': 'local', 'run': 'run-10'}}}), encoding='utf-8')
            settings = root / 'fleet-home' / 'example' / 'demo' / 'docs' / 'agents' / 'fleet.md'
            settings.parent.mkdir(parents=True)
            settings.write_text(FLEET_CLAUDE_CODEX + tempo, encoding='utf-8')
            base = {'LAUNCH_FLEET_STATE_DIR': str(state_dir), 'LAUNCH_FLEET_NOW': NOW}
            card = ['card', '--tickets', str(tickets_file), '--host', 'local', '--json']
            for label, env in (
                ('LAUNCH_FLEET_FLEET_MD', {'LAUNCH_FLEET_FLEET_MD': str(settings)}),
                ('LAUNCH_FLEET_HOME', {'LAUNCH_FLEET_HOME': str(root / 'fleet-home'), 'GH_REPO': 'example/demo'}),
            ):
                with self.subTest(settings_from=label):
                    proc = run_ship(card, cwd=project, env={**base, **env})
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                    data = json.loads(proc.stdout)
                    self.assertTrue(data['tempo_held'], f'catches: tempo gate skipped for settings from {label}')
                    self.assertEqual(data['card'], '4 tickets, 0 agents, on local, review by gpt: yes/no')

            other = root / 'other-fleet.md'
            other.write_text(FLEET_CLAUDE_CODEX, encoding='utf-8')
            clash = run_ship([*card, '--fleet', str(other)], cwd=project, env={**base, 'LAUNCH_FLEET_FLEET_MD': str(settings)})
            self.assertEqual(clash.returncode, 1, 'catches: a card built from different settings than the gate reads')

            local = project / 'docs' / 'agents' / 'fleet.md'
            local.symlink_to(settings)
            linked = run_ship(card, cwd=project, env=base)
            self.assertEqual(linked.returncode, 1, 'catches: linked settings ignored, so the tempo gate is skipped in silence')
            self.assertIn('pass --fleet', linked.stderr)
            local.unlink()
            secret = root / '.envrc'
            secret.write_text('x\n', encoding='utf-8')
            os.utime(secret, (946684800, 946684800))
            local.symlink_to(secret)
            hidden = run_ship([*card, '--gate-script', str(REPO_ROOT / 'skills/launch-fleet/scripts/gates/__init__.py')], cwd=project, env=base)
            self.assertEqual(hidden.returncode, 2, 'catches: the gate reading a secret through linked settings')
            self.assertEqual(int(secret.stat().st_atime), 946684800, 'catches: linked settings opened before refusal')
            local.unlink()

            def row_table(heading, harness, flag):
                return f'## {heading}\n\n| Setting | Value | flag |\n| --- | --- | --- |\n| Harness | {harness} | `--provider {flag}` |\n| Model | M | `--model m-{flag}` |\n\n'

            older = (
                row_table('Reviewer for Claude-built', 'Codex', 'codex')
                + row_table('Reviewer for GPT-built', 'Claude Code', 'claude-code')
            )
            for harness, flag, family in (('Claude Code', 'claude-code', 'gpt'), ('Codex', 'codex', 'claude')):
                with self.subTest(older_builder=flag):
                    local.write_text(row_table('Builder', harness, flag) + older, encoding='utf-8')
                    proc = run_ship(card, cwd=project, env=base)
                    self.assertEqual(json.loads(proc.stdout)['review_family'], family, 'catches: older settings tables read as an unknown reviewer')

    def test_a_project_folder_named_after_tokens_works_and_secrets_inside_it_stay_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'token-dashboard'
            (root / 'credentials').mkdir(parents=True)
            graph = json.dumps(sample_graph())
            for name in ('graph.json', 'api_token.json', '.envrc', 'credentials/graph.json'):
                (root / name).write_text(graph, encoding='utf-8')
            ok = run_ship(['card', '--tickets', str(root / 'graph.json'), '--host', 'local'], cwd=root)
            self.assertEqual(ok.returncode, 0, f'catches: a project folder with token in its name blocking the skill: {ok.stderr}')
            for name in ('api_token.json', '.envrc', 'credentials/graph.json'):
                with self.subTest(secret=name):
                    proc = run_ship(['card', '--tickets', str(root / name), '--host', 'local'], cwd=root)
                    self.assertEqual(proc.returncode, 2, f'catches: {name} readable once the project folder is exempt')
            outside = run_ship(['card', '--tickets', str(root / 'graph.json'), '--host', 'local'], cwd=Path(tmp))
            self.assertEqual(outside.returncode, 2, 'catches: a token folder below the working folder no longer refused')

    def test_scan_refuses_a_link_that_leaves_the_project_and_deep_json_fails_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'project'
            root.mkdir()
            (Path(tmp) / 'outside.md').write_text('x\n', encoding='utf-8')
            (Path(tmp) / 'outside').mkdir()
            (root / 'inside.md').write_text('x\n', encoding='utf-8')
            for link, target, code in (
                ('out.md', Path(tmp) / 'outside.md', 2), ('outdir', Path(tmp) / 'outside', 2), ('in.md', root / 'inside.md', 0),
            ):
                with self.subTest(link=link):
                    (root / link).symlink_to(target)
                    proc = run_ship(['scan', '--path', str(root / link)], cwd=root)
                    self.assertEqual(proc.returncode, code, f'catches: scan judging the link {link} wrongly')
            deep = root / 'deep.json'
            deep.write_text('[' * 200000 + ']' * 200000, encoding='utf-8')
            proc = run_ship(['card', '--tickets', str(deep), '--host', 'local'], cwd=root)
            self.assertEqual(proc.returncode, 1)
            self.assertNotIn('Traceback', proc.stderr, 'catches: deeply nested JSON ending in a traceback')

    def test_duplicate_ambiguous_unnumbered_or_corrupt_records_fail_closed_and_preserve_existing_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fleet = root / 'docs' / 'agents' / 'fleet.md'
            fleet.parent.mkdir(parents=True)
            fleet.write_text(FLEET_CLAUDE_CODEX, encoding='utf-8')
            unrelated = root / 'notes.txt'
            unrelated.write_text('keep-unrelated\n', encoding='utf-8')
            record_file = root / 'launch.json'
            seed = json.dumps({'schema': 'openwiz.wiz-ship-record.v1', 'spec': 42, 'ticket_count': 2, 'agent_count': 1}) + '\n'
            record_file.write_text(seed, encoding='utf-8')

            bad_inputs = [
                ('duplicate-ticket-id', json.dumps(sample_graph(42, [{'number': 101}, {'number': 101}]))),
                ('duplicate-json-key', '{"spec": 42, "spec": 99, "tickets": [{"number": 101}]}'),
                ('empty-tickets', json.dumps(sample_graph(42, []))),
                ('missing-number', json.dumps(sample_graph(42, [{'title': 'no id'}]))),
                ('truncated-json', '{"spec": 42, "tickets": ['),
                ('wrong-spec-against-existing', json.dumps(sample_graph(99, [{'number': 201}]))),
                ('unnumbered-plan-against-existing', json.dumps([{'number': 3}])),
            ]
            for label, payload in bad_inputs:
                with self.subTest(case=label):
                    bad_file = root / f'{label}.json'
                    bad_file.write_text(payload, encoding='utf-8')
                    preview_bad = run_ship(['card', '--tickets', str(bad_file), '--host', 'local', '--json'], cwd=root)
                    extra_digest = ['--plan-digest', json.loads(preview_bad.stdout)['plan_digest']] if preview_bad.returncode == 0 else []
                    proc = run_ship(
                        [
                            'consent',
                            '--tickets', str(bad_file),
                            '--host', 'local',
                            *extra_digest,
                            '--answer', 'yes',
                            '--record', str(record_file),
                            '--json',
                        ],
                        cwd=root,
                    )
                    self.assertEqual(proc.returncode, 1, f'catches: R8/bad input {label} succeeding instead of failing closed')
                    self.assertEqual(
                        record_file.read_text(encoding='utf-8'),
                        seed,
                        f'catches: R8 failed run {label} overwriting existing saved launch record',
                    )

            null_spec_record = root / 'null-spec-record.json'
            null_seed = json.dumps({'schema': 'openwiz.wiz-ship-record.v1', 'spec': None, 'ticket_count': 1}) + '\n'
            null_spec_record.write_text(null_seed, encoding='utf-8')
            good_file = root / 'good.json'
            good_file.write_text(json.dumps(sample_graph(42)), encoding='utf-8')
            good_card = run_ship(['card', '--tickets', str(good_file), '--host', 'local', '--json'], cwd=root)
            self.assertEqual(good_card.returncode, 0, good_card.stderr)
            good_digest = json.loads(good_card.stdout)['plan_digest']
            fail_null_existing = run_ship(
                ['consent', '--tickets', str(good_file), '--host', 'local', '--plan-digest', good_digest,
                 '--answer', 'yes', '--record', str(null_spec_record), '--json'],
                cwd=root,
            )
            self.assertEqual(fail_null_existing.returncode, 1, 'catches: R8 overwriting existing record with missing spec')
            self.assertEqual(null_spec_record.read_text(encoding='utf-8'), null_seed)

            corrupt_record = root / 'corrupt.json'
            corrupt_record.write_text('{"schema": "openwiz.wiz-ship-record.v1",', encoding='utf-8')
            fail_corrupt = run_ship(
                ['consent', '--tickets', str(good_file), '--host', 'local', '--plan-digest', good_digest,
                 '--answer', 'yes', '--record', str(corrupt_record), '--json'],
                cwd=root,
            )
            self.assertEqual(fail_corrupt.returncode, 1, 'catches: corrupt existing record overwritten without failing closed')
            self.assertEqual(corrupt_record.read_text(encoding='utf-8'), '{"schema": "openwiz.wiz-ship-record.v1",')

            retry_ok = run_ship(
                ['consent', '--tickets', str(good_file), '--host', 'local', '--plan-digest', good_digest,
                 '--answer', 'yes', '--record', str(record_file), '--json'],
                cwd=root,
            )
            self.assertEqual(retry_ok.returncode, 0, f'catches: safe retry on valid existing record failing: {retry_ok.stderr}')
            updated = json.loads(record_file.read_text(encoding='utf-8'))
            self.assertEqual(updated['spec'], 42)
            self.assertEqual(updated['ticket_count'], 4)
            self.assertEqual(updated['prior_ticket_count'], 2)
            self.assertEqual(unrelated.read_text(encoding='utf-8'), 'keep-unrelated\n')

    def test_openwiz_receipt_end_to_end_and_failure_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_bin = root / 'bin'
            fake_bin.mkdir()
            fake_openwiz = fake_bin / 'openwiz'
            receipt_doc = {
                'schema': 'openwiz.receipt.v1',
                'kind': 'receipt',
                'as_of': '2026-12-18T00:00:00Z',
                'repository': 'example/demo',
                'spec': 42,
                'coverage': {'state': 'complete', 'gaps': []},
                'window': {'started_at': '2026-12-18T00:00:00Z', 'last_record_at': '2026-12-18T00:10:00Z', 'open': False},
                'agents': [
                    {'role': 'builder', 'harness': 'claude-code', 'model': 'claude-opus-5-5', 'state': 'done'},
                    {'role': 'reviewer', 'harness': 'codex', 'model': 'gpt-6.2-sol', 'state': 'done'},
                ],
                'tickets': [
                    {'number': 101, 'outcome': 'merged'},
                    {'number': 102, 'outcome': 'merged'},
                ],
                'quota': [],
                'proof': {},
            }
            payload_file = root / 'receipt-payload.json'
            payload_file.write_text(json.dumps(receipt_doc), encoding='utf-8')
            write_exec(
                fake_openwiz,
                '#!/bin/sh\n'
                'case "${FAKE_MODE:-ok}" in\n'
                '  ok) cat "$FAKE_PAYLOAD" ;;\n'
                '  fail) printf "RAW_PRIVATE_STDERR_SECRET\\n" >&2; exit 1 ;;\n'
                '  badjson) printf "{broken\\n" ;;\n'
                '  wrongspec) printf \'{"schema":"openwiz.receipt.v1","kind":"receipt","spec":99,"coverage":{"state":"complete","gaps":[]},"agents":[],"tickets":[]}\\n\' ;;\n'
                '  hang) sleep 10 ;;\n'
                'esac\n',
            )

            ok = run_ship(
                ['receipt', '--json', '--spec', '42', '--openwiz', str(fake_openwiz)],
                cwd=root,
                env={'FAKE_PAYLOAD': str(payload_file)},
            )
            self.assertEqual(ok.returncode, 0, f'catches: valid openwiz receipt failing: {ok.stderr}')
            data = json.loads(ok.stdout)
            self.assertEqual(
                data['receipt'],
                'wiz-ship: spec #42 · 2 of 2 tickets merged, 2 agents (records complete) · claude-code/claude-opus-5-5, codex/gpt-6.2-sol',
                'catches: one-line receipt missing spec, counts, or models from openwiz receipt',
            )
            self.assertNotIn('error', data)

            receipt_doc['tickets'] = [{'number': 101, 'outcome': 'failed'}, {'number': 102, 'outcome': 'open'}]
            payload_file.write_text(json.dumps(receipt_doc), encoding='utf-8')
            unfinished = run_ship(
                ['receipt', '--spec', '42', '--openwiz', str(fake_openwiz)], cwd=root, env={'FAKE_PAYLOAD': str(payload_file)},
            )
            self.assertIn(
                '0 of 2 tickets merged, 2 agents (records complete)',
                unfinished.stdout,
                'catches: a receipt that reads as finished work when its tickets failed',
            )

            for mode in ('fail', 'badjson', 'wrongspec'):
                with self.subTest(mode=mode):
                    bad = run_ship(
                        ['receipt', '--spec', '42', '--openwiz', str(fake_openwiz)],
                        cwd=root,
                        env={'FAKE_MODE': mode, 'FAKE_PAYLOAD': str(payload_file)},
                    )
                    self.assertEqual(bad.returncode, 1, f'catches: receipt mode {mode} reporting success')
                    self.assertNotIn('RAW_PRIVATE_STDERR_SECRET', bad.stdout + bad.stderr)

            timeout_proc = run_ship(
                ['receipt', '--spec', '42', '--openwiz', str(fake_openwiz), '--timeout', '0.2'],
                cwd=root,
                env={'FAKE_MODE': 'hang', 'FAKE_PAYLOAD': str(payload_file)},
            )
            self.assertEqual(timeout_proc.returncode, 1, 'catches: hanging openwiz receipt ignoring timeout')

            for bad_spec in ('0', '-1', '01', 'abc', '12345678901'):
                with self.subTest(spec=bad_spec):
                    usage_err = run_ship(['receipt', '--spec', bad_spec, '--openwiz', str(fake_openwiz)], cwd=root)
                    self.assertEqual(usage_err.returncode, 2, f'catches: invalid spec {bad_spec!r} not refused with exit 2')

    def test_cli_quoting_flag_order_and_bad_shebang_boundaries(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            awkward_dir = root / "dir with 'spaces' $and;semi"
            awkward_dir.mkdir()
            fleet = awkward_dir / 'docs' / 'agents' / 'fleet.md'
            fleet.parent.mkdir(parents=True)
            fleet.write_text(FLEET_CLAUDE_CODEX, encoding='utf-8')
            tickets_file = awkward_dir / '-leading-dash.json'
            tickets_file.write_text(json.dumps(sample_graph(7)), encoding='utf-8')

            proc = run_ship(
                ['card', '--json', '--host', 'local', '--tickets', str(tickets_file)],
                cwd=awkward_dir,
            )
            self.assertEqual(proc.returncode, 0, f'catches: awkward path or reversed flag order breaking card: {proc.stderr}')
            self.assertEqual(json.loads(proc.stdout)['ticket_count'], 4)

            bad_host = run_ship(
                ['card', '--tickets', str(tickets_file), '--host', 'bad host; rm -rf'],
                cwd=awkward_dir,
            )
            self.assertEqual(bad_host.returncode, 2, 'catches: unsafe shell characters accepted in --host')

            bad_shebang = root / 'bad-openwiz'
            write_exec(bad_shebang, '#!/nonexistent/interp\necho hi\n')
            shebang_proc = run_ship(
                ['receipt', '--spec', '7', '--openwiz', str(bad_shebang)],
                cwd=root,
            )
            self.assertEqual(shebang_proc.returncode, 1, 'catches: bad shebang in openwiz binary crashing unhandled')


if __name__ == '__main__':
    unittest.main()
