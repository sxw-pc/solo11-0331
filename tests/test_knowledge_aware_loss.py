from .support import Scenario


class KnowledgeAwareLoss(Scenario):
    """One receiver, two frames, one repair round and one loss draft per history."""

    def setUp(self):
        super().setUp()
        self.channel = {'channel': 'alerts'}
        self.co = self.channel | {'cohort': 'west'}
        self.sender = self.channel | {'actor': 'radio'}
        self.custody = self.channel | {'custodian': 'vault'}
        self.coordinator = self.co | {'coordinator': 'captain'}
        self.receive = self.co | {'receiver': 'roof', 'actor': 'roof'}
        self.repair = self.co | {'receiver': 'roof', 'actor': 'medic', 'grant': 'recover'}
        self.loss = self.repair | {'grant': 'waive'}
        self.send('create_channel', **self.custody, hot_window=5, vault_window=15)
        self.send('bind_transmitter', **self.sender, custodian='vault')
        self.send('create_cohort', **self.coordinator, start_seq=1)
        self.send('enroll', **self.coordinator, receiver='roof')
        self.send('seal', **self.coordinator)
        self.send('grant_repair', **self.repair, custodian='vault', expires=30, vault_access=True)
        self.send('grant_loss', **self.loss, coordinator='captain', expires=30)

    def prepare_gap(self):
        # Frame 1 is preserved into the vault only; frame 2 is acknowledged directly.
        first = self.send('send', **self.sender, seq=1, body={'reading': 1})
        second = self.send('send', **self.sender, seq=2, body={'reading': 2})
        self.send('preserve', **self.custody, seq=1)
        self.ack(second)
        self.send('advance', tick=5)  # hot retention of frame 1 ends at tick 5
        return first, second

    def ack(self, frame, **params):
        return self.send('ack', **(self.receive | params | {'seq': frame['seq'], 'fingerprint': frame['fingerprint']}))

    def emit_repair(self, artifact):
        return self.send('repair', **self.repair, artifact=artifact, sequences=[1])

    def draft(self, artifact='draft-1'):
        return self.send('declare_loss', **self.loss, artifact=artifact, sequences=[1])

    def commit(self, artifact='draft-1', **params):
        return self.send('commit_loss', **(self.loss | {'artifact': artifact} | params))

    def endpoint(self, artifact, endpoint, actor):
        return self.send('record_endpoint', **self.co, receiver='roof',
                         artifact=artifact, endpoint=endpoint, actor=actor)

    def draft_row(self, artifact='draft-1'):
        found = [row for row in self.view('loss_drafts') if row['artifact'] == artifact]
        return found[0] if found else None

    def coverage_for(self, seq):
        found = [row for row in self.view('coverage') if row['seq'] == seq]
        return found[0] if found else None

    def cursor(self):
        return self.view('members')[0]['cursor']


class DraftVersusInflightRepair(KnowledgeAwareLoss):
    def test_ack_arriving_after_drafting_stales_the_draft_and_wins_the_gap(self):
        first, second = self.prepare_gap()
        self.send('advance', tick=6)
        emitted = self.emit_repair('r1')
        self.assertEqual(emitted['status'], 'repair_emitted')
        # A sent artifact is not a received frame: nothing is resolved by emitting it.
        self.assertIsNone(self.coverage_for(1))
        self.assertEqual(self.view('artifact_endpoints'), [])
        self.assertEqual(self.cursor(), 0)
        self.send('advance', tick=7)
        drafted = self.draft()
        self.assertEqual(drafted['status'], 'loss_drafted')
        self.assertEqual(drafted['repair_round'], 1)
        # The draft resolves nothing either, and loss authority never saw the vault body.
        self.assertIsNone(self.coverage_for(1))
        self.assertNotIn('body', drafted['items'][0])
        loss_items = [row for row in self.view('artifact_items') if row['artifact'] == 'draft-1']
        self.assertIsNone(loss_items[0]['body'])
        self.assertEqual(len(self.view('vault_payloads')), 1)
        self.assertEqual(self.draft_row()['state'], 'pending')
        self.assertEqual(self.cursor(), 0)
        self.send('advance', tick=8)
        arrived = self.ack(first, artifact='r1')
        self.assertEqual(arrived['status'], 'receipt_accepted')
        self.assertEqual(self.coverage_for(1)['state'], 'received')
        self.assertEqual(self.coverage_for(1)['basis'], 'ack')
        # Adopting the ack invalidated the pending candidate.
        self.assertEqual(self.draft_row()['state'], 'stale')
        endpoint = self.view('artifact_endpoints')[0]
        self.assertEqual((endpoint['artifact'], endpoint['endpoint']), ('r1', 'received'))
        self.send('advance', tick=9)
        late = self.commit(basis='factual')
        self.assertEqual(late['status'], 'loss_draft_not_pending')
        self.assertEqual(late['state'], 'stale')
        # The received coverage survives the rejected late commit.
        self.assertEqual(self.coverage_for(1)['state'], 'received')
        self.assertEqual(self.cursor(), 2)
        self.assert_replay()

    def test_a_newer_repair_round_expires_a_pending_draft(self):
        first, second = self.prepare_gap()
        self.send('advance', tick=6)
        self.emit_repair('r1')
        self.send('advance', tick=7)
        self.draft()
        self.assertEqual(self.draft_row()['state'], 'pending')
        self.send('advance', tick=8)
        self.assertEqual(self.emit_repair('r2')['status'], 'repair_emitted')
        # Emitting a newer repair expired the original draft as well.
        self.assertEqual(self.draft_row()['state'], 'stale')
        self.send('advance', tick=9)
        self.assertEqual(self.commit(basis='factual')['status'], 'loss_draft_not_pending')
        self.assertIsNone(self.coverage_for(1))
        self.assertEqual(self.cursor(), 0)
        self.assert_replay()


