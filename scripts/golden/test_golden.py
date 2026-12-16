import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from threading import Barrier, BrokenBarrierError
from unittest.mock import patch

sys.dont_write_bytecode = True

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
GENERATE = HERE / 'generate.py'
FIXTURES = ROOT / 'fixtures/records/v1'
FORMS = (
    'Status note', 'Decision request', 'Decision answer', 'Plan links', 'Labels',
    'Fleet OpenWiz rows', 'Fleet record authors', 'Fleet models', 'Models-offered snapshot',
    'Grill file', 'Spec and ticket templates', 'Narrated-spec video comment',
)
NOT_WIZSKILLS = {'Decision answer', 'Models-offered snapshot', 'Fleet OpenWiz rows'}


def generate(*args):
    return subprocess.run([sys.executable, '-I', str(GENERATE), *args], cwd=ROOT,
                          capture_output=True, text=True, timeout=300)


def on_disk(folder):
    return {p.relative_to(folder).as_posix(): (os.readlink(p) if p.is_symlink() else p.read_bytes())
            for p in sorted(folder.rglob('*')) if p.is_symlink() or p.is_file()}


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Golden(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index = json.loads((FIXTURES / 'index.json').read_text())

    def copy(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        target = Path(tmp.name) / 'v1'
        shutil.copytree(FIXTURES, target)
        return target

    def test_every_records_v1_form_is_indexed_once(self):
        self.assertEqual(self.index['records_contract'], 1)
        self.assertEqual([form['form'] for form in self.index['forms']], list(FORMS))

    def test_every_form_with_a_wizskills_writer_has_a_fixture_from_it(self):
        listed = set()
        for form in self.index['forms']:
            if form['form'] in NOT_WIZSKILLS:
                self.assertEqual(form['fixtures'], [], form['form'])
                self.assertTrue(form['why_none'], form['form'])
                continue
            self.assertTrue(form['fixtures'], form['form'])
            for fixture in form['fixtures']:
                self.assertIn(fixture['made_by'], ('script', 'template', 'checked'))
                self.assertTrue(fixture['writer'].startswith('skills/'), fixture)
                self.assertTrue((ROOT / fixture['writer']).is_file(), fixture)
                self.assertTrue((FIXTURES / fixture['path']).is_file(), fixture)
                listed.add(fixture['path'])
        files = {p.relative_to(FIXTURES).as_posix() for p in FIXTURES.rglob('*') if p.is_file()}
        self.assertEqual(files - {'index.json'}, listed)

    def test_status_notes_and_decision_requests_read_back(self):
        status = load('status', ROOT / 'skills/launch-fleet/scripts/status.py')
        notes = [f for f in self.index['forms'][0]['fixtures']]
        self.assertEqual({n['state'] for n in notes}, {'working', 'asking', 'done', 'stopped'})
        for note in notes:
            self.assertIsNotNone(status.parse((FIXTURES / note['path']).read_text()), note)
        grill = load('records', ROOT / 'skills/grill/scripts/records.py')
        kinds = set()
        for request in self.index['forms'][1]['fixtures']:
            _, record = grill.parse_comment((FIXTURES / request['path']).read_text())
            self.assertEqual(record['schema'], 'openwiz.decisions.v1')
            self.assertEqual((record['kind'], record['status']), (request['kind'], request['state']))
            kinds.add(record['kind'])
        self.assertEqual(kinds, {'grill_round', 'grill_confirmation', 'spec_confirmation', 'plan_approval'})

    def test_check_overlaps_writers_and_reports_first_failure_in_record_order(self):
        """catches: serial generation or a faster later failure hiding the first writer error."""
        gen = load('golden_parallel', GENERATE)
        target = self.copy()
        before = on_disk(target)
        ready = Barrier(2, timeout=5)

        def first():
            try:
                ready.wait()
            except BrokenBarrierError:
                self.fail('writers did not overlap')
            raise gen.Refused('first writer')

        def second(work):
            ready.wait()
            raise gen.Refused('second writer')

        with patch.object(gen.os, 'cpu_count', return_value=2), patch.object(gen, 'status_notes', first), \
                patch.object(gen, 'grill_requests', second):
            with self.assertRaisesRegex(gen.Refused, 'first writer'):
                gen.check(target)
        self.assertEqual(on_disk(target), before)
        self.assertEqual(gen.check(target), 0)
        self.assertEqual(on_disk(target), before)

    def test_committed_fixtures_are_fresh(self):
        result = generate('check')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_hand_edited_fixture_fails_the_freshness_check(self):
        target = self.copy()
        note = next(target.glob('status-note/*.md'))
        note.write_text(note.read_text().replace('state: ', 'state:  ', 1))
        result = generate('check', '--dir', str(target))
        self.assertEqual(result.returncode, 1)
        self.assertIn(note.relative_to(target).as_posix(), result.stdout)
        self.assertIn('scripts/golden/generate.py', result.stdout)

    def test_added_or_removed_fixture_fails_the_freshness_check(self):
        target = self.copy()
        (target / 'status-note/extra.md').write_text('hand made\n')
        result = generate('check', '--dir', str(target))
        self.assertEqual(result.returncode, 1)
        self.assertIn('status-note/extra.md', result.stdout)
        target = self.copy()
        (target / 'index.json').unlink()
        result = generate('check', '--dir', str(target))
        self.assertEqual(result.returncode, 1)
        self.assertIn('index.json', result.stdout)

    def scratch(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)

    def test_write_keeps_files_it_did_not_make(self):
        target = self.copy()
        (target / 'notes.txt').write_text('mine\n')
        (target / 'status-note/mine.md').write_text('mine\n')
        result = generate('write', '--dir', str(target))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((target / 'notes.txt').read_text(), 'mine\n')
        self.assertEqual((target / 'status-note/mine.md').read_text(), 'mine\n')

    def test_write_removes_only_fixtures_its_last_index_listed(self):
        target = self.copy()
        index = json.loads((target / 'index.json').read_text())
        index['forms'][0]['fixtures'].append({'path': 'status-note/retired.md'})
        (target / 'index.json').write_text(json.dumps(index))
        (target / 'status-note/retired.md').write_text('old fixture\n')
        result = generate('write', '--dir', str(target))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse((target / 'status-note/retired.md').exists())
        self.assertEqual(generate('check', '--dir', str(target)).returncode, 0)

    def test_write_refuses_a_directory_it_does_not_own_before_changing_anything(self):
        for name, setup in (
                ('foreign file at a fixture path', lambda d: (d / 'fleet').mkdir() or (d / 'fleet/fleet.md').write_text('mine\n')),
                ('foreign index', lambda d: (d / 'index.json').write_text('{"mine": true}\n')),
                ('index naming a path outside', lambda d: (d / 'index.json').write_text(json.dumps(
                    {'schema': 'wizskills.golden-records.v1', 'forms': [{'fixtures': [{'path': '../outside.txt'}]}]}))),
        ):
            with self.subTest(name):
                parent = self.scratch()
                target = parent / 'v1'
                target.mkdir()
                (parent / 'outside.txt').write_text('mine\n')
                setup(target)
                before = on_disk(parent)
                for refused_run_then_retry in range(2):
                    result = generate('write', '--dir', str(target))
                    self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                    self.assertIn('generate.py:', result.stderr)
                    self.assertEqual(on_disk(parent), before)

    def test_write_refuses_links_before_changing_anything(self):
        parent = self.scratch()
        real = parent / 'real'
        real.mkdir()
        (real / 'notes.txt').write_text('mine\n')
        (parent / 'link').symlink_to(real, target_is_directory=True)
        target = self.copy()
        (parent / 'mine.md').write_text('mine\n')
        note = target / 'status-note/builder-working.md'
        note.unlink()
        note.symlink_to(parent / 'mine.md')
        for folder in (parent / 'link', target):
            with self.subTest(str(folder)):
                before = on_disk(parent), on_disk(target)
                result = generate('write', '--dir', str(folder))
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn('link', result.stderr)
                self.assertEqual((on_disk(parent), on_disk(target)), before)

    def test_write_into_a_fresh_directory_then_a_retry_succeeds(self):
        target = self.scratch() / 'new'
        for _ in range(2):
            result = generate('write', '--dir', str(target))
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(on_disk(target), on_disk(FIXTURES))

    def test_archive_refuses_to_replace_an_existing_archive_or_follow_a_link(self):
        out = self.scratch()
        (out / 'wizskills-records-v1.tar.gz').write_bytes(b'previous release\n')
        result = generate('archive', str(out))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('wizskills-records-v1.tar.gz', result.stderr)
        self.assertEqual((out / 'wizskills-records-v1.tar.gz').read_bytes(), b'previous release\n')
        linked = self.scratch()
        (linked / 'wizskills-records-v1.tar.gz').symlink_to(out / 'elsewhere.tar.gz')
        result = generate('archive', str(linked))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertFalse((out / 'elsewhere.tar.gz').exists())
        (out / 'dir').symlink_to(self.scratch(), target_is_directory=True)
        result = generate('archive', str(out / 'dir'))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('link', result.stderr)

    def test_release_archive_is_named_with_the_records_contract_version(self):
        with tempfile.TemporaryDirectory() as out:
            first = generate('archive', out)
            self.assertEqual(first.returncode, 0, first.stderr)
            archive = Path(out) / 'wizskills-records-v1.tar.gz'
            self.assertEqual(first.stdout.strip(), str(archive))
            again = Path(out) / 'again'
            again.mkdir()
            self.assertEqual(generate('archive', str(again)).returncode, 0)
            self.assertEqual(archive.read_bytes(), (again / archive.name).read_bytes())
            with tarfile.open(archive) as tar:
                names = sorted(m.name for m in tar.getmembers() if m.isfile())
                self.assertEqual(tar.extractfile('records/v1/index.json').read(),
                                 (FIXTURES / 'index.json').read_bytes())
        files = sorted('records/v1/' + p.relative_to(FIXTURES).as_posix()
                       for p in FIXTURES.rglob('*') if p.is_file())
        self.assertEqual(names, files)


if __name__ == '__main__':
    unittest.main()
