import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parent
WIDTH_SCRIPT = SCRIPTS / 'width.py'
REQUEST_SCRIPT = SCRIPTS / 'request.py'
GUIDANCE = SCRIPTS.parent / 'references/width.md'
META = {
    'id': 'synthetic-width-req',
    'risk': 'ordinary',
    'spec': 910,
    'summary': ['Synthetic plan summary.'],
    'headline': 'Approve synthetic plan.',
}


def load_width():
    spec = importlib.util.spec_from_file_location('to_tickets_width', WIDTH_SCRIPT)
    if spec is None or spec.loader is None:
        raise FileNotFoundError(f'missing {WIDTH_SCRIPT}')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def make_revision(spec_num, tickets):
    ordered = sorted(tickets, key=lambda row: row['number'])
    lines = ['plan-graph revision v2', f'spec #{spec_num} body sha256 ' + '1' * 64]
    for row in ordered:
        blockers = ' '.join(f'#{n}' for n in sorted(row['blockers'])) or 'none'
        lines.append(
            f'ticket #{row["number"]} blocked-by {blockers} '
            f'body sha256 {"2" * 64} title {row["title"]}'
        )
    return '\n'.join(lines) + '\n'


def ticket_body(bullets):
    return '## What to build\n\nSynthetic.\n\n## Owned paths\n\n' + '\n'.join(f'- {b}' for b in bullets) + '\n'


def run_request(metadata, revision=None, drafts=None, fleet=None, override=None, extra=()):
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        args = [sys.executable, '-I', str(REQUEST_SCRIPT)]
        if revision is not None:
            rev_path = root / 'revision.txt'
            rev_path.write_bytes(revision.encode('utf-8'))
            args.extend(['--revision', str(rev_path)])
        if drafts is not None:
            drafts_path = root / 'drafts.json'
            if isinstance(drafts, str):
                drafts_path.write_text(drafts, encoding='utf-8')
            else:
                drafts_path.write_text(json.dumps(drafts), encoding='utf-8')
            args.extend(['--drafts', str(drafts_path)])
        if fleet is not None:
            fleet_path = root / 'fleet.md'
            if fleet != 'MISSING':
                fleet_path.write_text(fleet, encoding='utf-8')
            args.extend(['--fleet', str(fleet_path)])
        if override is not None:
            args.extend(['--width-override', override])
        args.extend(extra)
        return subprocess.run(args, input=json.dumps(metadata), text=True, capture_output=True)


def run_width_cli(drafts_content, fleet=None, extra=()):
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        drafts_path = root / 'drafts.json'
        if drafts_content != 'MISSING':
            if isinstance(drafts_content, str):
                drafts_path.write_text(drafts_content, encoding='utf-8')
            else:
                drafts_path.write_text(json.dumps(drafts_content), encoding='utf-8')
        args = [sys.executable, '-I', str(WIDTH_SCRIPT), str(drafts_path)]
        if fleet is not None:
            fleet_path = root / 'fleet.md'
            if fleet != 'MISSING':
                fleet_path.write_text(fleet, encoding='utf-8')
            args.extend(['--fleet', str(fleet_path)])
        args.extend(extra)
        return subprocess.run(args, text=True, capture_output=True)


