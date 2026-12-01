from .support import Scenario


class MulticastScenario(Scenario):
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
        for receiver in ['roof', 'street']:
            self.send('enroll', **self.coordinator, receiver=receiver)
        self.send('seal', **self.coordinator)
        self.send('grant_repair', **self.repair, custodian='vault', expires=30, vault_access=True)
        self.send('grant_loss', **self.loss, coordinator='captain', expires=30)

    def frames(self, count):
        return [self.send('send', **self.sender, seq=i, body={'reading': i}) for i in range(1, count + 1)]

    def ack(self, frame, receiver='roof', **params):
        identity = self.receive | {'actor': receiver, 'receiver': receiver}
        return self.send('ack', **(identity | params | {'seq': frame['seq'], 'fingerprint': frame['fingerprint']}))


class SelectiveRepairs(MulticastScenario):
    def test_out_of_order_repair_advances_the_slowest_cohort_member_only_after_ack(self):
        first, second, third = self.frames(3)
        for frame in [first, second, third]:
            self.ack(frame, 'street')
        self.ack(third)
        self.ack(first)
        self.send('preserve', **self.custody, seq=2)
        self.send('advance', tick=5)
        failed = self.ack(second, artifact='missing')
        self.assertEqual(failed['status'], 'repair_evidence_mismatch')
        result = self.send('repair', **self.repair, artifact='window', sequences=[2])
        self.assertEqual([(item['seq'], item['source']) for item in result['items']], [(2, 'vault')])
        self.assertEqual(self.view('cohorts')[0]['progress'], 1)
        self.assertEqual(self.ack(second, artifact='window')['cohort_progress'], 3)
        self.assertEqual(self.view('hot_payloads'), [])
        self.assertEqual(len(self.view('frames')), 3)
        self.assert_replay()

    def test_independent_artifact_authorities_resolve_the_same_expired_gap_differently(self):
        first, second = self.frames(2)
        self.send('preserve', **self.custody, seq=1)
        self.ack(second)
        self.ack(first, 'street')
        self.ack(second, 'street')
        same_gap = {'sequences': [1], 'artifact': 'handover'}
        self.assertEqual(self.send('declare_loss', **self.loss, **same_gap)['status'], 'hot_retention_active')
        self.send('advance', tick=5)
        self.assertEqual(self.send('repair', **self.loss, **same_gap)['status'], 'repair_grant_required')
        self.assertEqual(self.send('declare_loss', **self.repair, **same_gap)['status'], 'loss_grant_required')
        repair = self.send('repair', **self.repair, **same_gap)
        self.assertEqual(repair['items'][0]['body'], {'reading': 1})
        self.assertEqual(self.view('cohorts')[0]['progress'], 0)
        loss = self.send('declare_loss', **self.loss, **(same_gap | {'artifact': 'declaration'}))
        self.assertEqual(loss['status'], 'loss_drafted')
        self.assertNotIn('body', loss['items'][0])
        self.assertEqual(self.view('cohorts')[0]['progress'], 0)
        self.send('record_endpoint', **self.co, receiver='roof', artifact='handover',
                  endpoint='withdrawn', actor='medic')
        closed = self.send('commit_loss', **self.loss, artifact='declaration', basis='factual')
        self.assertEqual(closed['cohort_progress'], 2)
        self.assertEqual(self.ack(first, artifact='handover')['status'], 'already_declared_loss')
        self.assert_replay()

    def test_partial_bundle_rolls_back_and_can_recover_with_exact_available_gap(self):
        first, second = self.frames(2)
        self.send('preserve', **self.custody, seq=1)
        self.send('advance', tick=5)
        mixed = self.send('repair', **self.repair, artifact='mixed', sequences=[2, 1])
        self.assertEqual(mixed, {'status': 'repair_payload_unavailable', 'seq': 2})
        self.assertEqual(self.view('artifacts'), [])
        self.assertEqual(self.view('artifact_items'), [])
        recovery = self.send('repair', **self.repair, artifact='mixed', sequences=[1])
        self.assertEqual(recovery['status'], 'repair_emitted')
        self.ack(first, artifact='mixed')
        drafted = self.send('declare_loss', **self.loss, artifact='lost', sequences=[2])
        self.assertEqual(drafted['status'], 'loss_drafted')
        committed = self.send('commit_loss', **self.loss, artifact='lost', basis='factual')
        self.assertEqual(committed['receiver_cursor'], 2)
        self.assertEqual(self.ack(second)['status'], 'already_declared_loss')
        self.assert_replay()

    def test_hot_only_grant_cannot_read_vault_and_revocation_takes_effect(self):
        self.frames(1)
        self.send('preserve', **self.custody, seq=1)
        hot = self.repair | {'grant': 'hot-only'}
        self.send('grant_repair', **hot, custodian='vault', expires=30)
        self.assertEqual(self.send('repair', **hot, artifact='original', sequences=[1])['items'][0]['source'], 'hot')
        self.send('advance', tick=5)
        self.assertEqual(self.send('repair', **hot, artifact='missing', sequences=[1])['status'], 'repair_payload_unavailable')
        revocation = self.send('revoke_artifact_grant', **self.coordinator, kind='repair', grant='recover')
        self.assertEqual(revocation['status'], 'custodian_required')
        self.send('revoke_artifact_grant', **self.co, custodian='vault', kind='repair', grant='recover')
        self.assertEqual(self.send('repair', **self.repair, artifact='denied', sequences=[1])['status'], 'artifact_grant_inactive')
        self.assert_replay()

    def test_retention_eviction_has_exclusive_boundaries_independent_of_coverage(self):
        first, = self.frames(1)
        self.send('preserve', **self.custody, seq=1)
        self.ack(first)
        self.ack(first, 'street')
        self.send('advance', tick=4)
        self.assertEqual(len(self.view('hot_payloads')), 1)
        self.send('advance', tick=5)
        self.assertEqual(self.view('hot_payloads'), [])
        self.assertEqual(len(self.view('vault_payloads')), 1)
        self.send('advance', tick=15)
        self.assertEqual(self.view('vault_payloads'), [])
        self.assertEqual(self.view('cohorts')[0]['progress'], 1)
        self.assertEqual(len(self.view('frames')), 1)
        self.assert_replay()


