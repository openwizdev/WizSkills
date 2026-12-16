import copy
import hashlib
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location('ops_protocol', ROOT / 'skills/launch-fleet/test/ops-protocol/protocol.py')
protocol = importlib.util.module_from_spec(spec)
spec.loader.exec_module(protocol)
spec = importlib.util.spec_from_file_location('grants', Path(__file__).resolve().parent / 'grants.py')
grants = importlib.util.module_from_spec(spec)
spec.loader.exec_module(grants)
BINDING = ('repository', 'spec', 'ticket', 'approval')
OPTIONAL_STR = (str, type(None))
TYPES = {
    'producer': dict(ticket=int, approval=dict, merge=str, merged=bool, delta=str),
    'cutoff': dict(start=str, end=str, complete=bool, changes=list),
    'hold': dict(comment=int, kind=str, complete=bool, history=list),
    'revision': dict(comment=int, created_at=int, approval=dict, fingerprint_now=str,
                     table_complete=bool, relies_ok=bool, links_ok=bool),
    'labels': dict(held=bool, ready=bool, events=list),
    'consumer': dict(ticket=int, approval=dict, scope=str, paths=list, grants=list, relies=list, links=list),
    'change': dict(commit=str, path=str, previous_path=OPTIONAL_STR, producer_ticket=int, consumer_tickets=list),
    'hold history': dict(id=int, kind=str, created_at=int),
    'label event': dict(name=str, action=str, created_at=int),
    'evidence': dict(evidence_class=str, source=str, value=str),
    'grant': dict(grant=dict, envelope=dict, intent=dict, snapshot=dict, sources=dict, assessment=dict,
                  changes=list, history=list),
}
SOURCES = dict(producer=dict, consumers=list, cutoff=dict, hold=dict, revision=dict, rule=str, labels=dict,
               claims=list, evidence=list)
OPTIONAL_SOURCES = dict(fleet_md=str)
OPTIONAL_GRANT = dict(fleet_md=str, grant_comment=(dict, type(None)), grant_comment_ref=(dict, type(None)))


class Refusal(Exception):
    def __init__(self, state, reason, detail):
        super().__init__(detail)
        self.state, self.reason, self.detail = state, reason, detail


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False,
                                     allow_nan=False).encode()).hexdigest()


def checked(value, kind):
    record = protocol.read_record(json.dumps(value, allow_nan=False))
    if record['kind'] != kind:
        raise ValueError('wrong record kind')
    return record


def shape(value, what, types=None, optional=None):
    types = TYPES[what] if types is None else types
    optional = {} if optional is None else optional
    if type(value) is not dict or not (set(types) <= set(value) <= (set(types) | set(optional))):
        raise ValueError(f'incomplete {what} source')
    for key, kind in types.items():
        if type(value[key]) not in (kind if type(kind) is tuple else (kind,)):
            raise ValueError(f'malformed {what} source: {key}')
    for key, kind in optional.items():
        if key in value and type(value[key]) not in (kind if type(kind) is tuple else (kind,)):
            raise ValueError(f'malformed {what} source: {key}')
    return value


def listed(values, what, kind=None, optional=None):
    for value in values:
        if kind is None:
            shape(value, what, optional=optional)
        elif type(value) is not kind:
            raise ValueError(f'malformed {what} source')
    return values


def deny(state, reason, detail):
    raise Refusal(state, reason, detail)


def require(condition, detail, state='refused', reason='stale_binding'):
    if not condition:
        deny(state, reason, detail)


