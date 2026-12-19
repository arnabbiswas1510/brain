"""SQLite transactions are the receipt boundary; plaintext tokens are never stored."""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .validation import JournalError, canonical, enrollment, envelope

STATUSES = {"queued", "delivered", "blocked", "unknown", "skipped"}


def digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def secure_file(path: Path) -> None:
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    try:
        os.fchmod(fd, 0o600)
    finally:
        os.close(fd)


class Store:
    def __init__(self, path: Path, *, target: str, clock=time.time, pending_cap: int = 10000):
        self.path, self.clock, self.pending_cap = Path(path), clock, pending_cap
        self._lock = threading.RLock()
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self.path.parent.is_symlink():
            raise JournalError("unsafe_database_path", 503)
        self.path.parent.chmod(0o700)
        secure_file(self.path)
        with self._db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS enrollments (
                    token_hash TEXT PRIMARY KEY, label TEXT NOT NULL, policy TEXT NOT NULL,
                    expires REAL NOT NULL, used INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS devices (
                    id TEXT PRIMARY KEY, token_hash TEXT UNIQUE NOT NULL,
                    label TEXT NOT NULL, policy TEXT NOT NULL, created REAL NOT NULL,
                    revoked REAL, last_seen REAL);
                CREATE TABLE IF NOT EXISTS notes (
                    id TEXT PRIMARY KEY, envelope TEXT NOT NULL,
                    status TEXT NOT NULL, reason TEXT, phase TEXT NOT NULL DEFAULT 'ready',
                    attempts INTEGER NOT NULL DEFAULT 0, next_attempt REAL NOT NULL DEFAULT 0,
                    root_id TEXT UNIQUE, tags_applied INTEGER NOT NULL DEFAULT 0,
                    created REAL NOT NULL, updated REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS receipts (
                    note_id TEXT NOT NULL REFERENCES notes(id),
                    device_id TEXT NOT NULL REFERENCES devices(id),
                    PRIMARY KEY (note_id, device_id));
                CREATE INDEX IF NOT EXISTS notes_pending ON notes(status, next_attempt, created);
                CREATE TABLE IF NOT EXISTS operator_actions (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    note_id TEXT NOT NULL REFERENCES notes(id),
                    action TEXT NOT NULL, previous_reason TEXT, created REAL NOT NULL);
            """)
            # executescript commits an existing transaction before running DDL.
            # Re-lock the target binding so concurrent first starts cannot race.
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT value FROM settings WHERE key='target'").fetchone()
            if row and row[0] != digest(target):
                raise JournalError("database_target_mismatch", 503)
            db.execute("INSERT OR IGNORE INTO settings VALUES ('target', ?)", (digest(target),))

    @contextmanager
    def _db(self):
        with self._lock:
            db = sqlite3.connect(self.path, timeout=5, isolation_level=None)
            db.row_factory = sqlite3.Row
            try:
                db.execute("PRAGMA foreign_keys=ON")
                db.execute("PRAGMA synchronous=FULL")
                db.execute("BEGIN IMMEDIATE")
                yield db
                db.commit()
            except BaseException:
                db.rollback()
                raise
            finally:
                db.close()

    @staticmethod
    def _active(db, device_id):
        row = db.execute("SELECT * FROM devices WHERE id=? AND revoked IS NULL", (device_id,)).fetchone()
        if not row:
            raise JournalError("unauthorized", 401)
        return row

    def create_enrollment(self, value: dict) -> dict:
        label, policy = enrollment(value)
        token, expiry = secrets.token_urlsafe(32), self.clock() + 900
        with self._db() as db:
            db.execute("DELETE FROM enrollments WHERE expires<=? OR used=1", (self.clock(),))
            if (db.execute("SELECT COUNT(*) FROM enrollments").fetchone()[0] >= 1000
                    or db.execute("SELECT COUNT(*) FROM devices WHERE revoked IS NULL").fetchone()[0] >= 1000):
                raise JournalError("device_budget_exceeded", 429)
            db.execute("INSERT INTO enrollments(token_hash,label,policy,expires) VALUES (?,?,?,?)",
                       (digest(token), label, canonical(policy), expiry))
        return {"enrollment_token": token,
                "expires_at": datetime.fromtimestamp(expiry, timezone.utc).isoformat()}

    def _enrollment(self, db, token: str):
        row = db.execute("SELECT * FROM enrollments WHERE token_hash=? AND used=0 AND expires>?",
                         (digest(token), self.clock())).fetchone()
        if not row:
            raise JournalError("unauthorized", 401)
        return row

    def authenticate_enrollment(self, token: str) -> None:
        with self._db() as db:
            self._enrollment(db, token)

    def enroll(self, token: str) -> dict:
        with self._db() as db:
            row = self._enrollment(db, token)
            if db.execute("SELECT COUNT(*) FROM devices WHERE revoked IS NULL").fetchone()[0] >= 1000:
                raise JournalError("device_budget_exceeded", 429)
            device_id, device_token = secrets.token_hex(16), secrets.token_urlsafe(32)
            db.execute("UPDATE enrollments SET used=1 WHERE token_hash=?", (digest(token),))
            db.execute("INSERT INTO devices(id,token_hash,label,policy,created) VALUES (?,?,?,?,?)",
                       (device_id, digest(device_token), row["label"], row["policy"], self.clock()))
        return {"device_id": device_id, "device_token": device_token, "policy": json.loads(row["policy"])}

    def authenticate(self, token: str) -> str:
        with self._db() as db:
            row = db.execute("SELECT id FROM devices WHERE token_hash=? AND revoked IS NULL",
                             (digest(token),)).fetchone()
            if not row:
                raise JournalError("unauthorized", 401)
            return row["id"]

    def policy(self, device_id: str) -> dict:
        with self._db() as db:
            return json.loads(self._active(db, device_id)["policy"])

    def submit(self, device_id: str, value: dict) -> dict:
        with self._db() as db:
            device = self._active(db, device_id)
            validated = envelope(value, json.loads(device["policy"]))
            identity, encoded = validated["note_id"], canonical(validated)
            row = db.execute("SELECT envelope,status FROM notes WHERE id=?", (identity,)).fetchone()
            duplicate = row is not None
            if row and row["envelope"] != encoded:
                raise JournalError("note_conflict", 409)
            if not row:
                count = db.execute("SELECT COUNT(*) FROM notes WHERE status NOT IN ('delivered','skipped')").fetchone()[0]
                if count >= self.pending_cap:
                    raise JournalError("queue_full", 429)
                now = self.clock()
                db.execute("INSERT INTO notes(id,envelope,status,created,updated) VALUES (?,?,'queued',?,?)",
                           (identity, encoded, now, now))
            db.execute("INSERT OR IGNORE INTO receipts VALUES (?,?)", (identity, device_id))
            db.execute("UPDATE devices SET last_seen=? WHERE id=?", (self.clock(), device_id))
        return {"note_id": identity, "status": row["status"] if row else "queued", "duplicate": duplicate}

    def status(self, device_id: str, identity: str) -> dict:
        with self._db() as db:
            self._active(db, device_id)
            row = db.execute("SELECT n.id,n.status,n.reason FROM notes n JOIN receipts r ON n.id=r.note_id "
                             "WHERE n.id=? AND r.device_id=?", (identity, device_id)).fetchone()
            if not row:
                raise JournalError("not_found", 404)
            return self._status(row)

    @staticmethod
    def _status(row) -> dict:
        result = {"note_id": row["id"], "status": row["status"]}
        if row["reason"]:
            result["reason"] = row["reason"]
        return result

    def devices(self, limit: int = 100, offset: int = 0) -> list:
        with self._db() as db:
            return [dict(r) for r in db.execute(
                "SELECT id AS device_id,label,created,revoked,last_seen FROM devices ORDER BY created,id LIMIT ? OFFSET ?",
                (limit, offset))]

    def revoke(self, device_id: str) -> None:
        with self._db() as db:
            db.execute("UPDATE devices SET revoked=COALESCE(revoked,?) WHERE id=?", (self.clock(), device_id))
            self._block_revoked(db)

    def notes(self, limit: int = 100, offset: int = 0, status: str | None = None) -> list:
        if status is not None and status not in STATUSES:
            raise JournalError("invalid_status")
        with self._db() as db:
            rows = db.execute("SELECT id,status,reason FROM notes WHERE (? IS NULL OR status=?) "
                              "ORDER BY created DESC,id LIMIT ? OFFSET ?", (status, status, limit, offset))
            return [self._status(r) for r in rows]

    @staticmethod
    def _allowed(db, identity: str) -> bool:
        return db.execute("SELECT 1 FROM receipts r JOIN devices d ON d.id=r.device_id "
                          "WHERE r.note_id=? AND d.revoked IS NULL LIMIT 1", (identity,)).fetchone() is not None

    def _block_revoked(self, db):
        db.execute("UPDATE notes SET status='blocked',reason='device_revoked',updated=? "
                   "WHERE status='queued' AND phase IN ('ready','preflight','appended','tagged') "
                   "AND NOT EXISTS (SELECT 1 FROM receipts r JOIN devices d ON d.id=r.device_id "
                   "WHERE r.note_id=notes.id AND d.revoked IS NULL)", (self.clock(),))

    def recover(self):
        with self._db() as db:
            db.execute("UPDATE notes SET status='unknown',reason='interrupted_dispatch',updated=? "
                       "WHERE status='queued' AND phase IN ('dispatching','tagging')", (self.clock(),))
            db.execute("UPDATE notes SET phase='ready' WHERE status='queued' AND phase='preflight'")
            self._block_revoked(db)

    def claim(self) -> dict | None:
        with self._db() as db:
            self._block_revoked(db)
            row = db.execute("SELECT * FROM notes WHERE status='queued' AND next_attempt<=? "
                             "AND phase IN ('ready','appended','tagged') ORDER BY created,id LIMIT 1",
                             (self.clock(),)).fetchone()
            if row is None:
                return None
            phase = "preflight" if row["phase"] == "ready" else row["phase"]
            db.execute("UPDATE notes SET phase=?,attempts=attempts+1,updated=? WHERE id=?",
                       (phase, self.clock(), row["id"]))
            return dict(db.execute("SELECT * FROM notes WHERE id=?", (row["id"],)).fetchone())

    def get(self, identity: str) -> dict:
        with self._db() as db:
            row = db.execute("SELECT * FROM notes WHERE id=?", (identity,)).fetchone()
            if row is None:
                raise JournalError("not_found", 404)
            return dict(row)

    def retry_blocked(self, identity: str) -> dict:
        """Operator-only recovery for a proven nonwrite, never an uncertain mutation."""
        with self._db() as db:
            row = db.execute("SELECT * FROM notes WHERE id=?", (identity,)).fetchone()
            if row is None:
                raise JournalError("not_found", 404)
            if (row["status"] != "blocked" or row["phase"] not in {"ready", "preflight"}
                    or row["root_id"] or row["tags_applied"]):
                raise JournalError("retry_requires_known_nonwrite", 409)
            if not self._allowed(db, identity):
                raise JournalError("device_revoked", 409)
            db.execute("INSERT INTO operator_actions(note_id,action,previous_reason,created) VALUES (?,?,?,?)",
                       (identity, "retry_known_nonwrite", row["reason"], self.clock()))
            db.execute("UPDATE notes SET status='queued',phase='ready',reason=NULL,attempts=0,"
                       "next_attempt=0,updated=? WHERE id=?", (self.clock(), identity))
            return {"note_id": identity, "status": "queued"}

    def dispatch(self, identity: str, phase: str) -> bool:
        if phase not in {"dispatching", "tagging"}:
            raise ValueError("invalid dispatch phase")
        with self._db() as db:
            row = db.execute("SELECT status,phase,root_id FROM notes WHERE id=?", (identity,)).fetchone()
            expected = "preflight" if phase == "dispatching" else "appended"
            if row["status"] != "queued" or row["phase"] != expected:
                return False
            if not self._allowed(db, identity):
                db.execute("UPDATE notes SET status='blocked',reason='device_revoked',updated=? WHERE id=?",
                           (self.clock(), identity))
                return False
            if phase == "tagging" and not row["root_id"]:
                raise JournalError("missing_owned_root", 503)
            # Revocation after this commit cannot recall an already-dispatched request.
            db.execute("UPDATE notes SET phase=?,updated=? WHERE id=?", (phase, self.clock(), identity))
            return True

    def update(self, identity: str, **fields):
        allowed = {"status", "reason", "phase", "root_id", "tags_applied", "next_attempt"}
        if not fields or not set(fields) <= allowed:
            raise ValueError("invalid update")
        fields["updated"] = self.clock()
        with self._db() as db:
            db.execute(f"UPDATE notes SET {','.join(k+'=?' for k in fields)} WHERE id=?",
                       (*fields.values(), identity))
