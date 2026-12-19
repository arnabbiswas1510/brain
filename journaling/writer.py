"""A single locked writer. Unknown mutations are terminal, never append retries."""
from __future__ import annotations

import fcntl
import json
import logging
import os
import re
import threading
from pathlib import Path

from .store import Store, secure_file
from .validation import JournalError

LOG = logging.getLogger(__name__)
UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
ALLOWED_CALLS = {
    "logseq_read_page", "logseq_search", "logseq_list_tags",
    "logseq_append_to_journal", "logseq_set_block_property",
}


class LogseqAdapter:
    """Only append and owned-root tagging are reachable from this adapter."""

    def __init__(self, domain):
        self.domain = domain
        self.graph_id = getattr(domain, "LOGSEQ_GRAPH_ID", None)

    def call(self, name: str, arguments: dict) -> str:
        if name not in ALLOWED_CALLS:
            raise JournalError("adapter_operation_denied", 503)
        # Auto-selecting "the current graph" could silently move queued notes
        # after a snapshot replacement. Journal ingestion needs a pinned graph.
        if not self.graph_id:
            raise JournalError("graph_not_configured", 503)
        if self.domain.LOGSEQ_GRAPH_ID != self.graph_id:
            raise JournalError("graph_changed", 503)
        try:
            result = getattr(self.domain, name)(**arguments)
            if not isinstance(result, str):
                raise ValueError
            return result
        except Exception:
            # Domain errors can contain credentials or note content. Never propagate.
            raise JournalError("logseq_unavailable", 503) from None


def marker(identity: str) -> str:
    return f"[brain-journal:{identity}]"


def native_journal(text: str, day: str) -> str:
    if text.startswith(f"Logseq page or journal `{day}` not found."):
        raise JournalError("missing_native_journal", 503)
    canonical = f"00000001-{day[:4]}-{day[5:7]}{day[8:10]}-0000-000000000000"
    indexed = re.search(
        rf"^\*UUID: `({UUID})` \| Journal: {re.escape(day)}"
        rf"(?: \| Tags: [^\r\n]+?)?(?: \| Updated: [^\r\n]+?)?\*$",
        text, re.M)
    live = re.search(rf"^UUID: `({UUID})` \| \*Live from logseq-sync\*\s*$", text, re.M)
    found = indexed or live
    if not found or found.group(1).lower() != canonical:
        raise JournalError("unverified_native_journal", 503)
    return canonical


def parse_tag(text: str, name: str) -> str:
    if text.strip() == f"No tags found matching `{name}`.":
        raise JournalError("missing_approved_tag", 503)
    if not re.match(r"^# Logseq Tags \(\d+ of \d+\)\n", text):
        raise JournalError("tag_lookup_failed", 503)
    found = re.findall(rf"^- \*\*#{re.escape(name)}\*\* `\[uuid:({UUID})\]` \(`[^`\n]+`\)\s*$",
                       text, re.M)
    if len(found) != 1:
        raise JournalError("tag_lookup_failed", 503)
    return found[0].lower()


def append_root(text: str, day: str, journal_id: str, title: str) -> str:
    if text.startswith(f"Journal page for `{day}` does not exist yet"):
        raise JournalError("missing_native_journal", 503)
    header = rf"Appended 1 top-level block\(s\) to journal \*\*[^\n]+\*\* \(`{journal_id}`\):\n"
    if not re.match(header, text):
        raise JournalError("append_outcome_unknown", 503)
    # The public adapter truncates acknowledgement titles at 140 characters.
    displayed = title if len(title) <= 140 else title[:140] + "..."
    roots = re.findall(rf"^- {re.escape(displayed)} `\[uuid:({UUID})\]`\s*$", text, re.M)
    if len(roots) != 1 or roots[0].lower() == journal_id:
        raise JournalError("append_outcome_unknown", 503)
    return roots[0].lower()


def readback_matches(page: str, note: dict, root: str) -> bool:
    title = note["summary"]["title"] + " " + marker(note["note_id"])
    lines = page.splitlines()
    approved_tags = "|".join(re.escape(tag) for tag in note["summary"]["tags"])
    tag_annotations = rf"(?:  #(?:{approved_tags})(?: #(?:{approved_tags}))*)?"
    root_pattern = re.compile(
        rf"^- {re.escape(title)}{tag_annotations} `\[uuid:(?i:{re.escape(root)})\]`$")
    for i, line in enumerate(lines):
        if not root_pattern.fullmatch(line):
            continue
        children = []
        for child in lines[i + 1:]:
            if child.strip() and not child.startswith(" "):
                break
            match = re.fullmatch(rf"  - (.*) `\[uuid:{UUID}\]`", child)
            if match:
                children.append(match.group(1))
        return children == note["summary"]["lines"]
    return False


