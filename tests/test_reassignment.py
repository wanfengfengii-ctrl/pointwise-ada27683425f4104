import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from check_reassignment_baseline import JsonRelay
from tests.fixtures import DeskTestCase
from tests.http_client import (
    Request,
    finish_request,
    mark_request,
    receipt_request,
)

ROOT = Path(__file__).resolve().parents[1]


def reassign_request(body: dict) -> Request:
    return Request('POST', '/reassignments', body)


def reassign_lookup(reassignment_id: str) -> Request:
    return Request('GET', f'/reassignments/{reassignment_id}')


class ReassignmentDrillTests(DeskTestCase):
    def setUp(self):
        super().setUp()
        self.inputs = json.loads(
            (ROOT / 'samples' / 'reassignment.json').read_text(encoding='utf-8')
        )
        self.back = self.start_desk('back')
        self.desk.stop()
        self.desk.peer_url = f'http://127.0.0.1:{self.back.port}'
        self.desk.start()

    def _prepare_pair(self):
        source_lesson = self.publish(**self.inputs['source']['lesson'])
        target_lesson = self.publish(desk=self.back, **self.inputs['target']['lesson'])
        source = self.expect(Request('POST', '/frames', {
            'release_id': source_lesson['release_id'],
            'desk_id': 'front',
            'claim_id': 'P',
            'face': self.inputs['source']['face'],
            'trial_cell': self.inputs['source']['trial_cell'],
        }), 201)
        self.assertEqual(source['trial_cell'], self.inputs['source']['trial_cell'])
        target = self.expect(Request('POST', '/frames', {
            'release_id': target_lesson['release_id'],
            'desk_id': 'back',
            'claim_id': 'Q',
            'face': self.inputs['target']['face'],
        }), 201, desk=self.back)
        m = self.mark(source['frame_id'], 'M', self.inputs['source']['desk_cell'])
        return source, target, m

    def _body(self, reassignment_id: str, source, target) -> dict:
        return {
            'reassignment_id': reassignment_id,
            'source_frame_id': source['frame_id'],
            'source_request_id': 'M',
            'target_frame_id': target['frame_id'],
            'target_cell': self.inputs['target']['canonical_cell'],
        }

    def _restart_and_relink(self):
        self.desk.restart()
        self.back.restart()
        self.desk.peer_url = f'http://127.0.0.1:{self.back.port}'

    def test_full_drill_with_lost_reply_and_standalone_finish(self):
        source, target, m = self._prepare_pair()
        l = self.expect(
            mark_request(target['frame_id'], 'L', 'back',
                         self.inputs['target']['other_desk_cell']),
            200, desk=self.back,
        )
        self.assertEqual(l['actual_sequence'], 1)
        body = self._body('R1', source, target)

        parked = threading.Event()
        release = threading.Event()
        dropped = threading.Event()

        def hold_peer(method, path, request_body):
            if (method, path) == ('POST', '/peer/reassignments'):
                parked.set()
                if not release.wait(5):
                    raise TimeoutError('relay did not release the handoff')
            return False

        def drop_peer_reply(method, path, status, data):
            if (method, path) == ('POST', '/peer/reassignments'):
                dropped.set()
                return True
            return False

        with JsonRelay(lambda: self.back.port, before=hold_peer,
                       after=drop_peer_reply) as link:
            self.desk.stop()
            self.desk.peer_url = f'http://127.0.0.1:{link.port}'
            self.desk.start()

            with ThreadPoolExecutor(max_workers=1) as executor:
                pending = executor.submit(self.desk.deliver, reassign_request(body))
                self.assertTrue(parked.wait(5), 'handoff was not paused')
                self.assertEqual(
                    self.expect(reassign_lookup('R1'), 202),
                    {'reassignment_id': 'R1', 'status': 'pending'},
                )
                release.set()
                status, response = pending.result(timeout=10)
                self.assertTrue(dropped.is_set())
                self.assertEqual(status, 202)
                self.assertEqual(response, {'reassignment_id': 'R1', 'status': 'pending'})

            back_record = self.expect(reassign_lookup('R1'), 200, desk=self.back)
            self.assertEqual(back_record['status'], 'accepted')
            receipt = back_record['receipt']
            self.assertEqual(receipt['reassignment_id'], 'R1')
            self.assertEqual(receipt['target_frame_id'], target['frame_id'])
            self.assertEqual(receipt['source_receipt'], m)

            occupied = self.expect(
                mark_request(target['frame_id'], 'N', 'back',
                             self.inputs['target']['desk_cell']),
                409, desk=self.back,
            )
            self.assertEqual(occupied['error'], 'occupied_hole')

            self.desk.stop()
            back_piece = self.expect(
                finish_request(target['frame_id'], 'sign-Q'), 200, desk=self.back,
            )
            back_review = self.expect(
                Request('GET', f"/reviews/{back_piece['piece_id']}"), 200, desk=self.back,
            )
            self.desk.peer_url = f'http://127.0.0.1:{self.back.port}'

        local_rows = [row for row in back_piece['sources'] if 'actual_sequence' in row]
        external_rows = [row for row in back_piece['sources'] if 'reassignment_id' in row]
        self.assertEqual([row['canonical_cell'] for row in local_rows], [[0, 1]])
        self.assertEqual([row['actual_sequence'] for row in local_rows], [1])
        self.assertEqual(external_rows, [{
            'canonical_cell': self.inputs['target']['canonical_cell'],
            'reassignment_id': 'R1',
            'receipt': m,
        }])
        self.assertNotIn('actual_sequence', external_rows[0])
        self.assertEqual(back_review['actual'], [[0, 1]])
        self.assertEqual(back_review['external'], external_rows)
        self.assertEqual(back_review['suggested'], [[0, 1], [0, 0]])
        self.assertEqual(back_review['deviations'], [2])

        self.desk.start()
        status, response = self.desk.deliver(reassign_request(body))
        self.assertEqual(status, 200)
        self.assertEqual(response['status'], 'accepted')
        self.assertEqual(response['receipt'], receipt)
        self.assertEqual(self.expect(reassign_lookup('R1'), 200), response)

        self.assertEqual(
            self.expect(receipt_request(source['frame_id'], 'M'), 200), m,
        )

        missing = self.expect(
            finish_request(source['frame_id'], 'sign-P'), 409,
        )
        self.assertEqual(missing['error'], 'missing_holes')
        self.assertEqual(missing['missing'], [self.inputs['source']['trial_cell']])

        m2 = self.mark(source['frame_id'], 'M2', self.inputs['source']['desk_cell'])
        self.assertEqual((m2['canonical_cell'], m2['actual_sequence']), ([0, 0], 2))
        front_piece = self.expect(
            finish_request(source['frame_id'], 'sign-P'), 200,
        )
        self.assertEqual([row['receipt'] for row in front_piece['sources']], [m2])
        front_review = self.expect(
            Request('GET', f"/reviews/{front_piece['piece_id']}"), 200,
        )
        self.assertEqual(front_review['actual'], [[0, 0]])
        self.assertNotIn('external', front_review)

        for desk, piece in ((self.desk, front_piece), (self.back, back_piece)):
            desk.restart()
            self.assertEqual(
                self.expect(Request('GET', f"/pieces/{piece['piece_id']}"), 200, desk=desk),
                piece,
            )
            self.assertEqual(
                self.expect(
                    Request('GET', f"/reviews/{piece['piece_id']}"), 200, desk=desk,
                )['piece_id'],
                piece['piece_id'],
            )

        print('POINTWISE_SCENARIO ' + json.dumps({
            'case_id': 'reassignment.full_drill',
            'front_sources': [row['receipt']['request_id'] for row in front_piece['sources']],
            'back_local': [row['receipt']['request_id'] for row in local_rows],
            'back_external': [row['receipt']['request_id'] for row in external_rows],
            'back_deviations': back_review['deviations'],
            'redo_sequence': m2['actual_sequence'],
        }, sort_keys=True), flush=True)

    def test_signed_source_frame_is_disqualified(self):
        source, target, m = self._prepare_pair()
        self.assertEqual(
            self.expect(finish_request(source['frame_id'], 'early-sign'), 200)['frame_id'],
            source['frame_id'],
        )
        body = self._body('R2', source, target)
        status, response = self.desk.deliver(reassign_request(body))
        self.assertEqual(status, 409)
        self.assertEqual(response['status'], 'rejected')
        self.expect(reassign_lookup('R2'), 409)
        self.expect(reassign_lookup('R2'), 404, desk=self.back)
        self.assertEqual(
            self.expect(receipt_request(source['frame_id'], 'M'), 200), m,
        )
        self.assertEqual(self.desk.deliver(reassign_request(body))[0], 409)
        n = self.expect(
            mark_request(target['frame_id'], 'N', 'back',
                         self.inputs['target']['desk_cell']),
            200, desk=self.back,
        )
        self.assertEqual(n['canonical_cell'], [0, 0])

    def test_occupied_target_hole_is_disqualified(self):
        source, target, m = self._prepare_pair()
        n = self.expect(
            mark_request(target['frame_id'], 'N', 'back',
                         self.inputs['target']['desk_cell']),
            200, desk=self.back,
        )
        self.assertEqual((n['canonical_cell'], n['actual_sequence']), ([0, 0], 1))
        body = self._body('R3', source, target)
        status, response = self.desk.deliver(reassign_request(body))
        self.assertEqual(status, 409)
        self.assertEqual(response, {'reassignment_id': 'R3', 'status': 'rejected'})
        self.expect(reassign_lookup('R3'), 409)
        self.expect(reassign_lookup('R3'), 409, desk=self.back)
        front_piece = self.expect(
            finish_request(source['frame_id'], 'sign-P'), 200,
        )
        self.assertEqual([row['receipt'] for row in front_piece['sources']], [m])
        self.assertEqual(self.desk.deliver(reassign_request(body))[0], 409)
        self.assertEqual(
            self.expect(receipt_request(target['frame_id'], 'N'), 200, desk=self.back), n,
        )

    def test_validation_errors(self):
        source, target, _ = self._prepare_pair()
        good = self._body('R4', source, target)
        missing = dict(good)
        missing.pop('target_frame_id')
        cases = [
            missing,
            dict(good, reassignment_id='R5', target_cell=[0]),
            dict(good, reassignment_id='R6', target_cell='[0,0]'),
            dict(good, reassignment_id='R7', source_request_id=' '),
        ]
        for index, bad in enumerate(cases):
            with self.subTest(index=index):
                status, body = self.desk.deliver(reassign_request(bad))
                self.assertEqual(status, 422, body)
                self.assertEqual(body['error'], 'invalid_reassignment')

        self.expect(reassign_lookup('unknown'), 404)
        status, body = self.desk.deliver(reassign_request(dict(
            good, reassignment_id='R8', source_frame_id='frame-missing',
        )))
        self.assertEqual(status, 404)
        self.assertEqual(body['error'], 'unknown_frame')
        status, body = self.desk.deliver(reassign_request(dict(
            good, reassignment_id='R9', source_request_id='missing',
        )))
        self.assertEqual(status, 404)
        self.assertEqual(body['error'], 'receipt_not_found')

    def test_pending_blocks_only_conflicting_actions(self):
        source, target, m = self._prepare_pair()
        body = self._body('R10', source, target)
        # Cut the front desk off from the peer: the handoff stays pending.
        self.desk.stop()
        self.desk.peer_url = 'http://127.0.0.1:1'
        self.desk.start()

        status, response = self.desk.deliver(reassign_request(body))
        self.assertEqual((status, response), (202, {
            'reassignment_id': 'R10', 'status': 'pending',
        }))
        self.assertEqual(self.desk.deliver(reassign_request(body)), (202, response))
        changed = dict(body, target_cell=[0, 1])
        status, conflict = self.desk.deliver(reassign_request(changed))
        self.assertEqual(status, 409)
        self.assertEqual(conflict['error'], 'reassignment_conflict')

        self.assertEqual(
            self.expect(finish_request(source['frame_id'], 'sign'), 202)['error'],
            'pending_verification',
        )
        self.assertEqual(
            self.expect(
                mark_request(source['frame_id'], 'M2', 'front',
                             self.inputs['source']['desk_cell']),
                202,
            )['error'],
            'pending_verification',
        )
        self.assertEqual(
            self.expect(receipt_request(source['frame_id'], 'M'), 200), m,
        )
        # The other required hole on the back desk proceeds normally while the
        # handoff remains unverified at the front desk.
        l = self.expect(
            mark_request(target['frame_id'], 'L', 'back',
                         self.inputs['target']['other_desk_cell']),
            200, desk=self.back,
        )
        self.assertEqual(l['actual_sequence'], 1)

        self.desk.restart()
        self.back.restart()
        self.expect(reassign_lookup('R10'), 202)
        self.expect(reassign_lookup('R10'), 404, desk=self.back)

    def test_trial_claim_conflict_and_target_cell_rules(self):
        release = self.publish(**self.inputs['source']['lesson'])
        claim_body = {
            'release_id': release['release_id'], 'desk_id': 'front',
            'claim_id': 'trial', 'face': 'front', 'trial_cell': [0, 0],
        }
        claim = self.expect(Request('POST', '/frames', claim_body), 201)
        self.assertEqual(claim['trial_cell'], [0, 0])
        self.assertEqual(self.expect(Request('POST', '/frames', claim_body), 201), claim)
        self.assertEqual(
            self.expect(Request('POST', '/frames', dict(claim_body, trial_cell=None)), 409)[
                'error'],
            'claim_conflict',
        )
        self.assertEqual(
            self.expect(
                Request('POST', '/frames', dict(claim_body, trial_cell=[0, 2])), 422,
            )['error'],
            'outside_pattern',
        )
        ordinary = self.claim(release['release_id'], 'plain', 'front')
        self.assertNotIn('trial_cell', ordinary)

    def test_same_id_replay_after_acceptance(self):
        source, target, m = self._prepare_pair()
        body = self._body('R11', source, target)
        status, accepted = self.desk.deliver(reassign_request(body))
        self.assertEqual(status, 200)
        self.assertEqual(accepted['status'], 'accepted')
        self.assertEqual(accepted['receipt']['source_receipt'], m)
        # Same id and same params re-claim the terminal order without restart.
        self.assertEqual(self.desk.deliver(reassign_request(body)), (200, accepted))
        self.assertEqual(
            self.expect(reassign_lookup('R11'), 200, desk=self.back)['receipt'],
            accepted['receipt'],
        )

        # Each frame may only participate once: source-side local conflict.
        other_target_lesson = self.publish(desk=self.back, **self.inputs['target']['lesson'])
        other_target = self.expect(Request('POST', '/frames', {
            'release_id': other_target_lesson['release_id'], 'desk_id': 'back',
            'claim_id': 'Q2', 'face': 'back',
        }), 201, desk=self.back)
        status, body_error = self.desk.deliver(reassign_request(dict(
            body, reassignment_id='R12', target_frame_id=other_target['frame_id'],
        )))
        self.assertEqual(status, 409)
        self.assertEqual(body_error['status'], 'rejected')
        self.expect(reassign_lookup('R12'), 409)
        self.expect(reassign_lookup('R12'), 404, desk=self.back)

        # A frame already used as target once is rejected through the handoff.
        other_source_lesson = self.publish(**self.inputs['source']['lesson'])
        other_source = self.expect(Request('POST', '/frames', {
            'release_id': other_source_lesson['release_id'], 'desk_id': 'front',
            'claim_id': 'P2', 'face': 'front', 'trial_cell': [0, 0],
        }), 201)
        self.mark(other_source['frame_id'], 'M', [0, 0])
        status, body_error = self.desk.deliver(reassign_request(
            self._body('R13', other_source, target),
        ))
        self.assertEqual(status, 409)
        self.assertEqual(body_error['status'], 'rejected')
        self.expect(reassign_lookup('R13'), 409, desk=self.back)

        # Reopen both stores: the terminal order remains replayable.
        self._restart_and_relink()
        self.assertEqual(self.desk.deliver(reassign_request(body)), (200, accepted))
        self.assertEqual(
            self.expect(reassign_lookup('R11'), 200, desk=self.back)['receipt'],
            accepted['receipt'],
        )
