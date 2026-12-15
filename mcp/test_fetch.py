from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
import unittest

HERE = Path(__file__).resolve().parent
FIXTURES = json.loads((HERE.parent / 'contracts/fixtures/skills-mcp/sources.json').read_text())
COMMIT = '1' * 40
SOURCE = f'github:syn-owner/syn-skills@{COMMIT}'
TREE = '71a1d14a51019eb46aade982b77bffb5ff4390d1'
REQUEST = b'{"jsonrpc":"2.0","id":1,"method":"prompts/list"}\n'
PROMPTS = [{'name': 'syn-alpha', 'description': 'Synthetic alpha skill.'}]


class FetchTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cache = self.root / 'cache/openwiz/skills-mcp'
        self.archive = self.root / 'source.tar.gz'
        self.calls = self.root / 'fetches'
        gh = self.root / 'gh'
        gh.write_text(
            '#!/usr/bin/env python3\n'
            'import os, sys\n'
            'from pathlib import Path\n'
            'with open(os.environ["SYN_CALLS"], "a") as calls:\n'
            '    calls.write("fetch\\n")\n'
            'expected = ["api", "--hostname", "github.com", "repos/syn-owner/syn-skills/tarball/" + "1" * 40]\n'
            'if sys.argv[1:] != expected:\n'
            '    sys.exit(1)\n'
            'sys.stdout.buffer.write(Path(os.environ["SYN_ARCHIVE"]).read_bytes())\n',
            encoding='utf-8',
        )
        gh.chmod(0o700)
        self.env = {**os.environ, 'PATH': str(self.root) + os.pathsep + os.environ['PATH'],
                    'XDG_CACHE_HOME': str(self.root / 'cache'), 'SYN_CALLS': str(self.calls),
                    'SYN_ARCHIVE': str(self.archive)}

    def checkout(self, root):
        for name, text in FIXTURES['archiveFiles'].items():
            file = root / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(text, encoding='utf-8')

    def pack(self, commit=COMMIT, duplicate=False):
        prefix = 'syn-owner-syn-skills-1111111'
        with tarfile.open(self.archive, 'w:gz', pax_headers={'comment': commit}) as archive:
            directory = tarfile.TarInfo(prefix)
            directory.type = tarfile.DIRTYPE
            archive.addfile(directory)
            for name, text in FIXTURES['archiveFiles'].items():
                data = text.encode()
                member = tarfile.TarInfo(f'{prefix}/{name}')
                member.size = len(data)
                archive.addfile(member, BytesIO(data))
                if duplicate:
                    archive.addfile(member, BytesIO(data))

    def start(self, source=SOURCE, tree=TREE, *, extra_args=(), requests=REQUEST):
        args = ['--from', source]
        if tree is not None:
            args += ['--tree', tree]
        return subprocess.run(
            [sys.executable, '-I', str(HERE / 'server.py'), *args, *extra_args],
            cwd=self.root, env=self.env, input=requests, capture_output=True, timeout=20,
        )

    def fetches(self):
        return self.calls.read_text().count('fetch\n') if self.calls.exists() else 0

    def assert_serves(self, run):
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stderr, b'')
        self.assertEqual(json.loads(run.stdout)['result']['prompts'], PROMPTS)

    def assert_refuses(self, run, reason):
        self.assertEqual(run.returncode, 2)
        self.assertEqual(run.stdout, b'')
        self.assertEqual(run.stderr.decode().strip(), f'wizskills-mcp: {reason}')

    def test_source_contract_over_stdio(self):
        self.checkout(self.root / 'syn-checkout')
        self.pack()
        for case in FIXTURES['cases']:
            with self.subTest(case=case['name']):
                if self.calls.exists():
                    self.calls.unlink()
                with TemporaryDirectory(dir=self.root) as directory:
                    self.env['XDG_CACHE_HOME'] = directory
                    cache = Path(directory) / 'openwiz/skills-mcp'
                    cached = cache / COMMIT
                    if case.get('cached'):
                        self.checkout(cached)
                    run = self.start(case['from'], case.get('tree'))
                    if 'refusal' in case:
                        self.assert_refuses(run, case['refusal'])
                    else:
                        self.assert_serves(run)
                    self.assertEqual(self.fetches(), case['fetches'])
                    if case.get('discard'):
                        self.assertEqual(list(cache.iterdir()), [])
                    if case.get('cached'):
                        file = next(cached.glob('skills/*/SKILL.md'))
                        self.assertEqual(file.read_text(), next(iter(FIXTURES['archiveFiles'].values())))

    def test_restart_uses_verified_cache(self):
        self.pack()
        self.assert_serves(self.start())
        self.archive.unlink()
        self.assert_serves(self.start())
        self.assertEqual(self.fetches(), 1)

    def test_pinned_source_uses_role_scope_for_lists_and_resource_reads(self):
        self.pack()
        roles = self.root / 'roles.json'
        roles.write_text(json.dumps({
            'contract': 'openwiz.skills-roles.v1',
            'roles': {'builder': ['syn-alpha'], 'helper': []},
        }), encoding='utf-8')
        uri = 'wizskills://syn-alpha/SKILL.md'
        read = {'jsonrpc': '2.0', 'id': 2, 'method': 'resources/read', 'params': {'uri': uri}}
        requests = REQUEST + json.dumps(read).encode() + bytes([10])

        builder = self.start(extra_args=['--role', 'builder', '--roles', str(roles)], requests=requests)
        self.assertEqual(builder.returncode, 0, builder.stderr)
        self.assertEqual(builder.stderr, b'')
        listing, resource = map(json.loads, builder.stdout.splitlines())
        self.assertEqual(listing['result']['prompts'], PROMPTS)
        self.assertEqual(resource['result']['contents'][0]['text'], FIXTURES['archiveFiles']['skills/syn-alpha/SKILL.md'])

        helper = self.start(extra_args=['--role', 'helper', '--roles', str(roles)], requests=requests)
        self.assertEqual(helper.returncode, 0, helper.stderr)
        self.assertEqual(helper.stderr, b'')
        listing, refused = map(json.loads, helper.stdout.splitlines())
        self.assertEqual(listing['result']['prompts'], [])
        self.assertEqual(refused['error']['code'], -32002)
        self.assertEqual(self.fetches(), 1)

    def test_failed_download_can_be_retried_without_changing_existing_data(self):
        other = self.cache / ('2' * 40)
        self.checkout(other)
        before = next(other.glob('skills/*/SKILL.md')).read_bytes()
        for defect in ('truncated', 'duplicate', 'wrong commit'):
            with self.subTest(defect=defect):
                self.pack(commit='2' * 40 if defect == 'wrong commit' else COMMIT, duplicate=defect == 'duplicate')
                if defect == 'truncated':
                    self.archive.write_bytes(self.archive.read_bytes()[:-4])
                self.assert_refuses(self.start(), 'source-unavailable')
                self.assertEqual(list(self.cache.iterdir()), [other])
        self.pack()
        self.assert_serves(self.start())
        self.assertEqual(self.fetches(), 4)
        self.assertEqual(next(other.glob('skills/*/SKILL.md')).read_bytes(), before)


if __name__ == '__main__':
    unittest.main()
