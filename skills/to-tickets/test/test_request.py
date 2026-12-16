from datetime import datetime, timedelta, timezone
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
SCRIPT = SCRIPTS / 'request.py'
RECORDS = Path(__file__).resolve().parents[1] / 'records.md'
LINKS = Path(__file__).resolve().parents[1] / 'check-links.sh'


def catches(reason):
    if not reason.startswith('catches: '):
        raise ValueError(reason)

    def wrap(fn):
        fn.catches = reason
        return fn
    return wrap


def _unticked_sha256(body):
    spec = importlib.util.spec_from_file_location('to_tickets_approve', SCRIPTS / 'approve.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.unticked_sha256(body)


def make_body(summary, path, links='none'):
    return (
        f'## What to build\n\n{summary}\n\n## Owned paths\n\n- `{path}`\n\n'
        f'## Links\n\n{links}\n'
    )


def utc_stamp(offset_seconds=0):
    return (datetime.now(timezone.utc) + timedelta(seconds=offset_seconds)).strftime('%Y-%m-%dT%H:%M:%SZ')


def make_graph(spec_num, ticket_rows, *, repo='synthetic-owner/synthetic-repo',
               read_at=None, source=None):
    return {
        'schema': 'openwiz.plan-links.v1',
        'kind': 'graph',
        'repo': repo,
        'read_at': utc_stamp() if read_at is None else read_at,
        'source': source if source is not None else {'kind': 'spec', 'spec': spec_num},
        'tickets': [
            {
                'number': row['number'],
                'title': row['title'],
                'state': row.get('state', 'OPEN'),
                'labels': row.get('labels', []),
                'milestone': row.get('milestone', None),
                'parent': row.get('parent', spec_num),
                'blocked_by': row['blocked_by'],
                'body': row['body'],
                'start_recorded': row.get('start_recorded', False),
                'pull_requests': row.get('pull_requests', []),
            }
            for row in ticket_rows
        ],
    }


def make_revision(spec_num, ticket_rows):
    lines = ['plan-graph revision v2', f'spec #{spec_num} body sha256 ' + '1' * 64]
    for row in sorted(ticket_rows, key=lambda item: item['number']):
        nums = sorted(b['number'] if isinstance(b, dict) else b for b in row['blocked_by'])
        blockers = ' '.join(f'#{n}' for n in nums) or 'none'
        lines.append(
            f'ticket #{row["number"]} blocked-by {blockers} '
            f'body sha256 {_unticked_sha256(row["body"])} title {row["title"]}'
        )
    return '\n'.join(lines) + '\n'


META = {'id': 'synthetic-request', 'risk': 'ordinary', 'spec': 901,
        'summary': ['Review café / sample.'], 'headline': 'You can read a sample.'}
TICKETS = [{'number': 902, 'title': 'Synthetic reader', 'blockers': [900]},
           {'number': 903, 'title': 'Synthetic cards', 'blockers': [902]}]
DRAFTS = [
    {'number': 902, 'title': 'Synthetic reader', 'blockers': [900],
     'body': make_body('Synthetic reader.', 'src/reader.py', '- #900 real: external schema fixture ready first')},
    {'number': 903, 'title': 'Synthetic cards', 'blockers': [902],
     'body': make_body('Synthetic cards.', 'src/cards.py', '- #902 real: reader output consumed by cards')},
]
GRAPH = make_graph(
    901,
    [
        {'number': 902, 'title': 'Synthetic reader', 'blocked_by': [{'number': 900, 'state': 'OPEN'}],
         'body': DRAFTS[0]['body']},
        {'number': 903, 'title': 'Synthetic cards', 'blocked_by': [{'number': 902, 'state': 'OPEN'}],
         'body': DRAFTS[1]['body']},
    ],
)
REVISION = (
    'plan-graph revision v2\n'
    'spec #901 body sha256 ' + '1' * 64 + '\n'
    'ticket #902 blocked-by #900 body sha256 ' + _unticked_sha256(DRAFTS[0]['body']) + ' title Synthetic reader\n'
    'ticket #903 blocked-by #902 body sha256 ' + _unticked_sha256(DRAFTS[1]['body']) + ' title Synthetic cards\n'
)


def run(metadata, revision=None, drafts=None, graph=None, override=None, extra=(), workdir=None):
    def invoke(root):
        args = [sys.executable, '-I', str(SCRIPT)]
        if revision is not None:
            path = root / 'revision.txt'
            path.write_bytes(revision.encode())
            args.extend(['--revision', str(path)])
        if drafts is not None:
            drafts_path = root / 'drafts.json'
            if drafts != 'MISSING':
                drafts_path.write_text(drafts if isinstance(drafts, str) else json.dumps(drafts), encoding='utf-8')
            args.extend(['--drafts', str(drafts_path)])
        if graph is not None:
            graph_path = root / 'graph.json'
            if graph != 'MISSING':
                graph_path.write_text(graph if isinstance(graph, str) else json.dumps(graph), encoding='utf-8')
            args.extend(['--graph', str(graph_path)])
        if override is not None:
            args.extend(['--width-override', override])
        args.extend(extra)
        return subprocess.run(args, input=json.dumps(metadata), text=True, capture_output=True)

    if workdir is not None:
        return invoke(workdir)
    with tempfile.TemporaryDirectory() as directory:
        return invoke(Path(directory))


class DecisionRequest(unittest.TestCase):
    def record(self, result, expect_prose=False):
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.splitlines()
        self.assertEqual(lines[:1], ['```json'])
        close = lines.index('```', 1)
        prose = [line for line in lines[close + 1:] if line.strip()]
        if expect_prose:
            self.assertTrue(prose)
        else:
            self.assertEqual(lines[-1:], ['```'])
            self.assertEqual(prose, [])
        return json.loads('\n'.join(lines[1:close]))

    def documented_plan_command(self):
        records_text = RECORDS.read_text(encoding='utf-8')
        bullet_match = re.search(r'(?ms)^- For plan approval,.*?(?=\n\n|\Z)', records_text)
        self.assertIsNotNone(bullet_match, 'plan approval bullet missing from records.md')
        bullet = bullet_match.group(0)
        flags_match = re.search(r'`(--revision [^`]+)`', bullet)
        self.assertIsNotNone(flags_match, 'plan approval flags missing from records.md')
        jq_match = re.search(r"`jq '([^']+)' graph\.json > drafts\.json`", bullet)
        return shlex.split(flags_match.group(1)), jq_match.group(1) if jq_match else None

    def test_spec_request_hashes_exact_public_wording(self):
        record = self.record(run(META))
        canonical = ('{"graph":[],"headline":"You can read a sample.","id":"synthetic-request",'
                     '"kind":"spec_confirmation","risk":"ordinary","schema":"openwiz.decisions.v1",'
                     '"spec":901,"summary":["Review café / sample."],"tickets":[]}')
        self.assertEqual(record['fingerprint'], hashlib.sha256(canonical.encode()).hexdigest())
        self.assertEqual(record['status'], 'open')

    def test_plan_request_binds_revision_bytes_and_derives_edges(self):
        result = run(
            dict(META, tickets=list(reversed(TICKETS))),
            REVISION,
            graph=GRAPH,
            override='External prerequisite #900 gates the chain',
        )
        record = self.record(result, expect_prose=True)
        self.assertEqual(record['kind'], 'plan_approval')
        self.assertEqual(record['summary'], META['summary'])
        self.assertEqual(record['tickets'], TICKETS)
        self.assertEqual(record['graph'], [{'blocker': 900, 'ticket': 902},
                                           {'blocker': 902, 'ticket': 903}])
        self.assertEqual(record['fingerprint'], hashlib.sha256(REVISION.encode()).hexdigest())

    def test_stale_or_malformed_plan_produces_no_postable_record(self):
        for revision in [REVISION.replace('Synthetic reader', 'Changed reader'),
                         REVISION.replace('blocked-by #900', 'blocked-by none'),
                         REVISION.rstrip('\n'), REVISION.replace('revision v2', 'revision v1')]:
            with self.subTest(revision=revision):
                result = run(dict(META, tickets=TICKETS), revision, graph=GRAPH,
                             override='External prerequisite #900 gates the chain')
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, '')

    def test_documented_plan_approval_command_runs_above_floor_and_keeps_gate(self):
        doc_flags, jq_filter = self.documented_plan_command()
        parallel_rows = [
            {'number': 902, 'title': 'Synthetic reader', 'blocked_by': [],
             'body': make_body('Synthetic reader.', 'src/reader.py')},
            {'number': 903, 'title': 'Synthetic cards', 'blocked_by': [],
             'body': make_body('Synthetic cards.', 'src/cards.py')},
        ]
        parallel_tickets = [{'number': r['number'], 'title': r['title'], 'blockers': []} for r in parallel_rows]
        parallel_revision = make_revision(901, parallel_rows)
        graph = make_graph(901, parallel_rows)
        links_check = subprocess.run(
            ['sh', str(LINKS), '--graph', '-'],
            input=json.dumps(graph), text=True, capture_output=True,
        )
        self.assertEqual(links_check.returncode, 0, links_check.stderr)
        metadata = json.dumps(dict(META, tickets=parallel_tickets))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'revision.txt').write_bytes(parallel_revision.encode())
            (root / 'graph.json').write_text(json.dumps(graph), encoding='utf-8')
            if jq_filter is not None:
                captured = subprocess.run(
                    ['jq', jq_filter, 'graph.json'],
                    cwd=root, text=True, capture_output=True, check=True,
                )
                (root / 'drafts.json').write_text(captured.stdout, encoding='utf-8')
            result = subprocess.run(
                [sys.executable, '-I', str(SCRIPT), *doc_flags],
                cwd=root, input=metadata, text=True, capture_output=True,
            )
            record = self.record(result, expect_prose=True)
            self.assertEqual(record['kind'], 'plan_approval')
            self.assertEqual(record['summary'], META['summary'])
            self.assertEqual(record['fingerprint'], hashlib.sha256(parallel_revision.encode()).hexdigest())
            self.assertIn('Plan width: 2/2 buildable (1.00, floor 0.60); overlaps: 0', result.stdout)

            without_state = subprocess.run(
                [sys.executable, '-I', str(SCRIPT), '--revision', 'revision.txt'],
                cwd=root, input=metadata, text=True, capture_output=True,
            )
            self.assertEqual(without_state.returncode, 1)
            self.assertEqual(without_state.stdout, '')
            self.assertTrue(without_state.stderr.strip())

    @catches('catches: trusting draft CLOSED rows or unverifiable external blocker states to bypass the plan width floor')
    def test_drafts_cannot_mark_external_blocker_closed_or_bypass_live_graph(self):
        rows = [
            {'number': 902, 'title': 'Synthetic reader', 'blocked_by': [{'number': 900, 'state': 'OPEN'}],
             'body': make_body('Synthetic reader.', 'src/reader.py', '- #900 real: external prerequisite must land first')},
            {'number': 903, 'title': 'Synthetic cards', 'blocked_by': [{'number': 900, 'state': 'OPEN'}],
             'body': make_body('Synthetic cards.', 'src/cards.py', '- #900 real: external prerequisite must land first')},
        ]
        meta_tickets = [
            {'number': 902, 'title': 'Synthetic reader', 'blockers': [900]},
            {'number': 903, 'title': 'Synthetic cards', 'blockers': [900]},
        ]
        rev = make_revision(901, rows)
        meta = dict(META, tickets=meta_tickets)
        spoofed_drafts = [
            {'number': 902, 'title': 'Synthetic reader', 'state': 'OPEN', 'blockers': [900], 'body': rows[0]['body']},
            {'number': 903, 'title': 'Synthetic cards', 'state': 'OPEN', 'blockers': [900], 'body': rows[1]['body']},
            {'number': 900, 'state': 'CLOSED'},
        ]
        spoofed = run(meta, revision=rev, drafts=spoofed_drafts)
        self.assertEqual(spoofed.returncode, 1)
        self.assertEqual(spoofed.stdout, '')

        unverified_external = run(
            meta, revision=rev, drafts=spoofed_drafts[:2],
            override='Should still refuse unverifiable external blocker state without live graph',
        )
        self.assertEqual(unverified_external.returncode, 1)
        self.assertEqual(unverified_external.stdout, '')

        internal_rows = [
            {'number': 902, 'title': 'Synthetic reader', 'blocked_by': [],
             'body': make_body('Synthetic reader.', 'src/reader.py')},
            {'number': 903, 'title': 'Synthetic cards', 'blocked_by': [{'number': 902, 'state': 'OPEN'}],
             'body': make_body('Synthetic cards.', 'src/cards.py', '- #902 real: reader output consumed by cards')},
        ]
        internal_rev = make_revision(901, internal_rows)
        internal_meta = dict(META, tickets=[
            {'number': 902, 'title': 'Synthetic reader', 'blockers': []},
            {'number': 903, 'title': 'Synthetic cards', 'blockers': [902]},
        ])
        closed_internal_draft = [
            {'number': 902, 'title': 'Synthetic reader', 'state': 'CLOSED', 'blockers': [], 'body': internal_rows[0]['body']},
            {'number': 903, 'title': 'Synthetic cards', 'state': 'OPEN', 'blockers': [902], 'body': internal_rows[1]['body']},
        ]
        refused_internal = run(internal_meta, revision=internal_rev, drafts=closed_internal_draft)
        self.assertEqual(refused_internal.returncode, 1)
        self.assertEqual(refused_internal.stdout, '')

        reopened_graph = make_graph(901, rows)
        reopened = run(meta, revision=rev, graph=reopened_graph)
        self.assertEqual(reopened.returncode, 1)
        self.assertEqual(reopened.stdout, '')
        self.assertIn('0/2', reopened.stderr)

        combined = run(meta, revision=rev, graph=reopened_graph, drafts=spoofed_drafts)
        self.assertEqual(combined.returncode, 1)
        self.assertEqual(combined.stdout, '')

    @catches('catches: dropping closed external blocker state in documented capture or accepting inconsistent/malformed live graphs')
    def test_documented_plan_approval_command_handles_closed_external_prerequisite(self):
        doc_flags, jq_filter = self.documented_plan_command()
        rows = [
            {'number': 902, 'title': 'Synthetic reader', 'blocked_by': [{'number': 900, 'state': 'CLOSED'}],
             'body': make_body('Synthetic reader.', 'src/reader.py', '- #900 real: external prerequisite already shipped')},
            {'number': 903, 'title': 'Synthetic cards', 'blocked_by': [{'number': 900, 'state': 'CLOSED'}],
             'body': make_body('Synthetic cards.', 'src/cards.py', '- #900 real: external prerequisite already shipped')},
        ]
        meta_tickets = [
            {'number': 902, 'title': 'Synthetic reader', 'blockers': [900]},
            {'number': 903, 'title': 'Synthetic cards', 'blockers': [900]},
        ]
        rev = make_revision(901, rows)
        graph = make_graph(901, rows)
        links_check = subprocess.run(
            ['sh', str(LINKS), '--graph', '-'],
            input=json.dumps(graph), text=True, capture_output=True,
        )
        self.assertEqual(links_check.returncode, 0, links_check.stderr)
        metadata = json.dumps(dict(META, tickets=meta_tickets))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            keep = root / 'keep.txt'
            keep.write_text('preserved\n', encoding='utf-8')
            (root / 'revision.txt').write_bytes(rev.encode())
            (root / 'graph.json').write_text(json.dumps(graph), encoding='utf-8')
            if jq_filter is not None:
                captured = subprocess.run(
                    ['jq', jq_filter, 'graph.json'],
                    cwd=root, text=True, capture_output=True, check=True,
                )
                (root / 'drafts.json').write_text(captured.stdout, encoding='utf-8')
            result = subprocess.run(
                [sys.executable, '-I', str(SCRIPT), *doc_flags],
                cwd=root, input=metadata, text=True, capture_output=True,
            )
            record = self.record(result, expect_prose=True)
            self.assertEqual(record['kind'], 'plan_approval')
            self.assertEqual(record['graph'], [{'blocker': 900, 'ticket': 902}, {'blocker': 900, 'ticket': 903}])
            self.assertEqual(record['fingerprint'], hashlib.sha256(rev.encode()).hexdigest())
            self.assertIn('Plan width: 2/2 buildable (1.00, floor 0.60); overlaps: 0', result.stdout)
            self.assertEqual(keep.read_text(encoding='utf-8'), 'preserved\n')

        internal_closed_rows = [
            {'number': 902, 'title': 'Synthetic reader', 'state': 'CLOSED', 'blocked_by': [],
             'body': make_body('Synthetic reader.', 'src/reader.py')},
            {'number': 903, 'title': 'Synthetic cards', 'state': 'OPEN', 'blocked_by': [{'number': 902, 'state': 'CLOSED'}],
             'body': make_body('Synthetic cards.', 'src/cards.py', '- #902 real: reader output consumed by cards')},
        ]
        internal_rev = make_revision(901, internal_closed_rows)
        internal_meta = dict(META, tickets=[
            {'number': 902, 'title': 'Synthetic reader', 'blockers': []},
            {'number': 903, 'title': 'Synthetic cards', 'blockers': [902]},
        ])
        internal_ok = run(internal_meta, revision=internal_rev, graph=make_graph(901, internal_closed_rows))
        self.assertEqual(internal_ok.returncode, 0, internal_ok.stderr)
        self.assertIn('Plan width: 1/1 buildable (1.00, floor 0.60); overlaps: 0', internal_ok.stdout)

        inconsistent_external = make_graph(901, [
            rows[0],
            {**rows[1], 'blocked_by': [{'number': 900, 'state': 'OPEN'}]},
        ])
        inconsistent_internal = make_graph(901, [
            internal_closed_rows[0],
            {**internal_closed_rows[1], 'blocked_by': [{'number': 902, 'state': 'OPEN'}]},
        ])
        wrong_spec = make_graph(901, rows, source={'kind': 'spec', 'spec': 999})
        bool_spec = make_graph(901, rows, source={'kind': 'spec', 'spec': True})
        wrong_parent = make_graph(901, [{**rows[0], 'parent': 999}, rows[1]])
        board_graph = make_graph(901, rows, source={'kind': 'board'})
        bad_date = make_graph(901, rows, read_at='2026-02-30T00:00:00Z')
        bad_state = make_graph(901, [
            {**rows[0], 'blocked_by': [{'number': 900, 'state': 'closed'}]},
            rows[1],
        ])
        dup_key_json = '{"schema":"openwiz.plan-links.v1","schema":"openwiz.plan-links.v1"}'
        bad_cases = [
            ('inconsistent_external', dict(META, tickets=meta_tickets), rev, inconsistent_external),
            ('inconsistent_internal', internal_meta, internal_rev, inconsistent_internal),
            ('wrong_spec', dict(META, tickets=meta_tickets), rev, wrong_spec),
            ('bool_spec', dict(META, tickets=meta_tickets), rev, bool_spec),
            ('wrong_parent', dict(META, tickets=meta_tickets), rev, wrong_parent),
            ('board_graph', dict(META, tickets=meta_tickets), rev, board_graph),
            ('bad_date', dict(META, tickets=meta_tickets), rev, bad_date),
            ('bad_state', dict(META, tickets=meta_tickets), rev, bad_state),
            ('dup_key_json', dict(META, tickets=meta_tickets), rev, dup_key_json),
            ('missing_graph', dict(META, tickets=meta_tickets), rev, 'MISSING'),
            ('graph_without_revision', META, None, graph),
        ]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            keep = root / 'keep.txt'
            keep.write_text('preserved\n', encoding='utf-8')
            for label, case_meta, case_rev, case_graph in bad_cases:
                with self.subTest(case=label):
                    res = run(case_meta, revision=case_rev, graph=case_graph, workdir=root)
                    self.assertNotEqual(res.returncode, 0)
                    self.assertEqual(res.stdout, '')
            retried = run(dict(META, tickets=meta_tickets), revision=rev, graph=graph, workdir=root)
            self.assertEqual(retried.returncode, 0, retried.stderr)
            self.assertEqual(keep.read_text(encoding='utf-8'), 'preserved\n')

    @catches('catches: accepting stale or future live-graph read_at snapshots after a blocker reopens against an unchanged revision (R1)')
    def test_live_graph_refuses_stale_and_future_read_at_timestamps(self):
        closed_rows = [
            {'number': 902, 'title': 'Synthetic reader', 'blocked_by': [{'number': 900, 'state': 'CLOSED'}],
             'body': make_body('Synthetic reader.', 'src/reader.py', '- #900 real: external prerequisite must land first')},
            {'number': 903, 'title': 'Synthetic cards', 'blocked_by': [{'number': 900, 'state': 'CLOSED'}],
             'body': make_body('Synthetic cards.', 'src/cards.py', '- #900 real: external prerequisite must land first')},
        ]
        reopened_rows = [
            {**closed_rows[0], 'blocked_by': [{'number': 900, 'state': 'OPEN'}]},
            {**closed_rows[1], 'blocked_by': [{'number': 900, 'state': 'OPEN'}]},
        ]
        meta_tickets = [
            {'number': 902, 'title': 'Synthetic reader', 'blockers': [900]},
            {'number': 903, 'title': 'Synthetic cards', 'blockers': [900]},
        ]
        rev = make_revision(901, closed_rows)
        meta = dict(META, tickets=meta_tickets)

        for label, stamp, word in [
            ('ancient', '2001-01-01T00:00:00Z', 'stale'),
            ('just_stale', utc_stamp(-905), 'stale'),
            ('far_future', '2099-01-01T00:00:00Z', 'future'),
            ('just_future', utc_stamp(65), 'future'),
        ]:
            with self.subTest(case=label):
                bad = run(meta, revision=rev, graph=make_graph(901, closed_rows, read_at=stamp))
                self.assertEqual(bad.returncode, 1, bad.stdout + bad.stderr)
                self.assertEqual(bad.stdout, '')
                self.assertIn(word, bad.stderr.lower())

                with_override = run(
                    meta, revision=rev, graph=make_graph(901, closed_rows, read_at=stamp),
                    override='Override must not admit stale or future graph reads',
                )
                self.assertEqual(with_override.returncode, 1, with_override.stdout + with_override.stderr)
                self.assertEqual(with_override.stdout, '')
                self.assertIn(word, with_override.stderr.lower())

        for label, offset in [('recent_past', -60), ('small_skew', 30)]:
            with self.subTest(fresh=label):
                ok = run(meta, revision=rev, graph=make_graph(901, closed_rows, read_at=utc_stamp(offset)))
                self.assertEqual(ok.returncode, 0, ok.stderr)
                self.assertIn('Plan width: 2/2 buildable (1.00, floor 0.60); overlaps: 0', ok.stdout)

        reopened = run(meta, revision=rev, graph=make_graph(901, reopened_rows, read_at=utc_stamp()))
        self.assertEqual(reopened.returncode, 1, reopened.stdout + reopened.stderr)
        self.assertEqual(reopened.stdout, '')
        self.assertIn('0/2', reopened.stderr)

    @catches('catches: internal-only --drafts assuming all tickets open when blockers exist so a closed independent ticket inflates width past the floor (R3)')
    def test_drafts_refuses_internal_blockers_without_override_when_stale_state_could_change_decision(self):
        rows = [
            {'number': 902, 'title': 'Synthetic base', 'state': 'OPEN', 'blocked_by': [],
             'body': make_body('Synthetic base.', 'src/base.py')},
            {'number': 903, 'title': 'Synthetic independent', 'state': 'CLOSED', 'blocked_by': [],
             'body': make_body('Synthetic independent.', 'src/indep.py')},
            {'number': 904, 'title': 'Synthetic dependent', 'state': 'OPEN', 'blocked_by': [{'number': 902, 'state': 'OPEN'}],
             'body': make_body('Synthetic dependent.', 'src/dep.py', '- #902 real: base schema required first')},
        ]
        meta_tickets = [
            {'number': 902, 'title': 'Synthetic base', 'blockers': []},
            {'number': 903, 'title': 'Synthetic independent', 'blockers': []},
            {'number': 904, 'title': 'Synthetic dependent', 'blockers': [902]},
        ]
        rev = make_revision(901, rows)
        meta = dict(META, tickets=meta_tickets)

        live_refused = run(meta, revision=rev, graph=make_graph(901, rows, read_at=utc_stamp()))
        self.assertEqual(live_refused.returncode, 1, live_refused.stdout + live_refused.stderr)
        self.assertEqual(live_refused.stdout, '')
        self.assertIn('1/2', live_refused.stderr)

        drafts_all_open = [
            {'number': 902, 'title': 'Synthetic base', 'state': 'OPEN', 'blockers': [], 'body': rows[0]['body']},
            {'number': 903, 'title': 'Synthetic independent', 'state': 'OPEN', 'blockers': [], 'body': rows[1]['body']},
            {'number': 904, 'title': 'Synthetic dependent', 'state': 'OPEN', 'blockers': [902], 'body': rows[2]['body']},
        ]
        drafts_refused = run(meta, revision=rev, drafts=drafts_all_open)
        self.assertEqual(drafts_refused.returncode, 1, drafts_refused.stdout + drafts_refused.stderr)
        self.assertEqual(drafts_refused.stdout, '')
        self.assertIn('--graph', drafts_refused.stderr)

        with_override = run(
            meta, revision=rev, drafts=drafts_all_open,
            override='Explicit override covers blocked internal chain',
        )
        self.assertEqual(with_override.returncode, 0, with_override.stderr)
        self.assertIn('Width override: Explicit override covers blocked internal chain', with_override.stdout)

        unblocked_drafts = [
            {'number': 902, 'title': 'Synthetic base', 'blockers': [], 'body': rows[0]['body']},
            {'number': 903, 'title': 'Synthetic independent', 'blockers': [], 'body': rows[1]['body']},
        ]
        unblocked_rev = make_revision(901, [
            {'number': 902, 'title': 'Synthetic base', 'blocked_by': [], 'body': rows[0]['body']},
            {'number': 903, 'title': 'Synthetic independent', 'blocked_by': [], 'body': rows[1]['body']},
        ])
        unblocked_meta = dict(META, tickets=[
            {'number': 902, 'title': 'Synthetic base', 'blockers': []},
            {'number': 903, 'title': 'Synthetic independent', 'blockers': []},
        ])
        unblocked_ok = run(unblocked_meta, revision=unblocked_rev, drafts=unblocked_drafts)
        self.assertEqual(unblocked_ok.returncode, 0, unblocked_ok.stderr)
        self.assertIn('Plan width: 2/2 buildable (1.00, floor 0.60); overlaps: 0', unblocked_ok.stdout)


if __name__ == '__main__':
    unittest.main()
