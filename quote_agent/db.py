"""SQLite state store for Quote & Proposal Generator.
Enforces:
- UNIQUE(content_hash) on enquiries so duplicate enquiries are never reprocessed.
- Versioned proposal_versions (v1, v2...) with SHA-256 hash & explicit approval state.
- UNIQUE(quote_id) on send_log so the exact same proposal can NEVER be sent twice.
- Approval-gated followups and full audit_log.
"""

from __future__ import annotations

import datetime
import json
import sqlite3
from pathlib import Path
from typing import Any, Optional


class QuoteDB:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=10000;")
        return conn

    def _init_schema(self) -> None:
        conn = self.connect()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS enquiries (
                    quote_id TEXT PRIMARY KEY,
                    source_file TEXT NOT NULL,
                    content_hash TEXT NOT NULL UNIQUE,
                    raw_text TEXT NOT NULL,
                    received_at TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'intake',
                    extracted_json TEXT,
                    match_json TEXT,
                    price_json TEXT,
                    client_name TEXT,
                    client_contact TEXT,
                    replied_at TEXT
                );

                CREATE TABLE IF NOT EXISTS proposal_versions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    quote_id TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    issue_date TEXT NOT NULL,
                    expiry_date TEXT NOT NULL,
                    md_path TEXT NOT NULL,
                    pdf_path TEXT NOT NULL,
                    pdf_sha256 TEXT NOT NULL,
                    grand_total TEXT NOT NULL,
                    currency TEXT NOT NULL,
                    status TEXT NOT NULL,
                    requires_manual_review INTEGER NOT NULL DEFAULT 0,
                    manual_review_reasons_json TEXT NOT NULL DEFAULT '[]',
                    approved_at TEXT,
                    created_at TEXT NOT NULL,
                    UNIQUE (quote_id, version),
                    FOREIGN KEY (quote_id) REFERENCES enquiries(quote_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS send_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    quote_id TEXT NOT NULL UNIQUE,
                    version INTEGER NOT NULL,
                    recipient TEXT NOT NULL,
                    pdf_sha256 TEXT NOT NULL,
                    dry_run INTEGER NOT NULL,
                    sent_at TEXT NOT NULL,
                    FOREIGN KEY (quote_id) REFERENCES enquiries(quote_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS followups (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    quote_id TEXT NOT NULL UNIQUE,
                    draft_path TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending_approval',
                    created_at TEXT NOT NULL,
                    approved_at TEXT,
                    sent_at TEXT,
                    FOREIGN KEY (quote_id) REFERENCES enquiries(quote_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS audit_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    quote_id TEXT,
                    stage TEXT NOT NULL,
                    status TEXT NOT NULL,
                    message TEXT NOT NULL,
                    details_json TEXT NOT NULL DEFAULT '{}'
                );
                """
            )
        finally:
            conn.close()

    def get_enquiry_by_hash(self, content_hash: str) -> Optional[dict[str, Any]]:
        conn = self.connect()
        try:
            row = conn.execute("SELECT * FROM enquiries WHERE content_hash = ?", (content_hash,)).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def get_enquiry(self, quote_id: str) -> Optional[dict[str, Any]]:
        conn = self.connect()
        try:
            row = conn.execute("SELECT * FROM enquiries WHERE quote_id = ?", (quote_id,)).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def list_enquiries(self) -> list[dict[str, Any]]:
        conn = self.connect()
        try:
            return [dict(r) for r in conn.execute("SELECT * FROM enquiries ORDER BY received_at ASC").fetchall()]
        finally:
            conn.close()

    def insert_enquiry(self, quote_id: str, source_file: str, content_hash: str, raw_text: str, received_at: str) -> None:
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                INSERT INTO enquiries (quote_id, source_file, content_hash, raw_text, received_at, status)
                VALUES (?, ?, ?, ?, ?, 'intake')
                """,
                (quote_id, source_file, content_hash, raw_text, received_at),
            )
            conn.execute("COMMIT")
        finally:
            conn.close()

    def update_enquiry_fields(self, quote_id: str, **fields: Any) -> None:
        if not fields:
            return
        cols = ", ".join(f"{k} = ?" for k in fields)
        vals = list(fields.values()) + [quote_id]
        conn = self.connect()
        try:
            conn.execute(f"UPDATE enquiries SET {cols} WHERE quote_id = ?", vals)
        finally:
            conn.close()

    def next_version_number(self, quote_id: str) -> int:
        conn = self.connect()
        try:
            row = conn.execute(
                "SELECT COALESCE(MAX(version), 0) AS max_v FROM proposal_versions WHERE quote_id = ?", (quote_id,)
            ).fetchone()
            return int(row["max_v"]) + 1
        finally:
            conn.close()

    def insert_proposal_version(self, pv: dict[str, Any]) -> None:
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                INSERT INTO proposal_versions (
                    quote_id, version, issue_date, expiry_date, md_path, pdf_path, pdf_sha256,
                    grand_total, currency, status, requires_manual_review, manual_review_reasons_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    pv["quote_id"],
                    pv["version"],
                    pv["issue_date"],
                    pv["expiry_date"],
                    pv["md_path"],
                    pv["pdf_path"],
                    pv["pdf_sha256"],
                    str(pv["grand_total"]),
                    pv["currency"],
                    pv["status"],
                    1 if pv["requires_manual_review"] else 0,
                    json.dumps(pv["manual_review_reasons"]),
                    pv["created_at"],
                ),
            )
            conn.execute("COMMIT")
        finally:
            conn.close()

    def get_latest_version(self, quote_id: str) -> Optional[dict[str, Any]]:
        conn = self.connect()
        try:
            row = conn.execute(
                "SELECT * FROM proposal_versions WHERE quote_id = ? ORDER BY version DESC LIMIT 1", (quote_id,)
            ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def set_version_status(self, quote_id: str, version: int, status: str) -> None:
        now = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()
        approved_at = now if status == "approved" else None
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            if status == "approved":
                conn.execute(
                    "UPDATE proposal_versions SET status = ?, approved_at = ? WHERE quote_id = ? AND version = ?",
                    (status, approved_at, quote_id, version),
                )
            else:
                conn.execute(
                    "UPDATE proposal_versions SET status = ? WHERE quote_id = ? AND version = ?",
                    (status, quote_id, version),
                )
            conn.execute("UPDATE enquiries SET status = ? WHERE quote_id = ?", (status, quote_id))
            conn.execute("COMMIT")
        finally:
            conn.close()

    def get_send_record(self, quote_id: str) -> Optional[dict[str, Any]]:
        conn = self.connect()
        try:
            row = conn.execute("SELECT * FROM send_log WHERE quote_id = ?", (quote_id,)).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def record_send(self, quote_id: str, version: int, recipient: str, pdf_sha256: str, dry_run: bool, sent_at: str) -> None:
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                INSERT INTO send_log (quote_id, version, recipient, pdf_sha256, dry_run, sent_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (quote_id, version, recipient, pdf_sha256, 1 if dry_run else 0, sent_at),
            )
            conn.execute(
                "UPDATE proposal_versions SET status = 'sent' WHERE quote_id = ? AND version = ?",
                (quote_id, version),
            )
            conn.execute("UPDATE enquiries SET status = 'sent' WHERE quote_id = ?", (quote_id,))
            conn.execute("COMMIT")
        finally:
            conn.close()

    def get_followup(self, quote_id: str) -> Optional[dict[str, Any]]:
        conn = self.connect()
        try:
            row = conn.execute("SELECT * FROM followups WHERE quote_id = ?", (quote_id,)).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def upsert_followup(self, quote_id: str, draft_path: str, status: str = "pending_approval") -> None:
        now = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()
        conn = self.connect()
        try:
            conn.execute(
                """
                INSERT INTO followups (quote_id, draft_path, status, created_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(quote_id) DO UPDATE SET draft_path = excluded.draft_path, status = excluded.status
                """,
                (quote_id, draft_path, status, now),
            )
        finally:
            conn.close()

    def approve_followup(self, quote_id: str) -> None:
        now = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()
        conn = self.connect()
        try:
            conn.execute(
                "UPDATE followups SET status = 'approved', approved_at = ? WHERE quote_id = ?",
                (now, quote_id),
            )
        finally:
            conn.close()

    def insert_audit(self, record: dict[str, Any]) -> None:
        conn = self.connect()
        try:
            conn.execute(
                """
                INSERT INTO audit_log (timestamp, quote_id, stage, status, message, details_json)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    record["timestamp"],
                    record.get("quote_id"),
                    record["stage"],
                    record["status"],
                    record["message"],
                    json.dumps(record.get("details", {}), ensure_ascii=False),
                ),
            )
        finally:
            conn.close()

    def list_audit_logs(self, limit: int = 50) -> list[dict[str, Any]]:
        conn = self.connect()
        try:
            return [
                dict(r)
                for r in conn.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
            ]
        finally:
            conn.close()
