import json
import sqlite3
from dataclasses import dataclass

from app.templates.geometry import Cell


ACTIVE = 'active'
MOVED = 'moved'


@dataclass(frozen=True)
class ActualMark:
    frame_id: str
    request_id: str
    desk_id: str
    desk_cell: Cell
    canonical_cell: Cell
    actual_sequence: int
    receipt: dict
    status: str = ACTIVE


def initialize_mark_store(db: sqlite3.Connection) -> None:
    db.execute('''
        CREATE TABLE IF NOT EXISTS marks (
            frame_id TEXT NOT NULL REFERENCES mounts(frame_id),
            request_id TEXT NOT NULL,
            desk_id TEXT NOT NULL,
            desk_cell TEXT NOT NULL,
            canonical_cell TEXT NOT NULL,
            actual_sequence INTEGER NOT NULL CHECK (actual_sequence > 0),
            receipt_json TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'moved')),
            PRIMARY KEY (frame_id, request_id),
            UNIQUE (frame_id, actual_sequence)
        )
    ''')
    columns = {
        row['name'] for row in db.execute('PRAGMA table_info(marks)').fetchall()
    }
    if 'status' not in columns:
        db.execute('ALTER TABLE marks RENAME TO marks_legacy')
        db.execute('''
            CREATE TABLE marks (
                frame_id TEXT NOT NULL REFERENCES mounts(frame_id),
                request_id TEXT NOT NULL,
                desk_id TEXT NOT NULL,
                desk_cell TEXT NOT NULL,
                canonical_cell TEXT NOT NULL,
                actual_sequence INTEGER NOT NULL CHECK (actual_sequence > 0),
                receipt_json TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'moved')),
                PRIMARY KEY (frame_id, request_id),
                UNIQUE (frame_id, actual_sequence)
            )
        ''')
        db.execute('''
            INSERT INTO marks
                (frame_id, request_id, desk_id, desk_cell, canonical_cell,
                 actual_sequence, receipt_json, status)
            SELECT frame_id, request_id, desk_id, desk_cell, canonical_cell,
                   actual_sequence, receipt_json, 'active' FROM marks_legacy
        ''')
        db.execute('DROP TABLE marks_legacy')
    db.execute('''
        CREATE UNIQUE INDEX IF NOT EXISTS marks_active_hole
        ON marks(frame_id, canonical_cell) WHERE status = 'active'
    ''')


def _actual_mark(row: sqlite3.Row) -> ActualMark:
    return ActualMark(
        row['frame_id'],
        row['request_id'],
        row['desk_id'],
        Cell.from_pair(json.loads(row['desk_cell'])),
        Cell.from_pair(json.loads(row['canonical_cell'])),
        row['actual_sequence'],
        json.loads(row['receipt_json']),
        row['status'],
    )


def fetch_mark_for_request(
    db: sqlite3.Connection, frame_id: str, request_id: str
) -> ActualMark | None:
    row = db.execute(
        'SELECT * FROM marks WHERE frame_id = ? AND request_id = ?', (frame_id, request_id)
    ).fetchone()
    return None if row is None else _actual_mark(row)


def list_committed_marks(db: sqlite3.Connection, frame_id: str) -> tuple[ActualMark, ...]:
    rows = db.execute(
        "SELECT * FROM marks WHERE frame_id = ? AND status = 'active' "
        'ORDER BY actual_sequence',
        (frame_id,),
    )
    return tuple(_actual_mark(row) for row in rows)


def list_all_marks(db: sqlite3.Connection, frame_id: str) -> tuple[ActualMark, ...]:
    rows = db.execute(
        'SELECT * FROM marks WHERE frame_id = ? ORDER BY actual_sequence', (frame_id,)
    )
    return tuple(_actual_mark(row) for row in rows)


def insert_mark(db: sqlite3.Connection, mark: ActualMark) -> None:
    db.execute(
        '''INSERT INTO marks
           (frame_id, request_id, desk_id, desk_cell, canonical_cell, actual_sequence,
            receipt_json, status)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
        (
            mark.frame_id,
            mark.request_id,
            mark.desk_id,
            json.dumps(mark.desk_cell.pair()),
            json.dumps(mark.canonical_cell.pair()),
            mark.actual_sequence,
            json.dumps(mark.receipt),
            mark.status,
        ),
    )


def move_mark(db: sqlite3.Connection, frame_id: str, request_id: str) -> None:
    db.execute(
        "UPDATE marks SET status = 'moved' "
        "WHERE frame_id = ? AND request_id = ? AND status = 'active'",
        (frame_id, request_id),
    )
