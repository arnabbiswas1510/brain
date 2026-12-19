import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from brain_journal.capture import parse_copilot, parse_claude
from brain_journal.config import Config
from brain_journal.errors import JournalError, ProtocolError, RemoteError, ValidationError
from brain_journal.mcp import native_journal
from brain_journal.models import Conversation, question_date, validate_summary
from brain_journal.privacy import check_conversation
from brain_journal.store import Store
from brain_journal.writer import Writer

NOTE = {"title": "Portable journaling", "lines": [
    "Question: How can journaling work across machines?",
    "Decision: Reuse the active assistant and append through MCP.",
], "tags": ["tech"]}
ROOT_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
TAG_ID = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
JOURNAL = "00000001-2026-1214-0000-000000000000"


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)
        self.cfg = Config(state_dir=self.path, allowed_projects=(self.path,))
        self.conv = Conversation("copilot", "s", "u", "2026-12-15T03:00:00Z",
                                 str(self.path), "How to journal?", ("Use append.",), True)
        self.store = Store(self.path / "queue.sqlite3")
        self.addCleanup(self.store.close)

    def ready(self):
        self.store.enqueue(self.conv, "2026-12-14", summary=NOTE)
        return self.store.claim(("summarized",))


class ModelTests(Fixture):
    def test_timezone_and_dst(self):
        self.assertEqual(question_date("2026-12-15T03:00:00Z", "America/New_York"), "2026-12-14")
        self.assertEqual(question_date("2026-07-28T03:59:59Z", "America/New_York"), "2026-07-27")
        self.assertEqual(question_date("2026-11-01T05:30:00Z", "America/New_York"), "2026-11-01")
        with self.assertRaises(ValidationError):
            question_date("2026-12-14T03:00:00", "America/New_York")

    def test_summary_bounds(self):
        self.assertEqual(validate_summary(NOTE, self.cfg.tags), NOTE)
        for bad in [
            {**NOTE, "lines": ["one"]}, {**NOTE, "lines": ["x"] * 9},
            {**NOTE, "tags": ["invented"]}, {**NOTE, "tags": ["tech", "tech"]},
            {**NOTE, "tags": list(self.cfg.tags)}, {**NOTE, "title": "two\nlines"},
            {**NOTE, "title": "[brain-journal:fake]"}, {**NOTE, "title": "#tech"},
        ]:
            with self.assertRaises(ValidationError):
                validate_summary(bad, self.cfg.tags)

    def test_privacy_default_deny_and_secrets(self):
        self.assertTrue(check_conversation(self.conv, self.cfg).allowed)
        self.assertFalse(check_conversation(self.conv, Config()).allowed)
        self.assertFalse(check_conversation(
            replace(self.conv, question="password=synthetic-secret"), self.cfg).allowed)
        self.assertFalse(check_conversation(
            replace(self.conv, question="Proprietary customer records"), self.cfg).allowed)
        for text in ("[no-journal] Private question", "Don't journal this conversation"):
            self.assertEqual(check_conversation(replace(self.conv, question=text), self.cfg).reason,
                             "blocked_user_opt_out")


class StoreTests(Fixture):
    def test_source_dedupe_and_summary_immutability(self):
        self.assertTrue(self.store.enqueue(self.conv, "2026-12-14",
                                          question=self.conv.question, answers=self.conv.answers))
        self.assertFalse(self.store.enqueue(self.conv, "2026-12-14"))
        self.store.submit_summary(self.conv.id, NOTE)
        self.store.submit_summary(self.conv.id, NOTE)
        with self.assertRaises(JournalError):
            self.store.submit_summary(self.conv.id, {**NOTE, "title": "Changed"})

    def test_workers_cannot_claim_same_note(self):
        self.ready()
        with Store(self.path / "queue.sqlite3") as other:
            self.assertIsNone(other.claim(("summarized",)))

    def test_crashed_write_not_replayed(self):
        self.ready()
        self.store.update(self.conv.id, status="writing")
        with self.store.db:
            self.store.db.execute("UPDATE notes SET lease_until=0")
        self.assertIsNone(self.store.claim())
        self.assertEqual(self.store.get(self.conv.id)["status"], "unknown")
        self.assertFalse(self.store.retry_blocked(self.conv.id))

    def test_active_worker_does_not_claim_unsummarized(self):
        self.store.enqueue(self.conv, "2026-12-14")
        self.assertIsNone(self.store.claim(("summarized",)))
        self.assertEqual(self.store.pending_for_session("copilot", "s")[0]["id"], self.conv.id)
        self.assertTrue(self.store.request_hook_once("copilot", "s", self.conv.id))
        self.assertFalse(self.store.request_hook_once("copilot", "s", self.conv.id))

    def test_transient_retry_excludes_uncertain_and_privacy_failures(self):
        self.ready()
        self.store.update(self.conv.id, status="blocked",
                          reason="http_connection_failed_or_timed_out", release=True)
        self.assertEqual(self.store.retry_transient_nonwrites(), 0)
        with self.store.db:
            self.store.db.execute("UPDATE notes SET updated_at=0")
        self.assertEqual(self.store.retry_transient_nonwrites(), 1)
        self.store.claim()
        self.store.update(self.conv.id, status="unknown",
                          reason="http_connection_failed_or_timed_out", release=True)
        self.assertEqual(self.store.retry_transient_nonwrites(delay=0), 0)

    def test_report_groups_missing_date_nonwrites_without_content_or_mutation(self):
        cases = [
            ("first", "2026-12-14", "blocked", "blocked_missing_journal", None),
            ("same-date", "2026-12-14", "blocked", "blocked_missing_journal", None),
            ("other-date", "2026-12-15", "blocked", "blocked_missing_journal", None),
            ("unknown", "2026-12-16", "unknown", "blocked_missing_journal", None),
            ("other-error", "2026-12-17", "blocked", "blocked_project_not_allowlisted", None),
            ("has-root", "2026-12-18", "blocked", "blocked_missing_journal", ROOT_ID),
        ]
        for user, date, state, reason, root_id in cases:
            self.store.enqueue(replace(self.conv, user_id=user), date, summary=NOTE)
            record = self.store.claim(("summarized",))
            self.store.update(record["id"], status=state, reason=reason,
                              root_id=root_id, release=True)
        with Store(self.path / "queue.sqlite3", readonly=True) as store:
            result = store.report()
            self.assertEqual(store.db.total_changes, 0)
        self.assertEqual(result["missing_journals"], {"2026-12-14": 2, "2026-12-15": 1})
        self.assertNotIn(NOTE["title"], json.dumps(result))


