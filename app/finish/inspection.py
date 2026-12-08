from dataclasses import dataclass

from app.marks.progress import MarkProgress
from app.templates.geometry import Cell
from app.templates.store import IssuedPattern


@dataclass(frozen=True)
class Inspection:
    missing: tuple[Cell, ...]

    @property
    def complete(self) -> bool:
        return not self.missing


def inspect_required_holes(
    pattern: IssuedPattern,
    progress: MarkProgress,
    external: frozenset[Cell] = frozenset(),
) -> Inspection:
    remaining = pattern.holes.required - progress.occupied - external
    return Inspection(tuple(cell for cell in pattern.holes.suggested if cell in remaining))
