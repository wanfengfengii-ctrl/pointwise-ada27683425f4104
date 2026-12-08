import sqlite3
from dataclasses import dataclass
from uuid import uuid4

from app.bench.guidance import GuidanceStep, build_guidance
from app.bench.mounts import Mount, validate_face
from app.bench.store import fetch_mount, find_claim, insert_mount
from app.templates.geometry import Cell
from app.templates.releases import get_release


class ClaimConflict(ValueError):
    pass


class UnknownFrame(LookupError):
    pass


@dataclass(frozen=True)
class FrameClaim:
    mount: Mount
    guidance: tuple[GuidanceStep, ...]

    def response(self) -> dict:
        body = {
            'frame_id': self.mount.frame_id,
            'release_id': self.mount.release_id,
            'desk_id': self.mount.desk_id,
            'claim_id': self.mount.claim_id,
            'face': self.mount.face,
            'guidance': [step.response() for step in self.guidance],
        }
        if self.mount.trial_cell is not None:
            body['trial_cell'] = self.mount.trial_cell.pair()
        return body


def _trial_cell(pattern, value: object) -> Cell | None:
    if value is None:
        return None
    cell = Cell.from_pair(value)
    if not pattern.grid.contains(cell) or cell not in pattern.holes.required:
        raise ValueError('trial_cell must be a required hole of this release')
    return cell


def claim_frame(
    db: sqlite3.Connection,
    release_id: str,
    desk_id: str,
    claim_id: str,
    face: str,
    trial_cell: object = None,
) -> FrameClaim:
    with db:
        db.execute('BEGIN IMMEDIATE')
        mount = find_claim(db, claim_id)
        if mount is not None:
            pattern = get_release(db, mount.release_id)
            submitted = _trial_cell(pattern, trial_cell)
            if (
                mount.release_id,
                mount.desk_id,
                mount.face,
                mount.trial_cell,
            ) != (release_id, desk_id, face, submitted):
                raise ClaimConflict('claim_id already names a different claim')
            return FrameClaim(mount, build_guidance(pattern, mount))

        validate_face(face)
        pattern = get_release(db, release_id)
        trial = _trial_cell(pattern, trial_cell)
        mount = Mount(f'frame-{uuid4().hex}', release_id, desk_id, claim_id, face, trial)
        insert_mount(db, mount)
        return FrameClaim(mount, build_guidance(pattern, mount))


def get_mount(db: sqlite3.Connection, frame_id: str) -> Mount:
    mount = fetch_mount(db, frame_id)
    if mount is None:
        raise UnknownFrame('frame does not exist on this desk')
    return mount