class PlanWidthAnalysis(unittest.TestCase):
    def test_fully_serial_graph(self):
        """catches: miscounting buildable share or fabricating collisions on a serial graph"""
        w = load_width()
        drafts = [
            {'number': 101, 'title': 'Step one', 'blockers': [], 'body': ticket_body(['`src/a.py`'])},
            {'number': 102, 'title': 'Step two', 'blockers': [101], 'body': ticket_body(['`src/b.py`'])},
            {'number': 103, 'title': 'Step three', 'blockers': [102], 'body': ticket_body(['`src/c.py`'])},
        ]
        res = w.analyze(drafts)
        self.assertEqual(res['startable'], 1)
        self.assertEqual(res['total'], 3)
        self.assertAlmostEqual(res['share'], 1 / 3, places=4)
        self.assertTrue(res['below_floor'])
        self.assertEqual(res['collisions'], [])
        self.assertIsNone(res['hottest_file'])
        self.assertIsNone(res['seam_proposal'])

    def test_fully_parallel_graph(self):
        """catches: failing to report share=1.0 and zero collisions on a disjoint parallel graph"""
        w = load_width()
        drafts = [
            {'number': 201, 'title': 'Feature A', 'blockers': [], 'body': ticket_body(['`src/a/mod.py`'])},
            {'number': 202, 'title': 'Feature B', 'blockers': [], 'body': ticket_body(['`src/b/mod.py`'])},
            {'number': 203, 'title': 'Feature C', 'blockers': [], 'body': ticket_body(['`src/c/mod.py`'])},
        ]
        res = w.analyze(drafts)
        self.assertEqual(res['startable'], 3)
        self.assertEqual(res['total'], 3)
        self.assertEqual(res['share'], 1.0)
        self.assertFalse(res['below_floor'])
        self.assertEqual(res['collisions'], [])
        self.assertIsNone(res['hottest_file'])
        self.assertIsNone(res['seam_proposal'])

    def test_hot_shared_file_overlaps_and_seam_proposal(self):
        """catches: missing owned-path collisions or failing to propose one seam ticket for the hottest file"""
        w = load_width()
        drafts = [
            {'number': 301, 'title': 'Alpha', 'blockers': [], 'body': ticket_body(['`src/registry.py`', '`src/a.py`'])},
            {'number': 302, 'title': 'Beta', 'blockers': [], 'body': ticket_body(['`src/registry.py`', '`src/b.py`'])},
            {'number': 303, 'title': 'Gamma', 'blockers': [], 'body': ticket_body(['`src/registry.py`', '`src/c.py`'])},
            {'number': 304, 'title': 'Delta', 'blockers': [], 'body': ticket_body(['`src/d.py`'])},
        ]
        res = w.analyze(drafts)
        self.assertEqual((res['startable'], res['total'], res['share']), (4, 4, 1.0))
        self.assertEqual(len(res['collisions']), 3)
        pairs = [c['tickets'] for c in res['collisions']]
        self.assertEqual(pairs, [[301, 302], [301, 303], [302, 303]])
        self.assertEqual(res['hottest_file']['path'], 'src/registry.py')
        self.assertEqual(res['hottest_file']['tickets'], [301, 302, 303])
        self.assertEqual(res['hottest_file']['collisions'], 3)
        self.assertEqual(res['seam_proposal']['file'], 'src/registry.py')
        self.assertEqual(res['seam_proposal']['unblocks'], [301, 302, 303])
        self.assertEqual(res['seam_proposal']['collisions_removed'], 3)
        self.assertIn('src/registry.py', res['seam_proposal']['summary'])

    def test_both_shared_not_overlap_but_mixed_shared_is(self):
        """catches: flagging two (shared bullets as a collision or missing one shared vs one exclusive"""
        w = load_width()
        both_shared = [
            {'number': 401, 'title': 'One', 'blockers': [], 'body': ticket_body(['`src/lib.rs` (shared: module line)'])},
            {'number': 402, 'title': 'Two', 'blockers': [], 'body': ticket_body(['`src/lib.rs` (shared: module line)'])},
        ]
        res_shared = w.analyze(both_shared)
        self.assertEqual(res_shared['collisions'], [])
        mixed = [
            {'number': 401, 'title': 'One', 'blockers': [], 'body': ticket_body(['`src/lib.rs` (shared: module line)'])},
            {'number': 402, 'title': 'Two', 'blockers': [], 'body': ticket_body(['`src/lib.rs`'])},
        ]
        res_mixed = w.analyze(mixed)
        self.assertEqual(len(res_mixed['collisions']), 1)
        self.assertEqual(res_mixed['collisions'][0]['tickets'], [401, 402])
        self.assertEqual(res_mixed['collisions'][0]['shared'], [True, False])
        self.assertEqual(res_mixed['hottest_file']['path'], 'src/lib.rs')

    def test_fleet_floor_default_custom_boundary_and_malformed(self):
        """catches: wrong default floor, floating-point boundary error at 3/5 == 0.6, or silent fallback on bad fleet.md"""
        w = load_width()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertEqual(w.read_buildable_floor(root / 'missing.md'), 0.6)
            plain = root / 'plain.md'
            plain.write_text('# Fleet settings\n\nNo floor set.\n', encoding='utf-8')
            self.assertEqual(w.read_buildable_floor(plain), 0.6)
            table_md = root / 'table.md'
            table_md.write_text('# Fleet\n\n| Setting | Value |\n| --- | --- |\n| Buildable floor | `0.75` |\n', encoding='utf-8')
            self.assertEqual(w.read_buildable_floor(table_md), 0.75)
            kv_md = root / 'kv.md'
            kv_md.write_text('# Fleet\n\nBuildable floor: 0.5\n', encoding='utf-8')
            self.assertEqual(w.read_buildable_floor(kv_md), 0.5)
            dup_md = root / 'dup.md'
            dup_md.write_text('Buildable floor: 0.5\nBuildable floor: 0.7\n', encoding='utf-8')
            with self.assertRaises(ValueError):
                w.read_buildable_floor(dup_md)
            bad_md = root / 'bad.md'
            bad_md.write_text('Buildable floor: 1.5\n', encoding='utf-8')
            with self.assertRaises(ValueError):
                w.read_buildable_floor(bad_md)
        exact = [
            {'number': i, 'title': f'T{i}', 'blockers': [] if i <= 3 else [1], 'body': ticket_body([f'`src/f{i}.py`'])}
            for i in range(1, 6)
        ]
        res = w.analyze(exact, floor=0.6)
        self.assertEqual((res['startable'], res['total'], res['share']), (3, 5, 0.6))
        self.assertFalse(res['below_floor'])


