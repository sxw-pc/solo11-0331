import json

from .cohorts import coverage_row, key_of, member_for, recompute, scope, cohort_for, expire_loss_drafts
from .storage import clock, identifier, integer, one, require, rows
from .transmission import custody, frame_for


TABLES = {'repair': 'repair_grants', 'loss': 'loss_grants'}

BASES = ('factual', 'unknown_waiver')


def grant(db, args, *, kind):
    cohort = cohort_for(db, args)
    if kind == 'repair':
        custody(db, args)
    else:
        require(cohort['coordinator'] == args.get('coordinator'), 'coordinator_required')
    member = member_for(db, cohort, args.get('receiver'))
    actor = identifier(args.get('actor'), 'actor')
    grant_id = identifier(args.get('grant'), 'grant')
    expires = integer(args.get('expires'), 'expires', clock(db) + 1)
    require(one(db, 'SELECT 1 FROM repair_grants WHERE grant_id=? UNION ALL '
                    'SELECT 1 FROM loss_grants WHERE grant_id=?', (grant_id, grant_id)) is None, 'grant_exists')
    params = (grant_id, *key_of(cohort), actor, member['receiver'], expires)
    if kind == 'repair':
        vault = args.get('vault_access', False)
        require(type(vault) is bool, 'invalid_vault_scope')
        db.execute('INSERT INTO repair_grants VALUES (?,?,?,?,?,?,?,0)', (*params, vault))
    else:
        db.execute('INSERT INTO loss_grants VALUES (?,?,?,?,?,?,0)', params)
    return {'status': f'{kind}_grant_issued', 'grant': grant_id}


def revoke(db, args):
    cohort = cohort_for(db, args)
    kind = args.get('kind')
    require(isinstance(kind, str) and kind in TABLES, 'unknown_grant_kind')
    if kind == 'repair':
        custody(db, args)
    else:
        require(cohort['coordinator'] == args.get('coordinator'), 'coordinator_required')
    grant_id = identifier(args.get('grant'), 'grant')
    result = db.execute(f'UPDATE {TABLES[kind]} SET revoked=1 WHERE grant_id=? AND channel=? AND cohort=?',
                        (grant_id, *key_of(cohort)))
    require(result.rowcount == 1, 'unknown_grant')
    return {'status': 'artifact_grant_revoked', 'grant': grant_id}


def authority(db, args, kind, scope_key):
    grant_id = identifier(args.get('grant'), 'grant')
    policy = one(db, f'SELECT * FROM {TABLES[kind]} WHERE grant_id=?', (grant_id,))
    require(policy and (policy['channel'], policy['cohort'], policy['receiver']) == scope_key
            and policy['actor'] == args.get('actor'), f'{kind}_grant_required')
    require(not policy['revoked'] and clock(db) < policy['expires'], 'artifact_grant_inactive')
    return policy


def select_gaps(db, args, cohort, key):
    seqs = args.get('sequences')
    require(isinstance(seqs, list) and 1 <= len(seqs) <= 100, 'invalid_selection')
    indexes = [integer(seq, 'seq', cohort['start_seq']) for seq in seqs]
    require(len(set(indexes)) == len(indexes), 'duplicate_selection')
    for seq in sorted(indexes):
        frame = frame_for(db, key[0], seq)
        require(coverage_row(db, key, seq) is None, 'sequence_already_resolved', seq=seq)
        yield frame


def repair_part(db, key, frame, policy):
    params = (key[0], frame['seq'])
    payload = one(db, 'SELECT body FROM hot_payloads WHERE channel=? AND seq=?', params)
    if payload:
        return 'hot', payload['body']
    vault = one(db, 'SELECT body FROM vault_payloads WHERE channel=? AND seq=?', params)
    require(policy['vault_access'] and vault, 'repair_payload_unavailable', seq=frame['seq'])
    return 'vault', vault['body']


def repair_round(db, key):
    return one(db, "SELECT COUNT(*) AS n FROM artifacts WHERE kind='repair' "
                   'AND channel=? AND cohort=? AND receiver=?', key)['n']


