"""Offline central journal tests. Fixtures never use the operator's live graph."""
from __future__ import annotations

import copy
import asyncio
import json
import logging
import os
import secrets
import shutil
import sqlite3
import subprocess
import sys
import threading
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from mcp.server.fastmcp import FastMCP
from starlette.testclient import TestClient

from journaling.service import JournalService, create_app, operator_token
from journaling.store import Store
from journaling.validation import JournalError, TAGS, envelope, note_identity, strict_json
from journaling.writer import ALLOWED_CALLS, LogseqAdapter, Writer, marker

DAY = "2026-12-18"
JOURNAL = "00000001-2026-1218-0000-000000000000"
ROOT = "11111111-2222-4333-8444-555555555555"
TAG = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
PROP = "12345678-1234-4234-8234-123456789012"
CHILD = "22222222-3333-4444-8555-666666666666"


def example(**updates):
    value = {
        "schema_version": 1, "note_id": note_identity("copilot", "session-1", "turn-1"),
        "source": "copilot", "session_id": "session-1", "user_id": "turn-1",
        "timestamp": "2026-12-19T01:00:00+00:00", "timezone": "America/New_York",
        "journal_date": DAY, "project_ref": "personal-app", "policy_version": 1,
        "summary": {"title": "Learning queue safety", "lines": [
            "Compared durable receipts with transient process memory.",
            "Kept uncertain writes out of the automatic retry path.",
        ], "tags": ["tech"]},
    }
    value.update(updates)
    return value


def tool_value(response):
    result = response["result"]
    # Older negotiated MCP versions return text instead of structuredContent.
    return result.get("structuredContent") or json.loads(result["content"][0]["text"])


class FakeLogseq:
    def __init__(self):
        self.calls = []
        self.roots = []
        self.missing = False
        self.missing_tag = False
        self.unverified = False
        self.append_error = False
        self.tag_error = False
        self.read_error = False
        self.invisible = False
        self.search_text = None
        self.before_append = None
        self.before_tag = None
        self.after_append = None
        self.after_tag = None

    def page(self):
        header = f"# Journal\nUUID: `{JOURNAL}` | *Live from logseq-sync*\n\n"
        if self.invisible:
            return header
        lines = []
        for title, children, root in self.roots:
            lines.append(f"- {title} `[uuid:{root}]`")
            lines.extend(f"  - {line} `[uuid:{CHILD}]`" for line in children)
        return header + "\n".join(lines)

    def call(self, name, arguments):
        self.calls.append((name, copy.deepcopy(arguments)))
        if name not in ALLOWED_CALLS:
            raise AssertionError("global mutation attempted")
        if name == "logseq_read_page":
            if self.read_error:
                raise RuntimeError("private upstream diagnostic must not escape")
            if self.missing:
                return f"Logseq page or journal `{DAY}` not found."
            if self.unverified:
                return "# Ordinary dated page\nUUID: `" + ROOT + "` | *Live from logseq-sync*"
            return self.page()
        if name == "logseq_search":
            return self.search_text or f"No Logseq notes found matching `{arguments['query']}`."
        if name == "logseq_list_tags":
            tag = arguments["query"]
            if self.missing_tag:
                return f"No tags found matching `{tag}`."
            return f"# Logseq Tags (1 of 1)\n- **#{tag}** `[uuid:{TAG}]` (`tag/{tag}`)"
        if name == "logseq_append_to_journal":
            if self.before_append:
                self.before_append()
            block = arguments["blocks"][0]
            self.roots.append((block["title"], [c["title"] for c in block["children"]], ROOT))
            if self.append_error:
                raise OSError("private connection detail")
            if self.after_append:
                self.after_append()
            title = block["title"]
            title = title if len(title) <= 140 else title[:140] + "..."
            return f"Appended 1 top-level block(s) to journal **Journal** (`{JOURNAL}`):\n- {title} `[uuid:{ROOT}]`"
        if name == "logseq_set_block_property":
            if self.before_tag:
                self.before_tag()
            if self.tag_error:
                return "Failed to set property: private upstream detail"
            if self.after_tag:
                self.after_tag()
            return f"Set property `block/tags` (`{PROP}`) = `['{TAG}']` on `[uuid:{arguments['block_id']}]`."
        raise AssertionError(name)


class Fixture(unittest.TestCase):
    def setUp(self):
        self.root = Path(__file__).resolve().parent / (".journal-test-" + uuid.uuid4().hex)
        self.root.mkdir(mode=0o700)
        self.addCleanup(shutil.rmtree, self.root)
        self.now = 1800000000.0
        self.store = Store(self.root / "queue" / "queue.sqlite3", target="offline-test-graph",
                           clock=lambda: self.now)
        self.adapter = FakeLogseq()
        self.device = self.new_device()

    def new_device(self, **overrides):
        scope = {"label": "test-device", "projects": ["personal-app"],
                 "sources": ["copilot", "claude"], "tags": list(TAGS)}
        scope.update(overrides)
        invite = self.store.create_enrollment(scope)
        return self.store.enroll(invite["enrollment_token"])

    def writer(self):
        writer = Writer(self.store, self.adapter)
        writer.acquire()
        self.addCleanup(writer.release)
        return writer

    def submit(self, value=None, device=None):
        return self.store.submit((device or self.device)["device_id"], value or example())


