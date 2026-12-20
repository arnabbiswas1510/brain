from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid
from pathlib import Path

from .errors import JournalError
from .models import Conversation

STATUSES = ("pending", "summarized", "writing", "delivered", "blocked", "unknown", "skipped")
LEASE_SECONDS = 600


class Store:
    def __init__(self, path: Path, *, readonly: bool = False):
        self.path = path
        self.owner = uuid.uuid4().hex
        self.readonly = readonly
        if readonly:
            self.db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)
        else:
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            os.chmod(path.parent, 0o700)
            if path.exists() and path.is_symlink():
                raise JournalError("state_database_symlink_refused")
            fd = os.open(path, os.O_CREAT | os.O_WRONLY, 0o600)
            os.close(fd)
            os.chmod(path, 0o600)
            self.db = sqlite3.connect(path, timeout=10)
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS notes (
                    id TEXT PRIMARY KEY, source TEXT NOT NULL, session_id TEXT NOT NULL,
                    user_id TEXT NOT NULL, timestamp TEXT NOT NULL, journal_date TEXT NOT NULL,
                    project TEXT, question TEXT NOT NULL DEFAULT '', answers TEXT NOT NULL DEFAULT '[]',
                    complete INTEGER NOT NULL, status TEXT NOT NULL
                      CHECK(status IN ('pending','summarized','writing','delivered','blocked','unknown','skipped')),
                    reason TEXT, summary TEXT, root_id TEXT, tags_applied INTEGER NOT NULL DEFAULT 0,
                    owner TEXT, lease_until REAL, created_at REAL NOT NULL, updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS scans (
                    id INTEGER PRIMARY KEY, created_at REAL NOT NULL, counts TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS hook_signals (
                    source TEXT NOT NULL, path TEXT NOT NULL, stopped INTEGER NOT NULL,
                    updated_at REAL NOT NULL, PRIMARY KEY(source,path)
                );
                CREATE TABLE IF NOT EXISTS hook_requests (
                    source TEXT NOT NULL, session_id TEXT NOT NULL, note_id TEXT NOT NULL,
                    created_at REAL NOT NULL, PRIMARY KEY(source,session_id,note_id)
                );
            """)
            # NULL is deliberate for historical records: their original capture
            # timezone/provenance cannot be reconstructed from today's config.
            columns = {row[1] for row in self.db.execute("PRAGMA table_info(notes)")}
            for name, kind in (("timezone", "TEXT"), ("capture_binding", "TEXT"),
                               ("central_envelope", "TEXT"), ("central_target", "TEXT"),
                               ("remote_status", "TEXT")):
                if name not in columns:
                    self.db.execute(f"ALTER TABLE notes ADD COLUMN {name} {kind}")
            self.db.commit()
        self.db.row_factory = sqlite3.Row

    def close(self) -> None:
        self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def get(self, identity: str) -> dict | None:
        row = self.db.execute("SELECT * FROM notes WHERE id=?", (identity,)).fetchone()
        return dict(row) if row else None

    def enqueue(self, c: Conversation, date: str, *, question: str = "", answers: tuple = (),
                reason: str | None = None, summary: dict | None = None,
                timezone: str | None = None, capture_binding: str | None = None) -> bool:
        now = time.time()
        status = "blocked" if reason else "summarized" if summary else "pending"
        if not reason and c.interrupted and not answers and not summary:
            status, reason = "skipped", "interrupted_question_only"
        elif not reason and not c.complete:
            reason = "awaiting_answer_completion"
        with self.db:
            cursor = self.db.execute("""
                INSERT OR IGNORE INTO notes
                (id,source,session_id,user_id,timestamp,journal_date,project,question,answers,
                complete,status,reason,summary,created_at,updated_at,timezone,capture_binding)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """, (c.id, c.source, c.session_id, c.user_id, c.timestamp, date, c.project,
                  question, json.dumps(answers), int(c.complete), status, reason,
                  json.dumps(summary) if summary else None, now, now, timezone, capture_binding))
            if cursor.rowcount:
                return True
            existing = self.get(c.id)
            if any(existing[key] != value for key, value in (
                ("source", c.source), ("session_id", c.session_id), ("user_id", c.user_id),
                ("timestamp", c.timestamp), ("journal_date", date), ("project", c.project),
                ("timezone", timezone),
            )):
                raise JournalError("note_immutable_metadata_conflict")
            if (existing["status"] in ("pending", "skipped")
                    and reason is None
                    and (question or capture_binding == "transcript")
                    and existing["question"] != question):
                raise JournalError("note_immutable_question_conflict")
            # Resumed sessions may grow only while awaiting capture. Never replace a
            # summarized/written note, a claimed input, or a privacy-blocked note.
            self.db.execute("""
                UPDATE notes SET answers=?, complete=?,status=?,reason=?,updated_at=?
                WHERE id=? AND status IN ('pending','skipped') AND owner IS NULL
                  AND (complete=0 OR status='skipped')
            """, (json.dumps(answers), int(c.complete), status, reason, now, c.id))
        return False

    def claim(self, statuses: tuple[str, ...] = ("pending", "summarized")) -> dict | None:
        if not statuses or not set(statuses) <= {"pending", "summarized"}:
            raise JournalError("invalid_claim_status")
        now = time.time()
        self.db.execute("BEGIN IMMEDIATE")
        try:
            # A process killed after entering writing may already have appended.
            self.db.execute("""
                UPDATE notes SET status='unknown',reason='interrupted_write_requires_reconciliation',
                    owner=NULL,lease_until=NULL,updated_at=?
                WHERE status='writing' AND lease_until < ?
            """, (now, now))
            placeholders = ",".join("?" for _ in statuses)
            row = self.db.execute(f"""
                SELECT id FROM notes WHERE status IN ({placeholders}) AND complete=1
                  AND (owner IS NULL OR lease_until < ?) ORDER BY created_at,id LIMIT 1
            """, (*statuses, now)).fetchone()
            if row:
                self.db.execute("UPDATE notes SET owner=?,lease_until=?,updated_at=? WHERE id=?",
                                (self.owner, now + LEASE_SECONDS, now, row["id"]))
            self.db.commit()
        except sqlite3.Error:
            self.db.rollback()
            raise
        return self.get(row["id"]) if row else None

    def update(self, identity: str, *, status: str, reason: str | None = None,
               summary: dict | None = None, root_id: str | None = None,
               tags_applied: bool | None = None, release: bool = False) -> None:
        if status not in STATUSES:
            raise JournalError("invalid_queue_status")
        fields = ["status=?", "reason=?", "updated_at=?"]
        values: list = [status, reason, time.time()]
        for key, value in (("summary", json.dumps(summary) if summary else None),
                           ("root_id", root_id),
                           ("tags_applied", int(tags_applied) if tags_applied is not None else None)):
            if value is not None:
                fields.append(f"{key}=?")
                values.append(value)
        if release:
            fields += ["owner=NULL", "lease_until=NULL"]
        else:
            fields.append("lease_until=?")
            values.append(time.time() + LEASE_SECONDS)
        with self.db:
            cursor = self.db.execute(
                f"UPDATE notes SET {','.join(fields)} WHERE id=? AND owner=?",
                (*values, identity, self.owner),
            )
            if cursor.rowcount != 1:
                raise JournalError("queue_claim_lost")

    def claim_batch(self, limit: int = 10) -> list[dict]:
        if not 1 <= limit <= 20:
            raise JournalError("batch_size_out_of_range")
        first = self.claim(("summarized",))
        if not first:
            return []
        now = time.time()
        self.db.execute("BEGIN IMMEDIATE")
        try:
            rows = self.db.execute("""
                SELECT id FROM notes WHERE status='summarized' AND complete=1
                AND journal_date=? AND id<>? AND (owner IS NULL OR lease_until < ?)
                ORDER BY timestamp,id LIMIT ?
            """, (first["journal_date"], first["id"], now, limit - 1)).fetchall()
            for row in rows:
                self.db.execute("UPDATE notes SET owner=?,lease_until=?,updated_at=? WHERE id=?",
                                (self.owner, now + LEASE_SECONDS, now, row["id"]))
            self.db.commit()
        except sqlite3.Error:
            self.db.rollback()
            raise
        return [first, *(self.get(row["id"]) for row in rows)]

    def reconcile_delivered(self, identity: str) -> None:
        with self.db:
            self.db.execute("""
                UPDATE notes SET status='delivered',reason=NULL,updated_at=?
                WHERE id=? AND status='unknown' AND tags_applied=1 AND root_id IS NOT NULL
            """, (time.time(), identity))

    def submit_summary(self, identity: str, summary: dict) -> None:
        with self.db:
            row = self.db.execute("SELECT summary,status FROM notes WHERE id=?", (identity,)).fetchone()
            serialized = json.dumps(summary, sort_keys=True)
            if row and row["summary"] and json.loads(row["summary"]) == summary:
                return
            cursor = self.db.execute("""
                UPDATE notes SET summary=?,status='summarized',reason=NULL,updated_at=?
                WHERE id=? AND status='pending' AND complete=1 AND owner IS NULL
            """, (serialized, time.time(), identity))
            if cursor.rowcount != 1:
                raise JournalError("summary_requires_complete_unclaimed_pending_note")

    def pending_for_session(self, source: str, session_id: str) -> list[dict]:
        return [dict(row) for row in self.db.execute("""
            SELECT * FROM notes WHERE source=? AND session_id=?
            AND status='pending' AND complete=1 AND owner IS NULL ORDER BY timestamp,id
        """, (source, session_id))]

    def request_hook_once(self, source: str, session_id: str, note_id: str) -> bool:
        with self.db:
            cursor = self.db.execute(
                "INSERT OR IGNORE INTO hook_requests VALUES(?,?,?,?)",
                (source, session_id, note_id, time.time()),
            )
        return cursor.rowcount == 1

    def retry_blocked(self, identity: str) -> bool:
        # Only known nonwrites can be retried. Never unlock unknown or writing.
        with self.db:
            cursor = self.db.execute("""
                UPDATE notes SET status=CASE WHEN summary IS NULL THEN 'pending' ELSE 'summarized' END,
                    reason=NULL,owner=NULL,lease_until=NULL,updated_at=?
                WHERE id=? AND status='blocked' AND root_id IS NULL
                  AND central_envelope IS NULL AND remote_status IS NULL
                  AND reason NOT IN ('blocked_project_not_allowlisted','blocked_secret_detected',
                    'blocked_confidential_content','blocked_input_too_large','blocked_user_opt_out',
                    'blocked_missing_opt_in','blocked_original_provenance_missing')
            """, (time.time(), identity))
        return cursor.rowcount == 1

    def retry_transient_nonwrites(self, delay: float = 60) -> int:
        """Only pre-write transport failures are eligible; unknown is never retried."""
        with self.db:
            cursor = self.db.execute("""
                UPDATE notes SET status=CASE WHEN summary IS NULL THEN 'pending' ELSE 'summarized' END,
                    reason=NULL,owner=NULL,lease_until=NULL,updated_at=?
                WHERE status='blocked' AND root_id IS NULL AND owner IS NULL AND updated_at<=?
                    AND reason IN ('http_connection_failed_or_timed_out','http_status_429',
                                   'http_status_502','http_status_503','http_status_504')
            """, (time.time(), time.time() - delay))
        return cursor.rowcount

    def claim_central(self, limit: int, *, exclude: tuple[str, ...] = (),
                      identity: str | None = None) -> list[dict]:
        """Claim once per pass so an offline/queued note cannot spin in one run."""
        now = time.time()
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            skipped = ",".join("?" for _ in exclude)
            rows = self.db.execute(f"""
                SELECT id FROM notes WHERE complete=1
                AND (status='summarized' OR (status='unknown' AND central_envelope IS NOT NULL)
                     OR (status='blocked' AND reason='central_remote_blocked'
                         AND central_envelope IS NOT NULL))
                AND (owner IS NULL OR lease_until < ?)
                {"AND id=?" if identity is not None else ""}
                {"AND id NOT IN (" + skipped + ")" if exclude else ""}
                ORDER BY updated_at,id LIMIT ?
            """, (now, *((identity,) if identity is not None else ()), *exclude, limit)).fetchall()
            for row in rows:
                self.db.execute("UPDATE notes SET owner=?,lease_until=? WHERE id=?",
                                (self.owner, now + LEASE_SECONDS, row["id"]))
        return [self.get(row["id"]) for row in rows]

    def freeze_envelope(self, identity: str, envelope: dict, target: str) -> None:
        serialized = json.dumps(envelope, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        with self.db:
            row = self.get(identity)
            if not row or row["owner"] != self.owner:
                raise JournalError("queue_claim_lost")
            if row["central_envelope"]:
                if row["central_envelope"] != serialized or row["central_target"] != target:
                    raise JournalError("central_immutable_envelope_conflict")
                return
            self.db.execute("""
                UPDATE notes SET central_envelope=?,central_target=?,remote_status='submitting'
                WHERE id=? AND owner=?
            """, (serialized, target, identity, self.owner))

    def central_result(self, identity: str, remote_status: str | None, *,
                       status: str, reason: str | None = None) -> None:
        if status not in STATUSES:
            raise JournalError("invalid_queue_status")
        with self.db:
            cursor = self.db.execute("""
                UPDATE notes SET status=?,reason=?,remote_status=?,updated_at=?,owner=NULL,lease_until=NULL
                WHERE id=? AND owner=?
            """, (status, reason, remote_status, time.time(), identity, self.owner))
            if cursor.rowcount != 1:
                raise JournalError("queue_claim_lost")

    def report(self) -> dict:
        states = dict(self.db.execute("SELECT status,count(*) FROM notes GROUP BY status"))
        reasons = {row[0]: row[1] for row in self.db.execute(
            "SELECT reason,count(*) FROM notes WHERE reason IS NOT NULL GROUP BY reason")}
        sources = dict(self.db.execute("SELECT source,count(*) FROM notes GROUP BY source"))
        missing_journals = dict(self.db.execute("""
            SELECT journal_date,count(*) FROM notes
            WHERE status='blocked' AND reason='blocked_missing_journal' AND root_id IS NULL
            GROUP BY journal_date ORDER BY journal_date
        """))
        latest = self.db.execute("SELECT counts FROM scans ORDER BY id DESC LIMIT 1").fetchone()
        columns = {row[1] for row in self.db.execute("PRAGMA table_info(notes)")}
        remote = (dict(self.db.execute(
            "SELECT remote_status,count(*) FROM notes WHERE remote_status IS NOT NULL GROUP BY remote_status"
        )) if "remote_status" in columns else {})
        return {
            "statuses": {s: states.get(s, 0) for s in STATUSES}, "reasons": reasons,
            "sources": sources, "latest_scan": json.loads(latest[0]) if latest else {},
            "missing_journals": missing_journals,
            "remote_receipts": remote,
            "coverage_limitations": [
                "Only supported root Copilot event logs and Claude project JSONL are scanned.",
                "IDE chats without accessible supported logs are not covered.",
                "Question-only unfinished turns are not sent to an external model.",
                "Cross-machine duplicate prevention is best effort, not exactly once.",
            ],
        }

    def record_scan(self, counts: dict) -> None:
        with self.db:
            self.db.execute("INSERT INTO scans(created_at,counts) VALUES(?,?)",
                            (time.time(), json.dumps(counts)))

    def signal(self, source: str, path: Path, stopped: bool) -> None:
        with self.db:
            self.db.execute("""
                INSERT INTO hook_signals VALUES(?,?,?,?) ON CONFLICT(source,path)
                DO UPDATE SET stopped=excluded.stopped,updated_at=excluded.updated_at
            """, (source, str(path), int(stopped), time.time()))
