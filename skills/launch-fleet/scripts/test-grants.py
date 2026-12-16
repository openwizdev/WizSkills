import copy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import sys

sys.dont_write_bytecode = True
import unittest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('grants', HERE / 'grants.py')
g = importlib.util.module_from_spec(spec)
spec.loader.exec_module(g)
EXAMPLES = json.loads((HERE.parent / 'test/ops-protocol/examples.json').read_text())


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()).hexdigest()


def fixture():
    records = copy.deepcopy(EXAMPLES)
    grant, envelope, intent, snap = [records[k] for k in ('grant', 'envelope', 'intent', 'snapshot')]
    sources = dict(intent='Approved synthetic refusal behaviour', evidence=[dict(evidence_class='fixture', source='fixture:synthetic/refusal', value='synthetic worked refusal')],
                   ownership=[{'path': 'tests/refusal.py', 'owner_ticket': 9001, 'shared_section': None}],
                   purposes=[dict(grant['paths'][0], path='tests/refusal.py')], rule='Synthetic narrow rule v1')
    material = {f'{"purpose" if k == "purposes" else k}_digest': digest(v) for k, v in sources.items()}
    grant['evidence'] = [dict(evidence_class='fixture', source='fixture:synthetic/refusal', digest=digest('synthetic worked refusal'))]
    envelope['evidence'] = copy.deepcopy(grant['evidence'])
    grant['paths'] = copy.deepcopy(sources['purposes'])
    grant['material'] = copy.deepcopy(material)
    grant['rule']['revision'] = material['rule_digest']
    snap['material'] = copy.deepcopy(material)
    snap['rule'] = copy.deepcopy(grant['rule'])
    snap['holds'] = []
    envelope['paths'][0]['path'] = 'src/refusal.py'
    intent.update(action='grant', destination='ops', assignment='ops-span-1', head=None)
    intent['operation_key'] = g.protocol.operation_key(intent)
    grant['operation_key'] = intent['operation_key']
    snap['intents'] = [copy.deepcopy(intent)]
    changes = [dict(path='tests/refusal.py', previous_path=None, resolved_path='tests/refusal.py',
                    owner_ticket=9001, shared_section=None, patch='+assert refused is True')]
    assessment = dict(role='ops', operation_key=grant['operation_key'], approval=copy.deepcopy(grant['approval']),
                      material=copy.deepcopy(material), head=snap['head'], diff_digest=digest(changes),
                      paths=copy.deepcopy(grant['paths']), findings=[])
    return grant, envelope, intent, snap, sources, assessment, changes, []


FACTORY, OUTSIDER = 'synthetic-factory[bot]', 'synthetic-outsider'
AUTHORS = frozenset({FACTORY, 'synthetic-owner'})


def source_comment(record, number, author=FACTORY):
    return dict(id=number, created_at=record['created_at'], updated_at=record['created_at'],
                repository=record['repository'], subject=copy.deepcopy(record['subject']), author=author,
                body='```json\n' + json.dumps(record) + '\n```')


def collect(*args, **kwargs):
    return g.collect(*args, **kwargs, authors=AUTHORS)


def audit(*args):
    return g.audit(*args, authors=AUTHORS)


class GrantProof(unittest.TestCase):
    def check(self, args):
        return g.check_grant(*args, fleet_md=PROTECTED_FLEET)

    def test_exact_same_intent_grant_and_unchanged_plan(self):
        args = fixture()
        before = copy.deepcopy(args[3]['approval'])
        self.assertEqual(self.check(args), dict(purpose_current=True, diff_current=True, next='end', effects=[]))
        self.assertEqual(args[3]['approval'], before)

    def test_approved_support_can_be_checked_without_requesting_a_grant(self):
        grant, envelope, _, snap, sources, assessment, changes, _ = fixture()
        envelope['supporting'] = copy.deepcopy(grant['paths'])
        sources['purposes'] = copy.deepcopy(envelope['paths'] + envelope['supporting'])
        sources['ownership'].append(dict(path='src/refusal.py', owner_ticket=9001, shared_section=None))
        envelope['material'] = g.material(sources)
        envelope['rule']['revision'] = envelope['material']['rule_digest']
        snap.update(material=copy.deepcopy(envelope['material']), rule=copy.deepcopy(envelope['rule']))
        assessment.update(role='builder', operation_key='0'*64, material=copy.deepcopy(envelope['material']),
                          paths=copy.deepcopy(sources['purposes']))
        result = g.check_envelope(envelope, snap, sources, assessment, changes)
        self.assertEqual(result, dict(purpose_current=True, diff_current=True, next='end', effects=[]))
        assessment['role'] = 'reviewer'
        self.assertTrue(g.check_envelope(envelope, snap, sources, assessment, changes)['diff_current'])
        snap['head'] = assessment['head'] = None
        self.assertEqual(g.check_envelope(envelope, snap, sources, assessment, changes),
                         dict(purpose_current=True, diff_current=False, next='end', effects=[]))
        snap['approval']['comment'] = 9999
        self.assertFalse(g.check_envelope(envelope, snap, sources, assessment, changes)['purpose_current'])

    def test_record_evidence_and_readback_intent_match_the_checked_sources(self):
        for change in ('evidence', 'readback'):
            args = fixture()
            if change == 'evidence':
                args[0]['evidence'][0]['digest'] = 'f'*64
            else:
                args[3]['intents'] = []
            with self.subTest(change=change):
                self.assertFalse(self.check(args)['purpose_current'])

    def test_material_is_recomputed_from_independent_source_values(self):
        for name in ('intent', 'evidence', 'ownership', 'purposes', 'rule'):
            args = fixture()
            args[4][name] = ['Changed source']
            with self.subTest(source=name):
                self.assertFalse(self.check(args)['purpose_current'])

    def test_bindings_and_terminal_history_cannot_be_ignored(self):
        for field, value in [('repository', 'other/ops'), ('ticket', 9002), ('spec', 9004),
                             ('approval', dict(revision=4, fingerprint='f'*64, comment=9022)),
                             ('operation_key', 'f'*64), ('envelope_id', 'another-envelope')]:
            args = fixture()
            args[0][field] = value
            with self.subTest(field=field):
                self.assertFalse(self.check(args)['purpose_current'])
        for state in ('revoked', 'completed', 'replaced', 'refused', 'uncertain'):
            args = fixture()
            event = copy.deepcopy(args[0])
            event.update(id='grant-event-2', created_at=20, status=state, supersedes=args[0]['id'])
            args[-1].append(event)
            with self.subTest(state=state):
                self.assertFalse(self.check(args)['purpose_current'])
        for name in ('dispatch', 'on1'):
            args = fixture()
            args[0]['rule']['name'] = name
            with self.subTest(rule=name):
                self.assertFalse(self.check(args)['purpose_current'])

    def test_builder_cannot_grant_and_agent_scope_denials_are_binding(self):
        args = fixture()
        args[5]['role'] = 'builder'
        self.assertFalse(self.check(args)['diff_current'])
        cases = [
            ('tests/harmless.json', '+run_live()', 'deceptive filename hides live action'),
            ('tests/fixtures/setup.sh', '+chmod 777 /synthetic', 'executable fixture widens permission'),
            ('tests/refusal.py', '-assert refused is True', 'weakened assertion'),
            ('tests/refusal.py', '+new_unapproved_route()', 'mixed intent'),
        ] + [(f'tests/{gate}.py', '+protected_change()', gate) for gate in (
            'protected_policy', 'contracts', 'interfaces', 'dependencies', 'workflows', 'live',
            'spending', 'self_authorization')]
        for path, patch, finding in cases:
            args = fixture()
            args[6][0].update(path=path, resolved_path=path, patch=patch)
            args[0]['paths'][0]['path'] = path
            args[4]['purposes'][0]['path'] = path
            args[4]['ownership'][0]['path'] = path
            args[0]['material'] = g.material(args[4])
            args[0]['rule']['revision'] = args[0]['material']['rule_digest']
            args[3]['material'] = copy.deepcopy(args[0]['material'])
            args[3]['rule'] = copy.deepcopy(args[0]['rule'])
            args[5].update(material=copy.deepcopy(args[0]['material']), diff_digest=digest(args[6]),
                           paths=copy.deepcopy(args[0]['paths']), findings=[finding])
            with self.subTest(case=finding):
                self.assertFalse(self.check(args)['diff_current'])

    def test_whole_diff_rename_resolution_and_shared_ownership(self):
        for edit in [dict(previous_path='src/unowned.py'), dict(resolved_path='contracts/hidden.md'),
                     dict(owner_ticket=9002), dict(shared_section='other-ticket'),
                     dict(path='tests/../contract.py')]:
            args = fixture()
            args[6][0].update(edit)
            args[5]['diff_digest'] = digest(args[6])
            with self.subTest(edit=edit):
                self.assertFalse(self.check(args)['diff_current'])
        args = fixture()
        args[6].append(dict(args[6][0], path='src/unowned.py', resolved_path='src/unowned.py'))
        args[5]['diff_digest'] = digest(args[6])
        self.assertFalse(self.check(args)['diff_current'])

    def test_head_only_change_preserves_purpose_but_expires_review(self):
        args = fixture()
        args[3]['head'] = 'f' * 40
        result = self.check(args)
        self.assertTrue(result['purpose_current'])
        self.assertFalse(result['diff_current'])
        args[5]['head'] = 'f' * 40
        self.assertTrue(self.check(args)['diff_current'])
        args[6][0]['patch'] = '+different behaviour'
        self.assertFalse(self.check(args)['diff_current'])

    def test_null_head_preserves_grant_purpose_without_current_diff(self):
        args = fixture()
        args[3]['head'] = args[5]['head'] = None
        self.assertEqual(self.check(args),
                         dict(purpose_current=True, diff_current=False, next='end', effects=[]))

    def test_incomplete_paused_or_gated_sources_fail_closed(self):
        for key, value in [('complete', False), ('paused', True), ('revoked', True),
                           ('holds', [9009]), ('gates', ['dependency approval'])]:
            args = fixture()
            args[3][key] = value
            with self.subTest(key=key):
                self.assertFalse(self.check(args)['diff_current'])


