import sqlite3

from app.bench.intake import get_mount
from app.finish.store import find_piece_for_frame
from app.marks.receipts import ReceiptNotFound
from app.marks.store import (
    ACTIVE,
    fetch_mark_for_request,
    list_committed_marks,
    move_mark,
)
from app.reassign.gating import external_occupied_cells
from app.reassign.http import PeerUnavailable, peer_post
from app.reassign.store import (
    ACCEPTED,
    PENDING,
    REJECTED,
    SOURCE,
    TARGET,
    Reassignment,
    fetch_reassignment,
    find_frame_record,
    insert_reassignment,
    update_outcome,
)
from app.templates.releases import get_release


class ReassignmentConflict(ValueError):
    pass


class ReassignmentNotFound(LookupError):
    pass


class ReassignmentRequest(ValueError):
    pass


def _params_match(record: Reassignment, fields: tuple) -> bool:
    return (
        record.source_frame_id,
        record.source_request_id,
        record.target_frame_id,
        record.target_cell,
    ) == fields


def _known_body(record: Reassignment) -> dict:
    body = {'reassignment_id': record.reassignment_id, 'status': record.status}
    if record.status == ACCEPTED and record.receipt is not None:
        body['receipt'] = record.receipt
    return body


def _accepted_receipt(record: Reassignment, source_receipt: dict) -> dict:
    return {
        'reassignment_id': record.reassignment_id,
        'source_frame_id': record.source_frame_id,
        'source_request_id': record.source_request_id,
        'target_frame_id': record.target_frame_id,
        'target_cell': record.target_cell.pair(),
        'canonical_cell': record.target_cell.pair(),
        'source_receipt': source_receipt,
    }


def _insert_record(db: sqlite3.Connection, record: Reassignment) -> None:
    try:
        insert_reassignment(db, record)
    except sqlite3.IntegrityError as error:
        raise ReassignmentConflict('frame already participates in a reassignment') from error


def _apply_handoff(
    db: sqlite3.Connection,
    reassignment_id: str,
    fields: tuple,
    body: dict,
    peer_url: str | None,
) -> tuple[int, dict]:
    if peer_url is None:
        return 202, {'reassignment_id': reassignment_id, 'status': PENDING}

    try:
        status, response = peer_post(peer_url, '/peer/reassignments', body)
    except PeerUnavailable:
        return 202, {'reassignment_id': reassignment_id, 'status': PENDING}

    if status == 200:
        with db:
            db.execute('BEGIN IMMEDIATE')
            current = fetch_reassignment(db, reassignment_id)
            if current is not None and current.status == PENDING:
                receipt = response['receipt']
                update_outcome(db, reassignment_id, ACCEPTED, receipt)
                move_mark(db, fields[0], fields[1])
        return 200, response

    if status == 409:
        with db:
            db.execute('BEGIN IMMEDIATE')
            current = fetch_reassignment(db, reassignment_id)
            if current is not None and current.status == PENDING:
                update_outcome(db, reassignment_id, REJECTED)
        return 409, {'reassignment_id': reassignment_id, 'status': REJECTED}

    return 202, {'reassignment_id': reassignment_id, 'status': PENDING}


