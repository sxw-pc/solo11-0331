from .storage import clock, identifier, integer, one, require, rows
from .transmission import channel_for, frame_for


def cohort_for(db, args):
    channel = channel_for(db, args.get('channel'))
    cohort = identifier(args.get('cohort'), 'cohort')
    row = one(db, 'SELECT * FROM cohorts WHERE channel=? AND cohort=?', (channel['channel'], cohort))
    require(row is not None, 'unknown_cohort')
    return row


def key_of(cohort):
    return cohort['channel'], cohort['cohort']


def member_for(db, cohort, receiver):
    receiver = identifier(receiver, 'receiver')
    member = one(db, 'SELECT * FROM members WHERE channel=? AND cohort=? AND receiver=?', (*key_of(cohort), receiver))
    require(member is not None, 'unknown_receiver')
    return member


def create(db, args):
    channel = channel_for(db, args.get('channel'))
    actor = identifier(args.get('coordinator'), 'coordinator')
    name = identifier(args.get('cohort'), 'cohort')
    start = integer(args.get('start_seq'), 'start_seq', 1, channel['next_seq'])
    key = channel['channel'], name
    require(one(db, 'SELECT 1 FROM cohorts WHERE channel=? AND cohort=?', key) is None, 'cohort_exists')
    db.execute('INSERT INTO cohorts VALUES (?,?,?,?,?,0)', (*key, actor, start, start - 1))
    return {'status': 'cohort_created', 'cohort': name, 'start_seq': start}


def enroll(db, args):
    cohort = cohort_for(db, args)
    require(cohort['coordinator'] == args.get('coordinator'), 'coordinator_required')
    require(not cohort['sealed'], 'roster_sealed')
    name = identifier(args.get('receiver'), 'receiver')
    key = (*key_of(cohort), name)
    require(one(db, 'SELECT 1 FROM members WHERE channel=? AND cohort=? AND receiver=?', key) is None, 'receiver_exists')
    db.execute('INSERT INTO members VALUES (?,?,?,?)', (*key, cohort['start_seq'] - 1))
    return {'status': 'receiver_enrolled', 'receiver': name}


def seal(db, args):
    cohort = cohort_for(db, args)
    require(cohort['coordinator'] == args.get('coordinator'), 'coordinator_required')
    key = key_of(cohort)
    require(one(db, 'SELECT 1 FROM members WHERE channel=? AND cohort=? LIMIT 1', key), 'empty_roster')
    db.execute('UPDATE cohorts SET sealed=1 WHERE channel=? AND cohort=?', key)
    return {'status': 'roster_sealed', 'cohort': cohort['cohort']}


def scope(db, args):
    cohort = cohort_for(db, args)
    require(cohort['sealed'], 'roster_not_sealed')
    member = member_for(db, cohort, args.get('receiver'))
    return cohort, (*key_of(cohort), member['receiver'])


def coverage_row(db, key, seq):
    return one(db, 'SELECT * FROM coverage WHERE channel=? AND cohort=? AND receiver=? AND seq=?', (*key, seq))


def recompute(db, key):
    member = one(db, 'SELECT cursor FROM members WHERE channel=? AND cohort=? AND receiver=?', key)
    cursor = member['cursor']
    resolved = rows(db, 'SELECT seq FROM coverage WHERE channel=? AND cohort=? AND receiver=? AND seq>? ORDER BY seq', (*key, cursor))
    for row in resolved:
        if row['seq'] != cursor + 1:
            break
        cursor += 1
    db.execute('UPDATE members SET cursor=? WHERE channel=? AND cohort=? AND receiver=?', (cursor, *key))
    group = db.execute('SELECT min(cursor) FROM members WHERE channel=? AND cohort=?', key[:2]).fetchone()[0]
    db.execute('UPDATE cohorts SET progress=? WHERE channel=? AND cohort=?', (group, *key[:2]))
    return {'receiver_cursor': cursor, 'cohort_progress': group}


def expire_loss_drafts(db, key):
    db.execute("UPDATE loss_drafts SET state='stale' "
               'WHERE channel=? AND cohort=? AND receiver=? AND state=?', (*key, 'pending'))


def repair_evidence(db, key, artifact, seq):
    return one(db, 'SELECT 1 FROM artifacts a JOIN artifact_items i USING(artifact) '
                   'WHERE a.artifact=? AND a.channel=? AND a.cohort=? AND a.receiver=? AND i.seq=? AND a.kind=?',
               (artifact, *key, seq, 'repair'))


def observe_arrival(db, key, artifact, tick):
    if one(db, 'SELECT 1 FROM artifact_endpoints WHERE artifact=?', (artifact,)) is not None:
        return False
    db.execute('INSERT INTO artifact_endpoints VALUES (?,?,?,?)', (artifact, 'received', key[2], tick))
    return True


def ack(db, args):
    cohort, key = scope(db, args)
    require(args.get('actor') == key[2], 'receiver_required')
    seq = integer(args.get('seq'), 'seq', cohort['start_seq'])
    frame = frame_for(db, key[0], seq)
    require(frame['fingerprint'] == args.get('fingerprint'), 'receipt_digest_mismatch', seq=seq)
    artifact = args.get('artifact')
    if artifact is not None:
        artifact = identifier(artifact, 'artifact')
        require(repair_evidence(db, key, artifact, seq) is not None, 'repair_evidence_mismatch', seq=seq)
    before = coverage_row(db, key, seq)
    tick = clock(db)
    if before:
        if before['state'] == 'received':
            return {'status': 'receipt_duplicate', 'seq': seq, **recompute(db, key)}
        # The gap was already closed as a loss. A physical arrival now only
        # leaves an endpoint observation; it must not rewrite the closed
        # coverage or push the watermark again.
        observed = artifact is not None and observe_arrival(db, key, artifact, tick)
        require(observed, 'already_declared_loss', seq=seq)
        return {'status': 'arrival_observed', 'seq': seq, 'artifact': artifact}
    db.execute('INSERT INTO coverage VALUES (?,?,?,?,?,?,?,?)',
               (*key, seq, 'received', tick, artifact or 'direct', 'ack'))
    if artifact is not None:
        observe_arrival(db, key, artifact, tick)
    expire_loss_drafts(db, key)
    return {'status': 'receipt_accepted', 'seq': seq, **recompute(db, key)}

