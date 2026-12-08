import sqlite3
from uuid import uuid4

from app.bench.intake import get_mount
from app.finish.inspection import inspect_required_holes
from app.finish.provenance import (
    freeze_external_sources,
    freeze_mark_sources,
)
from app.finish.store import FinishedPiece, find_piece_for_frame, insert_piece
from app.marks.progress import read_progress
from app.reassign.gating import external_occupied_cells, gate_finish
from app.reassign.store import list_accepted_targets
from app.templates.releases import get_release


class IncompletePiece(ValueError):
    def __init__(self, missing):
        super().__init__('required holes remain unmarked')
        self.missing = missing


def issue_piece(db: sqlite3.Connection, frame_id: str, request_id: str) -> FinishedPiece:
    with db:
        db.execute('BEGIN IMMEDIATE')
        mount = get_mount(db, frame_id)
        previous = find_piece_for_frame(db, frame_id)
        if previous is not None:
            return previous

        gate_finish(db, frame_id)

        pattern = get_release(db, mount.release_id)
        progress = read_progress(db, frame_id)
        external_cells = external_occupied_cells(db, frame_id)
        inspection = inspect_required_holes(pattern, progress, external_cells)
        if not inspection.complete:
            raise IncompletePiece(inspection.missing)
        sources = freeze_mark_sources(progress) + freeze_external_sources(
            list_accepted_targets(db, frame_id)
        )
        piece = FinishedPiece(
            f'piece-{uuid4().hex}',
            frame_id,
            request_id,
            pattern.release_id,
            pattern.course_id,
            mount.desk_id,
            mount.face,
            sources,
        )
        insert_piece(db, piece)
        return piece
