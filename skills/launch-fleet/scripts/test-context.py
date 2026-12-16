import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


CLI = Path(__file__).with_name('context.py').resolve()
CARD = 'docs/agents/public-writes.md'
FLEET = 'docs/agents/fleet.md'
LABELS = 'docs/agents/triage-labels.md'
TABLE = '| Role | Label |\n| --- | --- |\n| triage | needs-triage |\n'


def section(name):
    return f'## {name}\n\nSynthetic {name}.\n'


class ContextTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
        self.git('init', '-q')

    def git(self, *args):
        return subprocess.check_output(
            ['git', '-c', 'user.name=Synthetic', '-c', 'user.email=fixture@example.com',
             '-c', 'core.hooksPath=/dev/null', *args], cwd=self.root, env=self.env, text=True).strip()

    def put(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')

    def run_cli(self, *args, cwd=None):
        return subprocess.run([sys.executable, '-I', CLI, *args], cwd=cwd or self.root,
                              env=self.env, capture_output=True, text=True)

    def test_role_sections_and_sources(self):
        builder = ['Supporting edits', 'Test commands', 'Approval rules']
        reviewer = ['Supporting edits', 'Test commands', 'CI checks', 'Approval rules']
        planner = ['Labels', 'Supporting edits']
        fleet = ['Models', 'CI checks', 'Labels', 'Other', 'Approval rules']
        legacy = ['Builder', 'Builder for small tickets', 'Reviewer for Claude-built',
                  'Reviewer for GPT-built', 'Fixer']
        self.put(FLEET, '# Fleet\n\n' + '\n'.join(map(section, legacy + fleet + builder[:2])))
        self.put(CARD, '# Public writes\n\nSynthetic card.\n')
        self.put(LABELS, '# Triage\n\n## Labels\n\nLead prose.\n\n' + TABLE + '\nTail prose.\n')
        self.put('docs/agents/host.md', '# Host\n\nSynthetic host.\n')
        self.put('docs/agents/roads.md', '# Roads\n\nSynthetic roads.\n')
        self.put('docs/agents/domain.md', section('Public') + '\n' + section('Private storage'))
        self.put('docs/agents/issue-tracker.md',
                 '\n'.join(map(section, ['Where things live', 'Unused', 'Repositories'])))
        self.put('GLOSSARY.md', '# Terms\n\n**Cherry**:\n\nDefinition with **emphasis**.\n\n**Pear**: Fruit.\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'Synthetic project')
        glossary = ('Use the words in `GLOSSARY.md`; read it when you name something new, '
                    'and the ADRs in `docs/adr/` that touch your area.')
        tracker = 'docs/agents/issue-tracker.md'
        domain = 'docs/agents/domain.md'
        roads = 'docs/agents/roads.md'
        host = 'docs/agents/host.md'
        cases = [
            ('builder', builder, [('GLOSSARY.md', glossary)]),
            ('reviewer', ['Models', *reviewer], [('GLOSSARY.md', glossary)]),
            ('fleet', fleet, [(LABELS, '# Triage\n\n## Labels\n\nLead prose.\n\n' + TABLE + '\nTail prose.'),
                              (host, '# Host\n\nSynthetic host.')]),
            ('planner', planner, [(tracker, section('Where things live').strip() + '\n\n'
                                    + section('Repositories').strip()),
                                   (domain, section('Private storage').strip()),
                                   (roads, '# Roads\n\nSynthetic roads.'),
                                   ('GLOSSARY.md', glossary)]),
        ]
        for role, sections, extras in cases:
            with self.subTest(role=role):
                result = self.run_cli(role, '--root', str(self.root), cwd=self.root / 'docs')
                header, _, body = result.stdout.partition('\n\n')
                source_line, _, body = body.partition('\n\n')
                paths = [CARD, FLEET, *(path for path, _ in extras)]
                self.assertEqual(body, '\n\n'.join(['# Public writes\n\nSynthetic card.',
                                 *(section(name).strip() for name in sections),
                                 *(value for _, value in extras)]) + '\n')
                self.assertEqual(header, f'# Context for {role} at {self.git("rev-parse", "--short", "HEAD")}')
                self.assertEqual(source_line, 'Blobs: ' + ', '.join(
                    f'{path} {self.git("rev-parse", f"HEAD:{path}")}' for path in paths))
                self.assertEqual(result.returncode, 0)
                self.assertEqual(result.stderr, '')

        with self.subTest(role='reviewer', settings='legacy'):
            claude_table = 'Reviewer for Claude-built'
            gpt_table = 'Reviewer for GPT-built'
            self.put(FLEET, '\n'.join(map(section, [gpt_table, 'Builder', *reviewer, claude_table])))
            result = self.run_cli('reviewer')
            body = result.stdout.split('\n\n', 2)[-1]
            self.assertEqual(body, '\n\n'.join([
                '# Public writes\n\nSynthetic card.',
                *(section(name).strip() for name in [claude_table, gpt_table, *reviewer]),
                glossary,
            ]) + '\n')
            self.assertEqual((result.returncode, result.stderr), (0, ''))

    def test_compacts_fleet_source_paragraphs_for_reviewer_and_fleet(self):
        self.put(CARD, '# Public writes\n\nSynthetic card.\n')
        self.put(FLEET, '\n\n'.join([
            '## Models\n\nModel rule.\n\n'
            'Source: Synthetic author, 2030-01-01 ([private record](https://github.com/example/private/issues/1#issuecomment-100)); '
            'also ([private record](https://github.com/example/private/issues/2#issuecomment-200)).\n\n'
            'Keep this trailing rule.',
            '## Supporting edits\n\nSupporting rule. '
            'Source: Synthetic author, 2030-01-02 ([private record](https://github.com/example/private/issues/3#issuecomment-300)).',
            '## Test commands\n\n```sh\nSource: keep inside fence\n```\n\n'
            'Source: [AGENTS.md](../../AGENTS.md).',
            '## CI checks\n\nDraft rule. Source: [ci.yml](../../.github/workflows/ci.yml).',
            '## Approval rules\n\nApproval table.\n\n'
            'Source: provenance ([private record](https://github.com/example/private/issues/4#issuecomment-400)).',
            '## Standing merge rules\n\nMerge rule.\n\n'
            'Source: provenance ([private record](https://github.com/example/private/issues/5#issuecomment-500)); [ADR](adr.md).',
        ]) + '\n')
        reviewer = self.run_cli('reviewer')
        self.assertEqual((reviewer.returncode, reviewer.stderr), (0, ''))
        self.assertIn('Model rule.\n\nKeep this trailing rule.\n\n'
                      'Source: https://github.com/example/private/issues/1#issuecomment-100, '
                      'https://github.com/example/private/issues/2#issuecomment-200', reviewer.stdout)
        self.assertIn('## Supporting edits\n\nSupporting rule.\n\n'
                      'Source: https://github.com/example/private/issues/3#issuecomment-300', reviewer.stdout)
        self.assertIn('Source: keep inside fence', reviewer.stdout)
        self.assertNotIn('[AGENTS.md]', reviewer.stdout)
        self.assertIn('## CI checks\n\nDraft rule.\n\n## Approval rules', reviewer.stdout)
        self.assertIn('## Approval rules\n\nApproval table.\n\n'
                      'Source: https://github.com/example/private/issues/4#issuecomment-400', reviewer.stdout)
        self.assertNotIn('Synthetic author', reviewer.stdout)
        fleet = self.run_cli('fleet')
        self.assertEqual((fleet.returncode, fleet.stderr), (0, ''))
        self.assertIn('## Standing merge rules\n\nMerge rule.\n\n'
                      'Source: https://github.com/example/private/issues/5#issuecomment-500', fleet.stdout)
        self.assertNotIn('provenance', fleet.stdout)
        self.assertNotIn('Synthetic author', fleet.stdout)

    def test_keeps_ci_rule_sharing_a_source_line_for_reviewer_and_fleet(self):
        clause = 'no bypass, no force-push, no branch deletion'
        self.put(CARD, '# Public writes\n\nSynthetic card.\n')
        self.put(FLEET, (
            '## CI checks\n\n'
            'A draft fails the plan and `ci`; marking it ready starts a full run. '
            'Source: [the workflow](../../.github/workflows/ci.yml) and the repository ruleset '
            f'"CI must pass": {clause}.\n'
        ))
        for role in ('reviewer', 'fleet'):
            with self.subTest(role=role):
                result = self.run_cli(role)
                self.assertEqual((result.returncode, result.stderr), (0, ''))
                self.assertIn(clause, result.stdout)

    def test_keeps_approval_rows_and_linked_rules_alongside_sources(self):
        row = ('| Read the release policy. Source: [policy](https://example.com/policy) '
               '| Release lead |')
        rule = '[Release approval](https://example.com/approval) is required before publishing.'
        standalone = 'Source: [Use the release checklist before publishing](https://example.com/checklist).'
        pointer = 'https://github.com/example/private/issues/1#issuecomment-100'
        self.put(FLEET, (
            '## Approval rules\n\n| Rule | Approver |\n| --- | --- |\n'
            f'{row}\n\n'
            f'Source: Synthetic author, 2030-01-01 ([private record]({pointer})). {rule}\n\n'
            f'{standalone}\n'
        ))
        for role in ('reviewer', 'fleet'):
            result = self.run_cli(role)
            self.assertEqual((result.returncode, result.stderr), (0, ''))
            for kept in (row, rule, standalone, f'Source: {pointer}'):
                with self.subTest(role=role, kept=kept):
                    self.assertIn(kept, result.stdout)
            self.assertNotIn('Synthetic author', result.stdout)

    def test_missing_sources_and_legacy_only_settings(self):
        missing = self.run_cli('builder')
        self.assertIn('read the open-development contract before your first public write.', missing.stdout)
        self.assertIn('run the `setup` skill first', missing.stdout)
        self.assertEqual(missing.returncode, 0)
        self.put(FLEET, section('Builder') + '\n' + section('Test commands'))
        reader = self.run_cli('builder', cwd=self.root / 'docs')
        self.assertIn(f'{FLEET} untracked', reader.stdout)
        self.assertIn(f'No `Supporting edits` section in `{FLEET}`.\n', reader.stdout)
        self.assertIn(f'No `Approval rules` section in `{FLEET}`.\n', reader.stdout)
        legacy = self.run_cli('fleet')
        self.assertIn(section('Builder'), legacy.stdout)
        self.assertNotIn('## Test commands', legacy.stdout)
        self.assertEqual((reader.returncode, legacy.returncode), (0, 0))

    def test_reports_kinds_and_locations_without_echo(self):
        planted = [('thr_' + 'planted1', 'thread id'), ('loop_' + 'planted1', 'loop id'),
                   *((prefix + '_planted1', 'CloudRoom id')
                     for prefix in ('proj', 'prj', 'mch', 'usr', 'acct', 'auto', 'cr')),
                   ('/Users/' + 'planted', 'home folder'), ('/home/' + 'runner-planted', 'home folder'),
                   ('fixture@' + 'planted.invalid', 'email address'),
                   ('fixture@example.com.' + 'planted.invalid', 'email address'),
                   ('fixture@host.example.' + 'planted.invalid', 'email address'),
                   ('fixture@' + 'github.com', 'email address'),
                   ('ghp_' + 'syntheticSeed', 'token shape'), ('github_pat_' + 'synthetic_seed', 'token shape'),
                   ('AKIA' + '0' * 16, 'token shape'), ('sk-' + 'X' * 16, 'token shape'),
                   ('xoxb-' + 'X' * 16, 'token shape'),
                   ('gl' + 'pat-' + 'X' * 16, 'token shape'),
                   ('ey' + 'Jhbgsynthetic.' + 'ey' + 'Jzdwsynthetic.sig', 'token shape'),
                   ('Authorization: Bea' + 'rer ' + 'ey' + 'Jhbgsynthetic.' + 'ey' + 'Jzdwsynthetic.sig', 'token shape'),
                   ('Authorization: Bea' + 'rer ' + 'synthetic0opaque0token0', 'token shape'),
                   ('-----BEGIN ' + 'RSA PRIVATE KEY-----', 'private key'),
                   ('-----BEGIN ' + 'OPENSSH PRIVATE KEY-----', 'private key'),
                   ('-----BEGIN ' + 'PRIVATE KEY-----', 'private key'),
                   ('pass' + 'word: synthetic-value-1234', 'password'),
                   ('DB_PASS' + 'WORD=synthetic-value-1234', 'password'),
                   ('"pass' + 'wd": "synthetic-value-1234"', 'password'),
                   ('p' + 'wd = `synthetic-value-1234`', 'password'),
                   ('pass' + 'word: "short phrase"', 'password'),
                   ('pass' + "word: 'short phrase'", 'password'),
                   ('pass' + 'word: `short phrase`', 'password'),
                   ('"pass' + 'word":"two words"', 'password'),
                   ('pass' + 'word = " lead space"', 'password'),
                   ('pass' + 'word=" lead space"', 'password'),
                   ('pass' + "word=' lead space'", 'password'),
                   ('pass' + 'word=` lead space`', 'password'),
                   ('"pass' + 'word":" lead space"', 'password'),
                   ('DB_PASS' + 'WORD=" lead space"', 'password'),
                   ('`' + 'pass' + 'word="two words"`', 'password'),
                   ("'" + 'pass' + 'word="two words"\'', 'password'),
                   ('"' + 'pass' + "word='two words'\"", 'password'),
                   ('`' + 'pass' + 'word:"two words"`', 'password'),
                   ('`' + 'pass' + 'word=" lead space"`', 'password'),
                   ("'" + 'pass' + 'word=" lead space"\'', 'password'),
                   ('"' + 'pass' + "word=' lead space'\"", 'password'),
                   ('**Synthetic decision:** \\"Fixture words"', 'quoted decision words'),
                   ('**Synthetic decision:** “Fixture words”', 'quoted decision words'),
                   ('https://github.com/jparker2006/ClosedWiz/blob/main/private/synthetic-note.md', 'non-pointer ClosedWiz URL'),
                   ('https://github.com/jparker2006/ClosedWiz/tree/main/private', 'non-pointer ClosedWiz URL'),
                   ('https://github.com/jparker2006/ClosedWiz/pull/1', 'non-pointer ClosedWiz URL'),
                   ('https://github.com/jparker2006/ClosedWiz/commit/1234567', 'non-pointer ClosedWiz URL'),
                   ('https://github.com/jparker2006/ClosedWiz/issues/12', 'non-pointer ClosedWiz URL'),
                   ('See docs/grills/synthetic-grill.md for details.', 'private grill path')]
        self.put('comment.md', '\n'.join(value for value, _ in planted))
        self.put('other.md', 'Plain text\n' + planted[0][0])
        private_filename = 'ClosedWiz/docs/grills/synthetic-input.md'
        self.put(private_filename, planted[0][0])
        result = self.run_cli('check', 'comment.md', 'other.md', private_filename)
        self.assertEqual(result.stdout.splitlines(), [
            *(f'comment.md:{i}: {kind}' for i, (_, kind) in enumerate(planted, 1)),
            'other.md:2: thread id', 'file 3:1: thread id', f'check: refused ({len(planted) + 2})'])
        self.assertEqual((result.returncode, result.stderr), (1, ''))

    def test_allows_synthetic_forms(self):
        self.put('comment.md', ' '.join([
            *(f'{prefix}_{example}1' for prefix in ('thr', 'loop', 'proj', 'prj', 'mch', 'usr', 'acct', 'auto', 'cr')
              for example in ('syn', 'web')),
            *('/home/' + name for name in ('runner', 'cache', 'token', 'secret', 'someone', 'synthetic-name',
                                           'example-name', '<name>')),
            'fixture@example.com fixture@example.org fixture@example.net fixture@example.invalid',
            'fixture@two.host.example 123+fixture@users.noreply.github.com noreply@github.com',
            'Ordinary prose:** "A quotation without a bold lead."',
            '**Ordinary emphasis** followed by prose:** "An unrelated quotation."',
            'https://github.com/jparker2006/ClosedWiz/issues/12#issuecomment-34',
            '(https://github.com/jparker2006/ClosedWiz/issues/12#issuecomment-34).',
            'https://github.com/jparker2006/ClosedWiz',
            'docs/grills/README.md',
            'any file under docs/grills/ (bar its README)',
            'password: <your password> password=$DB_PASSWORD password=%s "password": "${PASSWORD}" password: short',
            'password: "<your password>" password: "a b c d" password=\'${DB_PASSWORD} value\'',
            'the `pwd =` form and the `password:` key name are prose',
            'the "password:" key name and "other text" in prose; password=" <placeholder>"',
            "the 'password:' key name and 'other text' in prose; password=' <placeholder>'",
            'the `password=` form and `other text` in prose; password=` <placeholder>`',
            'a `password:` line, passwordless sign-in, password_file: /run/synthetic/secret-path',
            'Authorization: Bearer <token> and Bearer $GH_TOKEN; the bearer token is never printed',
            'a PEM private key block opens with -----BEGIN and names its kind; the glpat- prefix; eyJ opens a JWT',
            'commit 0123456789abcdef0123456789abcdef01234567',
        ]))
        result = self.run_cli('check', 'comment.md')
        self.assertEqual((result.stdout, result.returncode, result.stderr), ('check: ok\n', 0, ''))

    def test_closedwiz_comment_pointers(self):
        repo = 'https://github.com/jparker2006/ClosedWiz'
        cases = [
            ('issue pointer', f'({repo}/issues/12#issuecomment-34).', None),
            ('pull request pointer', f'({repo}/pull/12#issuecomment-34).', None),
            ('bare pull request', f'{repo}/pull/12', 'non-pointer ClosedWiz URL'),
            ('review comment', f'{repo}/pull/12#discussion_r34', 'non-pointer ClosedWiz URL'),
            ('leading zero', f'{repo}/pull/12#issuecomment-034', 'non-pointer ClosedWiz URL'),
        ]
        for description, body, kind in cases:
            with self.subTest(case=description):
                self.assert_public_text(body, kind)

    def test_grill_path_references(self):
        cases = [
            ('current directory', 'See ./docs/grills/synthetic.md.', 'private grill path'),
            ('parent directory', 'See ../docs/grills/synthetic.md.', 'private grill path'),
            ('nested parent directory', 'See ../../docs/grills/synthetic.md.', 'private grill path'),
            ('home directory', 'See ~/ClosedWiz/docs/grills/synthetic.md.', 'private grill path'),
            ('repository directory', 'See ClosedWiz/docs/grills/synthetic.md.', 'private grill path'),
            ('absolute path', 'See /docs/grills/synthetic.md.', 'private grill path'),
            ('nested directories', 'See synthetic/work/docs/grills/synthetic.md.', 'private grill path'),
            ('prefixed README', 'See ClosedWiz/docs/grills/README.md.', None),
            ('prefixed directory mention', 'See ClosedWiz/docs/grills/.', None),
            ('other directory component', 'See synthetic/notdocs/grills/synthetic.md.', None),
            ('README fragment', 'See docs/grills/README.md#scope.', None),
            ('private file fragment', 'See docs/grills/synthetic.md#scope.', 'private grill path'),
            ('sentence-final README', 'See docs/grills/README.md.', None),
            ('relative README', 'See [the README](./docs/grills/README.md).', None),
            ('parent-relative README', 'See ../docs/grills/README.md.', None),
            ('directory mention', 'See docs/grills/.', None),
            ('nested README', 'See docs/grills/synthetic/README.md.', 'private grill path'),
            ('README as path prefix', 'See docs/grills/README.md/synthetic.md.', 'private grill path'),
            ('README filename prefix', 'See docs/grills/README.md-synthetic.', 'private grill path'),
        ]
        for description, body, kind in cases:
            with self.subTest(case=description):
                self.assert_public_text(body, kind)

    def test_private_paths_and_sandbox_or_t3_ids(self):
        cases = [
            ('private file path', 'See private/synthetic-note.md.', 'private folder path'),
            ('nested private file', 'See private/map/synthetic.md.', 'private folder path'),
            ('private README is also refused', 'See private/README.md.', 'private folder path'),
            ('home ClosedWiz private path', 'See ~/ClosedWiz/private/synthetic-note.md.', 'private folder path'),
            ('relative private path', 'See ./private/synthetic/file.md.', 'private folder path'),
            ('private path with fragment', 'See private/synthetic.md#section.', 'private folder path'),
            ('bare private directory mention', 'Never commit under private/.', None),
            ('backticked bare private directory', 'Any file under `private/` stays private.', None),
            ('other directory component', 'See notprivate/synthetic.md.', None),
            ('macos system /private/tmp', 'Temp file at /private/tmp/synthetic.txt.', None),
            ('macos system /private/var', 'Socket at /private/var/folders/synthetic.', None),
            ('macos system /private/etc', 'Config at /private/etc/hosts.', None),
            ('live sandbox id', 'Sandbox bx_a1b2c3d4 failed.', 'sandbox id'),
            ('synthetic sandbox id syn', 'Sandbox bx_syn123 passed.', None),
            ('synthetic sandbox id web', 'Sandbox bx_web123 passed.', None),
            ('live T3 project thread id', 'Thread thread:project:abc12345 stalled.', 'T3 thread id'),
            ('live T3 mcp uuid', 'Session mcp:12345678-1234-1234-1234-123456789abc ran.', 'T3 thread id'),
            ('synthetic T3 thread syn', 'Thread thread:project:syn-1 passed.', None),
            ('synthetic T3 thread syn1', 'Thread thread:project:syn1 passed.', None),
            ('synthetic T3 thread synthetic-1', 'Thread thread:project:synthetic-1 passed.', None),
            ('synthetic T3 thread web', 'Thread thread:project:web-1 passed.', None),
            ('synthetic T3 thread web1', 'Thread thread:project:web1 passed.', None),
            ('generic mcp prose', 'Configure mcp:server locally.', None),
        ]
        for description, body, kind in cases:
            with self.subTest(case=description):
                self.assert_public_text(body, kind)

    def test_unlisted_openwizdev_repos_and_cursor_agent_urls(self):
        cases = [
            ('unlisted shorthand ref', 'See openwizdev/unlisted-internal#86.', 'unlisted openwizdev repository'),
            ('unlisted pull URL', 'PR https://github.com/openwizdev/unlisted-internal/pull/94.', 'unlisted openwizdev repository'),
            ('unlisted actions run URL', 'Run https://github.com/openwizdev/unlisted-internal/actions/runs/12345.', 'unlisted openwizdev repository'),
            ('unlisted git clone URL', 'Clone https://github.com/openwizdev/unlisted-internal.git.', 'unlisted openwizdev repository'),
            ('unlisted mixed case', 'Check OPENWIZDEV/Unlisted-Repo.', 'unlisted openwizdev repository'),
            ('unlisted driver prefix mismatch', 'Driver openwizdev/openwiz-driver-other failed.', 'unlisted openwizdev repository'),
            ('public OpenWiz shorthand', 'See openwizdev/OpenWiz#123.', None),
            ('public WizSkills git URL', 'Clone https://github.com/openwizdev/WizSkills.git.', None),
            ('public dot-github at sentence end', 'Profile in openwizdev/.github.', None),
            ('public WizMarket lowercase', 'Listing in openwizdev/wizmarket#72.', None),
            ('public WizSite and WizPlugins and WizLoops', 'Repos openwizdev/WizSite, openwizdev/WizPlugins, openwizdev/WizLoops.', None),
            ('public remaining repos', 'Also openwizdev/driver-template, openwizdev/todo-demo, openwizdev/lakers, openwizdev/marketplace.', None),
            ('synthetic example placeholder', 'Demo openwizdev/example-repo#99.', None),
            ('synthetic placeholder', 'Fixture openwizdev/synthetic-app.', None),
            ('documented driver placeholder', 'Driver openwizdev/driver-custom.', None),
            ('angle-bracket placeholder', 'Target openwizdev/<repo>.', None),
            ('ellipsis prose', 'Under openwizdev/...', None),
            ('other org prefix', 'Fork my-openwizdev/unlisted-internal.', None),
            ('bare unlisted Wiz shorthand', 'Check `WizSyntheticPrivate#2`.', 'unlisted openwizdev repository'),
            ('bare unlisted Wiz count', 'Drafts: `WizSyntheticPrivate`: 4.', 'unlisted openwizdev repository'),
            ('bare unlisted Wiz possessive', "Update WizUnlisted's publisher.", 'unlisted openwizdev repository'),
            ('bare unlisted Wiz path', 'Edit WizUnlisted/tools/check.py.', 'unlisted openwizdev repository'),
            ('bare public Wiz repos', 'See WizSkills#661, WizSite, WizMarket#72, WizPlugins, WizLoops.', None),
            ('bare public Wiz repo shorthand', 'See WizSkills#123.', None),
            ('bare public Wiz product terms', 'Use WizBar, WizPro, WizChat, WizHome, WizDev, WizFleet, and OpenWiz.', None),
            ('bare public Wiz code identifiers alone', 'Use WizSkillsRoute and WizSkillsIntegrity in checks.', None),
            ('code identifier shorthand refused', 'See WizSkillsRoute#123.', 'unlisted openwizdev repository'),
            ('second code identifier shorthand refused', 'See WizSkillsIntegrity#45.', 'unlisted openwizdev repository'),
            ('backticked code identifier shorthand refused', 'Check `WizSkillsRoute#123`.', 'unlisted openwizdev repository'),
            ('product term shorthand refused', 'See WizPro#42.', 'unlisted openwizdev repository'),
            ('unpadded table URL then unlisted shorthand', '|https://example.com/ok|WizSyntheticPrivate#2|', 'unlisted openwizdev repository'),
            ('unpadded table URL then unlisted bare name', '|https://example.com/ok|WizUnlisted|', 'unlisted openwizdev repository'),
            ('unpadded table URL then code identifier shorthand', '|https://example.com/ok|WizSkillsRoute#123|', 'unlisted openwizdev repository'),
            ('unpadded table URL then private path', '|https://example.com/ok|private/synthetic-note.md|', 'private folder path'),
            ('unpadded outerless table URL then unlisted shorthand', 'https://example.com/ok|WizSyntheticPrivate#2', 'unlisted openwizdev repository'),
            ('unpadded table ClosedWiz pointer and public shorthand', '|https://github.com/jparker2006/ClosedWiz/issues/12#issuecomment-34|WizSkills#123|', None),
            ('unpadded table allowed grill README and private dir', '|docs/grills/README.md|private/|', None),
            ('ordinary Wiz words', 'Ask Wiz or a Wizard about ClosedWiz.', None),
            ('cursor agents session URL', 'Footer https://cursor.com/agents/bc-12345678-1234-1234-1234-123456789abc?cursor_ref=pr_footer.', 'Cursor agent session URL'),
            ('cursor background-agent bcId URL', 'Link https://cursor.com/background-agent?bcId=bc-12345678-1234-1234-1234-123456789abc&cursor_ref=pr_footer.', 'Cursor agent session URL'),
            ('cursor www background-agent URL', 'Link https://www.cursor.com/background-agent?tab=1&bcId=bc-abcdef01-2345-6789-abcd-ef0123456789.', 'Cursor agent session URL'),
            ('cursor markdown link with pipe in query', 'See [session](https://cursor.com/background-agent?filter=a|b&bcId=bc-12345678-1234-1234-1234-123456789abc).', 'Cursor agent session URL'),
            ('cursor bare URL with pipe in query', 'See https://cursor.com/background-agent?filter=a|b&bcId=bc-12345678-1234-1234-1234-123456789abc.', 'Cursor agent session URL'),
            ('cursor www markdown link with pipe in query', 'See [session](https://www.cursor.com/background-agent?filter=a|b&bcId=bc-abcdef01-2345-6789-abcd-ef0123456789).', 'Cursor agent session URL'),
            ('schemeless cursor URL with pipe in query', 'Bare cursor.com/background-agent?filter=a|b&bcId=bc-12345678-1234-1234-1234-123456789abc.', 'Cursor agent session URL'),
            ('cursor background-agent URL in unpadded table', '|https://cursor.com/background-agent?bcId=bc-12345678-1234-1234-1234-123456789abc|ok|', 'Cursor agent session URL'),
            ('synthetic cursor markdown link with pipe in query', 'Fixture [synthetic](https://cursor.com/background-agent?filter=a|b&bcId=bc-00000000-0000-4000-8000-00000000c0de).', None),
            ('schemeless cursor agents session URL', 'Bare cursor.com/agents/bc-12345678-1234-1234-1234-123456789abc leak.', 'Cursor agent session URL'),
            ('schemeless cursor www agents URL', 'Bare www.cursor.com/agents/bc-abcdef01-2345-6789-abcd-ef0123456789.', 'Cursor agent session URL'),
            ('schemeless cursor background-agent bcId URL', 'Bare cursor.com/background-agent?bcId=bc-12345678-1234-1234-1234-123456789abc.', 'Cursor agent session URL'),
            ('schemeless synthetic cursor session URL', 'Fixture cursor.com/agents/bc-00000000-0000-4000-8000-00000000c0de.', None),
            ('unrelated host ending in cursor.com', 'Other host notcursor.com/agents/bc-12345678-1234-1234-1234-123456789abc.', None),
            ('synthetic cursor session URL', 'Fixture https://cursor.com/agents/bc-00000000-0000-4000-8000-00000000c0de.', None),
            ('generic cursor agents URL', 'See https://cursor.com/agents for docs.', None),
        ]
        for description, body, kind in cases:
            with self.subTest(case=description):
                self.assert_public_text(body, kind)

    def assert_public_text(self, body, kind):
        self.put('fixture.md', body)
        result = self.run_cli('check', 'fixture.md')
        expected = (f'fixture.md:1: {kind}\ncheck: refused (1)\n', 1, '') if kind else ('check: ok\n', 0, '')
        self.assertEqual((result.stdout, result.returncode, result.stderr), expected)

    def test_delegate_is_read_only_and_fails_closed(self):
        self.put('tools/privacy-check/check.py', """import argparse
from pathlib import Path
p = argparse.ArgumentParser()
p.add_argument('--title-file', type=Path, required=True)
p.add_argument('--body-file', type=Path, required=True)
a = p.parse_args()
assert a.title_file.read_bytes() == b''
body = a.body_file.read_text()
if body == 'Refuse':
    print('T3 pr-body:1')
    print('Sensitive fixture diagnostic')
    raise SystemExit(1)
raise SystemExit(3 if body == 'Broken' else 0)
""")
        self.put('ok.md', 'Allow')
        self.put('bad.md', 'Refuse')
        self.put('broken.md', 'Broken')
        files = list(self.root.rglob('*'))
        result = self.run_cli('check', 'ok.md', 'bad.md', 'bad.md')
        self.assertEqual((result.stdout, result.returncode, result.stderr),
                         ('bad.md:1: project privacy check T3\nbad.md:1: project privacy check T3\n'
                          'check: refused (2)\n', 1, ''))
        result = self.run_cli('check', 'broken.md')
        self.assertEqual((result.returncode, result.stderr), (2, ''))
        self.assertIn('project privacy check could not run', result.stdout)
        self.assertCountEqual(self.root.rglob('*'), files)

    def test_bad_arguments_and_unreadable_text(self):
        (self.root / 'invalid.md').write_bytes(b'\xff')
        for args in (('check',), ('builder', 'extra'), ('check', '--root', '.'),
                     ('check', 'missing.md'), ('check', 'invalid.md'), ('check', '.')):
            with self.subTest(args=args):
                self.assertEqual(self.run_cli(*args).returncode, 2)


if __name__ == '__main__':
    unittest.main()
