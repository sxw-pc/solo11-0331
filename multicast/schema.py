PROJECTIONS = (
    'virtual_clock',
    'channels',
    'transmitters',
    'frames',
    'hot_payloads',
    'vault_payloads',
    'cohorts',
    'members',
    'coverage',
    'repair_grants',
    'loss_grants',
    'artifacts',
    'artifact_items',
    'artifact_endpoints',
    'loss_drafts',
    'receiver_consents',
    'waiver_licenses',
)

SCHEMA = '''

CREATE TABLE IF NOT EXISTS command_journal (
 seq INTEGER PRIMARY KEY, request_id TEXT NOT NULL UNIQUE, raw TEXT NOT NULL,
 result TEXT NOT NULL, fingerprint TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS journal_head (
 anchor INTEGER PRIMARY KEY CHECK(anchor=1), seq INTEGER NOT NULL, fingerprint TEXT
);
INSERT OR IGNORE INTO journal_head VALUES (1,0,NULL);
CREATE TABLE IF NOT EXISTS virtual_clock (
 anchor INTEGER PRIMARY KEY CHECK(anchor=1), tick INTEGER NOT NULL CHECK(tick>=0)
);
INSERT OR IGNORE INTO virtual_clock VALUES (1,0);


CREATE TABLE IF NOT EXISTS channels (
 channel TEXT PRIMARY KEY, custodian TEXT NOT NULL, hot_window INTEGER NOT NULL, vault_window INTEGER NOT NULL,
 next_seq INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS transmitters (
 channel TEXT REFERENCES channels(channel), actor TEXT NOT NULL, enabled INTEGER NOT NULL,
 PRIMARY KEY(channel,actor)
);
CREATE TABLE IF NOT EXISTS frames (
 channel TEXT REFERENCES channels(channel), seq INTEGER NOT NULL, actor TEXT NOT NULL,
 sent_at INTEGER NOT NULL, hot_until INTEGER NOT NULL, fingerprint TEXT NOT NULL,
 PRIMARY KEY(channel,seq)
);
CREATE TABLE IF NOT EXISTS hot_payloads (
 channel TEXT NOT NULL, seq INTEGER NOT NULL, body TEXT NOT NULL, PRIMARY KEY(channel,seq),
 FOREIGN KEY(channel,seq) REFERENCES frames(channel,seq)
);
CREATE TABLE IF NOT EXISTS vault_payloads (
 channel TEXT NOT NULL, seq INTEGER NOT NULL, body TEXT NOT NULL, expires INTEGER NOT NULL,
 PRIMARY KEY(channel,seq), FOREIGN KEY(channel,seq) REFERENCES frames(channel,seq)
);
CREATE TABLE IF NOT EXISTS cohorts (
 channel TEXT REFERENCES channels(channel), cohort TEXT NOT NULL, coordinator TEXT NOT NULL,
 start_seq INTEGER NOT NULL, progress INTEGER NOT NULL, sealed INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(channel,cohort)
);
CREATE TABLE IF NOT EXISTS members (
 channel TEXT NOT NULL, cohort TEXT NOT NULL, receiver TEXT NOT NULL,
 cursor INTEGER NOT NULL, PRIMARY KEY(channel,cohort,receiver),
 FOREIGN KEY(channel,cohort) REFERENCES cohorts(channel,cohort)
);
CREATE TABLE IF NOT EXISTS coverage (
 channel TEXT NOT NULL, cohort TEXT NOT NULL, receiver TEXT NOT NULL, seq INTEGER NOT NULL,
 state TEXT NOT NULL, decided_at INTEGER NOT NULL, source TEXT NOT NULL, basis TEXT NOT NULL,
 PRIMARY KEY(channel,cohort,receiver,seq), FOREIGN KEY(channel,seq) REFERENCES frames(channel,seq),
 FOREIGN KEY(channel,cohort,receiver) REFERENCES members(channel,cohort,receiver)
);
CREATE TABLE IF NOT EXISTS repair_grants (
 grant_id TEXT PRIMARY KEY, channel TEXT NOT NULL, cohort TEXT NOT NULL, actor TEXT NOT NULL,
 receiver TEXT NOT NULL, expires INTEGER NOT NULL, vault_access INTEGER NOT NULL, revoked INTEGER NOT NULL DEFAULT 0,
 FOREIGN KEY(channel,cohort,receiver) REFERENCES members(channel,cohort,receiver)
);
CREATE TABLE IF NOT EXISTS loss_grants (
 grant_id TEXT PRIMARY KEY, channel TEXT NOT NULL, cohort TEXT NOT NULL, actor TEXT NOT NULL,
 receiver TEXT NOT NULL, expires INTEGER NOT NULL, revoked INTEGER NOT NULL DEFAULT 0,
 FOREIGN KEY(channel,cohort,receiver) REFERENCES members(channel,cohort,receiver)
);
CREATE TABLE IF NOT EXISTS artifacts (
 artifact TEXT PRIMARY KEY, kind TEXT NOT NULL, channel TEXT NOT NULL, cohort TEXT NOT NULL, receiver TEXT NOT NULL,
 grant_id TEXT NOT NULL, generated INTEGER NOT NULL, FOREIGN KEY(channel,cohort,receiver) REFERENCES members(channel,cohort,receiver)
);
CREATE TABLE IF NOT EXISTS artifact_items (
 artifact TEXT REFERENCES artifacts(artifact), seq INTEGER NOT NULL, source TEXT NOT NULL,
 fingerprint TEXT NOT NULL, body TEXT, PRIMARY KEY(artifact,seq)
);
CREATE TABLE IF NOT EXISTS artifact_endpoints (
 artifact TEXT PRIMARY KEY REFERENCES artifacts(artifact),
 endpoint TEXT NOT NULL, actor TEXT NOT NULL, recorded INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS loss_drafts (
 artifact TEXT PRIMARY KEY REFERENCES artifacts(artifact),
 channel TEXT NOT NULL, cohort TEXT NOT NULL, receiver TEXT NOT NULL,
 repair_round INTEGER NOT NULL, created INTEGER NOT NULL,
 state TEXT NOT NULL, basis TEXT, decided INTEGER
);
CREATE TABLE IF NOT EXISTS receiver_consents (
 draft TEXT PRIMARY KEY REFERENCES loss_drafts(artifact),
 receiver TEXT NOT NULL, recorded INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS waiver_licenses (
 license_id TEXT PRIMARY KEY, channel TEXT NOT NULL, cohort TEXT NOT NULL, receiver TEXT NOT NULL,
 coordinator TEXT NOT NULL, quota INTEGER NOT NULL, used INTEGER NOT NULL DEFAULT 0, expires INTEGER NOT NULL,
 FOREIGN KEY(channel,cohort,receiver) REFERENCES members(channel,cohort,receiver)
);

'''