class RequestWidthGate(unittest.TestCase):
    def test_below_floor_refuses_without_override_and_allows_with_override(self):
        """catches: permitting approval below floor without override or omitting override reason from the card"""
        drafts = [
            {'number': 911, 'title': 'First', 'blockers': [], 'body': ticket_body(['`src/a.py`'])},
            {'number': 912, 'title': 'Second', 'blockers': [911], 'body': ticket_body(['`src/b.py`'])},
            {'number': 913, 'title': 'Third', 'blockers': [912], 'body': ticket_body(['`src/c.py`'])},
        ]
        tickets = [{'number': d['number'], 'title': d['title'], 'blockers': d['blockers']} for d in drafts]
        rev = make_revision(META['spec'], tickets)
        meta = dict(META, tickets=tickets)

        refused = run_request(meta, revision=rev, drafts=drafts, fleet='MISSING')
        self.assertEqual(refused.returncode, 1)
        self.assertEqual(refused.stdout, '')
        self.assertIn('below buildable floor', refused.stderr.lower())

        bad_override = run_request(meta, revision=rev, drafts=drafts, fleet='MISSING', override='line1\nline2')
        self.assertEqual(bad_override.returncode, 1)
        self.assertEqual(bad_override.stdout, '')

        reason = 'Schema migration forces strict 3-step ordering'
        allowed = run_request(meta, revision=rev, drafts=drafts, fleet='MISSING', override=reason)
        self.assertEqual(allowed.returncode, 0, allowed.stderr)
        lines = allowed.stdout.splitlines()
        self.assertEqual(lines[:1], ['```json'])
        self.assertEqual(lines[-1:], ['```'])
        record = json.loads('\n'.join(lines[1:-1]))
        self.assertEqual(record['fingerprint'], hashlib.sha256(rev.encode('utf-8')).hexdigest())
        joined = '\n'.join(record['summary'])
        self.assertIn('1/3', joined)
        self.assertIn('0.60', joined)
        self.assertIn(reason, joined)

    def test_above_floor_prints_width_numbers_and_seam_on_card(self):
        """catches: failing to print buildable share, overlaps and seam proposal on an allowed approval card"""
        drafts = [
            {'number': 921, 'title': 'Alpha', 'blockers': [], 'body': ticket_body(['`src/hub.py`'])},
            {'number': 922, 'title': 'Beta', 'blockers': [], 'body': ticket_body(['`src/hub.py`'])},
            {'number': 923, 'title': 'Gamma', 'blockers': [], 'body': ticket_body(['`src/solo.py`'])},
        ]
        tickets = [{'number': d['number'], 'title': d['title'], 'blockers': d['blockers']} for d in drafts]
        rev = make_revision(META['spec'], tickets)
        meta = dict(META, tickets=tickets)
        res = run_request(meta, revision=rev, drafts=drafts, fleet='| Buildable floor | 0.5 |\n')
        self.assertEqual(res.returncode, 0, res.stderr)
        record = json.loads('\n'.join(res.stdout.splitlines()[1:-1]))
        joined = '\n'.join(record['summary'])
        self.assertIn('3/3', joined)
        self.assertIn('overlaps: 1', joined)
        self.assertIn('src/hub.py', joined)

    def test_request_rejects_mismatched_drafts_and_bad_fleet_safely(self):
        """catches: silently ignoring mismatched draft tickets, corrupt JSON, or unreadable fleet.md"""
        drafts = [
            {'number': 931, 'title': 'Only one', 'blockers': [], 'body': ticket_body(['`src/a.py`'])},
        ]
        tickets = [
            {'number': 931, 'title': 'Only one', 'blockers': []},
            {'number': 932, 'title': 'Missing draft', 'blockers': []},
        ]
        rev = make_revision(META['spec'], tickets)
        meta = dict(META, tickets=tickets)
        mismatch = run_request(meta, revision=rev, drafts=drafts, fleet='MISSING')
        self.assertEqual(mismatch.returncode, 1)
        self.assertEqual(mismatch.stdout, '')

        corrupt = run_request(meta, revision=rev, drafts='{bad json', fleet='MISSING')
        self.assertEqual(corrupt.returncode, 1)
        self.assertEqual(corrupt.stdout, '')

        bad_fleet = run_request(
            dict(META, tickets=tickets[:1]),
            revision=make_revision(META['spec'], tickets[:1]),
            drafts=drafts,
            fleet='Buildable floor: not-a-number\n',
        )
        self.assertEqual(bad_fleet.returncode, 1)
        self.assertEqual(bad_fleet.stdout, '')

        no_rev = run_request(META, revision=None, drafts=drafts)
        self.assertEqual(no_rev.returncode, 1)
        self.assertEqual(no_rev.stdout, '')

    def test_width_cli_boundaries_and_guidance_doc(self):
        """catches: crashing or emitting stdout on empty/missing/bad CLI input, or omitting folder-per-feature guidance"""
        empty = run_width_cli([])
        self.assertNotEqual(empty.returncode, 0)
        self.assertEqual(empty.stdout, '')

        missing = run_width_cli('MISSING')
        self.assertNotEqual(missing.returncode, 0)
        self.assertEqual(missing.stdout, '')

        dup_keys = run_width_cli('[{"number": 1, "number": 2, "blockers": []}]')
        self.assertNotEqual(dup_keys.returncode, 0)
        self.assertEqual(dup_keys.stdout, '')

        self.assertTrue(GUIDANCE.is_file(), f'missing {GUIDANCE}')
        doc = GUIDANCE.read_text(encoding='utf-8').lower()
        self.assertIn('buildable floor', doc)
        self.assertIn('folder per feature', doc)
        self.assertIn('(shared', doc)


if __name__ == '__main__':
    unittest.main()
