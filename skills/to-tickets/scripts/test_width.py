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


def load_approve():
    spec = importlib.util.spec_from_file_location('to_tickets_approve', SCRIPTS / 'approve.py')
    if spec is None or spec.loader is None:
        raise FileNotFoundError(f'missing {SCRIPTS / "approve.py"}')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def make_revision(spec_num, tickets):
    approve = load_approve()
    ordered = sorted(tickets, key=lambda row: row['number'])
    lines = ['plan-graph revision v2', f'spec #{spec_num} body sha256 ' + '1' * 64]
    for row in ordered:
        blockers = ' '.join(f'#{n}' for n in sorted(row['blockers'])) or 'none'
        digest = approve.unticked_sha256(row['body']) if 'body' in row else '2' * 64
        lines.append(
            f'ticket #{row["number"]} blocked-by {blockers} '
            f'body sha256 {digest} title {row["title"]}'
        )
    return '\n'.join(lines) + '\n'


def split_card(stdout):
    lines = stdout.splitlines()
    if not lines or lines[0] != '```json':
        raise AssertionError(f'expected opening ```json fence, got {lines[:2]!r}')
    close = lines.index('```', 1)
    record = json.loads('\n'.join(lines[1:close]))
    prose = [line for line in lines[close + 1:] if line.strip()]
    return record, prose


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

    @catches('catches: pooling folder or glob overlaps into a directory instead of attributing to concrete files')
    def test_folder_and_glob_collisions_attribute_to_concrete_file(self):
        w = load_width()
        folder_mix = [
            {'number': 501, 'title': 'Folder', 'blockers': [], 'body': ticket_body(['`src/`'])},
            {'number': 502, 'title': 'A1', 'blockers': [], 'body': ticket_body(['`src/a.py`'])},
            {'number': 503, 'title': 'B', 'blockers': [], 'body': ticket_body(['`src/b.py`'])},
            {'number': 504, 'title': 'C', 'blockers': [], 'body': ticket_body(['`src/c.py`'])},
            {'number': 505, 'title': 'A2', 'blockers': [], 'body': ticket_body(['`src/a.py`'])},
        ]
        res = w.analyze(folder_mix)
        self.assertEqual(res['hottest_file']['path'], 'src/a.py')
        self.assertEqual(res['hottest_file']['collisions'], 3)
        self.assertEqual(res['hottest_file']['tickets'], [501, 502, 505])
        self.assertEqual(res['seam_proposal']['file'], 'src/a.py')
        self.assertEqual(res['seam_proposal']['collisions_removed'], 3)

        glob_mix = [
            {'number': 511, 'title': 'Glob', 'blockers': [], 'body': ticket_body(['`src/*.py`'])},
            {'number': 512, 'title': 'A1', 'blockers': [], 'body': ticket_body(['`src/a.py`'])},
            {'number': 513, 'title': 'B', 'blockers': [], 'body': ticket_body(['`src/b.py`'])},
            {'number': 514, 'title': 'A2', 'blockers': [], 'body': ticket_body(['`src/a.py`'])},
        ]
        res_glob = w.analyze(glob_mix)
        self.assertEqual(res_glob['hottest_file']['path'], 'src/a.py')
        self.assertEqual(res_glob['hottest_file']['collisions'], 3)
        self.assertEqual(res_glob['hottest_file']['tickets'], [511, 512, 514])

        unresolved = [
            {'number': 521, 'title': 'Folder', 'blockers': [], 'body': ticket_body(['`src/`'])},
            {'number': 522, 'title': 'Glob', 'blockers': [], 'body': ticket_body(['`src/*.py`'])},
            {'number': 523, 'title': 'File', 'blockers': [], 'body': ticket_body(['`src/x.py`'])},
        ]
        res_unres = w.analyze(unresolved)
        self.assertEqual(res_unres['hottest_file']['path'], 'src/x.py')
        self.assertEqual(res_unres['hottest_file']['collisions'], 2)
        self.assertEqual(res_unres['hottest_file']['tickets'], [521, 522, 523])


