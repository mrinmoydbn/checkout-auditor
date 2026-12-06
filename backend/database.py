"""Local audit history. Each operation owns its SQLite connection."""
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel

from backend.schemas import AuditReport


DB_PATH = Path(__file__).resolve().parents[1] / "audits.db"


class HistoryEntry(BaseModel):
    id: int
    created_at: datetime
    report: AuditReport


def init_db() -> None:
    with closing(sqlite3.connect(DB_PATH)) as db, db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS audits (
                id INTEGER PRIMARY KEY,
                created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
                report_json TEXT NOT NULL
            )
        """)


def save_audit(report: AuditReport) -> int:
    with closing(sqlite3.connect(DB_PATH)) as db, db:
        cursor = db.execute("INSERT INTO audits (report_json) VALUES (?)", (report.model_dump_json(),))
        return cursor.lastrowid


def delete_audit(scan_id: int) -> bool:
    with closing(sqlite3.connect(DB_PATH)) as db, db:
        return db.execute("DELETE FROM audits WHERE id = ?", (scan_id,)).rowcount == 1


def record_removal(scan_id: int, control_id: str, note: str) -> bool:
    with closing(sqlite3.connect(DB_PATH)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT report_json FROM audits WHERE id = ?", (scan_id,)).fetchone()
        if not row:
            return False
        report = AuditReport.model_validate_json(row[0])
        if not any(p.control_id == control_id for p in report.detected_patterns):
            return False
        report.removal_observation = note
        db.execute("UPDATE audits SET report_json = ? WHERE id = ?", (report.model_dump_json(), scan_id))
        return True


def fetch_recent_audits(limit: int = 20) -> list[HistoryEntry]:
    with closing(sqlite3.connect(DB_PATH)) as db:
        rows = db.execute(
            "SELECT id, created_at, report_json FROM audits ORDER BY id DESC LIMIT ?", (limit,)
        )
        return [HistoryEntry(id=id_, created_at=when, report=AuditReport.model_validate_json(payload))
                for id_, when, payload in rows]
