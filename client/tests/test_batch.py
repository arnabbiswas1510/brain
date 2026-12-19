import unittest
from dataclasses import replace
from test_core import Fixture, FakeMCP, NOTE, JOURNAL
from brain_journal.writer import Writer


class BatchTests(Fixture):
    def test_revoked_project_blocks_batch_before_any_remote_call(self):
        self.store.enqueue(self.conv, "2026-12-14", summary=NOTE)
        mcp = FakeMCP()
        cfg = replace(self.cfg, allowed_projects=())
        outcomes = Writer(cfg, self.store, mcp).deliver_batch(self.store.claim_batch())
        self.assertEqual(set(outcomes.values()), {"blocked"})
        self.assertEqual(mcp.calls, [])

    def test_same_date_batch_appends_and_tags_only_new_roots(self):
        class BatchMCP(FakeMCP):
            def __init__(self):
                super().__init__()
                self.blocks = []

            def call(self, name, args):
                if name == "logseq_append_to_journal":
                    self.calls.append((name, args))
                    self.blocks = args["blocks"]
                    return (f"Appended 2 top-level block(s) to journal **Dec 14th, 2026** (`{JOURNAL}`):\n"
                            + "\n".join(f"- {b['title']} `[uuid:aaaaaaaa-aaaa-4aaa-8aaa-{i:012d}]`"
                                        for i, b in enumerate(self.blocks)))
                if name == "logseq_batch_set_block_properties":
                    self.calls.append((name, args))
                    return "Batch-set 2 property value(s) successfully."
                if name == "logseq_read_page" and self.blocks:
                    return (
                        f"# Journal\nUUID: `{JOURNAL}` | *Live from logseq-sync*\n- Foreign content\n"
                        + "".join(
                            f"- {b['title']} `[uuid:aaaaaaaa-aaaa-4aaa-8aaa-{i:012d}]`\n"
                            + "".join(f"  - {c['title']}\n" for c in b["children"])
                            for i, b in enumerate(self.blocks)
                        )
                    )
                return super().call(name, args)

        self.store.enqueue(self.conv, "2026-12-14", summary=NOTE)
        self.store.enqueue(replace(self.conv, user_id="u2"), "2026-12-14", summary=NOTE)
        mcp = BatchMCP()
        outcomes = Writer(self.cfg, self.store, mcp).deliver_batch(self.store.claim_batch())
        self.assertEqual(len(outcomes), 2)
        self.assertEqual(set(outcomes.values()), {"delivered"})
        properties = next(args for name, args in mcp.calls if name == "logseq_batch_set_block_properties")
        self.assertFalse(properties["reset_existing_values"])
        self.assertEqual(len(properties["entries"]), 2)

    def test_timeout_never_replays_batch(self):
        self.store.enqueue(self.conv, "2026-12-14", summary=NOTE)
        self.store.enqueue(replace(self.conv, user_id="u2"), "2026-12-14", summary=NOTE)
        rows = self.store.claim_batch()
        self.assertEqual(len(rows), 2)
        result = Writer(self.cfg, self.store, FakeMCP("timeout")).deliver_batch(rows)
        self.assertEqual(set(result.values()), {"unknown"})
        self.assertEqual(self.store.claim_batch(), [])


if __name__ == "__main__":
    unittest.main()
