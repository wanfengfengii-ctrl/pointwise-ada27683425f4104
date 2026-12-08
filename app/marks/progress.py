from dataclasses import dataclass

from app.marks.store import list_all_marks, list_committed_marks
from app.templates.geometry import Cell


@dataclass(frozen=True)
class MarkProgress:
    actual: tuple
    occupied: frozenset[Cell]


def read_progress(db, frame_id: str) -> MarkProgress:
    active = list_committed_marks(db, frame_id)
    return MarkProgress(active, frozenset(mark.canonical_cell for mark in active))


def next_actual_sequence(progress: MarkProgress) -> int:
    if not progress.actual:
        return 1
    return progress.actual[-1].actual_sequence + 1


def next_sequence_overall(db, frame_id: str) -> int:
    all_marks = list_all_marks(db, frame_id)
    if not all_marks:
        return 1
    return all_marks[-1].actual_sequence + 1
