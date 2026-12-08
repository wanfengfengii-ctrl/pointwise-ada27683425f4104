from app.bench.mounts import Mount
from app.reassign.store import (
    PENDING,
    SOURCE,
    TARGET,
    find_frame_record,
    list_accepted_targets,
)
from app.templates.geometry import Cell


class PendingVerification(Exception):
    def __init__(self, reassignment_id: str):
        super().__init__('reassignment is still being verified')
        self.reassignment_id = reassignment_id


def gate_new_mark(db, mount: Mount, canonical_cell: Cell) -> None:
    source = find_frame_record(db, mount.frame_id, SOURCE)
    if (
        source is not None
        and source.status == PENDING
        and mount.trial_cell is not None
        and canonical_cell == mount.trial_cell
    ):
        raise PendingVerification(source.reassignment_id)

    target = find_frame_record(db, mount.frame_id, TARGET)
    if (
        target is not None
        and target.status == PENDING
        and canonical_cell == target.target_cell
    ):
        raise PendingVerification(target.reassignment_id)


def gate_finish(db, frame_id: str) -> None:
    source = find_frame_record(db, frame_id, SOURCE)
    if source is not None and source.status == PENDING:
        raise PendingVerification(source.reassignment_id)


def external_occupied_cells(db, frame_id: str) -> frozenset[Cell]:
    return frozenset(
        record.target_cell for record in list_accepted_targets(db, frame_id)
    )
