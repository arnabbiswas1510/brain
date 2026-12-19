import unittest
from dataclasses import replace

from test_core import Fixture, FakeMCP, JOURNAL, NOTE, ROOT_ID
from brain_journal.errors import RemoteError
from brain_journal.writer import Writer, parse_append


class AdvertisedCreationMCP(FakeMCP):
    available = {"logseq_ensure_journal"}


class ManualJournalTests(Fixture):
    def test_native_identity_not_english_heading_controls_append_acknowledgement(self):
        text = (f"Appended 1 top-level block(s) to journal **2026/12/14** (`{JOURNAL}`):\n"
                f"- New note `[uuid:{ROOT_ID}]`\n")
        self.assertEqual(parse_append(text, "2026-12-14", JOURNAL, "New note"), ROOT_ID)

    def test_missing_date_stays_blocked_even_if_creation_is_advertised(self):
        mcp = AdvertisedCreationMCP("missing")
        record = self.ready()
        self.assertEqual(Writer(self.cfg, self.store, mcp).deliver(record), "blocked")
        self.assertEqual(self.store.get(record["id"])["reason"], "blocked_missing_journal")
        self.assertEqual(mcp.calls, [
            ("logseq_read_page", {"page_or_journal": "2026-12-14",
                                  "max_blocks": 5000, "include_uuids": True}),
        ])

    def test_missing_batch_never_calls_advertised_creation_or_any_write(self):
        self.store.enqueue(self.conv, "2026-12-14", summary=NOTE)
        self.store.enqueue(replace(self.conv, user_id="u2"), "2026-12-14", summary=NOTE)
        mcp = AdvertisedCreationMCP("missing")
        records = self.store.claim_batch()
        result = Writer(self.cfg, self.store, mcp).deliver_batch(records)
        self.assertEqual(result, {record["id"]: "blocked" for record in records})
        self.assertEqual([name for name, _ in mcp.calls], ["logseq_read_page"])

    def test_existing_native_date_still_appends_tags_and_reads_back(self):
        mcp = AdvertisedCreationMCP()
        record = self.ready()
        self.assertEqual(Writer(self.cfg, self.store, mcp).deliver(record), "delivered")
        self.assertEqual([name for name, _ in mcp.calls], [
            "logseq_read_page", "logseq_search", "logseq_list_tags",
            "logseq_append_to_journal", "logseq_set_block_property", "logseq_read_page",
        ])
        self.assertTrue(self.store.get(record["id"])["tags_applied"])

    def test_ordinary_date_page_refused_even_if_creation_is_advertised(self):
        class OrdinaryPageMCP(AdvertisedCreationMCP):
            def call(self, name, args):
                text = super().call(name, args)
                return text.replace(JOURNAL, ROOT_ID) if name == "logseq_read_page" else text

        mcp = OrdinaryPageMCP()
        record = self.ready()
        self.assertEqual(Writer(self.cfg, self.store, mcp).deliver(record), "blocked")
        self.assertEqual(self.store.get(record["id"])["reason"], "blocked_not_verified_native_journal")
        self.assertEqual([name for name, _ in mcp.calls], ["logseq_read_page"])

    def test_read_only_reconciliation_never_creates_missing_journals(self):
        record = self.ready()
        self.store.update(record["id"], status="unknown", release=True)
        mcp = AdvertisedCreationMCP("missing")
        with self.assertRaisesRegex(RemoteError, "blocked_missing_journal"):
            Writer(self.cfg, self.store, mcp).reconcile(record["id"])
        self.assertEqual([name for name, _ in mcp.calls], ["logseq_read_page"])
        self.assertEqual(self.store.get(record["id"])["status"], "unknown")

    def test_read_only_reconciliation_of_existing_note_does_not_write(self):
        record = self.ready()
        self.store.update(record["id"], status="unknown", root_id=ROOT_ID,
                          tags_applied=True, release=True)
        mcp = AdvertisedCreationMCP()
        mcp.title = f"{NOTE['title']} [brain-journal:{record['id']}]"
        mcp.children = NOTE["lines"]
        self.assertEqual(Writer(self.cfg, self.store, mcp).reconcile(record["id"]), "delivered")
        self.assertEqual([name for name, _ in mcp.calls], ["logseq_read_page"])


if __name__ == "__main__":
    unittest.main()