def read_sources(sources):
    shape(sources, 'ON1', SOURCES, OPTIONAL_SOURCES)
    for what in ('producer', 'cutoff', 'hold', 'revision', 'labels'):
        shape(sources[what], what)
    for consumer in listed(sources['consumers'], 'consumer'):
        for what, kind in (('paths', str), ('relies', str), ('links', str)):
            listed(consumer[what], what, kind)
        listed(consumer['grants'], 'grant', optional=OPTIONAL_GRANT)
    for change in listed(sources['cutoff']['changes'], 'change'):
        listed(change['consumer_tickets'], 'change consumer', int)
    listed(sources['hold']['history'], 'hold history')
    listed(sources['labels']['events'], 'label event')
    listed(sources['claims'], 'claim', str)
    listed(sources['evidence'], 'evidence')
    assessments = [bundle.get('assessment') for consumer in sources['consumers']
                   for bundle in consumer['grants'] if type(bundle) is dict]
    for value in [sources['producer']['approval'], sources['revision']['approval']] + [
            consumer['approval'] for consumer in sources['consumers']] + [
            a['approval'] for a in assessments if type(a) is dict and 'approval' in a]:
        protocol._validate(protocol._node('#/$defs/approval'), value)
    return sources


def bound_intent(record, snapshot):
    intents = [i for i in snapshot['intents'] if i['operation_key'] == record['operation_key']]
    if len(intents) != 1:
        raise ValueError('no single durable release intent for this operation')
    return checked(intents[0], 'intent')


def grant_valid(bundle, consumer, record, current, fleet_md=None, *, live_comment=None):
    grant, snap = bundle['grant'], bundle['snapshot']
    if 'fleet_md' in bundle and fleet_md is not None and bundle['fleet_md'] != fleet_md:
        return False
    effective_fleet = bundle['fleet_md'] if 'fleet_md' in bundle else fleet_md
    if type(effective_fleet) is not str:
        return False
    try:
        grants.protected_paths(effective_fleet)
        grants.record_authors(effective_fleet)
    except ValueError:
        return False
    if live_comment is not None and bundle.get('grant_comment') is not None and bundle['grant_comment'] != live_comment:
        return False
    call = {k: copy.deepcopy(bundle[k]) for k in TYPES['grant']}
    call['fleet_md'] = effective_fleet
    call['grant_comment'] = copy.deepcopy(live_comment if live_comment is not None else bundle.get('grant_comment'))
    return (type(grant) is dict and grant.get('ticket') == consumer['ticket'] == snap.get('ticket')
            and all(grant.get(k) == snap.get(k) == record[k] for k in ('repository', 'spec'))
            and grant.get('approval') == current
            and grants.check_grant(**call)['purpose_current'])


