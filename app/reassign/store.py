import json
import sqlite3
from dataclasses import dataclass

from app.templates.geometry import Cell


PENDING = 'pending'
ACCEPTED = 'accepted'
REJECTED = 'rejected'
SOURCE = 'source'
TARGET = 'target'


@dataclass(frozen=True)
class Reassignment:
    reassignment_id: str
    role: str
    source_frame_id: str
    source_request_id: str
    target_frame_id: str
    target_cell: Cell
    status: str
    source_receipt: dict | None
    receipt: dict | None


def initialize_reassign_store(db: sqlite3.Connection) -> None:
    db.execute('''
        CREATE TABLE IF NOT EXISTS reassignments (
            reassignment_id TEXT PRIMARY KEY,
            role TEXT NOT NULL CHECK (role IN ('source', 'target')),
            source_frame_id TEXT NOT NULL,
            source_request_id TEXT NOT NULL,
            target_frame_id TEXT NOT NULL,
            target_cell_json TEXT NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('pending', 'accepted', 'rejected')),
            source_receipt_json TEXT,
            receipt_json TEXT
        )
    ''')
    db.execute('''
        CREATE UNIQUE INDEX IF NOT EXISTS reassign_source_frame
        ON reassignments(source_frame_id)
        WHERE role = 'source' AND status != 'rejected'
    ''')
    db.execute('''
        CREATE UNIQUE INDEX IF NOT EXISTS reassign_target_frame
        ON reassignments(target_frame_id)
        WHERE role = 'target' AND status != 'rejected'
    ''')


def _row(row: sqlite3.Row | None) -> Reassignment | None:
    if row is None:
        return None
    source_value = row['source_receipt_json']
    receipt_value = row['receipt_json']
    return Reassignment(
        row['reassignment_id'],
        row['role'],
        row['source_frame_id'],
        row['source_request_id'],
        row['target_frame_id'],
        Cell.from_pair(json.loads(row['target_cell_json'])),
        row['status'],
        json.loads(source_value) if source_value is not None else None,
        json.loads(receipt_value) if receipt_value is not None else None,
    )


def fetch_reassignment(db: sqlite3.Connection, reassignment_id: str) -> Reassignment | None:
    row = db.execute(
        'SELECT * FROM reassignments WHERE reassignment_id = ?', (reassignment_id,)
    ).fetchone()
    return _row(row)


def find_frame_record(
    db: sqlite3.Connection, frame_id: str, role: str
) -> Reassignment | None:
    column = 'source_frame_id' if role == SOURCE else 'target_frame_id'
    row = db.execute(
        f'SELECT * FROM reassignments WHERE {column} = ? AND role = ?',
        (frame_id, role),
    ).fetchone()
    return _row(row)


def list_accepted_targets(db: sqlite3.Connection, frame_id: str) -> tuple[Reassignment, ...]:
    rows = db.execute(
        "SELECT * FROM reassignments WHERE target_frame_id = ? AND role = 'target' "
        "AND status = 'accepted' ORDER BY rowid",
        (frame_id,),
    )
    return tuple(_row(row) for row in rows)


def insert_reassignment(db: sqlite3.Connection, record: Reassignment) -> None:
    db.execute(
        '''INSERT INTO reassignments
           (reassignment_id, role, source_frame_id, source_request_id, target_frame_id,
            target_cell_json, status, source_receipt_json, receipt_json)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)''',
        (
            record.reassignment_id,
            record.role,
            record.source_frame_id,
            record.source_request_id,
            record.target_frame_id,
            json.dumps(record.target_cell.pair()),
            record.status,
            json.dumps(record.source_receipt) if record.source_receipt is not None else None,
            json.dumps(record.receipt) if record.receipt is not None else None,
        ),
    )


def update_outcome(
    db: sqlite3.Connection,
    reassignment_id: str,
    status: str,
    receipt: dict | None = None,
) -> None:
    db.execute(
        'UPDATE reassignments SET status = ?, receipt_json = ? WHERE reassignment_id = ?',
        (status, json.dumps(receipt) if receipt is not None else None, reassignment_id),
    )