class FrameAndRoster(MulticastScenario):
    def test_sender_sequence_and_immutable_evidence(self):
        self.assertEqual(self.send('send', **self.sender, seq=2, body=2)['expected'], 1)
        first, = self.frames(1)
        self.assertEqual(self.send('send', **self.sender, seq=1, body={'reading': 1})['status'], 'frame_duplicate')
        self.assertEqual(self.send('send', **self.sender, seq=1, body=2)['status'], 'frame_immutable')
        self.send('bind_transmitter', **self.sender, custodian='vault', enabled=False)
        self.assertEqual(self.send('send', **self.sender, seq=2, body=2)['status'], 'transmitter_required')
        self.assertEqual(self.view('frames')[0]['fingerprint'], first['fingerprint'])
        self.assert_replay()

    def test_roster_seal_and_separate_progress_for_cohorts(self):
        first, = self.frames(1)
        self.assertEqual(self.send('enroll', **self.coordinator, receiver='extra')['status'], 'roster_sealed')
        c2 = self.channel | {'cohort': 'east', 'coordinator': 'east-chief'}
        self.send('create_cohort', **c2, start_seq=1)
        self.assertEqual(self.send('seal', **c2)['status'], 'empty_roster')
        self.send('enroll', **c2, receiver='roof')
        self.assertEqual(self.ack(first, cohort='east')['status'], 'roster_not_sealed')
        self.send('seal', **c2)
        self.assertEqual(self.ack(first, cohort='east')['cohort_progress'], 1)
        self.assertEqual({r['cohort']: r['progress'] for r in self.view('cohorts')}, {'east': 1, 'west': 0})
        self.assert_replay()

    def test_receipt_digest_and_receiver_scope_checked_before_advancing(self):
        first, = self.frames(1)
        self.assertEqual(self.send('ack', **self.receive, seq=1, fingerprint='wrong')['status'], 'receipt_digest_mismatch')
        untrusted = self.receive | {'actor': 'street'}
        self.assertEqual(self.send('ack', **untrusted, seq=1, fingerprint=first['fingerprint'])['status'], 'receiver_required')
        self.assertEqual(self.view('coverage'), [])
        self.assertEqual(self.ack(first)['status'], 'receipt_accepted')
        self.assertEqual(self.ack(first)['status'], 'receipt_duplicate')
        self.assert_replay()

    def test_wrong_member_cannot_use_a_valid_repair_bundle(self):
        first, = self.frames(1)
        self.send('repair', **self.repair, artifact='roof-only', sequences=[1])
        self.assertEqual(self.ack(first, 'street', artifact='roof-only')['status'], 'repair_evidence_mismatch')
        self.assertEqual(self.ack(first, 'roof', artifact='roof-only')['status'], 'receipt_accepted')
        self.assert_replay()

