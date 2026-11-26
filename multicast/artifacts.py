import json

from .cohorts import coverage_row, key_of, member_for, recompute, scope, cohort_for
from .storage import clock, identifier, integer, one, require
from .transmission import custody, frame_for


TABLES = {'repair': 'repair_grants', 'loss': 'loss_grants'}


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


def deliver(db, args, *, kind):
    cohort, key = scope(db, args)
    policy = authority(db, args, kind, key)
    artifact = identifier(args.get('artifact'), 'artifact')
    require(one(db, 'SELECT 1 FROM artifacts WHERE artifact=?', (artifact,)) is None, 'artifact_exists')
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
            db.execute('INSERT INTO coverage VALUES (?,?,?,?,?,?,?)', (*key, seq, 'declared_loss', tick, artifact))
        db.execute('INSERT INTO artifact_items VALUES (?,?,?,?,?)', (artifact, seq, source, frame['fingerprint'], body))
        item = {'seq': seq, 'source': source, 'fingerprint': frame['fingerprint']}
        if body is not None:
            item['body'] = json.loads(body)
        items.append(item)
    outcome = {'status': 'repair_emitted' if kind == 'repair' else 'loss_declared', 'artifact': artifact, 'items': items}
    if kind == 'loss':
        outcome.update(recompute(db, key))
    return outcome