class AttestedWaiver(KnowledgeAwareLoss):
    def test_unknown_waiver_consumes_consent_and_quota_and_survives_late_arrival(self):
        first, second = self.prepare_gap()
        self.send('advance', tick=6)
        self.emit_repair('r1')
        self.send('advance', tick=7)
        self.draft()
        self.assertEqual(self.draft('draft-2')['status'], 'loss_draft_pending')
        # No ack exists for frame 1, yet that alone triggers neither closure:
        # the factual route waits for round endpoints, the waiver route for consent.
        factual = self.commit(basis='factual')
        self.assertEqual(factual['status'], 'repair_round_open')
        self.assertEqual(factual['artifacts'], ['r1'])
        waived = self.commit(basis='unknown_waiver', license='lic-1')
        self.assertEqual(waived['status'], 'receiver_consent_required')
        self.assertEqual(self.draft_row()['state'], 'pending')
        # Consent belongs to the receiver alone.
        stranger = self.co | {'receiver': 'roof', 'actor': 'captain', 'draft': 'draft-1'}
        self.assertEqual(self.send('record_consent', **stranger)['status'], 'receiver_required')
        consented = self.send('record_consent', **self.receive, draft='draft-1')
        self.assertEqual(consented['status'], 'consent_recorded')
        self.assertEqual(self.commit(basis='unknown_waiver', license='nope')['status'], 'waiver_license_required')
        # The coordinator licenses a bounded quota of unknown waivers.
        permit = self.co | {'receiver': 'roof', 'license': 'lic-1', 'quota': 1, 'expires': 30}
        self.assertEqual(self.send('issue_waiver_license', **permit, coordinator='roof')['status'],
                         'coordinator_required')
        self.assertEqual(self.send('issue_waiver_license', **permit, coordinator='captain')['status'],
                         'waiver_license_issued')
        # Consent and license are not endpoints: the factual route still waits.
        self.assertEqual(self.commit(basis='factual')['status'], 'repair_round_open')
        closed = self.commit(basis='unknown_waiver', license='lic-1')
        self.assertEqual(closed['status'], 'loss_committed')
        self.assertEqual(closed['basis'], 'unknown_waiver')
        self.assertEqual(closed['receiver_cursor'], 2)
        row = self.coverage_for(1)
        self.assertEqual((row['state'], row['basis'], row['decided_at']), ('declared_loss', 'unknown_waiver', 7))
        self.assertEqual(self.draft_row()['state'], 'committed')
        permit_row = self.view('waiver_licenses')[0]
        self.assertEqual((permit_row['used'], permit_row['quota']), (1, 1))
        self.assertEqual(self.commit(basis='unknown_waiver', license='lic-1')['status'], 'loss_draft_not_pending')
        self.send('advance', tick=8)
        # The late physical arrival leaves an observation but rewrites nothing:
        # no received state, no second watermark push.
        observed = self.ack(first, artifact='r1')
        self.assertEqual(observed['status'], 'arrival_observed')
        row = self.coverage_for(1)
        self.assertEqual((row['state'], row['basis'], row['decided_at']), ('declared_loss', 'unknown_waiver', 7))
        self.assertEqual(self.cursor(), 2)
        self.assertEqual(self.view('cohorts')[0]['progress'], 2)
        endpoint = self.view('artifact_endpoints')[0]
        self.assertEqual((endpoint['artifact'], endpoint['endpoint'], endpoint['actor']), ('r1', 'received', 'roof'))
        self.assertEqual(self.ack(first)['status'], 'already_declared_loss')
        self.assert_replay()


class FactualClosure(KnowledgeAwareLoss):
    def test_joint_round_endpoints_close_the_loss_factually(self):
        first, second = self.prepare_gap()
        self.send('advance', tick=6)
        self.emit_repair('r1')
        self.send('advance', tick=7)
        self.assertEqual(self.commit(basis='factual')['status'], 'unknown_loss_draft')
        self.draft()
        self.assertEqual(self.commit(basis='educated-guess')['status'], 'invalid_basis')
        # Endpoint attestation is bound to the receiving and transmitting roles.
        self.assertEqual(self.endpoint('r1', 'received', 'medic')['status'], 'receiver_required')
        self.assertEqual(self.endpoint('r1', 'withdrawn', 'roof')['status'], 'transmitter_required')
        self.assertEqual(self.endpoint('r1', 'lost', 'medic')['status'], 'invalid_endpoint')
        self.assertEqual(self.endpoint('draft-1', 'withdrawn', 'medic')['status'], 'unknown_artifact')
        self.assertEqual(self.commit(basis='factual')['status'], 'repair_round_open')
        self.assertEqual(self.endpoint('r1', 'withdrawn', 'medic')['status'], 'endpoint_recorded')
        self.assertEqual(self.endpoint('r1', 'received', 'roof')['status'], 'endpoint_exists')
        closed = self.commit(basis='factual')
        self.assertEqual(closed['status'], 'loss_committed')
        self.assertEqual(closed['basis'], 'factual')
        row = self.coverage_for(1)
        self.assertEqual((row['state'], row['basis']), ('declared_loss', 'factual'))
        self.assertEqual(self.cursor(), 2)
        self.send('advance', tick=8)
        self.assertEqual(self.ack(first)['status'], 'already_declared_loss')
        self.assertEqual(self.coverage_for(1)['state'], 'declared_loss')
        self.assert_replay()