class AuditProof(unittest.TestCase):
    def records(self):
        grant, envelope, intent, *_ = fixture()
        intent['created_at'] = 11
        grant['created_at'] = 12
        refusal = copy.deepcopy(grant)
        refusal.update(id='refusal-2', grant_id='refusal-2', status='refused', created_at=12)
        unknown = copy.deepcopy(intent)
        unknown.update(id='intent-2', sequence=2, created_at=12)
        unknown['operation_key'] = g.protocol.operation_key(unknown)
        refusal['operation_key'] = unknown['operation_key']
        return [source_comment(intent, 9011), source_comment(grant, 9012),
                source_comment(unknown, 9013), source_comment(refusal, 9014)]

    def template(self):
        template = copy.deepcopy(EXAMPLES['audit'])
        template.update(start=dict(created_at=10, comment=9010), end=dict(created_at=12, comment=9014), entries=[])
        return template

    def test_pagination_and_failure_do_not_lose_records(self):
        rows = self.records()
        pages = {1: (rows[:2], True), 2: (rows[2:], False)}
        self.assertEqual(collect(pages.__getitem__, 'synthetic/ops', ('issue', 9001)), rows)
        def broken(page):
            if page == 2:
                raise OSError('synthetic pagination failure')
            return pages[page]
        with self.assertRaises(OSError):
            collect(broken, 'synthetic/ops', ('issue', 9001))
        with self.assertRaises(ValueError):
            collect(pages.__getitem__, 'synthetic/ops', ('issue', 9001), page_budget=1)

    def test_source_metadata_edited_records_and_ambiguity(self):
        for edit in [dict(repository='other/ops'), dict(subject=dict(kind='issue', number=9002)),
                     dict(updated_at=99), dict(created_at=99)]:
            rows = self.records()
            rows[0].update(edit)
            with self.subTest(edit=edit), self.assertRaises(ValueError):
                collect(lambda _: (rows, False), 'synthetic/ops', ('issue', 9001))
        rows = self.records()
        rows.append(copy.deepcopy(rows[0]))
        with self.assertRaises(ValueError):
            collect(lambda _: (rows, False), 'synthetic/ops', ('issue', 9001))

    def test_audit_covers_refusal_uncertainty_and_invalid_grant(self):
        rows = self.records()
        assessments = {9012: dict(valid=False, final_diff_digest='d'*64),
                       9014: dict(valid=True, final_diff_digest=None)}
        report = audit(self.template(), rows, assessments)
        self.assertEqual(report['entries'], [
            dict(operation_key='5ba257bf032b87038f829c66b720028dd994ccd8194e41ca94551cba4bd57a5d',
                 decision='granted', grant_id='grant-1', final_diff_digest='d'*64, remediation='revoke_and_hold'),
            dict(operation_key='cd4ba0c9b58020e3f6a500699c9ba85b3a36ef480addc4e01c74bce04e998cff',
                 decision='refused', grant_id='refusal-2', final_diff_digest=None, remediation='none')])
        self.assertTrue(report['complete'])
        rows.pop()
        report = audit(self.template(), rows, {9012: dict(valid=True, final_diff_digest=None)})
        self.assertEqual(report['entries'][-1]['decision'], 'uncertain')
        self.assertEqual(report['entries'][-1]['remediation'], 'escalate')

    def test_an_outsider_or_authorless_grant_confers_nothing(self):
        decided = {9012: dict(valid=True, final_diff_digest=None), 9014: dict(valid=True, final_diff_digest=None)}
        for who in (OUTSIDER, None):
            rows = self.records()
            rows[1]['author'] = who
            with self.subTest(author=who):
                entries = audit(self.template(), rows, decided)['entries']
                self.assertEqual([e['decision'] for e in entries], ['refused', 'uncertain'])
        self.assertEqual(g.audit(self.template(), self.records(), decided)['entries'], [])
        rows = self.records()
        rows[1]['author'] = 'Synthetic-Owner'
        self.assertEqual([e['decision'] for e in audit(self.template(), rows, decided)['entries']], ['granted', 'refused'])

    def test_record_authors_come_from_the_fleet_settings(self):
        fleet = json.loads((HERE / 'fixtures/check.json').read_text())['files']['docs/agents/fleet.md']
        self.assertEqual(g.record_authors(fleet), AUTHORS)
        for broken in (fleet.replace('| Record authors |', '| Record writers |'),
                       fleet.replace('`Synthetic-Owner`', '`synthetic owner`'),
                       fleet.replace('`Synthetic-Owner`', 'Synthetic-Owner'),
                       fleet.replace('`synthetic-factory[bot]`, `Synthetic-Owner`', '`synthetic-factory[bot]` `Synthetic-Owner`'),
                       fleet.replace('`Synthetic-Owner`', '`Synthetic-Owner`; extra'),
                       fleet.replace(', `Synthetic-Owner` |', ' | `Synthetic-Owner`'),
                       fleet.replace('`synthetic-factory[bot]`, `Synthetic-Owner`', 'none'),
                       fleet.replace('## GitHub identity', '## Elsewhere')):
            with self.subTest(fleet=broken[-80:]), self.assertRaises(ValueError):
                g.record_authors(broken)

    def test_missing_assessment_and_backwards_cutoff_do_not_advance(self):
        report = audit(self.template(), self.records(), {})
        self.assertFalse(report['complete'])
        self.assertEqual(g.protocol.audit_cursor(report), dict(created_at=10, comment=9010))
        template = self.template()
        template['end'] = dict(created_at=9, comment=9009)
        with self.assertRaises(ValueError):
            audit(template, self.records(), {})

    def test_persist_report_before_cursor_and_idempotent_replay(self):
        report = audit(self.template(), self.records(), {
            9012: dict(valid=False, final_diff_digest='d'*64), 9014: dict(valid=True, final_diff_digest=None)})
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp)/'cursor.json').write_text(json.dumps(report['start']))
            g.save_audit(tmp, report)
            self.assertEqual(json.loads((Path(tmp)/'cursor.json').read_text()), report['end'])
            saved = list((Path(tmp)/'reports').glob('*.json'))
            self.assertEqual(len(saved), 1)
            self.assertEqual(json.loads(saved[0].read_text()), report)
            g.save_audit(tmp, report)
            self.assertEqual(len(list((Path(tmp)/'reports').glob('*.json'))), 1)
            conflicting = copy.deepcopy(report)
            conflicting['entries'][0]['remediation'] = 'none'
            with self.assertRaises(ValueError):
                g.save_audit(tmp, conflicting)


    def test_audit_retains_later_uncertain_transport_and_lifecycle_events(self):
        rows = self.records()
        intent = json.loads(rows[0]['body'].split('\n')[1])
        transport = copy.deepcopy(EXAMPLES['transport'])
        transport.update(operation_key=intent['operation_key'], intent_id=intent['id'], created_at=13)
        rows.append(source_comment(transport, 9015))
        template = self.template()
        template['end'] = dict(created_at=13, comment=9015)
        report = audit(template, rows, {9012: dict(valid=True, final_diff_digest=None),
                                        9014: dict(valid=True, final_diff_digest=None),
                                        9015: dict(valid=None, final_diff_digest=None)})
        self.assertEqual(report['entries'][-1]['decision'], 'uncertain')
        self.assertEqual(report['entries'][-1]['remediation'], 'escalate')

    def test_a_later_refusal_does_not_erase_prior_transport_uncertainty(self):
        rows = self.records()
        intent = json.loads(rows[0]['body'].split('\n')[1])
        transport = copy.deepcopy(EXAMPLES['transport'])
        transport.update(operation_key=intent['operation_key'], intent_id=intent['id'], created_at=13)
        rows.append(source_comment(transport, 9015))
        completion = copy.deepcopy(EXAMPLES['completion'])
        completion.update(id='completion-2', operation_key=intent['operation_key'], intent_id=intent['id'],
                          state='refused', created_at=14)
        rows.append(source_comment(completion, 9016))
        template = self.template()
        template.update(start=dict(created_at=13, comment=9015), end=dict(created_at=14, comment=9016))
        report = audit(template, rows, {9016: dict(valid=True, final_diff_digest=None)})
        self.assertEqual(report['entries'][0]['decision'], 'uncertain')
        self.assertEqual(report['entries'][0]['remediation'], 'escalate')

    def test_revocation_is_audited_after_the_original_grant_cursor(self):
        rows = self.records()
        revoked = json.loads(rows[1]['body'].split('\n')[1])
        revoked.update(id='revocation-2', created_at=14, status='revoked', supersedes='grant-1')
        rows.append(source_comment(revoked, 9015))
        template = self.template()
        template.update(start=dict(created_at=12, comment=9014), end=dict(created_at=14, comment=9015))
        report = audit(template, rows, {9015: dict(valid=True, final_diff_digest=None)})
        self.assertEqual([entry['decision'] for entry in report['entries']], ['revoked'])
        self.assertEqual(report['entries'][0]['grant_id'], 'grant-1')

    def test_duplicate_ticket_revision_sequence_refuses_the_audit(self):
        rows = self.records()
        duplicate = json.loads(rows[0]['body'].split('\n')[1])
        duplicate.update(id='conflicting-sequence', head='f'*40)
        duplicate['operation_key'] = g.protocol.operation_key(duplicate)
        rows.append(source_comment(duplicate, 9017))
        with self.assertRaises(ValueError):
            audit(self.template(), rows, {})

    def test_corrupt_duplicate_cursor_keys_cannot_advance(self):
        report = self.template()
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp)/'cursor.json').write_text('{"created_at":999,"created_at":10,"comment":9010}')
            with self.assertRaises(ValueError):
                g.save_audit(tmp, report)
            self.assertEqual((Path(tmp)/'cursor.json').read_text(), '{"created_at":999,"created_at":10,"comment":9010}')

    def test_missing_cursor_and_failed_report_write_never_skip_history(self):
        report = self.template()
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                g.save_audit(tmp, report)
            self.assertFalse((Path(tmp)/'cursor.json').exists())
            (Path(tmp)/'cursor.json').write_text(json.dumps(report['start']))
            (Path(tmp)/'reports').mkdir(exist_ok=True)
            (Path(tmp)/'reports'/f"{report['id']}.json").mkdir()
            with self.assertRaises((OSError, ValueError)):
                g.save_audit(tmp, report)
            self.assertEqual(json.loads((Path(tmp)/'cursor.json').read_text()), report['start'])