class Writer:
    def __init__(self, store: Store, adapter, *, max_attempts: int = 3, interval: float = 1.0):
        self.store, self.adapter = store, adapter
        self.max_attempts, self.interval = max_attempts, interval
        self._fd = None
        self._thread = None
        self._stop = threading.Event()
        self.state = "stopped"

    def acquire(self):
        path = Path(str(self.store.path) + ".writer.lock")
        secure_file(path)
        fd = os.open(path, os.O_RDWR | getattr(os, "O_NOFOLLOW", 0))
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            raise JournalError("writer_already_running", 503) from None
        self._fd = fd
        try:
            self.store.recover()
        except BaseException:
            self.release()
            raise

    def release(self):
        if self._fd is not None:
            fcntl.flock(self._fd, fcntl.LOCK_UN)
            os.close(self._fd)
            self._fd = None

    def start(self):
        if self._thread is not None:
            raise JournalError("writer_already_started", 503)
        self.acquire()
        self.state = "running"
        self._thread = threading.Thread(target=self._run, name="journal-writer", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
            if self._thread.is_alive():
                # Retain the process lock until the in-flight I/O really finishes.
                self.state = "stopping"
                LOG.error("journal_writer_shutdown_pending")

    def health(self) -> dict:
        return {"state": self.state, "alive": bool(self._thread and self._thread.is_alive())}

    def _run(self):
        try:
            while not self._stop.is_set():
                if not self.run_once():
                    self._stop.wait(self.interval)
            self.state = "stopped"
        except BaseException:
            self.state = "failed"
            LOG.error("journal_writer_failed")
        finally:
            self.release()

    def _read(self, day: str) -> str:
        result = self.adapter.call("logseq_read_page", {
            "page_or_journal": day, "max_blocks": 1500, "include_uuids": True,
        })
        native_journal(result, day)
        return result

    def run_once(self) -> bool:
        if self._fd is None:
            raise JournalError("writer_lock_required", 503)
        record = self.store.claim()
        if not record:
            return False
        identity = record["id"]
        if record["attempts"] > self.max_attempts:
            self.store.update(identity, status="blocked", reason="attempt_budget_exhausted")
            return True
        try:
            self._deliver(record)
        except Exception as exc:
            # Inspect durable state, not a local boolean: a failed receipt commit
            # must never turn an already-dispatched append into a retry.
            current = self.store.get(identity)
            if current["phase"] in {"dispatching", "tagging", "appended", "tagged"}:
                self.store.update(identity, status="unknown", reason="mutation_outcome_unknown")
            elif isinstance(exc, JournalError) and exc.code in {
                "missing_native_journal", "unverified_native_journal", "missing_approved_tag",
                "graph_not_configured", "graph_changed",
            }:
                self.store.update(identity, status="blocked", reason=exc.code)
            elif current["attempts"] >= self.max_attempts:
                self.store.update(identity, status="blocked", reason="preflight_unavailable")
            else:
                self.store.update(identity, phase="ready", reason="preflight_retry",
                                  next_attempt=self.store.clock() + 2 ** current["attempts"])
            LOG.warning("journal_delivery_failed")
        return True

    def _deliver(self, record: dict):
        note = json.loads(record["envelope"])
        identity, day = record["id"], note["journal_date"]
        summary = note["summary"]
        root = record["root_id"]
        page = self._read(day)
        journal_id = native_journal(page, day)
        if record["phase"] == "tagged":
            self._verify(record, page, note)
            return
        if not root:
            search_marker = marker(identity)
            search = self.adapter.call("logseq_search", {"query": search_marker, "limit": 10})
            no_hits = f"No Logseq notes found matching `{search_marker}`."
            search_lines = search.splitlines()
            search_hit = (
                search_lines
                and search_lines[0] == f"# Logseq Search Results for `{search_marker}`"
                and any(search_marker in line for line in search_lines[1:])
            )
            if search_marker in page or search_hit:
                self.store.update(identity, status="skipped", phase="done", reason="existing_marker_no_write")
                return
            if search.strip() != no_hits:
                raise JournalError("search_unavailable", 503)
        elif not readback_matches(page, note, root):
            self.store.update(identity, status="unknown", reason="owned_root_not_verified")
            return
        tag_ids = [parse_tag(self.adapter.call("logseq_list_tags", {"query": tag, "limit": 100}), tag)
                   for tag in summary["tags"]]
        if not root:
            title = summary["title"] + " " + marker(identity)
            if not self.store.dispatch(identity, "dispatching"):
                return
            response = self.adapter.call("logseq_append_to_journal", {
                "date": day, "blocks": [{"title": title, "children": [{"title": line} for line in summary["lines"]]}],
            })
            try:
                root = append_root(response, day, journal_id, title)
            except JournalError as exc:
                if exc.code == "missing_native_journal":
                    self.store.update(identity, status="blocked", reason=exc.code, phase="ready")
                    return
                raise
            if root in tag_ids:
                raise JournalError("append_outcome_unknown", 503)
            # The root was returned by OUR append; persist this proof before tagging.
            self.store.update(identity, root_id=root, phase="appended")
        if not self.store.dispatch(identity, "tagging"):
            return
        result = self.adapter.call("logseq_set_block_property", {
            "block_id": root, "property_id_or_name": "tags", "value": tag_ids,
        })
        expected = (rf"Set property `block/tags` \(`{UUID}`\) = `{re.escape(str(tag_ids))}` "
                    rf"on `\[uuid:{re.escape(root)}\]`\.")
        if not re.fullmatch(expected, result.strip()):
            raise JournalError("tag_outcome_unknown", 503)
        self.store.update(identity, phase="tagged", tags_applied=True)
        self._verify(self.store.get(identity), self._read(day), note)

    def _verify(self, record: dict, page: str, note: dict):
        if record["root_id"] and record["tags_applied"] and readback_matches(page, note, record["root_id"]):
            self.store.update(record["id"], status="delivered", phase="done", reason=None)
        else:
            self.store.update(record["id"], status="unknown", reason="append_not_visible")

    def reconcile(self, identity: str) -> str:
        """Read-only evidence recovery; never adopts or changes a found block."""
        record = self.store.get(identity)
        if record["status"] != "unknown":
            raise JournalError("reconcile_requires_unknown")
        if record["root_id"] and record["tags_applied"]:
            note = json.loads(record["envelope"])
            self._verify(record, self._read(note["journal_date"]), note)
        return self.store.get(identity)["status"]