def deliver(db, args, *, kind):
    cohort, key = scope(db, args)
    policy = authority(db, args, kind, key)
    artifact = identifier(args.get('artifact'), 'artifact')
    require(one(db, 'SELECT 1 FROM artifacts WHERE artifact=?', (artifact,)) is None, 'artifact_exists')
    if kind == 'loss':
        pending = one(db, "SELECT 1 FROM loss_drafts WHERE channel=? AND cohort=? AND receiver=? AND state='pending'",
                      key)
        require(pending is None, 'loss_draft_pending')
    tick = clock(db)
    items = []
    db.execute('INSERT INTO artifacts VALUES (?,?,?,?,?,?,?)', (artifact, kind, *key, policy['grant_id'], tick))
    for frame in select_gaps(db, args, cohort, key):
        seq = frame['seq']
        if kind == 'repair':
            source, body = repair_part(db, key, frame, policy)
        else:
            require(tick >= frame['hot_until'], 'hot_retention_active', seq=seq, until=frame['hot_until'])
            source, body = 'retention_lapsed', None
        db.execute('INSERT INTO artifact_items VALUES (?,?,?,?,?)', (artifact, seq, source, frame['fingerprint'], body))
        item = {'seq': seq, 'source': source, 'fingerprint': frame['fingerprint']}
        if body is not None:
            item['body'] = json.loads(body)
        items.append(item)
    if kind == 'repair':
        # A newer repair round supersedes any loss draft still awaiting closure.
        expire_loss_drafts(db, key)
        return {'status': 'repair_emitted', 'artifact': artifact, 'items': items}
    # Loss authority only opens a reviewable draft pinned to the current repair
    # round. It never reads retained payloads and never writes coverage here.
    round_no = repair_round(db, key)
    db.execute('INSERT INTO loss_drafts VALUES (?,?,?,?,?,?,?,NULL,NULL)', (artifact, *key, round_no, tick, 'pending'))
    return {'status': 'loss_drafted', 'artifact': artifact, 'repair_round': round_no, 'items': items}


def draft_for(db, key, artifact):
    draft = one(db, 'SELECT * FROM loss_drafts WHERE artifact=? AND channel=? AND cohort=? AND receiver=?',
                (artifact, *key))
    require(draft is not None, 'unknown_loss_draft')
    return draft


def commit(db, args):
    cohort, key = scope(db, args)
    authority(db, args, 'loss', key)
    artifact = identifier(args.get('artifact'), 'artifact')
    draft = draft_for(db, key, artifact)
    require(draft['state'] == 'pending', 'loss_draft_not_pending', state=draft['state'])
    items = rows(db, 'SELECT seq FROM artifact_items WHERE artifact=? ORDER BY seq', (artifact,))
    # Re-check the repair round and current knowledge before closing anything:
    # an ack adopted or a repair emitted since drafting must have expired it.
    current = repair_round(db, key) == draft['repair_round']
    current = current and all(coverage_row(db, key, item['seq']) is None for item in items)
    require(current, 'loss_draft_stale')
    basis = args.get('basis')
    require(basis in BASES, 'invalid_basis')
    tick = clock(db)
    if basis == 'factual':
        # Factual loss: receiver and transmitter have jointly closed the round,
        # i.e. every repair artifact carries a receive-or-withdraw endpoint and
        # the target is still missing. A missing ack alone never suffices.
        open_artifacts = rows(db, "SELECT a.artifact FROM artifacts a "
                                  "WHERE a.kind='repair' AND a.channel=? AND a.cohort=? AND a.receiver=? "
                                  'AND NOT EXISTS (SELECT 1 FROM artifact_endpoints e WHERE e.artifact=a.artifact) '
                                  'ORDER BY a.artifact', key)
        require(not open_artifacts, 'repair_round_open', artifacts=[row['artifact'] for row in open_artifacts])
    else:
        # Unknown waiver: both parties drop a still-unknown outcome, bounded by
        # the receiver's consent and the coordinator's licensed quota. One quota
        # is really consumed and the outcome is recorded as unknown, not as a
        # determined physical loss.
        require(one(db, 'SELECT 1 FROM receiver_consents WHERE draft=?', (artifact,)) is not None,
                'receiver_consent_required')
        license_id = args.get('license')
        permit = one(db, 'SELECT * FROM waiver_licenses WHERE license_id=?', (license_id,)) \
            if isinstance(license_id, str) else None
        require(permit and (permit['channel'], permit['cohort'], permit['receiver']) == key,
                'waiver_license_required')
        require(tick < permit['expires'], 'waiver_license_inactive')
        require(permit['used'] < permit['quota'], 'waiver_quota_exhausted')
        db.execute('UPDATE waiver_licenses SET used=used+1 WHERE license_id=?', (license_id,))
    for item in items:
        db.execute('INSERT INTO coverage VALUES (?,?,?,?,?,?,?,?)',
                   (*key, item['seq'], 'declared_loss', tick, artifact, basis))
    db.execute("UPDATE loss_drafts SET state='committed', basis=?, decided=? WHERE artifact=?",
               (basis, tick, artifact))
    return {'status': 'loss_committed', 'artifact': artifact, 'basis': basis, **recompute(db, key)}