class StoreTests(Fixture):
    def test_explicit_retry_only_requeues_known_nonwrites_with_an_audit_record(self):
        identity = self.submit()["note_id"]
        before = self.store.get(identity)["envelope"]
        self.store.update(identity, status="blocked", phase="preflight", reason="missing_native_journal")
        self.assertEqual(self.store.retry_blocked(identity), {"note_id": identity, "status": "queued"})
        after = self.store.get(identity)
        self.assertEqual(after["envelope"], before)
        self.assertEqual(after["phase"], "ready")
        self.assertEqual(after["attempts"], 0)
        with sqlite3.connect(self.store.path) as connection:
            action = connection.execute("SELECT action,previous_reason FROM operator_actions").fetchone()
        self.assertEqual(action, ("retry_known_nonwrite", "missing_native_journal"))
        with self.assertRaises(JournalError):
            self.store.retry_blocked(identity)

    def test_retry_never_unlocks_uncertain_or_owned_root_mutations(self):
        identity = self.submit()["note_id"]
        for state, phase, root, tagged in (
            ("unknown", "dispatching", None, False),
            ("blocked", "dispatching", None, False),
            ("blocked", "ready", ROOT, False),
            ("blocked", "ready", None, True),
            ("delivered", "done", ROOT, True),
            ("skipped", "done", None, False),
        ):
            with self.subTest(state=state, phase=phase):
                self.store.update(identity, status=state, phase=phase, root_id=root, tags_applied=tagged)
                with self.assertRaises(JournalError) as error:
                    self.store.retry_blocked(identity)
                self.assertEqual(error.exception.code, "retry_requires_known_nonwrite")
        self.store.update(identity, status="blocked", phase="ready", root_id=None, tags_applied=False)
        self.store.revoke(self.device["device_id"])
        with self.assertRaises(JournalError) as error:
            self.store.retry_blocked(identity)
        self.assertEqual(error.exception.code, "device_revoked")

    def test_tokens_hashed_and_files_private(self):
        with sqlite3.connect(self.store.path) as db:
            hashes = db.execute("SELECT token_hash FROM devices").fetchall()
        self.assertTrue(all(len(row[0]) == 64 for row in hashes))
        self.assertNotIn(self.device["device_token"].encode(), self.store.path.read_bytes())
        self.assertEqual(self.store.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.store.path.parent.stat().st_mode & 0o777, 0o700)

    def test_enrollment_expires_once_and_is_atomic(self):
        scope = {"label": "one-use", "projects": ["personal-app"], "sources": ["copilot"], "tags": ["tech"]}
        token = self.store.create_enrollment(scope)["enrollment_token"]
        self.now += 900
        with self.assertRaises(JournalError) as exc:
            self.store.enroll(token)
        self.assertEqual(exc.exception.status, 401)
        token = self.store.create_enrollment(scope)["enrollment_token"]
        def consume(_):
            try:
                return self.store.enroll(token)["device_id"]
            except JournalError:
                return None
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(consume, range(8)))
        self.assertEqual(sum(r is not None for r in results), 1)

    def test_exact_cross_device_dedup_and_changed_envelope_conflict(self):
        other = self.new_device()
        first, second = self.submit(), self.submit(device=other)
        self.assertFalse(first["duplicate"])
        self.assertTrue(second["duplicate"])
        self.assertEqual(self.store.status(other["device_id"], first["note_id"])["status"], "queued")
        third = self.new_device()
        for change in (
            {"timestamp": "2026-12-19T02:00:00+00:00"},
            {"summary": {**example()["summary"], "title": "Changed decision"}},
            {"timezone": "US/Eastern"},
        ):
            with self.subTest(change=tuple(change)):
                with self.assertRaises(JournalError) as exc:
                    self.submit(example(**change), third)
                self.assertEqual(exc.exception.code, "note_conflict")
                with self.assertRaises(JournalError):
                    self.store.status(third["device_id"], first["note_id"])

    def test_concurrent_receipts_across_independent_connections(self):
        other_store = Store(self.store.path, target="offline-test-graph", clock=lambda: self.now)
        devices = [self.new_device() for _ in range(12)]
        def submit(pair):
            i, device = pair
            target = self.store if i % 2 else other_store
            return target.submit(device["device_id"], example())
        with ThreadPoolExecutor(max_workers=12) as pool:
            results = list(pool.map(submit, enumerate(devices)))
        self.assertEqual(sum(not r["duplicate"] for r in results), 1)
        self.assertEqual(len(self.store.notes()), 1)
        for device in devices:
            self.assertEqual(self.store.status(device["device_id"], example()["note_id"])["status"], "queued")

    def test_durability_scope_and_graph_binding(self):
        self.submit()
        restart = Store(self.store.path, target="offline-test-graph", clock=lambda: self.now)
        self.assertEqual(restart.authenticate(self.device["device_token"]), self.device["device_id"])
        self.assertTrue(restart.submit(self.device["device_id"], example())["duplicate"])
        with self.assertRaises(JournalError):
            restart.status(self.new_device()["device_id"], example()["note_id"])
        with self.assertRaises(JournalError) as exc:
            Store(self.store.path, target="different-graph")
        self.assertEqual(exc.exception.code, "database_target_mismatch")

    def test_revocation_blocks_pending_and_auth(self):
        self.submit()
        self.store.revoke(self.device["device_id"])
        for fn, arg in ((self.store.authenticate, self.device["device_token"]),
                        (self.store.policy, self.device["device_id"])):
            with self.assertRaises(JournalError):
                fn(arg)
        self.assertEqual(self.store.get(example()["note_id"])["status"], "blocked")
        self.assertFalse(self.writer().run_once())
        self.assertEqual(self.adapter.calls, [])

    def test_other_live_receipt_preserves_delivery_after_revocation(self):
        self.submit()
        self.submit(device=self.new_device())
        self.store.revoke(self.device["device_id"])
        self.writer().run_once()
        self.assertEqual(self.store.get(example()["note_id"])["status"], "delivered")

    def test_pending_cap_and_existing_duplicate(self):
        self.store.pending_cap = 1
        self.submit()
        self.assertTrue(self.submit()["duplicate"])
        value = example(user_id="turn-2", note_id=note_identity("copilot", "session-1", "turn-2"))
        with self.assertRaises(JournalError) as exc:
            self.submit(value)
        self.assertEqual(exc.exception.code, "queue_full")

    def test_operator_list_has_no_content_or_hashes(self):
        self.submit()
        encoded = json.dumps({"devices": self.store.devices(), "notes": self.store.notes()})
        for forbidden in ("summary", "token_hash", "session-1", "turn-1", "Learning queue"):
            self.assertNotIn(forbidden, encoded)

    def test_symlink_database_refused(self):
        link = self.root / "unsafe.sqlite3"
        link.symlink_to(self.store.path)
        with self.assertRaises(OSError):
            Store(link, target="offline-test-graph")