def submit_reassignment(db: sqlite3.Connection, payload: dict, peer_url: str | None):
    fields = (
        payload['source_frame_id'],
        payload['source_request_id'],
        payload['target_frame_id'],
        payload['target_cell'],
    )
    reassignment_id = payload['reassignment_id']
    handoff_body = None

    with db:
        db.execute('BEGIN IMMEDIATE')
        existing = fetch_reassignment(db, reassignment_id)
        if existing is not None:
            if existing.role != SOURCE or not _params_match(existing, fields):
                raise ReassignmentConflict(
                    'reassignment_id already names a different reassignment'
                )
            if existing.status == ACCEPTED:
                return 200, _known_body(existing)
            if existing.status == REJECTED:
                return 409, _known_body(existing)
            # A pending order is continued: rebuild the handoff body and retry.
            source_mount = get_mount(db, fields[0])
            source_mark = fetch_mark_for_request(db, fields[0], fields[1])
            if (
                source_mark is None
                or source_mark.status != ACTIVE
                or find_piece_for_frame(db, source_mount.frame_id) is not None
            ):
                update_outcome(db, reassignment_id, REJECTED)
                return 409, {'reassignment_id': reassignment_id, 'status': REJECTED}
            source_pattern = get_release(db, source_mount.release_id)
            stored_receipt = existing.source_receipt or source_mark.receipt
            handoff_body = {
                'reassignment_id': reassignment_id,
                'source_frame_id': fields[0],
                'source_request_id': fields[1],
                'target_frame_id': fields[2],
                'target_cell': fields[3].pair(),
                'course_id': source_pattern.course_id,
                'width': source_pattern.grid.width,
                'height': source_pattern.grid.height,
                'source_receipt': stored_receipt,
            }
        else:
            source_mount = get_mount(db, fields[0])
            source_mark = fetch_mark_for_request(db, fields[0], fields[1])
            if source_mark is None:
                raise ReceiptNotFound('source locating request has no successful mark')

            def reject(message: str) -> tuple[int, dict]:
                rejected = Reassignment(
                    reassignment_id, SOURCE, fields[0], fields[1], fields[2], fields[3],
                    REJECTED, source_mark.receipt, None,
                )
                _insert_record(db, rejected)
                return 409, {'reassignment_id': reassignment_id, 'status': REJECTED}

            if source_mark.status != ACTIVE:
                return reject('source mark has already been moved out')
            source_pattern = get_release(db, source_mount.release_id)
            if source_mount.trial_cell is None:
                return reject('source frame was not claimed with a trial cell')
            if source_mark.canonical_cell != source_mount.trial_cell:
                return reject('locating request is not the frame trial cell')
            if find_piece_for_frame(db, source_mount.frame_id) is not None:
                return reject('source frame is already signed')
            if find_frame_record(db, source_mount.frame_id, SOURCE) is not None:
                return reject('frame already participates in a reassignment')
            if find_frame_record(db, fields[2], SOURCE) is not None:
                return reject('target frame already participates in a reassignment')

            pending = Reassignment(
                reassignment_id, SOURCE, fields[0], fields[1], fields[2], fields[3],
                PENDING, source_mark.receipt, None,
            )
            _insert_record(db, pending)
            handoff_body = {
                'reassignment_id': reassignment_id,
                'source_frame_id': fields[0],
                'source_request_id': fields[1],
                'target_frame_id': fields[2],
                'target_cell': fields[3].pair(),
                'course_id': source_pattern.course_id,
                'width': source_pattern.grid.width,
                'height': source_pattern.grid.height,
                'source_receipt': source_mark.receipt,
            }

    return _apply_handoff(db, reassignment_id, fields, handoff_body, peer_url)


def receive_reassignment(db: sqlite3.Connection, payload: dict) -> tuple[int, dict]:
    reassignment_id = payload['reassignment_id']
    fields = (
        payload['source_frame_id'],
        payload['source_request_id'],
        payload['target_frame_id'],
        payload['target_cell'],
    )

    with db:
        db.execute('BEGIN IMMEDIATE')
        existing = fetch_reassignment(db, reassignment_id)
        if existing is not None:
            if existing.role != TARGET or not _params_match(existing, fields):
                raise ReassignmentConflict(
                    'reassignment_id already names a different reassignment'
                )
            if existing.status == ACCEPTED:
                return 200, _known_body(existing)
            return 409, _known_body(existing)

        target_mount = get_mount(db, fields[2])
        target_pattern = get_release(db, target_mount.release_id)
        target_cell = fields[3]

        def reject_target() -> tuple[int, dict]:
            rejected = Reassignment(
                reassignment_id, TARGET, fields[0], fields[1], fields[2], target_cell,
                REJECTED, payload['source_receipt'], None,
            )
            _insert_record(db, rejected)
            return 409, {'reassignment_id': reassignment_id, 'status': REJECTED}

        if (
            payload['course_id'] != target_pattern.course_id
            or payload['width'] != target_pattern.grid.width
            or payload['height'] != target_pattern.grid.height
        ):
            return reject_target()
        if target_cell not in target_pattern.holes.required:
            return reject_target()
        if find_frame_record(db, target_mount.frame_id, TARGET) is not None:
            return reject_target()
        if find_piece_for_frame(db, target_mount.frame_id) is not None:
            return reject_target()

        progress_occupied = {
            mark.canonical_cell
            for mark in list_committed_marks(db, target_mount.frame_id)
        }
        if target_cell in progress_occupied:
            return reject_target()
        if target_cell in external_occupied_cells(db, target_mount.frame_id):
            return reject_target()

        source_receipt = payload['source_receipt']
        provisional = Reassignment(
            reassignment_id, TARGET, fields[0], fields[1], fields[2], target_cell,
            ACCEPTED, source_receipt, None,
        )
        record = Reassignment(
            reassignment_id, TARGET, fields[0], fields[1], fields[2], target_cell,
            ACCEPTED, source_receipt, _accepted_receipt(provisional, source_receipt),
        )
        _insert_record(db, record)
        return 200, _known_body(record)


def get_reassignment_record(db: sqlite3.Connection, reassignment_id: str) -> tuple[int, dict]:
    record = fetch_reassignment(db, reassignment_id)
    if record is None:
        raise ReassignmentNotFound('reassignment is not known on this desk')
    if record.status == PENDING:
        return 202, _known_body(record)
    if record.status == ACCEPTED:
        return 200, _known_body(record)
    return 409, _known_body(record)