def record_endpoint(db, args):
    cohort, key = scope(db, args)
    artifact = identifier(args.get('artifact'), 'artifact')
    item = one(db, "SELECT g.actor AS sender FROM artifacts a JOIN repair_grants g ON g.grant_id=a.grant_id "
                   "WHERE a.artifact=? AND a.channel=? AND a.cohort=? AND a.receiver=? AND a.kind='repair'",
               (artifact, *key))
    require(item is not None, 'unknown_artifact')
    endpoint = args.get('endpoint')
    require(endpoint in ('received', 'withdrawn'), 'invalid_endpoint')
    actor = identifier(args.get('actor'), 'actor')
    if endpoint == 'received':
        require(actor == key[2], 'receiver_required')
    else:
        require(actor == item['sender'], 'transmitter_required')
    require(one(db, 'SELECT 1 FROM artifact_endpoints WHERE artifact=?', (artifact,)) is None, 'endpoint_exists')
    db.execute('INSERT INTO artifact_endpoints VALUES (?,?,?,?)', (artifact, endpoint, actor, clock(db)))
    return {'status': 'endpoint_recorded', 'artifact': artifact, 'endpoint': endpoint}


def record_consent(db, args):
    cohort, key = scope(db, args)
    require(args.get('actor') == key[2], 'receiver_required')
    artifact = identifier(args.get('draft'), 'draft')
    draft = draft_for(db, key, artifact)
    require(draft['state'] == 'pending', 'loss_draft_not_pending', state=draft['state'])
    require(one(db, 'SELECT 1 FROM receiver_consents WHERE draft=?', (artifact,)) is None, 'consent_exists')
    db.execute('INSERT INTO receiver_consents VALUES (?,?,?)', (artifact, key[2], clock(db)))
    return {'status': 'consent_recorded', 'draft': artifact}


def issue_license(db, args):
    cohort = cohort_for(db, args)
    require(cohort['coordinator'] == args.get('coordinator'), 'coordinator_required')
    member = member_for(db, cohort, args.get('receiver'))
    license_id = identifier(args.get('license'), 'license')
    quota = integer(args.get('quota'), 'quota', 1)
    expires = integer(args.get('expires'), 'expires', clock(db) + 1)
    require(one(db, 'SELECT 1 FROM waiver_licenses WHERE license_id=?', (license_id,)) is None, 'license_exists')
    db.execute('INSERT INTO waiver_licenses VALUES (?,?,?,?,?,?,0,?)',
               (license_id, *key_of(cohort), member['receiver'], cohort['coordinator'], quota, expires))
    return {'status': 'waiver_license_issued', 'license': license_id}