class ValidationTests(Fixture):
    def test_valid_timezone_original_stamp_and_id(self):
        self.assertEqual(envelope(example(), self.device["policy"]), example())
        self.assertEqual(example()["note_id"], note_identity("copilot", "session-1", "turn-1"))
        self.assertNotEqual(note_identity("copilot", "a:b", "c"), note_identity("copilot", "a", "b:c"))

    def test_extra_fields_raw_input_and_shape_rejected(self):
        for update in (
            {"transcript": "raw text"}, {"question": "raw text"}, {"graph": "client graph"},
            {"principal": "client principal"}, {"schema_version": True}, {"policy_version": 1.0},
            {"summary": []}, {"summary": {**example()["summary"], "answers": ["raw"]}},
        ):
            with self.subTest(keys=tuple(update)):
                with self.assertRaises(JournalError):
                    self.submit(example(**update))

    def test_metadata_date_and_identity_binding(self):
        for update in (
            {"note_id": "0" * 32}, {"session_id": "another"}, {"user_id": "different"},
            {"source": "other"}, {"timestamp": "2026-12-19T01:00:00"}, {"timestamp": "not-a-date"},
            {"timezone": "Invalid/Zone"}, {"timezone": "../private"}, {"journal_date": "2026-12-19"},
            {"project_ref": "/private/project"}, {"project_ref": "other-app"},
            {"session_id": "password=synthetic-secret"},
        ):
            with self.subTest(keys=tuple(update)):
                with self.assertRaises(JournalError):
                    self.submit(example(**update))

    def test_privacy_and_markup_and_bounded_summary(self):
        for line in (
            "password=synthetic-secret", "This contains customer records.",
            "internal-only detail", "Bearer syntheticCredential12345",
            "secret:: value", "[brain-journal:" + "f" * 32 + "]",
            "#health should not be inline", "#[[health]]", "control\nline",
            " " + "leading", "x" * 241, "\ud800", "Private key -----BEGIN RSA PRIVATE KEY-----",
        ):
            value = example()
            value["summary"]["lines"][0] = line
            with self.subTest(line_kind=line[:8]):
                with self.assertRaises(JournalError):
                    self.submit(value)
        for summary in (
            {**example()["summary"], "lines": ["one"]},
            {**example()["summary"], "tags": ["tech", "tech"]},
            {**example()["summary"], "tags": ["unapproved"]},
            {**example()["summary"], "title": "x" * 121},
        ):
            with self.assertRaises(JournalError):
                self.submit(example(summary=summary))

    def test_scoped_sources_projects_and_tags(self):
        limited = self.new_device(projects=["different"], sources=["claude"], tags=["health"])
        with self.assertRaises(JournalError) as exc:
            self.submit(device=limited)
        self.assertEqual(exc.exception.status, 403)
        limited = self.new_device(tags=["health"])
        with self.assertRaises(JournalError):
            self.submit(device=limited)

    def test_strict_json_rejects_duplicates_nonfinite_and_limits(self):
        for raw in (b'{"a": 1, "a": 2}', b'{"x":NaN}', b'{"x":Infinity}', b'{"x":1e9999}',
                    b'[]', b'{"x":"\\ud800"}', b'{' + b' ' * 16384 + b'}',
                    b'{"x":' + b'[' * 2000 + b'0' + b']' * 2000 + b'}'):
            with self.assertRaises(JournalError):
                strict_json(raw)

    def test_enrollment_scope_rejects_secret_alias_and_unknown_tag(self):
        for change in ({"projects": ["/private/work"]}, {"tags": ["unknown"]},
                       {"label": "password=synthetic-secret"}, {"sources": ["unknown"]},
                       {"projects": ["same", "same"]}, {"extra": "no"},
                       {"projects": []}, {"sources": []}, {"tags": []}):
            value = {"label": "test", "projects": ["personal-app"], "sources": ["copilot"], "tags": ["tech"]}
            value.update(change)
            with self.assertRaises(JournalError):
                self.store.create_enrollment(value)

    def test_project_alias_contract_matches_central_client(self):
        device = self.new_device(projects=["7-project", "personal_app"])
        self.assertEqual(device["policy"]["projects"], ["7-project", "personal_app"])
        with self.assertRaises(JournalError):
            self.new_device(projects=["personal.app"])
        with self.assertRaises(JournalError):
            self.new_device(projects=["_project"])


