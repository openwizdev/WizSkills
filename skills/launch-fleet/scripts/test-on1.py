import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
import unittest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('on1', HERE / 'on1.py')
on1 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(on1)
spec = importlib.util.spec_from_file_location('test_grants', HERE / 'test-grants.py')
test_grants = importlib.util.module_from_spec(spec)
spec.loader.exec_module(test_grants)
EXAMPLES = json.loads((HERE.parent / 'test/ops-protocol/examples.json').read_text())
RULE_TEXT = 'Synthetic ON1 standing rule v1: consumers of merged contract changes, unchanged scope.'
DELTA = '+synthetic additive field `colour` in contracts/synthetic.v1.md'
EVIDENCE = dict(evidence_class='fixture', source='fixture:ops-on1/synthetic', value='synthetic ON1 application read')


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()).hexdigest()


def key(intent):
    fields = ('repository', 'spec', 'ticket', 'subject', 'approval', 'action',
              'destination', 'assignment', 'prior_verdict', 'head', 'sequence')
    raw = json.dumps({k: intent[k] for k in fields}, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    return hashlib.sha256(b'openwiz.ops-operation.v1\n' + raw.encode()).hexdigest()


def fixture():
    ex = copy.deepcopy(EXAMPLES)
    record, snap, intent, grant = ex['on1'], ex['snapshot'], ex['intent'], ex['grant']
    approval = copy.deepcopy(record['approval'])
    rule = dict(name='on1', revision=digest(RULE_TEXT), comment=9004)
    intent.update(action='hold_release', destination='ops', assignment='ops-span-1', head=None,
                  rule=copy.deepcopy(rule), id='intent-release-1')
    intent['operation_key'] = key(intent)
    bundle = dict(zip(('grant', 'envelope', 'intent', 'snapshot', 'sources', 'assessment', 'changes', 'history'),
                      test_grants.fixture()))
    grant = bundle['grant']
    history = [dict(id=9009, kind='contract', created_at=20)]
    consumer_src = dict(ticket=9001, approval=copy.deepcopy(approval), scope='Synthetic widget page, unchanged.',
                        paths=['src/page/'], grants=[bundle], relies=['contracts/synthetic.v1.md'],
                        links=['#8999 real'])
    change = dict(commit='7' * 40, path='contracts/synthetic.v1.md', previous_path='contracts/old-synthetic.v1.md',
                  producer_ticket=8999, consumer_tickets=[9001])
    sources = dict(
        producer=dict(ticket=8999, approval=copy.deepcopy(approval), merge='7' * 40, merged=True, delta=DELTA),
        consumers=[consumer_src],
        cutoff=dict(start='6' * 40, end='7' * 40, complete=True, changes=[change]),
        hold=dict(comment=9009, kind='contract', complete=True, history=history),
        revision=dict(comment=9011, created_at=30, approval=copy.deepcopy(approval),
                      fingerprint_now=approval['fingerprint'], table_complete=True, relies_ok=True, links_ok=True),
        rule=RULE_TEXT,
        labels=dict(held=True, ready=False, events=[dict(name='held', action='added', created_at=19)]),
        claims=[], evidence=[copy.deepcopy(EVIDENCE)], fleet_md=test_grants.PROTECTED_FLEET)
    consumer = dict(ticket=9001, approval=copy.deepcopy(approval), scope_digest=digest(consumer_src['scope']),
                    paths_digest=digest(consumer_src['paths']), grants=[grant['grant_id']],
                    relies_digest=digest(consumer_src['relies']), links_digest=digest(consumer_src['links']))
    producer = dict(ticket=8999, approval=copy.deepcopy(approval), merge='7' * 40, delta_digest=digest(DELTA))
    record.update(operation_key=intent['operation_key'], rule=copy.deepcopy(rule), producer=producer,
                  consumers=[consumer], hold=dict(record['hold'], history_digest=digest(history)),
                  cutoff=dict(record['cutoff'], changes=[change]),
                  evidence=[dict(evidence_class=EVIDENCE['evidence_class'], source=EVIDENCE['source'],
                                 digest=digest(EVIDENCE['value']))])
    record['verification']['before_digest'] = digest(sources)
    snap.update(rule=copy.deepcopy(rule), intents=[intent], holds=[9009], gates=[], cutoff='7' * 40,
                history_digest=digest(history), consumers=[copy.deepcopy(consumer)],
                cutoff_changes=[copy.deepcopy(change)], producer=copy.deepcopy(producer), head=None)
    return record, snap, sources


def never(*_):
    raise AssertionError('the release effect ran')


def run(change=None):
    record, snap, sources = fixture()
    if change:
        change(record, snap, sources)
        if not getattr(change, 'sealed', False):
            record['verification']['before_digest'] = digest(sources)
    return on1.check_on1(record, snap, sources, never)


def sealed(change):
    change.sealed = True
    return change


def grant_of(sources):
    return sources['consumers'][0]['grants'][0]


def grant_other_repository(record, snap, sources):
    grant_of(sources)['grant']['repository'] = 'synthetic/elsewhere'


def unrelated_grant(record, snap, sources):
    bundle = grant_of(sources)
    for value in [bundle['grant'], bundle['envelope'], bundle['intent'], bundle['snapshot']] + bundle['snapshot']['intents']:
        value['repository'] = 'synthetic/elsewhere'


def stale_grant_material(record, snap, sources):
    bundle = grant_of(sources)
    for value in (bundle['grant'], bundle['snapshot']):
        value['material']['evidence_digest'] = 'e' * 64


def ended_grant(record, snap, sources):
    bundle = grant_of(sources)
    bundle['history'].append(dict(copy.deepcopy(bundle['grant']), id='grant-1-revoked', status='revoked'))


def manual_history_kind(record, snap, sources):
    sources['hold']['history'][0]['kind'] = 'manual'
    record['hold']['history_digest'] = snap['history_digest'] = digest(sources['hold']['history'])


def duplicate_history(record, snap, sources):
    sources['hold']['history'].insert(0, dict(id=9009, kind='contract', created_at=18))
    record['hold']['history_digest'] = snap['history_digest'] = digest(sources['hold']['history'])


def forged_evidence(record, snap, sources):
    record['evidence'][0]['digest'] = 'c' * 64


@sealed
def forged_before_digest(record, snap, sources):
    record['verification']['before_digest'] = 'c' * 64


def ready_tied_with_hold(record, snap, sources):
    sources['labels']['events'].append(dict(name='ready-for-agent', action='added', created_at=20))


def unrelated_consumer(record, snap, sources):
    other = dict(sources['consumers'][0], ticket=9002, grants=[])
    sources['consumers'] = [other]
    entry = dict(record['consumers'][0], ticket=9002, grants=[])
    record['consumers'], snap['consumers'] = [entry], [copy.deepcopy(entry)]
    for changes in (sources['cutoff']['changes'], record['cutoff']['changes'], snap['cutoff_changes']):
        changes[0]['consumer_tickets'] = [9002]


def duplicate_consumer(record, snap, sources):
    sources['consumers'].append(copy.deepcopy(sources['consumers'][0]))
    record['consumers'].append(copy.deepcopy(record['consumers'][0]))
    snap['consumers'].append(copy.deepcopy(snap['consumers'][0]))


def late_change(record, snap, sources):
    later = dict(commit='8' * 40, path='contracts/synthetic.v1.md', previous_path=None,
                 producer_ticket=8998, consumer_tickets=[9001])
    sources['cutoff'].update(end='8' * 40, changes=sources['cutoff']['changes'] + [later])
    snap.update(cutoff='8' * 40, cutoff_changes=snap['cutoff_changes'] + [copy.deepcopy(later)])


def unassessed_rename(record, snap, sources):
    sources['cutoff']['changes'][0]['previous_path'] = None


def deletion(record, snap, sources):
    gone = dict(commit='7' * 40, path='contracts/retired.v1.md', previous_path=None,
                producer_ticket=8999, consumer_tickets=[9002])
    sources['cutoff']['changes'].append(gone)
    snap['cutoff_changes'].append(copy.deepcopy(gone))


def newer_hold(record, snap, sources):
    sources['hold']['history'].append(dict(id=9012, kind='manual', created_at=31))
    snap['holds'] = [9009, 9012]


def history_only_newer(record, snap, sources):
    sources['hold']['history'].append(dict(id=9012, kind='live', created_at=31))


def changed_scope(record, snap, sources):
    sources['consumers'][0]['scope'] = 'Synthetic widget page, plus a new export.'


def changed_paths(record, snap, sources):
    sources['consumers'][0]['paths'] = ['src/page/', 'src/export/']


def revoked_grant(record, snap, sources):
    grant_of(sources)['grant']['status'] = 'revoked'


def missing_grant(record, snap, sources):
    sources['consumers'][0]['grants'] = []


def stale_consumer_approval(record, snap, sources):
    sources['consumers'][0]['approval']['revision'] = 2


def fingerprint_moved(record, snap, sources):
    sources['revision']['fingerprint_now'] = 'e' * 64


def table_unchecked(record, snap, sources):
    sources['revision']['table_complete'] = False


def relies_failed(record, snap, sources):
    sources['revision']['relies_ok'] = False


def links_failed(record, snap, sources):
    sources['revision']['links_ok'] = False


def label_before_record(record, snap, sources):
    sources['labels']['events'].append(dict(name='ready-for-agent', action='added', created_at=25))


def partial_both(record, snap, sources):
    sources['labels'].update(held=True, ready=True)


def partial_neither(record, snap, sources):
    sources['labels'].update(held=False, ready=False)


def competing_claim(record, snap, sources):
    sources['claims'] = ['release-claim-2']


def recorded_competing_claim(record, snap, sources):
    record['competing_claims'] = ['release-claim-2']


def other_gate(record, snap, sources):
    record['other_gates'] = ['held live: verified live check still required']


def snapshot_gate(record, snap, sources):
    snap['gates'] = ['ordering: #8997 merges to main']


def unmerged_producer(record, snap, sources):
    sources['producer']['merged'] = False


def additive_only(record, snap, sources):
    sources['producer']['delta'] = 'additive optional field only'


def other_rule(record, snap, sources):
    for value in (record, snap):
        value['rule']['name'] = 'narrow-grant'


def rule_text_changed(record, snap, sources):
    sources['rule'] = RULE_TEXT + ' Amended.'


def factory_skill_hold(record, snap, sources):
    sources['hold']['kind'] = 'factory-skill'


def unread_cutoff(record, snap, sources):
    sources['cutoff']['complete'] = False


def unread_history(record, snap, sources):
    sources['hold']['complete'] = False


def unread_snapshot(record, snap, sources):
    snap['complete'] = False


def uncertain(record, snap, sources):
    snap['uncertain_keys'] = ['f' * 64]


def no_intent(record, snap, sources):
    snap['intents'] = []


def claimed_readback(record, snap, sources):
    record['verification']['after_digest'] = 'a' * 64
    record['verification']['labels_digest'] = 'b' * 64


def paused(record, snap, sources):
    snap['paused'] = True


def older_hold_active(record, snap, sources):
    sources['hold']['history'].insert(0, dict(id=9008, kind='manual', created_at=15))
    snap['holds'] = [9008, 9009]


def other_action(record, snap, sources):
    intent = snap['intents'][0]
    intent['action'] = 'builder_start'
    intent['operation_key'] = record['operation_key'] = key(intent)


def cutoff_start_moved(record, snap, sources):
    sources['cutoff']['start'] = '5' * 40


def merge_outside_cutoff(record, snap, sources):
    for producer in (record['producer'], snap['producer'], sources['producer']):
        producer['merge'] = '5' * 40


REFUSED = 'refused'
CASES = [
    ('a contract merge after the cutoff end', late_change, REFUSED, 'stale_binding'),
    ('a rename the record names differently', unassessed_rename, REFUSED, 'stale_binding'),
    ('a deletion missing from the record', deletion, REFUSED, 'stale_binding'),
    ('a newer manual hold', newer_hold, REFUSED, 'paused_or_revoked'),
    ('a newer live hold only in the full history', history_only_newer, REFUSED, 'paused_or_revoked'),
    ('a changed consumer scope', changed_scope, REFUSED, 'stale_binding'),
    ('changed effective owned paths', changed_paths, REFUSED, 'stale_binding'),
    ('a revoked grant', revoked_grant, REFUSED, 'stale_binding'),
    ('an unread grant', missing_grant, REFUSED, 'stale_binding'),
    ('a consumer on an older approval', stale_consumer_approval, REFUSED, 'stale_binding'),
    ('a plan fingerprint changed since the revision', fingerprint_moved, REFUSED, 'stale_binding'),
    ('an unchecked approval table', table_unchecked, REFUSED, 'stale_binding'),
    ('a failed Relies on check', relies_failed, REFUSED, 'stale_binding'),
    ('a failed link check', links_failed, REFUSED, 'stale_binding'),
    ('a label written before the revision record', label_before_record, 'reconcile', 'uncertain_outcome'),
    ('partial labels: ready back, held still on', partial_both, 'reconcile', 'uncertain_outcome'),
    ('partial labels: held off, ready not back', partial_neither, 'reconcile', 'uncertain_outcome'),
    ('a competing unresolved release claim read from source', competing_claim, REFUSED, 'paused_or_revoked'),
    ('a competing release claim in the record', recorded_competing_claim, REFUSED, 'paused_or_revoked'),
    ('another gate in the record', other_gate, REFUSED, 'paused_or_revoked'),
    ('another gate in the snapshot', snapshot_gate, REFUSED, 'paused_or_revoked'),
    ('a producer without a verified merge', unmerged_producer, REFUSED, 'stale_binding'),
    ('an additive summary in place of the actual delta', additive_only, REFUSED, 'stale_binding'),
    ('a grant rule standing in for ON1', other_rule, REFUSED, 'stale_binding'),
    ('a changed standing rule text', rule_text_changed, REFUSED, 'stale_binding'),
    ('a factory-skill hold', factory_skill_hold, REFUSED, 'stale_binding'),
    ('an unread cutoff page', unread_cutoff, REFUSED, 'incomplete_read'),
    ('an unread hold history page', unread_history, REFUSED, 'incomplete_read'),
    ('an incomplete snapshot', unread_snapshot, REFUSED, 'incomplete_read'),
    ('an uncertain earlier operation', uncertain, 'reconcile', 'uncertain_outcome'),
    ('claimed read-backs of a release nobody could make', claimed_readback, 'reconcile', 'uncertain_outcome'),
    ('a paused ticket', paused, REFUSED, 'paused_or_revoked'),
    ('an older unresolved hold still active', older_hold_active, REFUSED, 'paused_or_revoked'),
    ('an intent for another action', other_action, REFUSED, 'stale_binding'),
    ('a cutoff that starts elsewhere', cutoff_start_moved, REFUSED, 'stale_binding'),
    ('a producer merge outside the cutoff', merge_outside_cutoff, REFUSED, 'stale_binding'),
    ('R2: a grant moved to another repository', grant_other_repository, REFUSED, 'stale_binding'),
    ('R2: a grant valid only for another repository', unrelated_grant, REFUSED, 'stale_binding'),
    ('R2: a grant whose material changed', stale_grant_material, REFUSED, 'stale_binding'),
    ('R2: a grant ended by a later lifecycle event', ended_grant, REFUSED, 'stale_binding'),
    ('R3: the covered hold is manual in its history', manual_history_kind, REFUSED, 'stale_binding'),
    ('R3: two history entries for the covered hold', duplicate_history, REFUSED, 'stale_binding'),
    ('R4: record evidence not derived from the sources', forged_evidence, REFUSED, 'stale_binding'),
    ('R4: a pre-effect digest not derived from the sources', forged_before_digest, REFUSED, 'stale_binding'),
    ('R6: a ready label tied with the hold, before the revision', ready_tied_with_hold, 'reconcile',
     'uncertain_outcome'),
    ('R8: evidence for another consumer than the released ticket', unrelated_consumer, REFUSED, 'stale_binding'),
    ('R8: the released ticket evidenced twice', duplicate_consumer, REFUSED, 'stale_binding'),
]


class On1Proof(unittest.TestCase):
    def test_complete_evidence_is_current_and_the_release_stays_disabled(self):
        out = run()
        self.assertTrue(out['evidence_current'], out['detail'])
        self.assertEqual((out['result']['state'], out['result']['reason']), ('disabled', 'unfenced_effect'))
        self.assertEqual((out['result']['next'], out['result']['effects']), ('end', []))
        self.assertEqual(out['result']['intent_id'], 'intent-release-1')

    def test_each_missing_changed_or_racing_piece_prevents_release(self):
        for name, change, state, reason in CASES:
            with self.subTest(name):
                out = run(change)
                self.assertFalse(out['evidence_current'], name)
                self.assertEqual((out['result']['state'], out['result']['reason']), (state, reason), out['detail'])
                self.assertEqual((out['result']['next'], out['result']['effects']), ('end', []))
                self.assertEqual(out['result']['intent_id'], 'intent-release-1')

    def test_no_single_intent_raises_without_a_fabricated_reference(self):
        for change in (no_intent, lambda r, s, _: s['intents'].append(copy.deepcopy(s['intents'][0]))):
            with self.assertRaises(ValueError):
                run(change)

    def test_string_flags_are_malformed_not_true(self):
        flags = [('cutoff', 'complete'), ('hold', 'complete'), ('producer', 'merged'), ('revision', 'table_complete'),
                 ('revision', 'relies_ok'), ('revision', 'links_ok'), ('labels', 'held'), ('labels', 'ready')]
        for source, flag in flags:
            with self.subTest(f'{source}.{flag}'), self.assertRaises(ValueError):
                run(lambda r, s, src, source=source, flag=flag: src[source].__setitem__(flag, 'false'))
        for change in (lambda r, s, src: src['hold']['history'][0].__setitem__('created_at', '20'),
                       lambda r, s, src: src['consumers'][0].__setitem__('ticket', True),
                       lambda r, s, src: src['cutoff']['changes'][0].__setitem__('consumer_tickets', ['9001'])):
            with self.subTest('typed fields'), self.assertRaises(ValueError):
                run(change)

    def test_nested_approvals_are_strict_not_python_equal(self):
        def at(source):
            return {'consumer': lambda src: src['consumers'][0],
                    'assessment': lambda src: src['consumers'][0]['grants'][0]['assessment'],
                    }.get(source, lambda src: src[source])
        bad = [('revision', 3.0), ('revision', True), ('revision', 0), ('revision', 2 ** 53),
               ('fingerprint', 'not-a-sha'), ('comment', 9003.0), ('comment', False), ('comment', 0),
               ('comment', 2 ** 53), ('extra', 1)]
        for source in ('producer', 'revision', 'consumer', 'assessment'):
            for field, value in bad:
                with self.subTest(f'{source}.approval.{field}={value!r}'), self.assertRaises(ValueError):
                    run(lambda r, s, src, source=source, field=field, value=value:
                        at(source)(src)['approval'].__setitem__(field, value))

    def test_result_is_a_valid_contract_record(self):
        for change in (None, newer_hold, uncertain):
            out = run(change)
            self.assertEqual(on1.protocol.read_record(json.dumps(out['result']))['kind'], 'result')

    def test_malformed_records_raise_before_any_decision(self):
        record, snap, sources = fixture()
        record['hold']['owner_rule'] = 'c2'
        with self.assertRaises(ValueError):
            on1.check_on1(record, snap, sources, never)
        record, snap, sources = fixture()
        del sources['claims']
        with self.assertRaises(ValueError):
            on1.check_on1(record, snap, sources, never)

    def test_check_on1_enforces_fleet_protected_paths_and_live_grant_comment(self):
        protected_refusal_fleet = test_grants.PROTECTED_FLEET.replace(
            '- `tools/egress-audit/allowed.json`',
            '- `tools/egress-audit/allowed.json`\n- `tests/refusal.py`',
        )
        allowlist = 'tools/egress-audit/allowed.json'

        def retarget_grant(record, snap, sources, target_path, evidence_url=None):
            bundle = grant_of(sources)
            bundle['grant']['paths'][0]['path'] = target_path
            bundle['sources']['purposes'][0]['path'] = target_path
            bundle['sources']['ownership'][0]['path'] = target_path
            if evidence_url is not None:
                ev = dict(evidence_class='fixture', source=evidence_url, value='synthetic protected grant comment')
                bundle['sources']['evidence'] = [ev]
                bundle['grant']['evidence'] = [dict(evidence_class='fixture', source=evidence_url, digest=digest(ev['value']))]
            bundle['grant']['material'] = on1.grants.material(bundle['sources'])
            bundle['grant']['rule']['revision'] = bundle['grant']['material']['rule_digest']
            bundle['snapshot']['material'] = copy.deepcopy(bundle['grant']['material'])
            bundle['snapshot']['rule'] = copy.deepcopy(bundle['grant']['rule'])
            bundle['changes'][0].update(path=target_path, resolved_path=target_path)
            bundle['assessment'].update(
                material=copy.deepcopy(bundle['grant']['material']),
                diff_digest=digest(bundle['changes']),
                paths=copy.deepcopy(bundle['grant']['paths']),
            )

        def good_comment(path):
            return test_grants.bound_reaction_comment(
                f'IC_on1_{path}', f'**F4 supporting edit granted:** `{path}`.', nodes=[test_grants.rx()],
            )

        def protect_refusal_in_sources(record, snap, sources):
            sources['fleet_md'] = protected_refusal_fleet

        def protect_refusal_in_bundle(record, snap, sources):
            sources.pop('fleet_md', None)
            grant_of(sources)['fleet_md'] = protected_refusal_fleet

        for name, mutator in (
            ('protected-refusal-no-reaction-sources', protect_refusal_in_sources),
            ('protected-refusal-no-reaction-bundle', protect_refusal_in_bundle),
        ):
            with self.subTest(name):
                out = run(mutator)
                self.assertFalse(out['evidence_current'], name)
                self.assertEqual((out['result']['state'], out['result']['reason']), ('refused', 'stale_binding'))

        def protect_refusal_with_rx(record, snap, sources):
            sources['fleet_md'] = protected_refusal_fleet
            grant_of(sources)['grant_comment'] = good_comment('tests/refusal.py')

        out = run(protect_refusal_with_rx)
        self.assertTrue(out['evidence_current'], out['detail'])
        self.assertEqual((out['result']['state'], out['result']['reason']), ('disabled', 'unfenced_effect'))

        def allowlist_bundle_evidence(record, snap, sources):
            retarget_grant(record, snap, sources, allowlist)
            sources.pop('fleet_md', None)
            grant_of(sources)['fleet_md'] = test_grants.PROTECTED_FLEET
            grant_of(sources)['grant_comment'] = good_comment(allowlist)

        def allowlist_sources_evidence(record, snap, sources):
            retarget_grant(record, snap, sources, allowlist)
            sources['fleet_md'] = test_grants.PROTECTED_FLEET
            grant_of(sources)['grant_comment'] = good_comment(allowlist)

        for name, mutator in (
            ('allowlist-valid-bundle-evidence', allowlist_bundle_evidence),
            ('allowlist-valid-sources-evidence', allowlist_sources_evidence),
        ):
            with self.subTest(name):
                out = run(mutator)
                self.assertTrue(out['evidence_current'], out['detail'])
                self.assertEqual((out['result']['state'], out['result']['reason']), ('disabled', 'unfenced_effect'))

        def missing_policy(record, snap, sources):
            sources.pop('fleet_md', None)
            grant_of(sources).pop('fleet_md', None)

        def conflicting_policy(record, snap, sources):
            sources['fleet_md'] = test_grants.PROTECTED_FLEET
            grant_of(sources)['fleet_md'] = protected_refusal_fleet

        def malformed_policy(record, snap, sources):
            sources['fleet_md'] = test_grants.PROTECTED_FLEET.replace('- `tools/egress-audit/allowed.json`\n', '')

        incomplete_fleet = (
            "# Fleet (incomplete policy without Protected paths)\n\n"
            "## GitHub identity\n\n"
            "| Setting | Value |\n"
            "| --- | --- |\n"
            "| Record authors | `fleet-app[bot]`, `owner-one` |\n"
        )
        explicit_no_protected_fleet = incomplete_fleet + "\n## Protected paths\n\nnone\n"

        def incomplete_policy_in_sources(record, snap, sources):
            retarget_grant(record, snap, sources, allowlist)
            sources['fleet_md'] = incomplete_fleet

        def incomplete_policy_in_bundle(record, snap, sources):
            retarget_grant(record, snap, sources, allowlist)
            sources.pop('fleet_md', None)
            grant_of(sources)['fleet_md'] = incomplete_fleet

        def explicit_none_policy_in_sources(record, snap, sources):
            sources['fleet_md'] = explicit_no_protected_fleet

        def allowlist_no_comment(record, snap, sources):
            retarget_grant(record, snap, sources, allowlist)
            sources['fleet_md'] = test_grants.PROTECTED_FLEET

        def allowlist_excluded_comment(record, snap, sources):
            retarget_grant(record, snap, sources, allowlist)
            sources['fleet_md'] = test_grants.PROTECTED_FLEET
            grant_of(sources)['grant_comment'] = test_grants.reaction_comment(
                'IC_on1_excl', f'**F4 supporting edit granted:** `notes/ok.md`.\n\nExcluded: `{allowlist}`.',
                nodes=[test_grants.rx()],
            )

        def allowlist_edited_after(record, snap, sources):
            retarget_grant(record, snap, sources, allowlist)
            sources['fleet_md'] = test_grants.PROTECTED_FLEET
            grant_of(sources)['grant_comment'] = test_grants.reaction_comment(
                'IC_on1_edit', f'**F4 supporting edit granted:** `{allowlist}`.',
                edited='2026-12-15T10:02:00Z', nodes=[test_grants.rx()],
            )

        def allowlist_owner_authored(record, snap, sources):
            retarget_grant(record, snap, sources, allowlist)
            sources['fleet_md'] = test_grants.PROTECTED_FLEET
            grant_of(sources)['grant_comment'] = test_grants.bound_reaction_comment(
                'IC_on1_owner', f'**F4 supporting edit granted:** `{allowlist}`.',
                author_type='User', login='owner-one', nodes=[test_grants.rx()],
            )

        none_indented_fleet = test_grants.PROTECTED_FLEET.replace(
            '- `tools/egress-audit/allowed.json`', 'none\n\n  - `tools/egress-audit/allowed.json`')

        def none_indented_policy_in_sources(record, snap, sources):
            retarget_grant(record, snap, sources, allowlist)
            sources['fleet_md'] = none_indented_fleet

        def allowlist_unbound_comment(record, snap, sources):
            retarget_grant(record, snap, sources, allowlist)
            sources['fleet_md'] = test_grants.PROTECTED_FLEET
            grant_of(sources)['grant_comment'] = test_grants.reaction_comment(
                'IC_on1_unbound', f'**F4 supporting edit granted:** `{allowlist}`.', nodes=[test_grants.rx()],
            )

        def allowlist_wrong_ticket_comment(record, snap, sources):
            retarget_grant(record, snap, sources, allowlist)
            sources['fleet_md'] = test_grants.PROTECTED_FLEET
            grant_of(sources)['grant_comment'] = test_grants.bound_reaction_comment(
                'IC_on1_wrong_t', f'**F4 supporting edit granted:** `{allowlist}`.', ticket=9999,
                nodes=[test_grants.rx()],
            )

        def allowlist_unlinked_pr_comment(record, snap, sources):
            retarget_grant(record, snap, sources, allowlist)
            sources['fleet_md'] = test_grants.PROTECTED_FLEET
            grant_of(sources)['grant_comment'] = test_grants.bound_reaction_comment(
                'IC_on1_bad_pr', f'**F4 supporting edit granted:** `{allowlist}`.', pr=77,
                linked_tickets=[{'repository': 'synthetic/ops', 'number': 9999}], nodes=[test_grants.rx()],
            )

        for name, mutator in (
            ('absent-fleet-policy', missing_policy),
            ('conflicting-fleet-policy', conflicting_policy),
            ('malformed-fleet-policy', malformed_policy),
            ('incomplete-fleet-policy-sources', incomplete_policy_in_sources),
            ('incomplete-fleet-policy-bundle', incomplete_policy_in_bundle),
            ('none-indented-fleet-policy-sources', none_indented_policy_in_sources),
            ('allowlist-absent-comment', allowlist_no_comment),
            ('allowlist-unbound-comment', allowlist_unbound_comment),
            ('allowlist-wrong-ticket-comment', allowlist_wrong_ticket_comment),
            ('allowlist-unlinked-pr-comment', allowlist_unlinked_pr_comment),
            ('allowlist-excluded-comment', allowlist_excluded_comment),
            ('allowlist-edited-after', allowlist_edited_after),
            ('allowlist-owner-authored', allowlist_owner_authored),
        ):
            with self.subTest(name, catches=f'{name} bypasses ON1 protected grant guard'):
                out = run(mutator)
                self.assertFalse(out['evidence_current'], name)
                self.assertEqual((out['result']['state'], out['result']['reason']), ('refused', 'stale_binding'))

        out_none = run(explicit_none_policy_in_sources)
        self.assertTrue(out_none['evidence_current'], out_none['detail'])
        self.assertEqual((out_none['result']['state'], out_none['result']['reason']), ('disabled', 'unfenced_effect'))

        for name, mutator in (
            ('bad-sources-fleet-type', lambda r, s, src: src.__setitem__('fleet_md', 123)),
            ('bad-bundle-fleet-type', lambda r, s, src: grant_of(src).__setitem__('fleet_md', 123)),
            ('bad-grant-comment-type', lambda r, s, src: grant_of(src).__setitem__('grant_comment', 'not-a-dict')),
            ('injected-protected-override', lambda r, s, src: grant_of(src).__setitem__('protected', [])),
        ):
            with self.subTest(name), self.assertRaises(ValueError):
                run(mutator)

        record, snap, sources = fixture()
        retarget_grant(record, snap, sources, allowlist)
        sources['fleet_md'] = test_grants.PROTECTED_FLEET
        record['verification']['before_digest'] = digest(sources)
        before_record, before_snap, before_sources = copy.deepcopy((record, snap, sources))
        first = on1.check_on1(record, snap, sources, never)
        self.assertFalse(first['evidence_current'])
        self.assertEqual((record, snap, sources), (before_record, before_snap, before_sources))
        grant_of(sources)['grant_comment'] = good_comment(allowlist)
        record['verification']['before_digest'] = digest(sources)
        second = on1.check_on1(record, snap, sources, never)
        self.assertTrue(second['evidence_current'], second['detail'])

    def test_check_on1_live_fetches_policy_and_bound_comment_via_graphql(self):
        allowlist = 'tools/egress-audit/allowed.json'
        issue_url = 'https://github.com/synthetic/ops/issues/9001#issuecomment-9050'
        pr_url = 'https://github.com/synthetic/ops/pull/77#issuecomment-9055'
        body = f'**F4 supporting edit granted:** `{allowlist}`.'

        def make_live(evidence_url):
            record, snap, sources = fixture()
            sources.pop('fleet_md', None)
            bundle = grant_of(sources)
            bundle['grant']['paths'][0]['path'] = allowlist
            bundle['sources']['purposes'][0]['path'] = allowlist
            bundle['sources']['ownership'][0]['path'] = allowlist
            if evidence_url is not None:
                ev = dict(evidence_class='fixture', source=evidence_url, value='synthetic protected grant comment')
                bundle['sources']['evidence'] = [ev]
                bundle['grant']['evidence'] = [dict(evidence_class='fixture', source=evidence_url, digest=digest(ev['value']))]
            bundle['grant']['material'] = on1.grants.material(bundle['sources'])
            bundle['grant']['rule']['revision'] = bundle['grant']['material']['rule_digest']
            bundle['snapshot']['material'] = copy.deepcopy(bundle['grant']['material'])
            bundle['snapshot']['rule'] = copy.deepcopy(bundle['grant']['rule'])
            bundle['changes'][0].update(path=allowlist, resolved_path=allowlist)
            bundle['assessment'].update(
                material=copy.deepcopy(bundle['grant']['material']),
                diff_digest=digest(bundle['changes']),
                paths=copy.deepcopy(bundle['grant']['paths']),
            )
            record['verification']['before_digest'] = digest(sources)
            return record, snap, sources

        state = {
            'fleet_md': test_grants.PROTECTED_FLEET,
            'fail': False,
            'pr_closing': [{'number': 9001, 'repository': {'nameWithOwner': 'synthetic/ops'}}],
            'issue_nodes': [{
                'id': 'IC_on1_live_9050', 'databaseId': 9050, 'url': issue_url,
                'createdAt': '2026-12-15T10:00:00Z', 'lastEditedAt': None,
                'author': {'__typename': 'Bot', 'login': 'fleet-app'}, 'body': body,
                'reactions': {'pageInfo': {'hasNextPage': False, 'endCursor': None}, 'nodes': [test_grants.rx()]},
            }],
            'pr_nodes': [{
                'id': 'IC_on1_live_9055', 'databaseId': 9055, 'url': pr_url,
                'createdAt': '2026-12-15T10:00:00Z', 'lastEditedAt': None,
                'author': {'__typename': 'Bot', 'login': 'fleet-app'}, 'body': body,
                'reactions': {'pageInfo': {'hasNextPage': False, 'endCursor': None}, 'nodes': [test_grants.rx()]},
            }],
        }

        def fake_graphql(query, variables):
            if state['fail']:
                raise ValueError('simulated graphql read outage')
            if 'object(expression:' in query:
                return {'repository': {'object': {'text': state['fleet_md']}}}
            if 'issue(number:' in query:
                return {'repository': {'issue': {'number': variables['number'], 'comments': {
                    'pageInfo': {'hasNextPage': False, 'endCursor': None}, 'nodes': copy.deepcopy(state['issue_nodes'])}}}}
            if 'pullRequest(number:' in query:
                pr_body = state.get('pr_body')
                if pr_body is None:
                    pr_body = 'Part of #9001' if state['pr_closing'] and state['pr_closing'][0]['number'] == 9001 else 'Part of #8888'
                return {'repository': {'pullRequest': {
                    'number': variables['number'],
                    'body': pr_body,
                    'closingIssuesReferences': {'nodes': copy.deepcopy(state['pr_closing'])},
                    'comments': {'pageInfo': {'hasNextPage': False, 'endCursor': None},
                                 'nodes': copy.deepcopy(state['pr_nodes'])},
                }}}
            raise ValueError('unexpected query')

        record, snap, sources = make_live(issue_url)
        before = copy.deepcopy((record, snap, sources))
        state['fail'] = True
        failed = on1.check_on1_live(record, snap, sources, never, graphql=fake_graphql)
        self.assertFalse(failed['evidence_current'])
        self.assertEqual((failed['result']['state'], failed['result']['reason']), ('refused', 'incomplete_read'))
        self.assertEqual((record, snap, sources), before)
        state['fail'] = False
        passed = on1.check_on1_live(record, snap, sources, never, graphql=fake_graphql)
        self.assertTrue(passed['evidence_current'], passed['detail'])
        self.assertEqual((passed['result']['state'], passed['result']['reason']), ('disabled', 'unfenced_effect'))
        self.assertEqual((record, snap, sources), before)

        passed_pr = on1.check_on1_live(*make_live(pr_url), never, graphql=fake_graphql)
        self.assertTrue(passed_pr['evidence_current'], passed_pr['detail'])
        saved_pos = copy.deepcopy(state)
        try:
            state['pr_closing'] = []
            state['pr_body'] = '<!-- Fill in ticket link below -->\nPart of #9001\n\n## Summary\nCompanion PR.'
            passed_comment_pr = on1.check_on1_live(*make_live(pr_url), never, graphql=fake_graphql)
            self.assertTrue(passed_comment_pr['evidence_current'], passed_comment_pr['detail'])
        finally:
            state.clear()
            state.update(saved_pos)

        for label, url, mut in (
            ('missing-comment-ref', None, None),
            ('missing-comment-id', 'https://github.com/synthetic/ops/issues/9001#issuecomment-9999', None),
            ('wrong-ticket-ref', 'https://github.com/synthetic/ops/issues/8888#issuecomment-9050', None),
            ('unlinked-pr', pr_url, lambda: state.__setitem__('pr_closing', [{'number': 8888, 'repository': {'nameWithOwner': 'synthetic/ops'}}])),
            ('unlinked-pr-negated-body', pr_url, lambda: (
                state.__setitem__('pr_closing', [{'number': 8888, 'repository': {'nameWithOwner': 'synthetic/ops'}}]),
                state.__setitem__('pr_body', 'Part of #8888. This is not part of #9001.'),
            )),
            ('unlinked-pr-quoted-body', pr_url, lambda: (
                state.__setitem__('pr_closing', [{'number': 8888, 'repository': {'nameWithOwner': 'synthetic/ops'}}]),
                state.__setitem__('pr_body', 'Part of #8888\n\n> Part of #9001'),
            )),
            ('unlinked-pr-fenced-body', pr_url, lambda: (
                state.__setitem__('pr_closing', [{'number': 8888, 'repository': {'nameWithOwner': 'synthetic/ops'}}]),
                state.__setitem__('pr_body', 'Part of #8888\n\n```\nPart of #9001\n```'),
            )),
            ('unlinked-pr-example-section', pr_url, lambda: (
                state.__setitem__('pr_closing', [{'number': 8888, 'repository': {'nameWithOwner': 'synthetic/ops'}}]),
                state.__setitem__('pr_body', 'Part of #8888\n\n## Example\nPart of #9001'),
            )),
            ('unlinked-pr-contradicted-part-of', pr_url, lambda: (
                state.__setitem__('pr_closing', [{'number': 8888, 'repository': {'nameWithOwner': 'synthetic/ops'}}]),
                state.__setitem__('pr_body', 'Part of #9001\n\n## Summary\nThis is not part of #9001.'),
            )),
            ('unlinked-pr-hidden-example', pr_url, lambda: (
                state.__setitem__('pr_closing', [{'number': 8888, 'repository': {'nameWithOwner': 'synthetic/ops'}}]),
                state.__setitem__('pr_body', 'Part of #8888\n\n<!--\nExample:\nPart of #9001\n-->'),
            )),
            ('unlinked-pr-heading-multiline-html-comment-example', pr_url, lambda: (
                state.__setitem__('pr_closing', [{'number': 8888, 'repository': {'nameWithOwner': 'synthetic/ops'}}]),
                state.__setitem__('pr_body', 'Part of #8888\n\n## Example <!-- template note\nstill comment\n-->\nPart of #9001'),
            )),
            ('unlinked-pr-after-close-heading-multiline-comment', pr_url, lambda: (
                state.__setitem__('pr_closing', [{'number': 8888, 'repository': {'nameWithOwner': 'synthetic/ops'}}]),
                state.__setitem__('pr_body', 'Part of #8888\n\n<!-- c1\nend --> ## Example <!-- template note\n-->\nPart of #9001'),
            )),
            ('unlinked-pr-unclosed-html-comment', pr_url, lambda: (
                state.__setitem__('pr_closing', [{'number': 8888, 'repository': {'nameWithOwner': 'synthetic/ops'}}]),
                state.__setitem__('pr_body', 'Part of #8888\n\n<!-- unclosed\nPart of #9001'),
            )),
            ('unlinked-pr-ambiguous-inline-comment', pr_url, lambda: (
                state.__setitem__('pr_closing', [{'number': 8888, 'repository': {'nameWithOwner': 'synthetic/ops'}}]),
                state.__setitem__('pr_body', 'Part of #8888\n\nPart of #9001 <!-- example -->'),
            )),
            ('unlinked-pr-hidden-details', pr_url, lambda: (
                state.__setitem__('pr_closing', [{'number': 8888, 'repository': {'nameWithOwner': 'synthetic/ops'}}]),
                state.__setitem__('pr_body', 'Part of #8888\n\n<details><summary>Template</summary>\n\nPart of #9001\n\n</details>'),
            )),
            ('unlinked-pr-nested-fence', pr_url, lambda: (
                state.__setitem__('pr_closing', [{'number': 8888, 'repository': {'nameWithOwner': 'synthetic/ops'}}]),
                state.__setitem__('pr_body', 'Part of #8888\n\n````\n```\nPart of #9001\n````'),
            )),
            ('unlinked-pr-h3-and-lazy-quote', pr_url, lambda: (
                state.__setitem__('pr_closing', [{'number': 8888, 'repository': {'nameWithOwner': 'synthetic/ops'}}]),
                state.__setitem__('pr_body', 'Part of #8888\n\n> Quote\nPart of #9001'),
            )),
            ('none-indented-policy', issue_url, lambda: state.__setitem__(
                'fleet_md', test_grants.PROTECTED_FLEET.replace('- `tools/egress-audit/allowed.json`', 'none\n\n  - `tools/egress-audit/allowed.json`'))),
        ):
            saved = copy.deepcopy(state)
            try:
                if mut:
                    mut()
                with self.subTest(case=label, catches=f'{label} passes check_on1_live instead of failing closed'):
                    out = on1.check_on1_live(*make_live(url), never, graphql=fake_graphql)
                    self.assertFalse(out['evidence_current'], label)
                    self.assertEqual(out['result']['state'], 'refused')
            finally:
                state.clear()
                state.update(saved)


if __name__ == '__main__':
    unittest.main(verbosity=1)
