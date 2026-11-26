from .storage import canonical, clock, digest, identifier, integer, one, require, rows


def channel_for(db, name):
    name = identifier(name, 'channel')
    channel = one(db, 'SELECT * FROM channels WHERE channel=?', (name,))
    require(channel is not None, 'unknown_channel')
    return channel


def custody(db, args):
    channel = channel_for(db, args.get('channel'))
    require(channel['custodian'] == args.get('custodian'), 'custodian_required')
    return channel


def create(db, args):
    name = identifier(args.get('channel'), 'channel')
    actor = identifier(args.get('custodian'), 'custodian')
    hot = integer(args.get('hot_window'), 'hot_window', 1)
    vault = integer(args.get('vault_window'), 'vault_window', hot + 1)
    require(one(db, 'SELECT 1 FROM channels WHERE channel=?', (name,)) is None, 'channel_exists')
    db.execute('INSERT INTO channels VALUES (?,?,?,?,1)', (name, actor, hot, vault))
    return {'status': 'channel_created', 'channel': name}


def bind(db, args):
    channel = custody(db, args)['channel']
    actor = identifier(args.get('actor'), 'actor')
    enabled = args.get('enabled', True)
    require(type(enabled) is bool, 'invalid_switch')
    db.execute('INSERT INTO transmitters VALUES (?,?,?) ON CONFLICT(channel,actor) '
               'DO UPDATE SET enabled=excluded.enabled', (channel, actor, enabled))
    return {'status': 'transmitter_bound' if enabled else 'transmitter_revoked'}


def frame_for(db, channel, seq):
    frame = one(db, 'SELECT * FROM frames WHERE channel=? AND seq=?', (channel, seq))
    require(frame is not None, 'unknown_frame', seq=seq)
    return frame


def send(db, args):
    settings = channel_for(db, args.get('channel'))
    channel = settings['channel']
    actor = identifier(args.get('actor'), 'actor')
    seq = integer(args.get('seq'), 'seq', 1)
    transmitter = one(db, 'SELECT enabled FROM transmitters WHERE channel=? AND actor=?', (channel, actor))
    require(transmitter and transmitter['enabled'], 'transmitter_required')
    require('body' in args, 'body_required')
    body = canonical(args['body'])
    require(len(body) <= 65536, 'body_too_large')
    fingerprint = digest(args['body'])
    if seq < settings['next_seq']:
        frame = frame_for(db, channel, seq)
        require(frame['actor'] == actor and frame['fingerprint'] == fingerprint, 'frame_immutable', seq=seq)
        return {'status': 'frame_duplicate', 'seq': seq, 'fingerprint': fingerprint}
    require(seq == settings['next_seq'], 'sequence_gap_at_sender', expected=settings['next_seq'])
    tick = clock(db)
    until = tick + settings['hot_window']
    db.execute('INSERT INTO frames VALUES (?,?,?,?,?,?)', (channel, seq, actor, tick, until, fingerprint))
    db.execute('INSERT INTO hot_payloads VALUES (?,?,?)', (channel, seq, body))
    db.execute('UPDATE channels SET next_seq=next_seq+1 WHERE channel=?', (channel,))
    return {'status': 'frame_sent', 'seq': seq, 'hot_until': until, 'fingerprint': fingerprint}


def preserve(db, args):
    settings = custody(db, args)
    channel = settings['channel']
    seq = integer(args.get('seq'), 'seq', 1)
    frame = frame_for(db, channel, seq)
    hot = one(db, 'SELECT body FROM hot_payloads WHERE channel=? AND seq=?', (channel, seq))
    require(hot and clock(db) < frame['hot_until'], 'hot_window_closed')
    expires = frame['sent_at'] + settings['vault_window']
    db.execute('INSERT OR IGNORE INTO vault_payloads VALUES (?,?,?,?)', (channel, seq, hot['body'], expires))
    return {'status': 'frame_preserved', 'seq': seq, 'expires': expires}


def advance(db, args):
    tick = integer(args.get('tick'), 'tick', clock(db))
    hot = rows(db, 'SELECT p.channel,p.seq FROM hot_payloads p JOIN frames f USING(channel,seq) '
                   'WHERE f.hot_until<=? ORDER BY p.channel,p.seq', (tick,))
    vault = rows(db, 'SELECT channel,seq FROM vault_payloads WHERE expires<=? ORDER BY channel,seq', (tick,))
    for table, items in [('hot_payloads', hot), ('vault_payloads', vault)]:
        db.executemany(f'DELETE FROM {table} WHERE channel=? AND seq=?', [(row['channel'], row['seq']) for row in items])
    db.execute('UPDATE virtual_clock SET tick=? WHERE anchor=1', (tick,))
    return {'status': 'retention_advanced', 'tick': tick, 'hot_evicted': hot, 'vault_evicted': vault}

