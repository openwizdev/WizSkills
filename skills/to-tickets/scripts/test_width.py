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
PLAN_APPROVAL_KEYS = {
    'schema', 'id', 'status', 'fingerprint', 'risk', 'kind',
    'spec', 'summary', 'headline', 'tickets', 'graph',
}
META = {
    'id': 'synthetic-width-req',
    'risk': 'ordinary',
    'spec': 910,
    'summary': ['Synthetic plan summary.'],
    'headline': 'Approve synthetic plan.',
}


def catches(reason):
    if not reason.startswith('catches: '):
        raise ValueError(reason)

    def wrap(fn):
        fn.catches = reason
        return fn
    return wrap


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


def run_request(metadata, revision=None, drafts=None, fleet=None, override=None, extra=(), workdir=None):
    def invoke(root):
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

    if workdir is not None:
        return invoke(workdir)
    with tempfile.TemporaryDirectory() as directory:
        return invoke(Path(directory))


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
    @catches('catches: miscounting buildable share or fabricating collisions on a fully serial graph')
    def test_fully_serial_graph(self):
        w = load_width()
        drafts = [
            {'number': 101, 'title': 'Step one', 'blockers': [], 'body': ticket_body(['`src/a.py`'])},
            {'number': 102, 'title': 'Step two', 'blockers': [101], 'body': ticket_body(['`src/b.py`'])},
            {'number': 103, 'title': 'Step three', 'blockers': [102], 'body': ticket_body(['`src/c.py`'])},
        ]
        res = w.analyze(drafts)
        self.assertEqual((res['startable'], res['total']), (1, 3))
        self.assertAlmostEqual(res['share'], 1 / 3, places=4)
        self.assertTrue(res['below_floor'])
        self.assertEqual(res['collisions'], [])
        self.assertIsNone(res['hottest_file'])
        self.assertIsNone(res['seam_proposal'])

    @catches('catches: failing to report share=1.0 and zero collisions on a disjoint parallel graph')
    def test_fully_parallel_graph(self):
        w = load_width()
        drafts = [
            {'number': 201, 'title': 'Feature A', 'blockers': [], 'body': ticket_body(['`src/a/mod.py`'])},
            {'number': 202, 'title': 'Feature B', 'blockers': [], 'body': ticket_body(['`src/b/mod.py`'])},
            {'number': 203, 'title': 'Feature C', 'blockers': [], 'body': ticket_body(['`src/c/mod.py`'])},
        ]
        res = w.analyze(drafts)
        self.assertEqual((res['startable'], res['total'], res['share']), (3, 3, 1.0))
        self.assertFalse(res['below_floor'])
        self.assertEqual(res['collisions'], [])
        self.assertIsNone(res['hottest_file'])
        self.assertIsNone(res['seam_proposal'])

    @catches('catches: missing owned-path collisions or failing to propose one seam ticket for the hottest file')
    def test_hot_shared_file_overlaps_and_seam_proposal(self):
        w = load_width()
        drafts = [
            {'number': 301, 'title': 'Alpha', 'blockers': [], 'body': ticket_body(['`src/registry.py`', '`src/a.py`'])},
            {'number': 302, 'title': 'Beta', 'blockers': [], 'body': ticket_body(['`src/registry.py`', '`src/b.py`'])},
            {'number': 303, 'title': 'Gamma', 'blockers': [], 'body': ticket_body(['`src/registry.py`', '`src/c.py`'])},
            {'number': 304, 'title': 'Delta', 'blockers': [], 'body': ticket_body(['`src/d.py`'])},
        ]
        res = w.analyze(drafts)
        self.assertEqual((res['startable'], res['total'], res['share']), (4, 4, 1.0))
        self.assertEqual([c['tickets'] for c in res['collisions']], [[301, 302], [301, 303], [302, 303]])
        self.assertEqual(res['hottest_file']['path'], 'src/registry.py')
        self.assertEqual(res['hottest_file']['tickets'], [301, 302, 303])
        self.assertEqual(res['hottest_file']['collisions'], 3)
        self.assertEqual(res['seam_proposal']['file'], 'src/registry.py')
        self.assertEqual(res['seam_proposal']['unblocks'], [301, 302, 303])
        self.assertEqual(res['seam_proposal']['collisions_removed'], 3)
        self.assertIn('src/registry.py', res['seam_proposal']['summary'])

    @catches('catches: flagging two (shared bullets as a collision or missing one shared vs one exclusive')
    def test_both_shared_not_overlap_but_mixed_shared_is(self):
        w = load_width()
        both_shared = [
            {'number': 401, 'title': 'One', 'blockers': [], 'body': ticket_body(['`src/lib.rs` (shared: module line)'])},
            {'number': 402, 'title': 'Two', 'blockers': [], 'body': ticket_body(['`src/lib.rs` (shared: module line)'])},
        ]
        self.assertEqual(w.analyze(both_shared)['collisions'], [])
        mixed = [
            {'number': 401, 'title': 'One', 'blockers': [], 'body': ticket_body(['`src/lib.rs` (shared: module line)'])},
            {'number': 402, 'title': 'Two', 'blockers': [], 'body': ticket_body(['`src/lib.rs`'])},
        ]
        res_mixed = w.analyze(mixed)
        self.assertEqual(len(res_mixed['collisions']), 1)
        self.assertEqual(res_mixed['collisions'][0]['tickets'], [401, 402])
        self.assertEqual(res_mixed['collisions'][0]['shared'], [True, False])
        self.assertEqual(res_mixed['hottest_file']['path'], 'src/lib.rs')

    @catches('catches: wrong default floor, code-fence misread, 3/5==0.6 boundary bug, or silent fallback on bad fleet.md')
    def test_fleet_floor_default_custom_boundary_and_malformed(self):
        w = load_width()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertEqual(w.read_buildable_floor(root / 'missing.md'), 0.6)
            fenced = root / 'fenced.md'
            fenced.write_text('# Fleet\n\n```md\nBuildable floor: 0.9\n```\n<!-- Buildable floor: 0.9 -->\n', encoding='utf-8')
            self.assertEqual(w.read_buildable_floor(fenced), 0.6)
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
    @catches('catches: permitting approval below floor without override or omitting override reason from the card')
    def test_below_floor_refuses_without_override_and_allows_with_override(self):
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
        self.assertEqual(set(record), PLAN_APPROVAL_KEYS)
        self.assertLessEqual(len(record['summary']), 10)
        self.assertEqual(record['fingerprint'], hashlib.sha256(rev.encode('utf-8')).hexdigest())
        joined = '\n'.join(record['summary'])
        self.assertIn('1/3', joined)
        self.assertIn('0.60', joined)
        self.assertIn(reason, joined)

    @catches('catches: failing to print buildable share, overlaps and seam proposal on an allowed approval card')
    def test_above_floor_prints_width_numbers_and_seam_on_card(self):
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
        self.assertEqual(set(record), PLAN_APPROVAL_KEYS)
        joined = '\n'.join(record['summary'])
        self.assertIn('3/3', joined)
        self.assertIn('overlaps: 1', joined)
        self.assertIn('src/hub.py', joined)

    @catches('catches: bypassing width gate with mismatched draft blockers, corrupt inputs, or unsafe retry')
    def test_request_rejects_mismatched_drafts_and_retries_safely(self):
        drafts = [
            {'number': 931, 'title': 'One', 'blockers': [], 'body': ticket_body(['`src/a.py`'])},
            {'number': 932, 'title': 'Two', 'blockers': [], 'body': ticket_body(['`src/b.py`'])},
        ]
        real_tickets = [
            {'number': 931, 'title': 'One', 'blockers': []},
            {'number': 932, 'title': 'Two', 'blockers': [931]},
        ]
        rev = make_revision(META['spec'], real_tickets)
        meta = dict(META, tickets=real_tickets)

        spoofed = run_request(meta, revision=rev, drafts=drafts, fleet='MISSING')
        self.assertEqual(spoofed.returncode, 1)
        self.assertEqual(spoofed.stdout, '')

        no_rev = run_request(META, revision=None, drafts=drafts)
        self.assertEqual(no_rev.returncode, 1)
        self.assertEqual(no_rev.stdout, '')

        overflow = dict(META, summary=[f'Line {i}' for i in range(10)], tickets=real_tickets[:1])
        too_full = run_request(overflow, revision=make_revision(META['spec'], real_tickets[:1]), drafts=drafts[:1], fleet='MISSING')
        self.assertEqual(too_full.returncode, 1)
        self.assertEqual(too_full.stdout, '')

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            existing = root / 'keep.txt'
            existing.write_text('untouched\n', encoding='utf-8')
            ok_tickets = [{'number': 931, 'title': 'One', 'blockers': []}]
            ok_rev = make_revision(META['spec'], ok_tickets)
            failed = run_request(
                dict(META, tickets=ok_tickets), revision=ok_rev, drafts='{bad json', fleet='MISSING', workdir=root,
            )
            self.assertEqual(failed.returncode, 1)
            self.assertEqual(failed.stdout, '')
            self.assertEqual(existing.read_text(encoding='utf-8'), 'untouched\n')
            retried = run_request(
                dict(META, tickets=ok_tickets), revision=ok_rev, drafts=drafts[:1], fleet='MISSING', workdir=root,
            )
            self.assertEqual(retried.returncode, 0, retried.stderr)
            self.assertEqual(existing.read_text(encoding='utf-8'), 'untouched\n')

    @catches('catches: crashing or emitting stdout on empty/missing/bad CLI input, or omitting folder-per-feature guidance')
    def test_width_cli_boundaries_and_guidance_doc(self):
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