class WriterTests(Fixture):
    def test_append_only_and_owned_root_commit_before_tag(self):
        self.submit()
        self.adapter.before_append = lambda: self.assertEqual(
            self.store.get(example()["note_id"])["phase"], "dispatching")
        def assert_owned():
            record = self.store.get(example()["note_id"])
            self.assertEqual(record["root_id"], ROOT)
            self.assertEqual(record["phase"], "tagging")
        self.adapter.before_tag = assert_owned
        self.writer().run_once()
        record = self.store.get(example()["note_id"])
        self.assertEqual(record["status"], "delivered")
        mutations = [(n, a) for n, a in self.adapter.calls if n in {
            "logseq_append_to_journal", "logseq_set_block_property"}]
        self.assertEqual(len(mutations), 2)
        self.assertEqual(mutations[1][1]["block_id"], ROOT)
        self.assertEqual(set(mutations[0][1]), {"date", "blocks"})
        self.assertEqual(len(mutations[0][1]["blocks"]), 1)
        self.assertEqual(set(mutations[0][1]["blocks"][0]), {"title", "children"})

    def test_long_title_public_ack_truncation_is_supported(self):
        value = example()
        value["summary"]["title"] = "A" * 120
        self.submit(value)
        self.writer().run_once()
        self.assertEqual(self.store.get(value["note_id"])["status"], "delivered")

    def test_missing_and_ordinary_journals_and_missing_tags_block_without_mutation(self):
        for flag, reason in (("missing", "missing_native_journal"),
                             ("unverified", "unverified_native_journal"),
                             ("missing_tag", "missing_approved_tag")):
            with self.subTest(flag=flag):
                self.adapter = FakeLogseq()
                setattr(self.adapter, flag, True)
                self.submit()
                self.store.update(example()["note_id"], status="queued", phase="ready")
                writer = self.writer()
                writer.run_once()
                writer.release()
                self.assertEqual(self.store.get(example()["note_id"])["reason"], reason)
                self.assertFalse(any(n.startswith("logseq_append") or n.startswith("logseq_set")
                                     for n, _ in self.adapter.calls))

    def test_preexisting_marker_is_never_adopted_or_tagged(self):
        self.adapter.roots.append((example()["summary"]["title"] + " " + marker(example()["note_id"]),
                                   example()["summary"]["lines"], ROOT))
        self.submit()
        self.writer().run_once()
        record = self.store.get(example()["note_id"])
        self.assertEqual(record["status"], "skipped")
        self.assertIsNone(record["root_id"])
        self.assertFalse(any(n == "logseq_set_block_property" for n, _ in self.adapter.calls))

    def test_unknown_append_is_never_retried_even_after_restart(self):
        self.submit()
        self.adapter.append_error = True
        writer = self.writer()
        writer.run_once()
        writer.release()
        self.assertEqual(self.store.get(example()["note_id"])["status"], "unknown")
        self.assertIsNone(self.store.get(example()["note_id"])["root_id"])
        restarted = self.writer()
        self.adapter.append_error = False
        self.assertFalse(restarted.run_once())
        self.assertEqual(restarted.reconcile(example()["note_id"]), "unknown")
        self.assertEqual(sum(n == "logseq_append_to_journal" for n, _ in self.adapter.calls), 1)

    def test_tag_failure_preserves_root_but_never_replays_append_or_adopts_other_root(self):
        self.submit()
        self.adapter.tag_error = True
        writer = self.writer()
        writer.run_once()
        record = self.store.get(example()["note_id"])
        self.assertEqual(record["status"], "unknown")
        self.assertEqual(record["root_id"], ROOT)
        self.assertFalse(record["tags_applied"])
        self.assertEqual(writer.reconcile(record["id"]), "unknown")
        self.assertFalse(writer.run_once())
        self.assertEqual(sum(n == "logseq_append_to_journal" for n, _ in self.adapter.calls), 1)

    def test_readonly_reconciliation_after_confirmed_tag(self):
        self.submit()
        self.adapter.after_tag = lambda: setattr(self.adapter, "invisible", True)
        writer = self.writer()
        writer.run_once()
        self.assertEqual(self.store.get(example()["note_id"])["status"], "unknown")
        self.adapter.invisible = False
        before = len(self.adapter.calls)
        self.assertEqual(writer.reconcile(example()["note_id"]), "delivered")
        self.assertTrue(all(n == "logseq_read_page" for n, _ in self.adapter.calls[before:]))

    def test_crash_recovery_before_and_after_dispatch(self):
        self.submit()
        self.store.claim()
        self.assertEqual(self.store.get(example()["note_id"])["phase"], "preflight")
        self.store.recover()
        self.assertEqual(self.store.get(example()["note_id"])["phase"], "ready")
        self.store.claim()
        self.store.dispatch(example()["note_id"], "dispatching")
        self.store.recover()
        self.assertEqual(self.store.get(example()["note_id"])["status"], "unknown")
        self.assertFalse(self.writer().run_once())

    def test_crash_after_root_commit_resumes_tags_without_append(self):
        self.submit()
        self.adapter.roots.append((example()["summary"]["title"] + " " + marker(example()["note_id"]),
                                   example()["summary"]["lines"], ROOT))
        self.store.update(example()["note_id"], root_id=ROOT, phase="appended")
        self.writer().run_once()
        self.assertEqual(self.store.get(example()["note_id"])["status"], "delivered")
        self.assertEqual(sum(n == "logseq_append_to_journal" for n, _ in self.adapter.calls), 0)
        self.assertEqual(sum(n == "logseq_set_block_property" for n, _ in self.adapter.calls), 1)

    def test_crash_in_tag_dispatch_remains_unknown(self):
        self.submit()
        self.store.update(example()["note_id"], root_id=ROOT, phase="tagging")
        self.store.recover()
        self.assertEqual(self.store.get(example()["note_id"])["status"], "unknown")
        self.assertFalse(self.writer().run_once())

    def test_crash_after_tag_receipt_only_reads(self):
        self.submit()
        self.adapter.roots.append((example()["summary"]["title"] + " " + marker(example()["note_id"]),
                                   example()["summary"]["lines"], ROOT))
        self.store.update(example()["note_id"], root_id=ROOT, phase="tagged", tags_applied=True)
        self.writer().run_once()
        self.assertEqual(self.store.get(example()["note_id"])["status"], "delivered")
        self.assertTrue(all(n == "logseq_read_page" for n, _ in self.adapter.calls))

    def test_revocation_during_preflight_prevents_append(self):
        self.submit()
        original = self.adapter.call
        def revoke_on_tag_lookup(name, args):
            result = original(name, args)
            if name == "logseq_list_tags":
                self.store.revoke(self.device["device_id"])
            return result
        self.adapter.call = revoke_on_tag_lookup
        self.writer().run_once()
        self.assertFalse(any(n == "logseq_append_to_journal" for n, _ in self.adapter.calls))
        self.assertEqual(self.store.get(example()["note_id"])["status"], "blocked")

    def test_finite_preflight_retry_and_no_exception_text(self):
        self.submit()
        self.adapter.read_error = True
        writer = self.writer()
        for _ in range(3):
            writer.run_once()
            self.now += 10
        record = self.store.get(example()["note_id"])
        self.assertEqual(record["status"], "blocked")
        self.assertEqual(record["attempts"], 3)
        self.assertEqual(record["reason"], "preflight_unavailable")
        self.assertFalse(writer.run_once())

    def test_second_writer_lock_refused(self):
        first = self.writer()
        second = Writer(self.store, self.adapter)
        with self.assertRaises(JournalError) as exc:
            second.acquire()
        self.assertEqual(exc.exception.code, "writer_already_running")
        first.release()
        second.acquire()
        second.release()

    def test_lock_refuses_another_process(self):
        self.writer()
        script = (
            "import sys; from pathlib import Path; from journaling.store import Store; "
            "from journaling.writer import Writer; from journaling.validation import JournalError\n"
            "s=Store(Path(sys.argv[1]),target='offline-test-graph')\n"
            "try: Writer(s,None).acquire()\n"
            "except JournalError: sys.exit(3)\n"
            "sys.exit(0)\n"
        )
        result = subprocess.run([sys.executable, "-c", script, str(self.store.path)],
                                cwd=Path(__file__).resolve().parents[1], capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 3)

    def test_bad_tag_acknowledgement_stays_unknown(self):
        self.submit()
        original = self.adapter.call
        def wrong_tags(name, args):
            result = original(name, args)
            if name == "logseq_set_block_property":
                return result.replace(TAG, CHILD)
            return result
        self.adapter.call = wrong_tags
        self.writer().run_once()
        self.assertEqual(self.store.get(example()["note_id"])["status"], "unknown")
        self.assertFalse(self.store.get(example()["note_id"])["tags_applied"])

    def test_adapter_refuses_all_global_mutations(self):
        adapter = LogseqAdapter(object())
        for method in ("logseq_create_page", "logseq_update_page", "logseq_update_block",
                       "logseq_delete_block", "logseq_create_tag", "logseq_batch_set_block_properties"):
            with self.assertRaises(JournalError):
                adapter.call(method, {})

    def test_adapter_requires_server_pinned_graph(self):
        domain = SimpleNamespace(LOGSEQ_GRAPH_ID=None, logseq_read_page=lambda: "offline")
        with self.assertRaises(JournalError) as exc:
            LogseqAdapter(domain).call("logseq_read_page", {})
        self.assertEqual(exc.exception.code, "graph_not_configured")
        domain.LOGSEQ_GRAPH_ID = "offline-graph"
        adapter = LogseqAdapter(domain)
        self.assertEqual(adapter.call("logseq_read_page", {}), "offline")
        domain.LOGSEQ_GRAPH_ID = "different-graph"
        with self.assertRaises(JournalError) as exc:
            adapter.call("logseq_read_page", {})
        self.assertEqual(exc.exception.code, "graph_changed")

    def test_background_worker_failure_is_visible(self):
        writer = Writer(self.store, self.adapter, interval=0.01)
        with patch.object(writer, "run_once", side_effect=RuntimeError("private detail")):
            writer.start()
            writer._thread.join(timeout=2)
        self.assertEqual(writer.health(), {"state": "failed", "alive": False})
        self.assertIsNone(writer._fd)