def assess(record, snapshot, sources, intent, *, live_fleet=None, live_comments=None):
    labels, hold, revision = sources['labels'], sources['hold'], sources['revision']
    current = snapshot['approval']
    covered = [h for h in hold['history'] if h['id'] == hold['comment']]

    require(not snapshot['uncertain_keys'], 'an earlier operation on this ticket is unresolved',
            'reconcile', 'uncertain_outcome')
    require(labels['held'] and not labels['ready'],
            'partial or unexplained labels: reconcile before any other effect', 'reconcile', 'uncertain_outcome')
    require(all(e['created_at'] > revision['created_at'] for e in labels['events']
                if e['created_at'] >= max([h['created_at'] for h in covered] or [0])),
            'a label changed at or after the hold but before the revision record', 'reconcile', 'uncertain_outcome')
    require(record['verification']['after_digest'] is None and record['verification']['labels_digest'] is None,
            'the record claims read-backs of a release no enabled effect could make', 'reconcile', 'uncertain_outcome')

    require(snapshot['complete'], 'the snapshot read is incomplete', reason='incomplete_read')
    require(sources['cutoff']['complete'] and record['cutoff']['complete'] and record['cutoff']['inclusive'],
            'the inclusive cutoff inventory is incomplete', reason='incomplete_read')
    require(hold['complete'] and record['verification']['history_complete'],
            'the hold history is incomplete', reason='incomplete_read')

    gates = 'paused_or_revoked'
    require(not snapshot['paused'] and not snapshot['revoked'], 'paused or revoked', reason=gates)
    require(not record['other_gates'] and not snapshot['gates'], 'another gate remains', reason=gates)
    require(not record['competing_claims'] and not sources['claims'], 'a competing release claim is unresolved',
            reason=gates)
    require(snapshot['holds'] == [record['hold']['comment']], 'another hold is active', reason=gates)
    newest = max(hold['history'], key=lambda h: (h['created_at'], h['id']), default=None)
    require(newest is not None and newest['id'] == hold['comment'], 'a newer hold is in the full history',
            reason=gates)

    require(all(record[k] == snapshot[k] for k in BINDING)
            and record['subject'] == {'kind': 'issue', 'number': snapshot['ticket']}, 'stale record binding')
    require(record['rule']['name'] == 'on1' and record['rule'] == snapshot['rule']
            and record['rule']['revision'] == digest(sources['rule']), 'not the current ON1 rule')
    require(intent['action'] == 'hold_release' and all(intent[k] == record[k] for k in BINDING)
            and intent['subject'] == record['subject'] and intent['rule'] == record['rule'],
            'the release intent is bound elsewhere')

    require(record['revision_record'] == revision['comment'] and revision['approval'] == current
            and revision['fingerprint_now'] == current['fingerprint'],
            'the plan is not the approved revision now')
    require(revision['table_complete'] and revision['relies_ok'] and revision['links_ok'],
            'the revision table, Relies on or link checks did not pass')

    producer = sources['producer']
    require(producer['merged'] and producer['delta'], 'the producer merge is unverified')
    require(record['producer'] == snapshot['producer'] == dict(
        ticket=producer['ticket'], approval=producer['approval'], merge=producer['merge'],
        delta_digest=digest(producer['delta'])), 'the producer or its actual delta changed')

    expected = []
    tickets = [c['ticket'] for c in sources['consumers']]
    require(len(set(tickets)) == len(tickets) and tickets.count(snapshot['ticket']) == 1,
            'the released ticket is not exactly one evidenced consumer')
    if live_fleet is not None and 'fleet_md' in sources:
        require(sources['fleet_md'] == live_fleet, 'supplied fleet policy disagrees with live policy')
    effective_sources_fleet = live_fleet if live_fleet is not None else sources.get('fleet_md')
    live_comments = live_comments or {}
    for consumer in sources['consumers']:
        require(consumer['approval'] == current, f"consumer #{consumer['ticket']} is not on the current approval")
        ids = []
        for idx, bundle in enumerate(consumer['grants']):
            live_comment = live_comments.get((consumer['ticket'], idx))
            require(grant_valid(bundle, consumer, record, current, effective_sources_fleet, live_comment=live_comment),
                    f"a grant is not valid for consumer #{consumer['ticket']}")
            ids.append(bundle['grant']['grant_id'])
        expected.append(dict(ticket=consumer['ticket'], approval=consumer['approval'],
                             scope_digest=digest(consumer['scope']), paths_digest=digest(consumer['paths']),
                             grants=ids, relies_digest=digest(consumer['relies']),
                             links_digest=digest(consumer['links'])))
    require(record['consumers'] == snapshot['consumers'] == expected, 'a consumer changed since the assessment')

    cutoff, changes = sources['cutoff'], sources['cutoff']['changes']
    require(record['cutoff']['start'] == cutoff['start'] and record['cutoff']['end'] == cutoff['end']
            == snapshot['cutoff'], 'the cutoff moved')
    require(record['cutoff']['changes'] == changes == snapshot['cutoff_changes'],
            'a declared-contract change through the cutoff is unassessed')
    tickets = set(tickets)
    require(any(c['commit'] == producer['merge'] for c in changes)
            and all(c['producer_ticket'] == producer['ticket'] and set(c['consumer_tickets']) <= tickets
                    for c in changes)
            and tickets <= {t for c in changes for t in c['consumer_tickets']},
            'a change through the cutoff has another producer or consumer')

    ids = [h['id'] for h in hold['history']]
    require(hold['comment'] == record['hold']['comment'] and hold['kind'] == 'contract'
            and len(set(ids)) == len(ids) and len(covered) == 1 and covered[0]['kind'] == 'contract'
            and record['hold']['history_digest'] == snapshot['history_digest'] == digest(hold['history']),
            'not the exact covered contract hold')

    try:
        grants.evidence_matches(record, sources)
    except ValueError as error:
        deny('refused', 'stale_binding', str(error))
    require(record['verification']['before_digest'] == pre_effect(sources),
            'the pre-effect evidence digest does not match the sources read')