PROTECTED_FLEET = (
    "# Fleet (synthetic protected-paths fixture)\n\n"
    "## Supporting edits\n\n"
    "1. **Its own rows in shared registries:** `tools/registry/paths.json`.\n\n"
    "## Protected paths\n\n"
    "A protected grant is the bot's exact grant comment plus a live 👍 reaction from the owner's login "
    "(with no edit to the comment after the reaction); nothing else counts.\n\n"
    "- `tools/egress-audit/allowed.json`\n\n"
    "## GitHub identity\n\n"
    "| Setting | Value |\n"
    "| --- | --- |\n"
    "| Record authors | `fleet-app[bot]`, `owner-one` |\n"
)


def reaction_comment(cid, body, *, author_type='Bot', login='fleet-app', created='2026-12-15T10:00:00Z',
                     edited=None, include_edited=True, nodes=(), has_next=False,
                     repository=None, subject=None, database_id=None, url=None, linked_tickets=None):
    row = {
        'id': cid,
        'createdAt': created,
        'author': {'__typename': author_type, 'login': login},
        'body': body,
        'reactions': {'pageInfo': {'hasNextPage': has_next, 'endCursor': 'c1' if has_next else None},
                      'nodes': list(nodes)},
    }
    if include_edited:
        row['lastEditedAt'] = edited
    if repository is not None:
        row['repository'] = repository
    if subject is not None:
        row['subject'] = copy.deepcopy(subject)
    if database_id is not None:
        row['databaseId'] = database_id
    if url is not None:
        row['url'] = url
    if linked_tickets is not None:
        row['linked_tickets'] = copy.deepcopy(linked_tickets)
    return row


def bound_reaction_comment(cid, body, *, repository='synthetic/ops', ticket=9001, pr=None,
                           database_id=9050, linked_tickets=None, **kwargs):
    if pr is not None:
        subject = {'kind': 'pull_request', 'number': pr}
        url = f'https://github.com/{repository}/pull/{pr}#issuecomment-{database_id}'
        if linked_tickets is None:
            linked_tickets = [{'repository': repository, 'number': ticket}]
    else:
        subject = {'kind': 'issue', 'number': ticket}
        url = f'https://github.com/{repository}/issues/{ticket}#issuecomment-{database_id}'
    return reaction_comment(cid, body, repository=repository, subject=subject, database_id=database_id,
                            url=url, linked_tickets=linked_tickets, **kwargs)


def rx(login='owner-one', content='THUMBS_UP', created='2026-12-15T10:01:00Z', user_type='User'):
    return {'content': content, 'createdAt': created, 'user': {'__typename': user_type, 'login': login}}