class RequestWidthGate(unittest.TestCase):
    @catches('catches: permitting approval below floor without override or omitting override reason from the card')
    def test_below_floor_refuses_without_override_and_allows_with_override(self):
        drafts = [
            {'number': 911, 'title': 'First', 'blockers': [], 'body': ticket_body(['`src/a.py`'])},
            {'number': 912, 'title': 'Second', 'blockers': [911], 'body': ticket_body(['`src/b.py`'])},
            {'number': 913, 'title': 'Third', 'blockers': [912], 'body': ticket_body(['`src/c.py`'])},
        ]
        tickets = [{'number': d['number'], 'title': d['title'], 'blockers': d['blockers']} for d in drafts]
        rev = make_revision(META['spec'], drafts)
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
        record, prose = split_card(allowed.stdout)
        self.assertEqual(set(record), PLAN_APPROVAL_KEYS)
        self.assertEqual(record['summary'], META['summary'])
        self.assertEqual(record['fingerprint'], hashlib.sha256(rev.encode('utf-8')).hexdigest())
        joined = '\n'.join(prose)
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
        rev = make_revision(META['spec'], drafts)
        meta = dict(META, tickets=tickets)
        res = run_request(meta, revision=rev, drafts=drafts, fleet='| Buildable floor | 0.5 |\n')
        self.assertEqual(res.returncode, 0, res.stderr)
        record, prose = split_card(res.stdout)
        self.assertEqual(set(record), PLAN_APPROVAL_KEYS)
        self.assertEqual(record['summary'], META['summary'])
        joined = '\n'.join(prose)
        self.assertIn('3/3', joined)
        self.assertIn('overlaps: 1', joined)
        self.assertIn('src/hub.py', joined)

    @catches('catches: bypassing width gate on plain --revision invocation or altering spec_confirmation')
    def test_plan_request_runs_width_gate_without_optional_flags(self):
        drafts = [
            {'number': 941, 'title': 'Blocked one', 'blockers': [940], 'body': ticket_body(['`src/a.py`'])},
            {'number': 942, 'title': 'Blocked two', 'blockers': [941], 'body': ticket_body(['`src/b.py`'])},
        ]
        tickets = [{'number': d['number'], 'title': d['title'], 'blockers': d['blockers']} for d in drafts]
        rev = make_revision(META['spec'], drafts)
        meta = dict(META, tickets=tickets)

        plain_plan = run_request(meta, revision=rev)
        self.assertEqual(plain_plan.returncode, 1)
        self.assertEqual(plain_plan.stdout, '')

        spec_only = run_request(META, revision=None)
        self.assertEqual(spec_only.returncode, 0, spec_only.stderr)
        record, prose = split_card(spec_only.stdout)
        self.assertEqual(record['kind'], 'spec_confirmation')
        self.assertEqual(prose, [])

    @catches('catches: accepting missing or stale ownership evidence or silent empty bodies')
    def test_request_rejects_missing_or_stale_ownership_evidence(self):
        w = load_width()
        with self.assertRaises(ValueError):
            w.analyze([{'number': 951, 'title': 'No body', 'blockers': []}])

        body_a = ticket_body(['`src/hub.py`']) + '\n## Acceptance criteria\n\n- [ ] Check A\n'
        body_b = ticket_body(['`src/hub.py`']) + '\n## Acceptance criteria\n\n- [ ] Check B\n'
        drafts = [
            {'number': 951, 'title': 'One', 'blockers': [], 'body': body_a},
            {'number': 952, 'title': 'Two', 'blockers': [], 'body': body_b},
        ]
        tickets = [{'number': d['number'], 'title': d['title'], 'blockers': d['blockers']} for d in drafts]
        rev = make_revision(META['spec'], drafts)
        meta = dict(META, tickets=tickets)

        no_bodies = run_request(meta, revision=rev, drafts=tickets, fleet='MISSING')
        self.assertEqual(no_bodies.returncode, 1)
        self.assertEqual(no_bodies.stdout, '')

        stale_drafts = [
            {'number': 951, 'title': 'One', 'blockers': [], 'body': ticket_body(['`src/other.py`'])},
            {'number': 952, 'title': 'Two', 'blockers': [], 'body': body_b},
        ]
        stale = run_request(meta, revision=rev, drafts=stale_drafts, fleet='MISSING')
        self.assertEqual(stale.returncode, 1)
        self.assertEqual(stale.stdout, '')

        ticked_drafts = [
            {'number': 951, 'title': 'One', 'blockers': [], 'body': body_a.replace('- [ ]', '- [x]')},
            {'number': 952, 'title': 'Two', 'blockers': [], 'body': body_b},
        ]
        ticked = run_request(meta, revision=rev, drafts=ticked_drafts, fleet='MISSING')
        self.assertEqual(ticked.returncode, 0, ticked.stderr)
        _, prose = split_card(ticked.stdout)
        self.assertIn('overlaps: 1', '\n'.join(prose))

        spoofed_owned = [
            {'number': 951, 'title': 'One', 'blockers': [], 'body': body_a, 'owned_paths': ['src/other.py']},
            {'number': 952, 'title': 'Two', 'blockers': [], 'body': body_b, 'owned_paths': ['src/another.py']},
        ]
        spoofed = run_request(meta, revision=rev, drafts=spoofed_owned, fleet='MISSING')
        self.assertEqual(spoofed.returncode, 0, spoofed.stderr)
        _, spoof_prose = split_card(spoofed.stdout)
        self.assertIn('overlaps: 1', '\n'.join(spoof_prose))

    @catches('catches: mutating or overflowing a full ten-line confirmed summary when rendering width or override')
    def test_full_ten_line_summary_preserved_verbatim_with_and_without_override(self):
        ten_lines = [f'Confirmed summary line {i}.' for i in range(1, 11)]
        wide_drafts = [
            {'number': 961, 'title': 'Alpha', 'blockers': [], 'body': ticket_body(['`src/a.py`'])},
            {'number': 962, 'title': 'Beta', 'blockers': [], 'body': ticket_body(['`src/b.py`'])},
        ]
        wide_tickets = [{'number': d['number'], 'title': d['title'], 'blockers': d['blockers']} for d in wide_drafts]
        wide_rev = make_revision(META['spec'], wide_drafts)
        wide_meta = dict(META, summary=ten_lines, tickets=wide_tickets)

        res_wide = run_request(wide_meta, revision=wide_rev, drafts=wide_drafts, fleet='MISSING')
        self.assertEqual(res_wide.returncode, 0, res_wide.stderr)
        rec_wide, prose_wide = split_card(res_wide.stdout)
        self.assertEqual(rec_wide['summary'], ten_lines)
        self.assertIn('Plan width: 2/2 buildable', '\n'.join(prose_wide))

        serial_drafts = [
            {'number': 963, 'title': 'Step 1', 'blockers': [], 'body': ticket_body(['`src/a.py`'])},
            {'number': 964, 'title': 'Step 2', 'blockers': [963], 'body': ticket_body(['`src/b.py`'])},
            {'number': 965, 'title': 'Step 3', 'blockers': [964], 'body': ticket_body(['`src/c.py`'])},
        ]
        serial_tickets = [{'number': d['number'], 'title': d['title'], 'blockers': d['blockers']} for d in serial_drafts]
        serial_rev = make_revision(META['spec'], serial_drafts)
        serial_meta = dict(META, summary=ten_lines, tickets=serial_tickets)
        reason = 'Ordered migration steps'

        res_serial = run_request(serial_meta, revision=serial_rev, drafts=serial_drafts, fleet='MISSING', override=reason)
        self.assertEqual(res_serial.returncode, 0, res_serial.stderr)
        rec_serial, prose_serial = split_card(res_serial.stdout)
        self.assertEqual(rec_serial['summary'], ten_lines)
        joined_serial = '\n'.join(prose_serial)
        self.assertIn('Plan width: 1/3 buildable', joined_serial)
        self.assertIn(f'Width override: {reason}', joined_serial)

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
        rev = make_revision(META['spec'], [
            {'number': 931, 'title': 'One', 'blockers': [], 'body': drafts[0]['body']},
            {'number': 932, 'title': 'Two', 'blockers': [931], 'body': drafts[1]['body']},
        ])
        meta = dict(META, tickets=real_tickets)

        spoofed = run_request(meta, revision=rev, drafts=drafts, fleet='MISSING')
        self.assertEqual(spoofed.returncode, 1)
        self.assertEqual(spoofed.stdout, '')

        no_rev = run_request(META, revision=None, drafts=drafts)
        self.assertEqual(no_rev.returncode, 1)
        self.assertEqual(no_rev.stdout, '')

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            existing = root / 'keep.txt'
            existing.write_text('untouched\n', encoding='utf-8')
            ok_tickets = [{'number': 931, 'title': 'One', 'blockers': []}]
            ok_rev = make_revision(META['spec'], drafts[:1])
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
