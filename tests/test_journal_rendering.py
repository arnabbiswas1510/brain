"""Exercise the writer against the actual Logseq presentation code, not just fakes."""
from collections import defaultdict
import unittest
from unittest.mock import patch

from domains import logseq
from journaling.validation import JournalError
from journaling.writer import marker, native_journal, readback_matches
from test_journaling import CHILD, DAY, JOURNAL, ROOT, TAG, Fixture, example


def snapshot(note, *, page_tag=True, root_tag=True, updated=True):
    index = object.__new__(logseq._LogseqGraphIndex)
    index.entities = {
        1: {"~:block/title": "Example journal"},
        2: {"~:block/title": "tech"},
        3: {"~:block/title": note["summary"]["title"] + " " + marker(note["note_id"])},
    }
    if updated:
        index.entities[1]["~:block/updated-at"] = 1800000000000
    index.pages = {1: {"title": "Example journal", "journal_day": 20261218}}
    index.eid_to_uuid = {1: JOURNAL, 2: TAG, 3: ROOT}
    index.multi = defaultdict(lambda: defaultdict(list))
    index.children = {1: [3], 3: []}
    if page_tag:
        index.multi[1]["~:block/tags"] = [2]
    if root_tag:
        index.multi[3]["~:block/tags"] = [2]
    for position, text in enumerate(note["summary"]["lines"], start=4):
        index.entities[position] = {"~:block/title": text}
        index.eid_to_uuid[position] = f"{position:08x}-3333-4444-8555-666666666666"
        index.children[3].append(position)
    index.uuid_to_eid = {value: key for key, value in index.eid_to_uuid.items()}
    return index.render_page(1, include_uuids=True)


class ActualRendererTests(Fixture):
    def test_native_page_identity_survives_optional_tag_and_update_metadata(self):
        for tagged in (False, True):
            for updated in (False, True):
                with self.subTest(tagged=tagged, updated=updated):
                    page = snapshot(example(), page_tag=tagged, updated=updated)
                    self.assertEqual(native_journal(page, DAY), JOURNAL)
                    with self.assertRaises(JournalError):
                        native_journal(page, "2026-12-19")
                    with self.assertRaises(JournalError):
                        native_journal(page.replace(JOURNAL, ROOT), DAY)

    def test_live_and_tagged_snapshot_content_match_the_same_owned_root(self):
        note = example()
        live = logseq._render_live_page_blocks("Example journal", JOURNAL, [{
            "uuid": ROOT, "title": note["summary"]["title"] + " " + marker(note["note_id"]),
            "children": [{"uuid": CHILD, "title": line} for line in note["summary"]["lines"]],
        }], True)
        for page in (live, snapshot(note)):
            self.assertTrue(readback_matches(page, note, ROOT))
            self.assertFalse(readback_matches(page.replace(ROOT, TAG), note, ROOT))
            self.assertFalse(readback_matches(
                page.replace(note["summary"]["title"], note["summary"]["title"].upper()), note, ROOT))
            self.assertFalse(readback_matches(
                page.replace(note["summary"]["lines"][0], "Altered content"), note, ROOT))

    def test_tagged_snapshot_can_reconcile_without_any_new_mutation(self):
        note = example()
        self.submit(note)
        self.store.update(note["note_id"], status="unknown", phase="tagged",
                          root_id=ROOT, tags_applied=True)
        writer = self.writer()
        with patch.object(self.adapter, "call", return_value=snapshot(note)) as call:
            self.assertEqual(writer.reconcile(note["note_id"]), "delivered")
        self.assertEqual(call.call_count, 1)
        self.assertEqual(call.call_args.args[0], "logseq_read_page")

    def test_error_or_query_header_is_not_proof_of_an_existing_note(self):
        note = example()
        self.submit(note)
        writer = self.writer()
        for response in (
            "Failed to search for " + marker(note["note_id"]),
            "# Logseq Search Results for `" + marker(note["note_id"]) + "`",
        ):
            self.adapter.search_text = response
            self.now += 100
            writer.run_once()
            self.assertNotEqual(self.store.get(note["note_id"])["status"], "skipped")
        self.assertFalse(any(name == "logseq_append_to_journal" for name, _ in self.adapter.calls))


if __name__ == "__main__":
    unittest.main()