def pre_effect(sources):
    return digest(sources)


def check_on1(record, snapshot, sources, effect_boundary):
    record, snapshot = checked(record, 'on1'), checked(snapshot, 'snapshot')
    sources = read_sources(copy.deepcopy(sources))
    intent = bound_intent(record, snapshot)
    try:
        assess(record, snapshot, sources, intent)
        state, reason, detail, current = 'disabled', 'unfenced_effect', 'evidence current; release disabled (OB-A1)', True
    except Refusal as refusal:
        state, reason, detail, current = refusal.state, refusal.reason, refusal.detail, False
    except (KeyError, TypeError) as error:
        raise ValueError('incomplete ON1 source') from error
    result = dict(schema='openwiz.ops-dispatch.v1', kind='result', operation_key=record['operation_key'],
                  intent_id=intent['id'], state=state, reason=reason, next='end', effects=[])
    return dict(result=checked(result, 'result'), evidence_current=current, detail=detail)


def check_on1_live(record, snapshot, sources, effect_boundary, *, base_ref='HEAD', graphql=None):
    record, snapshot = checked(record, 'on1'), checked(snapshot, 'snapshot')
    work_sources = read_sources(copy.deepcopy(sources))
    intent = bound_intent(record, snapshot)
    try:
        try:
            live_fleet = grants.read_live_fleet_policy(record['repository'], base_ref=base_ref, graphql=graphql)
            protected = grants.protected_paths(live_fleet)
        except ValueError as error:
            deny('refused', 'incomplete_read', f'live fleet policy unreadable: {error}')
        live_comments = {}
        if protected:
            for consumer in work_sources['consumers']:
                for idx, bundle in enumerate(consumer['grants']):
                    grant = bundle['grant']
                    touched = [p['path'] for p in (grant.get('paths') or ()) if type(p) is dict and type(p.get('path')) is str]
                    for change in bundle.get('changes') or ():
                        if type(change) is dict:
                            if type(change.get('path')) is str:
                                touched.append(change['path'])
                            if type(change.get('previous_path')) is str:
                                touched.append(change['previous_path'])
                    if not any(grants.is_protected(p, protected) for p in touched):
                        continue
                    try:
                        ref = grants.extract_grant_comment_ref(grant, bundle.get('grant_comment_ref'))
                    except ValueError as error:
                        deny('refused', 'stale_binding', str(error))
                    require(ref is not None, f"protected grant for consumer #{consumer['ticket']} names no comment reference")
                    try:
                        live = grants.read_protected_grant_evidence(
                            ref['repository'], ref['subject'], comment_id=ref['comment_id'],
                            database_id=ref['database_id'], ticket=consumer['ticket'],
                            base_ref=base_ref, graphql=graphql, fleet_md=live_fleet,
                        )
                    except ValueError as error:
                        msg = str(error)
                        reason = ('stale_binding' if any(w in msg for w in (
                            'not found', 'mismatch', 'another ticket', 'not linked', 'does not match'))
                            else 'incomplete_read')
                        deny('refused', reason, msg)
                    live_comments[(consumer['ticket'], idx)] = live['grant_comment']
        assess(record, snapshot, work_sources, intent, live_fleet=live_fleet, live_comments=live_comments)
        state, reason, detail, current = 'disabled', 'unfenced_effect', 'evidence current; release disabled (OB-A1)', True
    except Refusal as refusal:
        state, reason, detail, current = refusal.state, refusal.reason, refusal.detail, False
    except (KeyError, TypeError) as error:
        raise ValueError('incomplete ON1 source') from error
    result = dict(schema='openwiz.ops-dispatch.v1', kind='result', operation_key=record['operation_key'],
                  intent_id=intent['id'], state=state, reason=reason, next='end', effects=[])
    return dict(result=checked(result, 'result'), evidence_current=current, detail=detail)
