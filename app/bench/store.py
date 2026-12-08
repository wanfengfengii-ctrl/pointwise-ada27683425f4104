import json
import sqlite3

from app.bench.mounts import Mount
from app.templates.geometry import Cell


def initialize_bench_store(db: sqlite3.Connection) -> None:
    db.execute('''
        CREATE TABLE IF NOT EXISTS mounts (
            frame_id TEXT PRIMARY KEY,
            release_id TEXT NOT NULL REFERENCES releases(release_id),
            desk_id TEXT NOT NULL,
            claim_id TEXT NOT NULL UNIQUE,
            face TEXT NOT NULL CHECK (face IN ('front', 'back')),
            trial_cell_json TEXT
        )
    ''')
    columns = {row['name'] for row in db.execute('PRAGMA table_info(mounts)').fetchall()}
    if 'trial_cell_json' not in columns:
        db.execute('ALTER TABLE mounts ADD COLUMN trial_cell_json TEXT')


def _mount(row: sqlite3.Row | None) -> Mount | None:
    if row is None:
        return None
    trial_value = row['trial_cell_json']
    trial_cell = Cell.from_pair(json.loads(trial_value)) if trial_value is not None else None
    return Mount(
        row['frame_id'], row['release_id'], row['desk_id'], row['claim_id'],
        row['face'], trial_cell,
    )


def find_claim(db: sqlite3.Connection, claim_id: str) -> Mount | None:
    row = db.execute('SELECT * FROM mounts WHERE claim_id = ?', (claim_id,)).fetchone()
    return _mount(row)


def fetch_mount(db: sqlite3.Connection, frame_id: str) -> Mount | None:
    row = db.execute('SELECT * FROM mounts WHERE frame_id = ?', (frame_id,)).fetchone()
    return _mount(row)


def insert_mount(db: sqlite3.Connection, mount: Mount) -> None:
    db.execute(
        '''INSERT INTO mounts (frame_id, release_id, desk_id, claim_id, face, trial_cell_json)
           VALUES (?, ?, ?, ?, ?, ?)''',
        (
            mount.frame_id,
            mount.release_id,
            mount.desk_id,
            mount.claim_id,
            mount.face,
            json.dumps(mount.trial_cell.pair()) if mount.trial_cell is not None else None,
        ),
    )