class HTTPTests(Fixture):
    def setUp(self):
        super().setUp()
        self.operator = secrets.token_urlsafe(40)
        self.environment = patch.dict(os.environ, {"MCP_AUTH_TOKEN": self.operator})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.legacy = FastMCP("offline-legacy")
        @self.legacy.tool()
        def broad_private_tool() -> str:
            return "operator-only fixture"
        self.service = JournalService(self.store, self.adapter, start_worker=False)
        self.client = TestClient(self.service.app(self.legacy), base_url="http://localhost:8000")
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.device_headers = {"Authorization": "Bearer " + self.device["device_token"]}
        self.admin_headers = {"Authorization": "Bearer " + self.operator}

    def rpc(self, token, method, params=None, path="/journal/mcp"):
        payload = {"jsonrpc": "2.0", "id": 1, "method": method}
        if params is not None:
            payload["params"] = params
        return self.client.post(path, json=payload, headers={
            "Authorization": "Bearer " + token, "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": "2025-03-26",
        })

    def test_network_auth_isolation_all_routes(self):
        invite = self.store.create_enrollment({
            "label": "isolation", "projects": ["personal-app"], "sources": ["copilot"], "tags": ["tech"],
        })["enrollment_token"]
        for path in ("/sse", "/mcp", "/messages/", "/journal/v1/admin/devices"):
            for token in ("", self.device["device_token"], invite):
                with self.subTest(path=path):
                    response = self.client.get(path, headers={"Authorization": "Bearer " + token})
                    self.assertEqual(response.status_code, 401)
        for path in ("/journal/v1/policy", "/journal/mcp"):
            for token in (self.operator, invite, ""):
                self.assertEqual(self.client.get(path, headers={
                    "Authorization": "Bearer " + token}).status_code, 401)
        self.assertEqual(self.client.get("/journal/v1/policy", headers=self.device_headers).status_code, 200)
        self.assertEqual(self.client.get("/journal/v1/admin/devices", headers=self.admin_headers).status_code, 200)

    def test_admin_enrollment_once_and_empty_body_contract(self):
        response = self.client.post("/journal/v1/admin/enrollments", headers=self.admin_headers, json={
            "label": "new-machine", "projects": ["personal-app"], "sources": ["copilot"], "tags": ["tech"],
        })
        self.assertEqual(response.status_code, 201)
        headers = {"Authorization": "Bearer " + response.json()["enrollment_token"]}
        self.assertEqual(self.client.post("/journal/v1/enroll", headers=headers,
                                         json={"label": "override"}).status_code, 400)
        enrolled = self.client.post("/journal/v1/enroll", headers=headers, json={})
        self.assertEqual(enrolled.status_code, 201)
        self.assertEqual(set(enrolled.json()), {"device_id", "device_token", "policy"})
        self.assertEqual(self.client.post("/journal/v1/enroll", headers=headers, json={}).status_code, 401)
        self.assertEqual(self.client.post("/journal/v1/enroll", headers=headers,
                                         content="invalid json").status_code, 401)
        self.assertEqual(self.client.post("/journal/v1/enroll", headers=self.admin_headers,
                                         json={}).status_code, 401)

    def test_durable_http_receipt_status_scope_and_revocation(self):
        response = self.client.post("/journal/v1/notes", headers=self.device_headers, json=example())
        self.assertEqual(response.status_code, 202)
        self.assertFalse(response.json()["duplicate"])
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(self.store.get(example()["note_id"])["status"], "queued")
        path = "/journal/v1/notes/" + example()["note_id"]
        self.assertEqual(set(self.client.get(path, headers=self.device_headers).json()), {"note_id", "status"})
        other = self.new_device()
        headers = {"Authorization": "Bearer " + other["device_token"]}
        self.assertEqual(self.client.get(path, headers=headers).status_code, 404)
        self.assertEqual(self.client.post("/journal/v1/notes", headers=headers, json=example()).status_code, 202)
        self.assertEqual(self.client.get(path, headers=headers).status_code, 200)
        self.client.delete("/journal/v1/admin/devices/" + other["device_id"], headers=self.admin_headers)
        self.assertEqual(self.client.get(path, headers=headers).status_code, 401)

    def test_http_bodies_content_type_size_and_json_rejected(self):
        for body in ('{"schema_version":1,"schema_version":1}', '{"x":NaN}', "[]", " " * 16385):
            response = self.client.post("/journal/v1/notes", headers={
                **self.device_headers, "Content-Type": "application/json"}, content=body)
            self.assertIn(response.status_code, (400, 413))
        response = self.client.post("/journal/v1/notes", headers=self.device_headers, content="{}")
        self.assertEqual(response.status_code, 415)
        self.assertEqual(self.client.get("/journal/v1/policy?token=nope",
                                         headers=self.device_headers).status_code, 400)
        self.assertEqual(self.client.get("/journal/v1/policy", headers=[
            ("Authorization", self.device_headers["Authorization"]),
            ("Authorization", self.device_headers["Authorization"]),
        ]).status_code, 401)

    def test_admin_lists_are_bounded_and_include_worker_health(self):
        self.submit()
        response = self.client.get("/journal/v1/admin/notes?limit=1", headers=self.admin_headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["worker"]["state"], "stopped")
        self.assertEqual(len(response.json()["notes"]), 1)
        self.assertNotIn("summary", response.text)
        for query in ("limit=201", "limit=0", "offset=-1", "limit=nan", "status=writing"):
            self.assertEqual(self.client.get("/journal/v1/admin/notes?" + query,
                                             headers=self.admin_headers).status_code, 400)

    def test_graph_is_required_before_initial_queue_creation(self):
        for graph in ("", " ", "@bws"):
            destination = self.root / "uncreated"
            with self.subTest(graph=graph), patch.dict(os.environ, {"JOURNAL_DB_PATH": str(destination)}):
                with self.assertRaises(JournalError) as error:
                    create_app(None, SimpleNamespace(LOGSEQ_GRAPH_ID=graph), self.root)
                self.assertEqual(error.exception.code, "graph_not_configured")
                self.assertFalse(destination.exists())

    def test_operator_can_repair_missing_journal_without_device_retry_rights(self):
        identity = self.submit()["note_id"]
        self.adapter.missing = True
        writer = self.writer()
        writer.run_once()
        self.assertEqual(self.store.get(identity)["status"], "blocked")
        path = "/journal/v1/admin/notes/" + identity + "/retry"
        self.assertEqual(self.client.post(path, headers=self.device_headers, json={}).status_code, 401)
        self.assertEqual(self.client.post(path, headers=self.admin_headers,
                                         json={"journal_date": "2026-12-19"}).status_code, 400)
        self.adapter.missing = False
        self.assertEqual(self.client.post(path, headers=self.admin_headers, json={}).json(),
                         {"note_id": identity, "status": "queued"})
        writer.run_once()
        self.assertEqual(self.store.get(identity)["status"], "delivered")
        self.assertEqual(sum(name == "logseq_append_to_journal" for name, _ in self.adapter.calls), 1)
        self.assertEqual(self.client.post(path, headers=self.admin_headers, json={}).status_code, 409)

    def test_operator_reconciliation_is_read_only_and_never_retries_unknown_append(self):
        identity = self.submit()["note_id"]
        self.adapter.append_error = True
        self.writer().run_once()
        self.assertEqual(self.store.get(identity)["status"], "unknown")
        path = "/journal/v1/admin/notes/" + identity
        self.assertEqual(self.client.post(path + "/retry", headers=self.admin_headers, json={}).status_code, 409)
        before = list(self.adapter.calls)
        response = self.client.post(path + "/reconcile", headers=self.admin_headers, json={})
        self.assertEqual(response.json(), {"note_id": identity, "status": "unknown"})
        self.assertEqual(self.adapter.calls, before)
        self.assertEqual(self.client.post(path + "/reconcile", headers=self.device_headers, json={}).status_code, 401)

    def test_mcp_namespace_has_only_restricted_tools(self):
        result = self.rpc(self.device["device_token"], "tools/list")
        self.assertEqual(result.status_code, 200, result.text)
        names = {t["name"] for t in result.json()["result"]["tools"]}
        self.assertEqual(names, {"journal_policy", "journal_submit", "journal_status"})
        result = self.rpc(self.device["device_token"], "tools/call", {
            "name": "broad_private_tool", "arguments": {},
        })
        self.assertEqual(result.status_code, 403)
        self.assertEqual(result.json(), {"error": "tool_not_allowed"})

    def test_mcp_invalid_arguments_are_generic_and_cannot_override_identity(self):
        for name, args in (
            ("journal_submit", {"envelope": "synthetic private text"}),
            ("journal_policy", {"ctx": {"journal_device_id": "another-device"}}),
            ("journal_status", {"note_id": {"private": "synthetic private text"}}),
        ):
            result = self.rpc(self.device["device_token"], "tools/call", {"name": name, "arguments": args})
            self.assertEqual(result.status_code, 400)
            self.assertNotIn("synthetic private text", result.text)

    def test_legacy_streamable_http_lifespan_and_operator_auth(self):
        result = self.rpc(self.operator, "initialize", {
            "protocolVersion": "2025-03-26", "capabilities": {},
            "clientInfo": {"name": "offline-test", "version": "1"},
        }, path="/mcp")
        self.assertEqual(result.status_code, 200)
        self.assertIn("mcp-session-id", result.headers)

    def test_legacy_sse_emits_endpoint_for_operator(self):
        async def probe():
            disconnected = asyncio.Event()
            messages = []

            async def receive():
                await disconnected.wait()
                return {"type": "http.disconnect"}

            async def send(message):
                messages.append(message)
                if message["type"] == "http.response.body" and b"event: endpoint" in message.get("body", b""):
                    disconnected.set()

            scope = {
                "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
                "method": "GET", "scheme": "http", "path": "/sse", "raw_path": b"/sse",
                "root_path": "", "query_string": b"", "server": ("localhost", 8000),
                "client": ("127.0.0.1", 12345),
                "headers": [(b"host", b"localhost:8000"),
                            (b"authorization", ("Bearer " + self.operator).encode())],
            }
            await asyncio.wait_for(self.client.app(scope, receive, send), timeout=3)
            return messages

        messages = self.client.portal.call(probe)
        starts = [m for m in messages if m["type"] == "http.response.start"]
        self.assertEqual(len(starts), 1)
        self.assertEqual(starts[0]["status"], 200)
        self.assertTrue(any(b"event: endpoint" in m.get("body", b"") for m in messages))

    def test_mcp_validation_logs_do_not_include_inputs(self):
        with self.assertLogs("mcp.server.fastmcp.tools", level="ERROR") as captured:
            logging.getLogger("mcp.server.fastmcp.tools").error(
                "invalid input %r", {"summary": "synthetic private text"})
        self.assertNotIn("synthetic private text", "\n".join(captured.output))
        self.assertIn("mcp_protocol_event", "\n".join(captured.output))

    def test_mcp_context_binds_device_not_tool_arguments(self):
        other = self.new_device(projects=["different"])
        def call_policy(token):
            return self.rpc(token, "tools/call", {"name": "journal_policy", "arguments": {}}).json()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(call_policy, [self.device["device_token"], other["device_token"]]))
        self.assertEqual(tool_value(results[0])["projects"], ["personal-app"])
        self.assertEqual(tool_value(results[1])["projects"], ["different"])
        result = self.rpc(self.device["device_token"], "tools/call", {
            "name": "journal_submit", "arguments": {"envelope": example()},
        })
        self.assertEqual(tool_value(result.json())["status"], "queued")
        result = self.rpc(other["device_token"], "tools/call", {
            "name": "journal_status", "arguments": {"note_id": example()["note_id"]},
        })
        self.assertEqual(tool_value(result.json()), {"error": "not_found"})

    def test_mcp_and_http_duplicate_share_receipt_and_revoke(self):
        self.client.post("/journal/v1/notes", headers=self.device_headers, json=example())
        result = self.rpc(self.device["device_token"], "tools/call", {
            "name": "journal_submit", "arguments": {"envelope": example()},
        })
        self.assertTrue(tool_value(result.json())["duplicate"])
        self.store.revoke(self.device["device_id"])
        self.assertEqual(self.rpc(self.device["device_token"], "tools/list").status_code, 401)

    def test_missing_placeholder_operator_token_fails_closed(self):
        for token in ("", "changeme", "replace-" + "x" * 50, "x" * 60):
            with patch.dict(os.environ, {"MCP_AUTH_TOKEN": token}):
                with self.assertRaises(JournalError):
                    operator_token()

    def test_rate_budget(self):
        boundary = self.client.app
        for _ in range(120):
            boundary._rate("test-rate-principal")
        with self.assertRaises(JournalError) as exc:
            boundary._rate("test-rate-principal")
        self.assertEqual(exc.exception.status, 429)

    def test_blocking_writer_keeps_http_reads_responsive(self):
        self.submit()
        entered, release = threading.Event(), threading.Event()
        original = self.adapter.call
        def slow_call(name, args):
            if name == "logseq_read_page":
                entered.set()
                release.wait(timeout=5)
            return original(name, args)
        self.adapter.call = slow_call
        self.service.writer.start()
        try:
            self.assertTrue(entered.wait(timeout=2))
            result = self.client.get("/journal/v1/policy", headers=self.device_headers)
            self.assertEqual(result.status_code, 200)
            result = self.client.get("/journal/v1/admin/health", headers=self.admin_headers)
            self.assertEqual(result.json()["worker"]["state"], "running")
        finally:
            release.set()
            self.service.writer.stop()

    def test_failed_worker_is_visible_without_breaking_reads(self):
        with patch.object(self.service.writer, "run_once", side_effect=RuntimeError("private diagnostic")):
            self.service.writer.start()
            self.service.writer._thread.join(timeout=2)
        response = self.client.get("/journal/v1/admin/health", headers=self.admin_headers)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["worker"]["state"], "failed")
        self.assertEqual(self.client.get("/journal/v1/policy", headers=self.device_headers).status_code, 200)
        self.assertNotIn("private diagnostic", response.text)
        liveness = self.client.get("/healthz")
        self.assertEqual(liveness.status_code, 200)
        self.assertEqual(liveness.json(), {"status": "alive"})

    def test_public_liveness_has_no_backend_state(self):
        response = self.client.get("/healthz")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "alive"})
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(self.client.get("/journal/v1/admin/health").status_code, 401)


if __name__ == "__main__":
    logging.basicConfig(level=logging.CRITICAL)
    unittest.main()
