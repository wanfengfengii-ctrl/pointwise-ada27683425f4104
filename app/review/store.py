import json
import sqlite3

from app.finish.provenance import ExternalPieceSource
from app.review.sequence import SequenceComparison
from app.review.worksheet import ReviewWorksheet
from app.templates.geometry import Cell


def initialize_review_store(db: sqlite3.Connection) -> None:
    db.execute('''
        CREATE TABLE IF NOT EXISTS reviews (
            piece_id TEXT PRIMARY KEY REFERENCES pieces(piece_id),
            course_id TEXT NOT NULL,
            release_id TEXT NOT NULL REFERENCES releases(release_id),
            suggested_json TEXT NOT NULL,
            actual_json TEXT NOT NULL,
            deviations_json TEXT NOT NULL,
            external_json TEXT
        )
    ''')
    columns = {row['name'] for row in db.execute('PRAGMA table_info(reviews)').fetchall()}
    if 'external_json' not in columns:
        db.execute('ALTER TABLE reviews ADD COLUMN external_json TEXT')


def fetch_saved_review(db: sqlite3.Connection, piece_id: str) -> ReviewWorksheet | None:
    row = db.execute('SELECT * FROM reviews WHERE piece_id = ?', (piece_id,)).fetchone()
    if row is None:
        return None
    external_value = row['external_json']
    external = tuple(
        ExternalPieceSource(
            Cell.from_pair(item['canonical_cell']),
            item['reassignment_id'],
            item['receipt'],
        )
        for item in (json.loads(external_value) if external_value else [])
    )
    return ReviewWorksheet(
        row['piece_id'],
        row['course_id'],
        row['release_id'],
        SequenceComparison(
            tuple(Cell.from_pair(pair) for pair in json.loads(row['suggested_json'])),
            tuple(Cell.from_pair(pair) for pair in json.loads(row['actual_json'])),
            tuple(json.loads(row['deviations_json'])),
        ),
        external,
    )


def save_worksheet(db: sqlite3.Connection, worksheet: ReviewWorksheet) -> None:
    comparison = worksheet.comparison
    external = [
        {
            'canonical_cell': source.canonical_cell.pair(),
            'reassignment_id': source.reassignment_id,
            'receipt': source.receipt,
        }
        for source in worksheet.external
    ]
    db.execute(
        '''INSERT INTO reviews
           (piece_id, course_id, release_id, suggested_json, actual_json,
            deviations_json, external_json)
           VALUES (?, ?, ?, ?, ?, ?, ?)''',
        (
            worksheet.piece_id,
            worksheet.course_id,
            worksheet.release_id,
            json.dumps([cell.pair() for cell in comparison.suggested]),
            json.dumps([cell.pair() for cell in comparison.actual]),
            json.dumps(comparison.deviations),
            json.dumps(external),
        ),
    )