class ProtectedGrantProof(unittest.TestCase):
    def test_protected_comment_grant_cases_match_owned_paths_fixtures(self):
        path = 'tools/egress-audit/allowed.json'
        grant_body = f'**F4 supporting edit granted:** `{path}`.'
        cases = [
            ('owner_thumbs_up_passes', [path], [reaction_comment('IC_valid_1', grant_body, nodes=[rx()])], True, [path], []),
            ('edited_before_reaction_passes', [path],
             [reaction_comment('IC_edit_before_1', grant_body, edited='2026-12-15T10:00:30Z', nodes=[rx()])],
             True, [path], []),
            ('no_reaction_refused', [path], [reaction_comment('IC_no_rx_1', grant_body)], False, [], [path]),
            ('other_login_thumbs_up_refused', [path],
             [reaction_comment('IC_other_rx_1', grant_body, nodes=[
                 rx(login='stranger-two'),
                 rx(login='fleet-app', created='2026-12-15T10:01:05Z', user_type='Bot'),
                 rx(login='owner-one', created='2026-12-15T10:01:10Z', user_type='Bot'),
             ])], False, [], [path]),
            ('wrong_emoji_from_owner_refused', [path],
             [reaction_comment('IC_heart_1', grant_body, nodes=[rx(content='HEART')])], False, [], [path]),
            ('edited_after_reaction_refused', [path],
             [reaction_comment('IC_edit_after_1', grant_body, edited='2026-12-15T10:02:00Z', nodes=[rx()])],
             False, [], [path]),
            ('edited_same_second_as_reaction_refused', [path],
             [reaction_comment('IC_edit_same_1', grant_body, edited='2026-12-15T10:01:00Z', nodes=[rx()])],
             False, [], [path]),
            ('reaction_removed_before_check_refused', [path],
             [reaction_comment('IC_removed_1', grant_body, nodes=[])], False, [], [path]),
            ('deleted_and_reposted_comment_refused', [path], [
                reaction_comment('IC_earlier_1', f'Status note on `{path}` without a grant marker.',
                                 created='2026-12-15T09:50:00Z', nodes=[rx(created='2026-12-15T09:51:00Z')]),
                reaction_comment('IC_reposted_2', grant_body, created='2026-12-15T10:05:00Z'),
                reaction_comment('IC_reposted_predated_3', grant_body, created='2026-12-15T10:10:00Z',
                                 nodes=[rx(created='2026-12-15T10:01:00Z')]),
            ], False, [], [path]),
            ('outsider_author_with_owner_thumbs_up_refused', [path],
             [reaction_comment('IC_outsider_1', grant_body, author_type='User', login='stranger-two', nodes=[rx()])],
             False, [], [path]),
            ('owner_comment_without_thumbs_up_refused', [path],
             [reaction_comment('IC_owner_plain_1', grant_body, author_type='User', login='owner-one')],
             False, [], [path]),
            ('folder_grant_cannot_bypass_protected_path', [path, 'tools/egress-audit/other.py'],
             [reaction_comment('IC_folder_1', '**F4 supporting edit granted:** `tools/egress-audit/`.')],
             False, ['tools/egress-audit/other.py'], [path]),
            ('standalone_approval_protected_requires_thumbs_up', [path, 'notes/unprotected.md'],
             [reaction_comment('IC_standalone_1',
                               f'**Approved on its own by Owner, 2026-12-15:** widening.\n\n'
                               f'Owned paths: plus `{path}` and `notes/unprotected.md`')],
             False, ['notes/unprotected.md'], [path]),
            ('missing_edit_metadata_fails_closed', [path],
             [reaction_comment('IC_missing_meta_1', grant_body, include_edited=False, nodes=[rx()])],
             False, [], [path]),
            ('truncated_reactions_fail_closed', [path],
             [reaction_comment('IC_trunc_1', grant_body, nodes=[rx()], has_next=True)],
             False, [], [path]),
            ('owner_authored_f4_grant_with_owner_thumbs_up_refused', [path],
             [reaction_comment('IC_owner_f4_rx_1', grant_body, author_type='User', login='owner-one', nodes=[rx()])],
             False, [], [path]),
            ('reacted_standalone_approval_refused_for_protected_path', [path, 'notes/unprotected.md'], [
                reaction_comment('IC_standalone_bot_rx_1',
                                 f'**Approved on its own by Owner, 2026-12-15:** widening.\n\n'
                                 f'Owned paths: plus `{path}` and `notes/unprotected.md`', nodes=[rx()]),
                reaction_comment('IC_standalone_owner_rx_2',
                                 f'**Approved on its own by Owner, 2026-12-15:** widening.\n\n'
                                 f'Owned paths: plus `{path}`', author_type='User', login='owner-one', nodes=[rx()]),
            ], False, ['notes/unprotected.md'], [path]),
            ('reacted_folder_grant_does_not_admit_protected_child', [path, 'tools/egress-audit/other.py'],
             [reaction_comment('IC_folder_rx_1', '**F4 supporting edit granted:** `tools/egress-audit/`.', nodes=[rx()])],
             False, ['tools/egress-audit/other.py'], [path]),
        ]
        for name, files, comments, ok, admitted, refused in cases:
            with self.subTest(case=name):
                got = g.check_comment_grants(comments, 'example/project', PROTECTED_FLEET, files)
                self.assertEqual(got, {'ok': ok, 'admitted': admitted, 'refused': refused})

    def test_protected_contract_grant_requires_live_unedited_owner_thumbs_up(self):
        path = 'tools/egress-audit/allowed.json'

        def protected_fixture():
            args = fixture()
            args[0]['paths'][0]['path'] = path
            args[4]['purposes'][0]['path'] = path
            args[4]['ownership'][0]['path'] = path
            args[0]['material'] = g.material(args[4])
            args[0]['rule']['revision'] = args[0]['material']['rule_digest']
            args[3]['material'] = copy.deepcopy(args[0]['material'])
            args[3]['rule'] = copy.deepcopy(args[0]['rule'])
            args[6][0].update(path=path, resolved_path=path)
            args[5].update(material=copy.deepcopy(args[0]['material']), diff_digest=digest(args[6]),
                           paths=copy.deepcopy(args[0]['paths']))
            return args

        good_comment = bound_reaction_comment('IC_good', f'**F4 supporting edit granted:** `{path}`.', nodes=[rx()])
        self.assertEqual(
            g.check_grant(*protected_fixture(), fleet_md=PROTECTED_FLEET, grant_comment=good_comment),
            dict(purpose_current=True, diff_current=True, next='end', effects=[]),
        )
        edited_before = bound_reaction_comment('IC_before', f'**F4 supporting edit granted:** `{path}`.',
                                               edited='2026-12-15T10:00:30Z', nodes=[rx()])
        self.assertTrue(
            g.check_grant(*protected_fixture(), fleet_md=PROTECTED_FLEET, grant_comment=edited_before)['diff_current']
        )
        self.assertEqual(
            g.check_grant(*fixture(), fleet_md=PROTECTED_FLEET),
            dict(purpose_current=True, diff_current=True, next='end', effects=[]),
        )
        bad_comments = [
            ('missing_comment', None),
            ('no_reaction', bound_reaction_comment('IC_no', f'**F4 supporting edit granted:** `{path}`.')),
            ('other_login', bound_reaction_comment('IC_other', f'**F4 supporting edit granted:** `{path}`.',
                                                   nodes=[rx(login='stranger-two')])),
            ('edited_after', bound_reaction_comment('IC_after', f'**F4 supporting edit granted:** `{path}`.',
                                                    edited='2026-12-15T10:02:00Z', nodes=[rx()])),
            ('edited_same_second', bound_reaction_comment('IC_same', f'**F4 supporting edit granted:** `{path}`.',
                                                          edited='2026-12-15T10:01:00Z', nodes=[rx()])),
            ('reposted_predated', bound_reaction_comment('IC_repost', f'**F4 supporting edit granted:** `{path}`.',
                                                         created='2026-12-15T10:05:00Z', nodes=[rx()])),
            ('outsider_author', bound_reaction_comment('IC_out', f'**F4 supporting edit granted:** `{path}`.',
                                                       author_type='User', login='stranger-two', nodes=[rx()])),
            ('truncated_page', bound_reaction_comment('IC_trunc', f'**F4 supporting edit granted:** `{path}`.',
                                                      nodes=[rx()], has_next=True)),
            ('owner_authored_f4_with_rx', bound_reaction_comment('IC_owner_f4', f'**F4 supporting edit granted:** `{path}`.',
                                                                 author_type='User', login='owner-one', nodes=[rx()])),
            ('reacted_standalone_bot', bound_reaction_comment(
                'IC_standalone_rx',
                f'**Approved on its own by Owner, 2026-12-15:** widening.\n\nOwned paths: plus `{path}`',
                nodes=[rx()])),
            ('reacted_folder_grant', bound_reaction_comment('IC_folder_rx', '**F4 supporting edit granted:** `tools/egress-audit/`.',
                                                            nodes=[rx()])),
            ('wrong_path_f4_grant', bound_reaction_comment('IC_other_path', '**F4 supporting edit granted:** `notes/other.md`.',
                                                           nodes=[rx()])),
        ]
        for label, bad in bad_comments:
            with self.subTest(case=label):
                self.assertEqual(
                    g.check_grant(*protected_fixture(), fleet_md=PROTECTED_FLEET, grant_comment=bad),
                    dict(purpose_current=False, diff_current=False, next='end', effects=[]),
                )

    def test_on1_production_caller_fails_closed_on_protected_grant_without_reaction(self):
        on1_spec = importlib.util.spec_from_file_location('on1', HERE / 'on1.py')
        on1 = importlib.util.module_from_spec(on1_spec)
        on1_spec.loader.exec_module(on1)
        path = 'tools/egress-audit/allowed.json'

        def bundle_for(target_path):
            args = fixture()
            args[0]['paths'][0]['path'] = target_path
            args[4]['purposes'][0]['path'] = target_path
            args[4]['ownership'][0]['path'] = target_path
            args[0]['material'] = g.material(args[4])
            args[0]['rule']['revision'] = args[0]['material']['rule_digest']
            args[3]['material'] = copy.deepcopy(args[0]['material'])
            args[3]['rule'] = copy.deepcopy(args[0]['rule'])
            args[6][0].update(path=target_path, resolved_path=target_path)
            args[5].update(material=copy.deepcopy(args[0]['material']), diff_digest=digest(args[6]),
                           paths=copy.deepcopy(args[0]['paths']))
            keys = ('grant', 'envelope', 'intent', 'snapshot', 'sources', 'assessment', 'changes', 'history')
            return dict(zip(keys, args))

        prot = bundle_for(path)
        consumer = {'ticket': prot['grant']['ticket']}
        record = {'repository': prot['grant']['repository'], 'spec': prot['grant']['spec']}
        current = copy.deepcopy(prot['grant']['approval'])
        self.assertFalse(on1.grant_valid(prot, consumer, record, current))
        self.assertEqual(g.check_grant(**copy.deepcopy(prot)),
                         dict(purpose_current=False, diff_current=False, next='end', effects=[]))
        unprot = bundle_for('tests/refusal.py')
        self.assertFalse(on1.grant_valid(unprot, consumer, record, current))
        self.assertTrue(on1.grant_valid(unprot, consumer, record, current, PROTECTED_FLEET))
        with_valid_rx = dict(copy.deepcopy(prot), fleet_md=PROTECTED_FLEET,
                             grant_comment=bound_reaction_comment('IC_on1_ok', f'**F4 supporting edit granted:** `{path}`.',
                                                                  nodes=[rx()]))
        self.assertTrue(on1.grant_valid(with_valid_rx, consumer, record, current))
        with_owner_f4 = dict(copy.deepcopy(prot), fleet_md=PROTECTED_FLEET,
                             grant_comment=bound_reaction_comment('IC_on1_owner', f'**F4 supporting edit granted:** `{path}`.',
                                                                  author_type='User', login='owner-one', nodes=[rx()]))
        self.assertFalse(on1.grant_valid(with_owner_f4, consumer, record, current))

    def test_malformed_protected_paths_or_missing_owner_fails_closed(self):
        missing_section = (
            "# Fleet (incomplete policy without Protected paths)\n\n"
            "## GitHub identity\n\n"
            "| Setting | Value |\n"
            "| --- | --- |\n"
            "| Record authors | `fleet-app[bot]`, `owner-one` |\n"
        )
        none_with_indented = PROTECTED_FLEET.replace(
            '- `tools/egress-audit/allowed.json`', 'none\n\n  - `tools/egress-audit/allowed.json`')
        for label, bad_fleet in (
            ('missing_section', missing_section),
            ('empty', PROTECTED_FLEET.replace('- `tools/egress-audit/allowed.json`\n', '')),
            ('unbackticked', PROTECTED_FLEET.replace('- `tools/egress-audit/allowed.json`',
                                                     '- tools/egress-audit/allowed.json')),
            ('duplicate_section', PROTECTED_FLEET + '\n## Protected paths\n\n- `tools/other.json`\n'),
            ('none_mixed_with_path', PROTECTED_FLEET.replace('- `tools/egress-audit/allowed.json`\n',
                                                             '- `tools/egress-audit/allowed.json`\n- none\n')),
            ('duplicate_none', missing_section + '\n## Protected paths\n\n- none\n- none\n'),
            ('qualified_none', missing_section + '\n## Protected paths\n\n- none (except tools/egress-audit/allowed.json)\n'),
            ('none_with_indented_bullet', none_with_indented),
            ('bare_none_then_indented_bullet', missing_section + '\n## Protected paths\n\nnone\n\n  - `tools/egress-audit/allowed.json`\n'),
            ('none_with_prose', PROTECTED_FLEET.replace('- `tools/egress-audit/allowed.json`', 'none')),
            ('indented_bullet_alone', PROTECTED_FLEET.replace('- `tools/egress-audit/allowed.json`', '  - `tools/egress-audit/allowed.json`')),
            ('valid_plus_indented_bullet', PROTECTED_FLEET.replace(
                '- `tools/egress-audit/allowed.json`', '- `tools/other.json`\n  - `tools/egress-audit/allowed.json`')),
            ('star_bullet_mixed_with_none', missing_section + '\n## Protected paths\n\nnone\n* `tools/egress-audit/allowed.json`\n'),
        ):
            with self.subTest(case=label, catches=f'{label} malformed protected policy accepted'), self.assertRaises(ValueError):
                g.protected_paths(bad_fleet)
        for label, explicit_none in (
            ('bare_none', missing_section + '\n## Protected paths\n\nnone\n'),
            ('bullet_none', missing_section + '\n## Protected paths\n\n- none\n'),
            ('backtick_none', missing_section + '\n## Protected paths\n\n- `none`\n'),
        ):
            with self.subTest(case=label):
                self.assertEqual(g.protected_paths(explicit_none), [])
        bot_only = PROTECTED_FLEET.replace('`fleet-app[bot]`, `owner-one`', '`fleet-app[bot]`')
        with self.assertRaises(ValueError):
            g.owner_login(bot_only)
        comment = reaction_comment('IC_valid_1', '**F4 supporting edit granted:** `tools/egress-audit/allowed.json`.',
                                   nodes=[rx()])
        self.assertEqual(
            g.check_comment_grants([comment], 'example/project', bot_only, ['tools/egress-audit/allowed.json']),
            {'ok': False, 'admitted': [], 'refused': ['tools/egress-audit/allowed.json']},
        )
        no_rx_comment = reaction_comment('IC_no_rx', '**F4 supporting edit granted:** `tools/egress-audit/allowed.json`.')
        with self.assertRaises(ValueError):
            g.check_comment_grants([no_rx_comment], 'example/project', missing_section, ['tools/egress-audit/allowed.json'])
        with self.assertRaises(ValueError):
            g.check_comment_grants([no_rx_comment], 'example/project', none_with_indented, ['tools/egress-audit/allowed.json'])
        explicit_none_fleet = missing_section + '\n## Protected paths\n\nnone\n'
        self.assertEqual(
            g.check_comment_grants([no_rx_comment], 'example/project', explicit_none_fleet, ['tools/egress-audit/allowed.json']),
            {'ok': True, 'admitted': ['tools/egress-audit/allowed.json'], 'refused': []},
        )
        self.assertEqual(
            g.check_grant(*fixture(), fleet_md=missing_section),
            dict(purpose_current=False, diff_current=False, next='end', effects=[]),
        )
        self.assertEqual(
            g.check_grant(*fixture(), fleet_md=none_with_indented),
            dict(purpose_current=False, diff_current=False, next='end', effects=[]),
        )
        self.assertEqual(
            g.check_grant(*fixture(), protected=[]),
            dict(purpose_current=False, diff_current=False, next='end', effects=[]),
        )
        self.assertEqual(
            g.check_grant(*fixture(), fleet_md=explicit_none_fleet),
            dict(purpose_current=True, diff_current=True, next='end', effects=[]),
        )

    def test_protected_grant_rejects_excluded_or_ambiguous_text(self):
        path = 'tools/egress-audit/allowed.json'

        def protected_fixture():
            args = fixture()
            args[0]['paths'][0]['path'] = path
            args[4]['purposes'][0]['path'] = path
            args[4]['ownership'][0]['path'] = path
            args[0]['material'] = g.material(args[4])
            args[0]['rule']['revision'] = args[0]['material']['rule_digest']
            args[3]['material'] = copy.deepcopy(args[0]['material'])
            args[3]['rule'] = copy.deepcopy(args[0]['rule'])
            args[6][0].update(path=path, resolved_path=path)
            args[5].update(material=copy.deepcopy(args[0]['material']), diff_digest=digest(args[6]),
                           paths=copy.deepcopy(args[0]['paths']))
            return args

        refused_bodies = [
            ('excluded-second-paragraph', f'**F4 supporting edit granted:** `notes/ok.md`.\n\nExcluded: `{path}`.'),
            ('excluded-same-line-parens', f'**F4 supporting edit granted:** `notes/ok.md` (excluding `{path}`).'),
            ('negated-same-line', f'**F4 supporting edit granted:** `notes/ok.md`, not `{path}`.'),
            ('excluded-second-sentence', f'**F4 supporting edit granted:** `notes/ok.md`. Excluded: `{path}`.'),
            ('unrelated-second-paragraph', f'**F4 supporting edit granted:** `notes/ok.md`.\n\nNote: `{path}` stays protected.'),
            ('next-line-excluded', f'**F4 supporting edit granted:** `notes/ok.md`.\nExcluded: `{path}`.'),
            ('bullet-with-excluded-note', f'**F4 supporting edits granted:**\n- `notes/ok.md`\n- `{path}` (excluded)'),
            ('contradicted-in-body', f'**F4 supporting edit granted:** `{path}`.\n\nExcluded: `{path}`.'),
            ('revoked-in-body', f'**F4 supporting edit granted:** `{path}`.\n\nRevoked.'),
            ('blockquoted-marker', f'> **F4 supporting edit granted:** `{path}`.'),
            ('fenced-marker', f'```\n**F4 supporting edit granted:** `{path}`.\n```'),
            ('mid-sentence-marker', f'Do not treat as F4 supporting edit granted: `{path}`.'),
            ('other-repo-declaration', f'**F4 supporting edit granted:** `{path}` in `example/other`.'),
            ('multi-repo-ambiguous', f'**F4 supporting edits granted:** `notes/ok.md` in `example/project`, `{path}` in `example/other`.'),
            ('header-paren-exclusion', f'**F4 supporting edit granted (excluding `{path}`):** `{path}`.'),
            ('header-paren-revoked', f'**F4 supporting edit granted (revoked):** `{path}`.'),
            ('header-paren-note', f'**F4 supporting edit granted (notes only):** `{path}`.'),
            ('header-unbalanced-bold', f'**F4 supporting edit granted: `{path}`.'),
            ('header-code-indented', f'    **F4 supporting edit granted:** `{path}`.'),
            ('header-dangling-and', f'**F4 supporting edits granted:** and\n- `{path}`'),
            ('bullet-code-indented', f'**F4 supporting edits granted:**\n    - `{path}`'),
        ]
        for label, body in refused_bodies:
            comment = reaction_comment(f'IC_r1_{label}', body, nodes=[rx()])
            bound_comment = bound_reaction_comment(f'IC_r1_{label}', body, nodes=[rx()])
            with self.subTest(reader='comment', case=label, catches=f'{label} bypasses canonical protected F4 guard'):
                self.assertEqual(
                    g.check_comment_grants([comment], 'example/project', PROTECTED_FLEET, [path]),
                    {'ok': False, 'admitted': [], 'refused': [path]},
                )
            with self.subTest(reader='grant', case=label, catches=f'{label} bypasses canonical protected F4 guard'):
                self.assertEqual(
                    g.check_grant(*protected_fixture(), fleet_md=PROTECTED_FLEET, grant_comment=bound_comment),
                    dict(purpose_current=False, diff_current=False, next='end', effects=[]),
                )

        admitted_bodies = [
            ('positive-multi-path', f'**F4 supporting edits granted:** `notes/ok.md`, `{path}`.',
             f'**F4 supporting edits granted:** `notes/ok.md`, `{path}`.'),
            ('positive-bullets', f'**F4 supporting edits granted:**\n- `notes/ok.md`\n- `{path}`',
             f'**F4 supporting edits granted:**\n- `notes/ok.md`\n- `{path}`'),
            ('positive-repo-with-why', f'**F4 supporting edit granted:** `{path}` in `example/project`.\n\nWhy: synthetic allowlist update.',
             f'**F4 supporting edit granted:** `{path}` in `synthetic/ops`.\n\nWhy: synthetic allowlist update.'),
            ('positive-bold-before-colon', f'**F4 supporting edit granted**: `{path}`.',
             f'**F4 supporting edit granted**: `{path}`.'),
            ('positive-plain-marker', f'F4 supporting edit granted: `{path}`.',
             f'F4 supporting edit granted: `{path}`.'),
        ]
        for label, comment_body, grant_body in admitted_bodies:
            with self.subTest(reader='comment-ok', case=label):
                comment = reaction_comment(f'IC_ok_c_{label}', comment_body, nodes=[rx()])
                self.assertEqual(
                    g.check_comment_grants([comment], 'example/project', PROTECTED_FLEET, [path]),
                    {'ok': True, 'admitted': [path], 'refused': []},
                )
            with self.subTest(reader='grant-ok', case=label):
                comment = bound_reaction_comment(f'IC_ok_g_{label}', grant_body, nodes=[rx()])
                self.assertEqual(
                    g.check_grant(*protected_fixture(), fleet_md=PROTECTED_FLEET, grant_comment=comment),
                    dict(purpose_current=True, diff_current=True, next='end', effects=[]),
                )

    def test_protected_grant_requires_bound_comment_and_live_graphql_evidence(self):
        path = 'tools/egress-audit/allowed.json'

        def protected_fixture(evidence_url=None):
            args = fixture()
            args[0]['paths'][0]['path'] = path
            args[4]['purposes'][0]['path'] = path
            args[4]['ownership'][0]['path'] = path
            if evidence_url is not None:
                ev = dict(evidence_class='fixture', source=evidence_url, value='synthetic protected grant comment')
                args[4]['evidence'] = [ev]
                args[0]['evidence'] = [dict(evidence_class='fixture', source=evidence_url, digest=digest(ev['value']))]
            args[0]['material'] = g.material(args[4])
            args[0]['rule']['revision'] = args[0]['material']['rule_digest']
            args[3]['material'] = copy.deepcopy(args[0]['material'])
            args[3]['rule'] = copy.deepcopy(args[0]['rule'])
            args[6][0].update(path=path, resolved_path=path)
            args[5].update(material=copy.deepcopy(args[0]['material']), diff_digest=digest(args[6]),
                           paths=copy.deepcopy(args[0]['paths']))
            return args

        body = f'**F4 supporting edit granted:** `{path}`.'
        refused_bindings = [
            ('unbound_missing_container', reaction_comment('IC_unbound', body, nodes=[rx()]), None),
            ('wrong_repository', bound_reaction_comment('IC_repo', body, repository='other/repo', nodes=[rx()]), None),
            ('wrong_ticket', bound_reaction_comment('IC_ticket', body, ticket=9999, nodes=[rx()]), None),
            ('pr_missing_linked_tickets', reaction_comment(
                'IC_pr_no_link', body, repository='synthetic/ops', subject={'kind': 'pull_request', 'number': 77},
                database_id=9050, url='https://github.com/synthetic/ops/pull/77#issuecomment-9050', nodes=[rx()]), None),
            ('pr_linked_other_ticket', bound_reaction_comment(
                'IC_pr_other', body, pr=77, linked_tickets=[{'repository': 'synthetic/ops', 'number': 9999}],
                nodes=[rx()]), None),
            ('url_mismatches_subject', reaction_comment(
                'IC_url_bad', body, repository='synthetic/ops', subject={'kind': 'issue', 'number': 9001},
                database_id=9050, url='https://github.com/synthetic/ops/issues/9999#issuecomment-9050', nodes=[rx()]), None),
            ('url_mismatches_database_id', reaction_comment(
                'IC_dbid_bad', body, repository='synthetic/ops', subject={'kind': 'issue', 'number': 9001},
                database_id=9050, url='https://github.com/synthetic/ops/issues/9001#issuecomment-9051', nodes=[rx()]), None),
            ('evidence_ref_mismatch', bound_reaction_comment('IC_ev_bad', body, database_id=9050, nodes=[rx()]),
             'https://github.com/synthetic/ops/issues/9001#issuecomment-9051'),
        ]
        for label, bad_comment, ev_url in refused_bindings:
            with self.subTest(case=label, catches=f'{label} admits protected grant without verified container binding'):
                self.assertEqual(
                    g.check_grant(*protected_fixture(ev_url), fleet_md=PROTECTED_FLEET, grant_comment=bad_comment),
                    dict(purpose_current=False, diff_current=False, next='end', effects=[]),
                )

        pr_comment = bound_reaction_comment('IC_pr_ok', body, pr=77, database_id=9055, nodes=[rx()])
        self.assertEqual(
            g.check_grant(*protected_fixture('https://github.com/synthetic/ops/pull/77#issuecomment-9055'),
                          fleet_md=PROTECTED_FLEET, grant_comment=pr_comment),
            dict(purpose_current=True, diff_current=True, next='end', effects=[]),
        )

        issue_url = 'https://github.com/synthetic/ops/issues/9001#issuecomment-9050'
        pr_url = 'https://github.com/synthetic/ops/pull/77#issuecomment-9055'
        state = {'fleet_md': PROTECTED_FLEET, 'fail_rx': False, 'issue_nodes': [
            {
                'id': 'IC_live_9050', 'databaseId': 9050, 'url': issue_url,
                'createdAt': '2026-12-15T10:00:00Z', 'lastEditedAt': None,
                'author': {'__typename': 'Bot', 'login': 'fleet-app'}, 'body': body,
                'reactions': {'pageInfo': {'hasNextPage': True, 'endCursor': 'rx-1'},
                              'nodes': [rx(login='stranger-two')]},
            }
        ], 'pr_closing': [{'number': 9001, 'repository': {'nameWithOwner': 'synthetic/ops'}}], 'pr_nodes': [
            {
                'id': 'IC_live_9055', 'databaseId': 9055, 'url': pr_url,
                'createdAt': '2026-12-15T10:00:00Z', 'lastEditedAt': None,
                'author': {'__typename': 'Bot', 'login': 'fleet-app'}, 'body': body,
                'reactions': {'pageInfo': {'hasNextPage': False, 'endCursor': None}, 'nodes': [rx()]},
            }
        ]}

        def fake_graphql(query, variables):
            if 'object(expression:' in query:
                return {'repository': {'object': {'text': state['fleet_md']}}}
            if 'issue(number:' in query:
                if variables.get('number') != 9001:
                    return {'repository': {'issue': None}}
                return {'repository': {'issue': {'number': 9001, 'comments': {
                    'pageInfo': {'hasNextPage': False, 'endCursor': None}, 'nodes': copy.deepcopy(state['issue_nodes'])}}}}
            if 'pullRequest(number:' in query:
                pr_body = state.get('pr_body')
                if pr_body is None:
                    pr_body = 'Closes #9001' if state['pr_closing'] and state['pr_closing'][0]['number'] == 9001 else 'Closes #8888'
                return {'repository': {'pullRequest': {
                    'number': 77, 'body': pr_body,
                    'closingIssuesReferences': {'nodes': copy.deepcopy(state['pr_closing'])},
                    'comments': {'pageInfo': {'hasNextPage': False, 'endCursor': None},
                                 'nodes': copy.deepcopy(state['pr_nodes'])},
                }}}
            if 'node(id:' in query:
                if state['fail_rx']:
                    raise ValueError('simulated reaction page read failure')
                return {'node': {'reactions': {'pageInfo': {'hasNextPage': False, 'endCursor': None},
                                               'nodes': [rx()]}}}
            raise ValueError('unexpected query')

        args = protected_fixture(issue_url)
        before = copy.deepcopy(args)
        state['fail_rx'] = True
        self.assertEqual(
            g.check_grant_live(*args, graphql=fake_graphql),
            dict(purpose_current=False, diff_current=False, next='end', effects=[]),
        )
        self.assertEqual(args, before)
        state['fail_rx'] = False
        self.assertEqual(
            g.check_grant_live(*args, graphql=fake_graphql),
            dict(purpose_current=True, diff_current=True, next='end', effects=[]),
        )
        self.assertEqual(
            g.check_grant_live(*protected_fixture(pr_url), graphql=fake_graphql),
            dict(purpose_current=True, diff_current=True, next='end', effects=[]),
        )
        self.assertEqual(
            g.check_grant_live(*protected_fixture('https://github.com/synthetic/ops/issues/9001#issuecomment-9999'),
                               graphql=fake_graphql),
            dict(purpose_current=False, diff_current=False, next='end', effects=[]),
        )
        state['pr_closing'] = [{'number': 8888, 'repository': {'nameWithOwner': 'synthetic/ops'}}]
        self.assertEqual(
            g.check_grant_live(*protected_fixture(pr_url), graphql=fake_graphql),
            dict(purpose_current=False, diff_current=False, next='end', effects=[]),
        )
        for label, bad_pr_body in (
            ('negated-part-of-prose', 'Part of #8888. This is not part of #9001.'),
            ('blockquoted-part-of', 'Part of #8888\n\n> Part of #9001'),
            ('fenced-part-of', 'Part of #8888\n\n```\nPart of #9001\n```'),
            ('indented-code-part-of', 'Part of #8888\n\n    Part of #9001'),
            ('example-section-part-of', 'Part of #8888\n\n## Example\nPart of #9001'),
            ('unverified-closes-prose', 'Part of #8888\n\nCloses #9001'),
            ('contradicted-standalone-part-of', 'Part of #9001\n\n## Summary\nThis is not part of #9001.'),
            ('hidden-html-comment-multiline', 'Part of #8888\n\n<!--\nExample:\nPart of #9001\n-->'),
            ('heading-multiline-html-comment-example', 'Part of #8888\n\n## Example <!-- template note\nstill comment\n-->\nPart of #9001'),
            ('between-comments-heading-multiline-example', 'Part of #8888\n\n<!-- c1 --> ## Example <!-- template note\n-->\nPart of #9001'),
            ('after-close-heading-multiline-example', 'Part of #8888\n\n<!-- c1\nend --> ## Example <!-- template note\n-->\nPart of #9001'),
            ('prose-prefix-multiline-html-comment', 'Part of #8888\n\nTemplate note: <!-- comment\n-->\nPart of #9001'),
            ('hidden-html-comment-single-line', 'Part of #8888\n\n<!-- Part of #9001 -->'),
            ('ambiguous-html-comment-inline-prefix', 'Part of #8888\n\n<!-- example --> Part of #9001'),
            ('ambiguous-html-comment-inline-suffix', 'Part of #8888\n\nPart of #9001 <!-- example -->'),
            ('ambiguous-html-comment-unclosed', 'Part of #8888\n\n<!-- unclosed template\nPart of #9001'),
            ('ambiguous-html-comment-unclosed-after-decl', 'Part of #9001\n\n<!-- unclosed comment'),
            ('ambiguous-html-comment-nested', 'Part of #8888\n\n<!-- outer <!-- inner -->\nPart of #9001\n-->'),
            ('ambiguous-html-comment-stray-close', 'Part of #8888\n\n-->\nPart of #9001'),
            ('ambiguous-html-comment-abrupt', 'Part of #8888\n\n<!-->\nPart of #9001'),
            ('hidden-html-details-block', 'Part of #8888\n\n<details><summary>Template</summary>\n\nPart of #9001\n\n</details>'),
            ('hidden-html-div-block', 'Part of #8888\n\n<div hidden>\n\nPart of #9001\n\n</div>'),
            ('nested-four-backtick-fence', 'Part of #8888\n\n````\n```\nPart of #9001\n````'),
            ('mismatched-tilde-in-backtick-fence', 'Part of #8888\n\n```\n~~~\nPart of #9001\n```'),
            ('unclosed-fence-after-decl', 'Part of #9001\n\n```\nunclosed'),
            ('h3-section-part-of', 'Part of #8888\n\n### Example\nPart of #9001'),
            ('setext-section-part-of', 'Part of #8888\n\nExample\n-------\nPart of #9001'),
            ('setext-underline-on-part-of', 'Part of #9001\n-------'),
            ('lazy-blockquote-part-of', 'Part of #8888\n\n> Example quote\nPart of #9001'),
            ('prose-continuation-part-of', 'Part of #8888\n\nTemplate example:\nPart of #9001'),
            ('loose-list-continuation-part-of', 'Part of #8888\n\n- Template item:\n\n  Part of #9001'),
        ):
            state['pr_body'] = bad_pr_body
            with self.subTest(case=label, catches=f'{label} falsely links PR to target ticket'):
                self.assertEqual(
                    g.check_grant_live(*protected_fixture(pr_url), graphql=fake_graphql),
                    dict(purpose_current=False, diff_current=False, next='end', effects=[]),
                )
        state['pr_closing'] = []
        for label, good_pr_body in (
            ('standalone-part-of-short', 'Part of #9001\n\n## Summary\nCompanion PR.'),
            ('standalone-part-of-qualified', 'Part of synthetic/ops#9001\n\n## Summary\nCompanion PR.'),
            ('standalone-part-of-after-closed-template-comment',
             '<!-- Fill in ticket link below -->\nPart of #9001\n\n## Summary\nCompanion PR.'),
            ('standalone-part-of-after-multiline-template-comment',
             '  <!-- Fill in\nticket link below -->\nPart of #9001\n\n## Summary\nCompanion PR.'),
            ('standalone-part-of-with-html-after-summary',
             'Part of #9001\n\n## Summary\n<details><summary>Logs</summary>ok</details>'),
        ):
            state['pr_body'] = good_pr_body
            with self.subTest(case=label, catches=f'{label} valid standalone Part of declaration wrongly refused'):
                self.assertEqual(
                    g.check_grant_live(*protected_fixture(pr_url), graphql=fake_graphql),
                    dict(purpose_current=True, diff_current=True, next='end', effects=[]),
                )
        state['pr_body'] = None
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            payloads = {
                'policy': {'data': {'repository': {'object': {'text': PROTECTED_FLEET}}}},
                'issue': {'data': {'repository': {'issue': {'number': 9001, 'comments': {
                    'pageInfo': {'hasNextPage': False, 'endCursor': None},
                    'nodes': [{
                        'id': 'IC_gh_9050', 'databaseId': 9050, 'url': issue_url,
                        'createdAt': '2026-12-15T10:00:00Z', 'lastEditedAt': None,
                        'author': {'__typename': 'Bot', 'login': 'fleet-app'}, 'body': body,
                        'reactions': {'pageInfo': {'hasNextPage': False, 'endCursor': None}, 'nodes': [rx()]},
                    }],
                }}}}},
            }
            (tmp / 'payloads.json').write_text(json.dumps(payloads))
            fake_gh = tmp / 'gh'
            fake_gh.write_text(
                '#!/usr/bin/env python3\nimport json, os, sys\n'
                'p = json.load(open(os.environ["FAKE_GRANTS_GH"]))\n'
                'fields = dict(a.split("=", 1) for a in sys.argv[3:] if "=" in a)\n'
                'q = fields["query"]\n'
                'print(json.dumps(p["policy"] if "object(expression:" in q else p["issue"]))\n'
            )
            fake_gh.chmod(0o755)
            old_path, old_env = os.environ['PATH'], os.environ.get('FAKE_GRANTS_GH')
            os.environ['PATH'] = f'{tmp}{os.pathsep}{old_path}'
            os.environ['FAKE_GRANTS_GH'] = str(tmp / 'payloads.json')
            try:
                self.assertEqual(
                    g.check_grant_live(*protected_fixture(issue_url)),
                    dict(purpose_current=True, diff_current=True, next='end', effects=[]),
                )
            finally:
                os.environ['PATH'] = old_path
                if old_env is None:
                    os.environ.pop('FAKE_GRANTS_GH', None)
                else:
                    os.environ['FAKE_GRANTS_GH'] = old_env

    def test_check_grant_requires_policy_instead_of_single_default_path(self):
        self.assertEqual(
            g.check_grant(*fixture()),
            dict(purpose_current=False, diff_current=False, next='end', effects=[]),
        )

    def test_repository_fleet_md_declares_protected_paths_and_enforces_owner_reaction(self):
        fleet_md = (HERE.parents[2] / 'docs/agents/fleet.md').read_text(encoding='utf-8')
        path = 'tools/egress-audit/allowed.json'
        with self.subTest(
            case='protected-paths-list',
            catches='catches: WizSkills docs/agents/fleet.md omitting ## Protected paths or tools/egress-audit/allowed.json, causing all protected grants in WizSkills to fail closed',
        ):
            try:
                paths = g.protected_paths(fleet_md)
            except ValueError as exc:
                self.fail(f'docs/agents/fleet.md rejected by protected_paths(): {exc}')
            self.assertEqual(paths, [path])
        owner = g.owner_login(fleet_md)
        bots = sorted(g.bot_authors(fleet_md))
        self.assertTrue(owner)
        self.assertTrue(bots)
        bot_login = bots[0].removesuffix('[bot]')
        body = f'**F4 supporting edit granted:** `{path}`.'
        with self.subTest(
            case='refuses-bot-grant-without-owner-reaction',
            catches='catches: WizSkills docs/agents/fleet.md admitting a protected-path grant without the owner thumbs-up reaction',
        ):
            no_rx = reaction_comment('IC_repo_no_rx', body, login=bot_login)
            try:
                res = g.check_comment_grants([no_rx], 'openwizdev/WizSkills', fleet_md, [path])
            except ValueError as exc:
                self.fail(f'docs/agents/fleet.md rejected by check_comment_grants(): {exc}')
            self.assertEqual(res, {'ok': False, 'admitted': [], 'refused': [path]})
        with self.subTest(
            case='refuses-outsider-reaction-edited-comment-and-owner-comment',
            catches='catches: WizSkills docs/agents/fleet.md accepting outsider reactions, post-reaction edits, or non-bot grant comments for protected paths',
        ):
            outsider_rx = reaction_comment('IC_repo_out', body, login=bot_login, nodes=[rx(login='outsider')])
            edited_after = reaction_comment(
                'IC_repo_edit', body, login=bot_login,
                edited='2026-12-15T10:02:00Z', nodes=[rx(login=owner, created='2026-12-15T10:01:00Z')],
            )
            owner_authored = reaction_comment(
                'IC_repo_owner', body, author_type='User', login=owner, nodes=[rx(login=owner)],
            )
            for comment in (outsider_rx, edited_after, owner_authored):
                try:
                    res = g.check_comment_grants([comment], 'openwizdev/WizSkills', fleet_md, [path])
                except ValueError as exc:
                    self.fail(f'docs/agents/fleet.md rejected by check_comment_grants(): {exc}')
                self.assertEqual(res, {'ok': False, 'admitted': [], 'refused': [path]})
        with self.subTest(
            case='admits-bot-grant-with-live-owner-reaction-and-preserves-unprotected-grants',
            catches='catches: WizSkills docs/agents/fleet.md refusing a valid bot grant with live owner thumbs-up or breaking unprotected path grants',
        ):
            valid_rx = reaction_comment('IC_repo_ok', body, login=bot_login, nodes=[rx(login=owner)])
            try:
                res_ok = g.check_comment_grants([valid_rx], 'openwizdev/WizSkills', fleet_md, [path])
                unprotected = reaction_comment(
                    'IC_repo_unprot', '**F4 supporting edit granted:** `notes/ok.md`.', login=bot_login,
                )
                res_unprot = g.check_comment_grants([unprotected], 'openwizdev/WizSkills', fleet_md, ['notes/ok.md'])
            except ValueError as exc:
                self.fail(f'docs/agents/fleet.md rejected by check_comment_grants(): {exc}')
            self.assertEqual(res_ok, {'ok': True, 'admitted': [path], 'refused': []})
            self.assertEqual(res_unprot, {'ok': True, 'admitted': ['notes/ok.md'], 'refused': []})


if __name__ == '__main__':
    unittest.main()
