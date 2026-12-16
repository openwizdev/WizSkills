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


def _unticked_sha256(body):
    spec = importlib.util.spec_from_file_location('to_tickets_approve', SCRIPTS / 'approve.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.unticked_sha256(body)


META = {'id': 'synthetic-request', 'risk': 'ordinary', 'spec': 901,
        'summary': ['Review café / sample.'], 'headline': 'You can read a sample.'}
TICKETS = [{'number': 902, 'title': 'Synthetic reader', 'blockers': [900]},
           {'number': 903, 'title': 'Synthetic cards', 'blockers': [902]}]
DRAFTS = [
    {'number': 902, 'title': 'Synthetic reader', 'blockers': [900],
     'body': '## What to build\n\nSynthetic reader.\n\n## Owned paths\n\n- `src/reader.py`\n'},
    {'number': 903, 'title': 'Synthetic cards', 'blockers': [902],
     'body': '## What to build\n\nSynthetic cards.\n\n## Owned paths\n\n- `src/cards.py`\n'},
]
REVISION = (
    'plan-graph revision v2\n'
    'spec #901 body sha256 ' + '1' * 64 + '\n'
    'ticket #902 blocked-by #900 body sha256 ' + _unticked_sha256(DRAFTS[0]['body']) + ' title Synthetic reader\n'
    'ticket #903 blocked-by #902 body sha256 ' + _unticked_sha256(DRAFTS[1]['body']) + ' title Synthetic cards\n'
)


def run(metadata, revision=None, drafts=None, override=None):
    with tempfile.TemporaryDirectory() as directory:
        args = [sys.executable, '-I', SCRIPT]
        if revision is not None:
            path = Path(directory) / 'revision.txt'
            path.write_bytes(revision.encode())
            args.extend(['--revision', path])
        if drafts is not None:
            drafts_path = Path(directory) / 'drafts.json'
            drafts_path.write_text(json.dumps(drafts), encoding='utf-8')
            args.extend(['--drafts', drafts_path])
        if override is not None:
            args.extend(['--width-override', override])
        return subprocess.run(args, input=json.dumps(metadata), text=True, capture_output=True)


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
            drafts=DRAFTS,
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
                result = run(dict(META, tickets=TICKETS), revision, drafts=DRAFTS,
                             override='External prerequisite #900 gates the chain')
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, '')

    def test_documented_plan_approval_command_runs_above_floor_and_keeps_gate(self):
        records_text = RECORDS.read_text(encoding='utf-8')
        bullet_match = re.search(r'(?ms)^- For plan approval,.*?(?=\n\n|\Z)', records_text)
        self.assertIsNotNone(bullet_match, 'plan approval bullet missing from records.md')
        bullet = bullet_match.group(0)
        flags_match = re.search(r'`(--revision [^`]+)`', bullet)
        self.assertIsNotNone(flags_match, 'plan approval flags missing from records.md')
        doc_flags = shlex.split(flags_match.group(1))
        jq_match = re.search(r"`jq '([^']+)' graph\.json > drafts\.json`", bullet)

        parallel_tickets = [
            {'number': 902, 'title': 'Synthetic reader', 'blockers': []},
            {'number': 903, 'title': 'Synthetic cards', 'blockers': []},
        ]
        parallel_revision = (
            'plan-graph revision v2\n'
            'spec #901 body sha256 ' + '1' * 64 + '\n'
            'ticket #902 blocked-by none body sha256 ' + _unticked_sha256(DRAFTS[0]['body']) + ' title Synthetic reader\n'
            'ticket #903 blocked-by none body sha256 ' + _unticked_sha256(DRAFTS[1]['body']) + ' title Synthetic cards\n'
        )
        graph = {
            'schema': 'openwiz.plan-links.v1',
            'kind': 'graph',
            'repo': 'synthetic-owner/synthetic-repo',
            'read_at': '2026-11-01T12:00:00Z',
            'source': {'kind': 'spec', 'spec': 901},
            'tickets': [
                {'number': 902, 'title': 'Synthetic reader', 'state': 'OPEN', 'labels': [], 'milestone': None,
                 'parent': 901, 'blocked_by': [], 'body': DRAFTS[0]['body'], 'start_recorded': False, 'pull_requests': []},
                {'number': 903, 'title': 'Synthetic cards', 'state': 'OPEN', 'labels': [], 'milestone': None,
                 'parent': 901, 'blocked_by': [], 'body': DRAFTS[1]['body'], 'start_recorded': False, 'pull_requests': []},
            ],
        }
        metadata = json.dumps(dict(META, tickets=parallel_tickets))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'revision.txt').write_bytes(parallel_revision.encode())
            (root / 'graph.json').write_text(json.dumps(graph), encoding='utf-8')
            if jq_match is not None:
                captured = subprocess.run(
                    ['jq', jq_match.group(1), 'graph.json'],
                    cwd=root, text=True, capture_output=True, check=True,
                )
                (root / 'drafts.json').write_text(captured.stdout, encoding='utf-8')
            result = subprocess.run(
                [sys.executable, '-I', str(SCRIPT), *doc_flags],
                cwd=root, input=metadata, text=True, capture_output=True,
            )
            record = self.record(result, expect_prose=True)
            self.assertIsNotNone(jq_match, 'records.md must document capturing drafts.json from graph.json')
            self.assertEqual(record['kind'], 'plan_approval')
            self.assertEqual(record['summary'], META['summary'])
            self.assertEqual(record['fingerprint'], hashlib.sha256(parallel_revision.encode()).hexdigest())
            self.assertIn('Plan width: 2/2 buildable (1.00, floor 0.60); overlaps: 0', result.stdout)

            without_drafts = subprocess.run(
                [sys.executable, '-I', str(SCRIPT), '--revision', 'revision.txt'],
                cwd=root, input=metadata, text=True, capture_output=True,
            )
            self.assertEqual(without_drafts.returncode, 1)
            self.assertEqual(without_drafts.stdout, '')
            self.assertIn('plan approval requires --drafts with ticket bodies matching the revision', without_drafts.stderr)


if __name__ == '__main__':
    unittest.main()