class FakeMCP:
    def __init__(self, fail=None):
        self.fail, self.calls, self.title, self.children = fail, [], None, []

    def call(self, name, args):
        self.calls.append((name, args))
        if name == "logseq_read_page":
            if self.fail == "missing":
                return "Logseq page or journal `2026-12-14` not found."
            text = f"# Dec 14th, 2026\nUUID: `{JOURNAL}` | *Live from logseq-sync*\n\n- Foreign writer's untouched block\n"
            if self.title:
                text += f"- {self.title} `[uuid:{ROOT_ID}]`\n"
                text += "".join(f"  - {x}\n" for x in self.children)
            return text
        if name == "logseq_search":
            return f"No Logseq notes found matching `{args['query']}`."
        if name == "logseq_list_tags":
            return f"# Logseq Tags (1 of 1)\n- **#tech** `[uuid:{TAG_ID}]` (`tech-ident`)"
        if name == "logseq_append_to_journal":
            if self.fail == "timeout":
                raise RemoteError("http_connection_failed_or_timed_out")
            if self.fail == "text":
                return "Failed to write despite isError=false"
            self.title = args["blocks"][0]["title"]
            self.children = [c["title"] for c in args["blocks"][0]["children"]]
            return (f"Appended 1 top-level block(s) to journal **Dec 14th, 2026** (`{JOURNAL}`):\n"
                    f"- {self.title} `[uuid:{ROOT_ID}]`\n")
        if name == "logseq_set_block_property":
            return f"Set property `block/tags` (`{TAG_ID}`) = `['{TAG_ID}']` on `[uuid:{ROOT_ID}]`."
        raise AssertionError(name)


class WriterTests(Fixture):
    def test_append_and_tag_only_owned_block(self):
        mcp = FakeMCP()
        self.assertEqual(Writer(self.cfg, self.store, mcp).deliver(self.ready()), "delivered")
        writes = [(name, args) for name, args in mcp.calls if name not in (
            "logseq_read_page", "logseq_search", "logseq_list_tags")]
        self.assertEqual([x[0] for x in writes], ["logseq_append_to_journal", "logseq_set_block_property"])
        self.assertEqual(writes[-1][1]["block_id"], ROOT_ID)
        self.assertEqual(writes[0][1]["date"], "2026-12-14")
        self.assertNotIn("Foreign", json.dumps(writes))

    def test_missing_journal_never_falls_back_to_today_or_plain_page(self):
        mcp = FakeMCP("missing")
        self.assertEqual(Writer(self.cfg, self.store, mcp).deliver(self.ready()), "blocked")
        self.assertEqual([x[0] for x in mcp.calls], ["logseq_read_page"])

    def test_timeout_unknown_never_auto_retried(self):
        mcp = FakeMCP("timeout")
        self.assertEqual(Writer(self.cfg, self.store, mcp).deliver(self.ready()), "unknown")
        self.assertIsNone(self.store.claim())
        self.assertFalse(self.store.retry_blocked(self.conv.id))

    def test_text_failure_is_not_success(self):
        mcp = FakeMCP("text")
        self.assertEqual(Writer(self.cfg, self.store, mcp).deliver(self.ready()), "unknown")
        self.assertFalse(self.store.get(self.conv.id)["tags_applied"])

    def test_ordinary_date_page_rejected(self):
        with self.assertRaises(ProtocolError):
            native_journal(f"# Dec 14th, 2026\nUUID: `{ROOT_ID}` | *Live from logseq-sync*", "2026-12-14")
        self.assertEqual(native_journal(
            f"# Title\n*UUID: `{JOURNAL}` | Journal: 2026-12-14 | Updated: stamp*",
            "2026-12-14"), JOURNAL)


if __name__ == "__main__":
    unittest.main()
