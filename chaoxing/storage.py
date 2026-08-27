# -*- coding: utf-8 -*-
"""SQLite persistence for accounts, orders, items, events and notifications.

Only masked/non-reversible account identifiers belong in this database.
Passwords, cookies and API tokens are stored by ``chaoxing.secrets``.
"""

import contextlib
import datetime as dt
import json
import sqlite3
import threading
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence

from .redaction import mask_phone, stable_hash


SCHEMA_VERSION = 4


def utcnow() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


class Database:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._write_lock = threading.RLock()

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as connection:
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS accounts (
                    id TEXT PRIMARY KEY,
                    phone_hash TEXT NOT NULL UNIQUE,
                    phone_mask TEXT NOT NULL,
                    display_name TEXT NOT NULL DEFAULT '',
                    uid_hash TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'active',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS orders (
                    id TEXT PRIMARY KEY,
                    account_id TEXT NOT NULL REFERENCES accounts(id),
                    kind TEXT NOT NULL,
                    status TEXT NOT NULL,
                    priority INTEGER NOT NULL DEFAULT 0,
                    policy_json TEXT NOT NULL DEFAULT '{}',
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    result_json TEXT,
                    error_code TEXT,
                    error_message TEXT,
                    idempotency_key TEXT UNIQUE,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    started_at TEXT,
                    finished_at TEXT,
                    worker_id TEXT,
                    lease_expires_at TEXT,
                    cancel_requested INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_orders_queue
                    ON orders(status, priority DESC, created_at ASC);
                CREATE INDEX IF NOT EXISTS idx_orders_account
                    ON orders(account_id, status);

                CREATE TABLE IF NOT EXISTS order_items (
                    id TEXT PRIMARY KEY,
                    order_id TEXT NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
                    sequence INTEGER NOT NULL,
                    kind TEXT NOT NULL,
                    status TEXT NOT NULL,
                    priority INTEGER NOT NULL DEFAULT 0,
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    result_json TEXT,
                    error_code TEXT,
                    error_message TEXT,
                    idempotency_key TEXT UNIQUE,
                    requires_confirmation INTEGER NOT NULL DEFAULT 0,
                    confirmed_at TEXT,
                    confirmation_note TEXT,
                    attempt_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    started_at TEXT,
                    finished_at TEXT,
                    worker_id TEXT,
                    lease_expires_at TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_items_order
                    ON order_items(order_id, sequence);

                CREATE TABLE IF NOT EXISTS order_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    order_id TEXT NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
                    item_id TEXT,
                    event_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_events_order
                    ON order_events(order_id, id);

                CREATE TABLE IF NOT EXISTS notification_deliveries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    order_id TEXT,
                    channel TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    status TEXT NOT NULL,
                    recipient_mask TEXT NOT NULL DEFAULT '',
                    provider_message_id TEXT,
                    error_message TEXT,
                    created_at TEXT NOT NULL,
                    delivered_at TEXT
                );

                CREATE TABLE IF NOT EXISTS questions (
                    id TEXT PRIMARY KEY,
                    stem_hash TEXT NOT NULL,
                    question_type TEXT NOT NULL,
                    normalized_stem TEXT NOT NULL,
                    options_json TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_questions_type_stem
                    ON questions(question_type, stem_hash);

                CREATE TABLE IF NOT EXISTS question_occurrences (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    question_id TEXT NOT NULL REFERENCES questions(id) ON DELETE CASCADE,
                    course_hash TEXT NOT NULL DEFAULT '',
                    source_kind TEXT NOT NULL DEFAULT '',
                    source_ref_hash TEXT NOT NULL DEFAULT '',
                    seen_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_occurrence_question
                    ON question_occurrences(question_id, seen_at DESC);

                CREATE TABLE IF NOT EXISTS answer_records (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    question_id TEXT NOT NULL REFERENCES questions(id) ON DELETE CASCADE,
                    answer_json TEXT NOT NULL,
                    source TEXT NOT NULL,
                    confidence REAL NOT NULL,
                    model_name TEXT NOT NULL DEFAULT '',
                    verified INTEGER NOT NULL DEFAULT 0,
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_answers_question
                    ON answer_records(question_id, verified DESC, confidence DESC);
            """)
            self._ensure_column(connection, "order_items", "confirmed_at", "TEXT")
            self._ensure_column(connection, "order_items", "confirmation_note", "TEXT")
            self._ensure_column(connection, "orders", "cancel_requested",
                                "INTEGER NOT NULL DEFAULT 0")
            connection.execute("PRAGMA user_version = %d" % SCHEMA_VERSION)

    @staticmethod
    def _ensure_column(connection: sqlite3.Connection, table: str,
                       column: str, declaration: str) -> None:
        existing = {row[1] for row in connection.execute(
            "PRAGMA table_info(%s)" % table).fetchall()}
        if column not in existing:
            connection.execute("ALTER TABLE %s ADD COLUMN %s %s" %
                               (table, column, declaration))

    @contextlib.contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(str(self.path), timeout=30,
                                     isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA busy_timeout = 30000")
        try:
            yield connection
        finally:
            connection.close()

    @contextlib.contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._write_lock, self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                yield connection
            except Exception:
                connection.rollback()
                raise
            else:
                connection.commit()

    def upsert_account(self, account_id: str, phone: str,
                       display_name: str = "", uid: str = "") -> Dict[str, Any]:
        now = utcnow()
        with self.transaction() as connection:
            connection.execute("""
                INSERT INTO accounts
                    (id, phone_hash, phone_mask, display_name, uid_hash,
                     created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    phone_hash=excluded.phone_hash,
                    phone_mask=excluded.phone_mask,
                    display_name=excluded.display_name,
                    uid_hash=excluded.uid_hash,
                    updated_at=excluded.updated_at
            """, (account_id, stable_hash(phone), mask_phone(phone), display_name,
                  stable_hash(uid) if uid else "", now, now))
        return self.get_account(account_id)

    def get_account(self, account_id: str) -> Optional[Dict[str, Any]]:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
        return dict(row) if row else None

    def backup(self, destination: Path) -> Path:
        destination = Path(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        temp = destination.with_suffix(destination.suffix + ".tmp")
        with self._write_lock, self.connect() as source:
            target = sqlite3.connect(str(temp))
            try:
                source.backup(target)
            finally:
                target.close()
        temp.replace(destination)
        return destination

    def execute(self, sql: str, params: Sequence[Any] = ()) -> int:
        with self.transaction() as connection:
            cursor = connection.execute(sql, params)
            return cursor.rowcount

    def fetchone(self, sql: str, params: Sequence[Any] = ()) -> Optional[Dict[str, Any]]:
        with self.connect() as connection:
            row = connection.execute(sql, params).fetchone()
        return dict(row) if row else None

    def fetchall(self, sql: str, params: Sequence[Any] = ()) -> List[Dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(sql, params).fetchall()
        return [dict(row) for row in rows]


def json_dumps(payload: Any) -> str:
    return json.dumps(payload if payload is not None else {}, ensure_ascii=False,
                      separators=(",", ":"), sort_keys=True)


def json_loads(payload: Optional[str]) -> Any:
    if not payload:
        return None
    return json.loads(payload)
