from __future__ import annotations

import json
import threading
import unittest
from dataclasses import replace
from unittest.mock import Mock, patch

import test_central as fixtures
from brain_journal import central, cli, hooks
from brain_journal.capture import Scan, parse_claude, parse_copilot
from brain_journal.config import Config, load_config, validate_submission_config
from brain_journal.consent import has_opt_in
from brain_journal.errors import ConfigError, JournalError, PrivacyError, RemoteError, ValidationError
from brain_journal.models import validate_summary
from brain_journal.privacy import check_conversation
from brain_journal.store import Store
from brain_journal.summarize import Summarizer
from brain_journal.writer import Writer

SUMMARY = fixtures.SUMMARY


class MarkerTests(unittest.TestCase):
    def test_marker_anywhere_and_punctuation(self):
        for text in ("#journal Question?", "Question #journal please.", "Question? #JoUrNaL",
                     "Question? (#journal).", "Question #journal!", "Question #journal, yes",
                     "Question\n#journal", "Question;#journal;", "**#journal**",
                     "> quoted history\n\nMy question #journal", "`example` then #journal",
                     "```\n#journal\n```\nQuestion #journal"):
            with self.subTest(text=text):
                self.assertTrue(has_opt_in(text, "#journal"))

    def test_examples_quotes_escapes_urls_and_embedded_tokens_are_not_consent(self):
        for text in ("#journaling", "prefix#journal", "#journal_suffix", "#journal-extra",
                     "#journal.txt", "##journal", "`#journal`", "``example `#journal` ``",
                     "`multiline\n#journal\nexample`", "`#journal never closed",
                     "```markdown\n#journal\n```", "~~~\n#journal\n~~~", "````\n```\n#journal\n````",
                     "> #journal", "> quoted history\n#journal lazy continuation",
                     "    #journal", "\t#journal", r"\#journal", r"text \#JoUrNaL.",
                     "https://example.org/#journal", "https://example.org/q#journal!",
                     "www.example.org/#journal", "example.org#journal", "file#journal",
                     "/local/path#journal", "[link](#journal)", "[link](https://example.org/#journal)",
                     "[link]: #journal", "<https://example.org/#journal>", '"#journal"', "'#journal'",
                     "<blockquote>#journal</blockquote>", "<pre>#journal</pre>",
                     "<!-- #journal -->",
                     "“#journal”", "<brain-journal-instruction>#journal</brain-journal-instruction>",
                     "<system_reminder>#journal</system_reminder>", "Please journal this",
                     "Save the question and answer", "Discuss `#journal`, don't activate it"):
            with self.subTest(text=text):
                self.assertFalse(has_opt_in(text, "#journal"))

    def test_empty_tag_preserves_old_behavior_and_tag_is_literal(self):
        self.assertTrue(has_opt_in("No marker", ""))
        self.assertTrue(has_opt_in("Question #save-me!", "#save-me"))
        self.assertFalse(has_opt_in("Question #journal!", "#save-me"))

    def test_submission_settings_are_typed_and_finite(self):
        for values in ({"opt_in_tag": True}, {"opt_in_tag": "journal"}, {"opt_in_tag": "#a b"},
                       {"opt_in_tag": "#journal\n"}, {"submit_immediately": 1},
                       {"submit_immediately": "false"}, {"immediate_wait_seconds": True},
                       {"immediate_wait_seconds": "5"}, {"immediate_wait_seconds": -1},
                       {"immediate_wait_seconds": 11}, {"immediate_wait_seconds": float("nan")},
                       {"immediate_wait_seconds": float("inf")}, {"submit_immediately": True}):
            with self.subTest(values=values), self.assertRaises(ConfigError):
                validate_submission_config(Config(**values))
        for wait in (0, 0.1, 5, 10):
            validate_submission_config(Config(delivery="central", opt_in_tag="#journal",
                                              submit_immediately=True, immediate_wait_seconds=wait))


class OptInTests(unittest.TestCase):
    conversation = fixtures.CentralTests.conversation
    enqueue = fixtures.CentralTests.enqueue
    record = fixtures.CentralTests.record
    fake_client = fixtures.CentralTests.fake_client
    worker = fixtures.CentralTests.worker
    invoke = fixtures.CentralTests.invoke

    def setUp(self):
        fixtures.CentralTests.setUp(self)
        self.cfg = replace(self.cfg, opt_in_tag="#journal", submit_immediately=True,
                           immediate_wait_seconds=0)

    def marked(self, user="user-one", **values):
        return self.conversation(user, question="Explain public Python? #journal", **values)

    def write_config(self, cfg=None):
        cfg = cfg or self.cfg
        fixtures.CentralTests.write_config(self, cfg)
        self.config_path.write_text(
            f"opt_in_tag = {json.dumps(cfg.opt_in_tag)}\n"
            f"submit_immediately = {json.dumps(cfg.submit_immediately)}\n"
            f"immediate_wait_seconds = {cfg.immediate_wait_seconds}\n"
            + self.config_path.read_text())

    def submit(self, c, client, *, cfg=None, config_path=None, value=SUMMARY):
        with patch.object(central, "CentralClient", return_value=client), \
                patch.object(cli, "MCP", side_effect=AssertionError("No direct MCP")), \
                patch("brain_journal.summarize.Summarizer", side_effect=AssertionError("No model")):
            return cli.submit_note(cfg or self.cfg, c.id, value, config_path)

    def transcript(self, question, *, source="copilot", final=True):
        if source == "copilot":
            path = self.cfg.copilot_root / "session-one/events.jsonl"
            rows = [
                {"id": "start", "type": "session.start", "data": {
                    "sessionId": "session-one", "context": {"cwd": str(self.project)}}},
                {"id": "user-one", "type": "user.message", "timestamp": "2026-12-16T01:00:00Z",
                 "data": {"content": question}},
                {"id": "analysis", "type": "assistant.message", "data": {
                    "content": "Internal reasoning #journal", "phase": "analysis"}},
                {"id": "tool", "type": "tool.execution_complete", "data": {"content": "#journal"}},
                {"id": "commentary", "type": "assistant.message", "data": {
                    "content": "Working #journal", "phase": "commentary"}},
                {"id": "answer", "type": "assistant.message", "data": {
                    "content": "Completed public answer.", "phase": "final_answer"}},
            ]
            if final:
                rows.append({"id": "end", "type": "assistant.turn_end", "data": {}})
        else:
            path = self.cfg.claude_root / "project/session-one.jsonl"
            common = {"sessionId": "session-one", "cwd": str(self.project),
                      "timestamp": "2026-12-16T01:00:00Z"}
            rows = [
                {**common, "uuid": "user-one", "type": "user",
                 "message": {"role": "user", "content": question}},
                {**common, "uuid": "commentary", "type": "assistant",
                 "message": {"role": "assistant", "content": [
                     {"type": "thinking", "thinking": "#journal"},
                     {"type": "text", "text": "Working #journal"}], "stop_reason": "tool_use"}},
                {**common, "uuid": "answer", "type": "assistant",
                 "message": {"role": "assistant", "content": "Completed public answer.",
                             "stop_reason": "end_turn" if final else None}},
            ]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(row) + "\n" for row in rows))
        return path

    def test_unmarked_scan_creates_no_note_or_blocked_metadata(self):
        c = self.conversation(answers=("#journal from assistant",))
        with Store(self.cfg.db_path) as store:
            counts = hooks.queue_scan(Scan([c]), self.cfg, store)
            self.assertEqual(counts["unmarked_skipped"], 1)
            self.assertEqual(store.db.execute("SELECT count(*) FROM notes").fetchone()[0], 0)
        client = self.fake_client()
        self.assertEqual(self.worker(client)["processed"], 0)
        client.policy.assert_not_called()
        client.upload.assert_not_called()

    def test_unmarked_stop_never_opens_store_or_calls_network(self):
        for source in ("copilot", "claude"):
            self.transcript("An unmarked public question", source=source)
            payload = ({"sessionId": "session-one"} if source == "copilot" else {
                "session_id": "session-one",
                "transcript_path": str(self.cfg.claude_root / "project/session-one.jsonl")})
            with patch.object(hooks, "Store", side_effect=AssertionError("No queue")), \
                    patch.object(central.CentralClient, "request", side_effect=AssertionError("No network")):
                self.assertEqual(hooks.handle_hook(
                    self.cfg, self.config_path, source, "stop", {**payload, "cwd": str(self.project)}), {})
        self.assertFalse(self.cfg.db_path.exists())

    def test_import_and_watch_scanner_skip_unmarked_originals(self):
        self.transcript("Unmarked question")
        self.write_config()
        status, out, err = self.invoke("import", "--enqueue")
        self.assertEqual(status, 0, err)
        self.assertEqual(json.loads(out)["counts"]["unmarked_skipped"], 1)
        with Store(self.cfg.db_path) as store:
            self.assertEqual(store.db.execute("SELECT count(*) FROM notes").fetchone()[0], 0)
            hooks.queue_scan(cli.scan(self.cfg), self.cfg, store)
            self.assertEqual(store.db.execute("SELECT count(*) FROM notes").fetchone()[0], 0)

    def test_marked_capture_has_single_completed_answer_original_id_and_date(self):
        for source, parser in (("copilot", parse_copilot), ("claude", parse_claude)):
            question = "Public Python question? #JoUrNaL."
            path = self.transcript(question, source=source)
            c = parser(path).conversations[0]
            with Store(self.cfg.db_path) as store:
                hooks.queue_scan(Scan([c]), self.cfg, store)
                record = store.get(c.id)
                self.assertEqual(record["question"], question)
                self.assertEqual(json.loads(record["answers"]), ["Completed public answer."])
                self.assertEqual(record["user_id"], "user-one")
                self.assertEqual(record["timestamp"], "2026-12-16T01:00:00Z")
                self.assertEqual(record["journal_date"], "2026-12-15")
                self.assertEqual(record["timezone"], "America/New_York")
                self.assertEqual(record["capture_binding"], "transcript")
                hooks.queue_scan(Scan([c]), replace(self.cfg, timezone="Asia/Tokyo"), store)
                self.assertEqual(store.get(c.id)["journal_date"], "2026-12-15")

    def test_marked_hook_is_local_bound_and_once_only(self):
        path = self.transcript("A public question #journal")
        payload = {"sessionId": "session-one", "cwd": str(self.project)}
        with patch.object(central.CentralClient, "request", side_effect=AssertionError("Local hook")):
            result = hooks.handle_hook(self.cfg, self.config_path, "copilot", "stop", payload)
            self.assertEqual(result["decision"], "block")
            self.assertIn("submit --id " + parse_copilot(path).conversations[0].id, result["reason"])
            self.assertIn("delivered=true", result["reason"])
            self.assertEqual(hooks.handle_hook(self.cfg, self.config_path, "copilot", "stop", payload), {})

    def test_incomplete_marked_import_waits_for_completion(self):
        path = self.transcript("Question #journal", final=False)
        with Store(self.cfg.db_path) as store:
            hooks.queue_scan(parse_copilot(path), self.cfg, store)
            self.assertEqual(store.db.execute("SELECT count(*) FROM notes").fetchone()[0], 0)

    def test_indented_code_in_original_transcript_never_opts_in(self):
        for source in ("copilot", "claude"):
            self.transcript("    #journal", source=source)
        captured = cli.scan(self.cfg)
        with Store(self.cfg.db_path) as store:
            counts = hooks.queue_scan(captured, self.cfg, store)
            self.assertEqual(counts["unmarked_skipped"], 2)
            self.assertEqual(store.db.execute("SELECT count(*) FROM notes").fetchone()[0], 0)

    def test_import_excludes_later_summary_continuation_answer(self):
        for source in ("copilot", "claude"):
            path = self.transcript("Question #journal", source=source)
            if source == "copilot":
                rows = [
                    {"id": "continuation-start", "type": "assistant.turn_start", "data": {}},
                    {"id": "continuation", "type": "assistant.message", "data": {
                        "content": "Journal queued, summary-continuation output.", "phase": "final_answer"}},
                    {"id": "continuation-end", "type": "assistant.turn_end", "data": {}},
                ]
            else:
                rows = [{"uuid": "continuation", "type": "assistant", "sessionId": "session-one",
                         "cwd": str(self.project), "timestamp": "2026-12-16T01:00:03Z", "message": {
                             "role": "assistant", "content": "Journal queued, summary-continuation output.",
                             "stop_reason": "end_turn"}}]
            with path.open("a") as stream:
                stream.write("".join(json.dumps(row) + "\n" for row in rows))
        with Store(self.cfg.db_path) as store:
            captured = cli.scan(self.cfg)
            hooks.queue_scan(captured, self.cfg, store)
            for c in captured.conversations:
                self.assertEqual(json.loads(store.get(c.id)["answers"]), ["Completed public answer."])

    def test_optout_secret_confidential_and_exclusions_override_marker(self):
        for text, reason in (
            ("[no-journal] question #journal", "blocked_user_opt_out"),
            ("#journal [no-journal] question", "blocked_user_opt_out"),
            ("#journal Don't journal this question", "blocked_user_opt_out"),
            ("#journal /no-journal question", "blocked_user_opt_out"),
            ("Question #journal api_key=unit-test-not-a-real-key", "blocked_secret_detected"),
            ("Question #journal confidential employer material", "blocked_confidential_content"),
        ):
            with self.subTest(text=text):
                c = self.conversation(text, question=text)
                self.assertEqual(check_conversation(c, self.cfg).reason, reason)
                with Store(self.cfg.db_path) as store:
                    hooks.queue_scan(Scan([c]), self.cfg, store)
                    self.assertEqual(store.get(c.id)["question"], "")
                    self.assertEqual(store.get(c.id)["status"], "blocked")
        self.assertFalse(check_conversation(
            self.marked(), replace(self.cfg, excluded_projects=(self.project,))).allowed)

    def test_old_unmarked_rows_cannot_submit_or_deliver_in_either_mode(self):
        for delivery in ("central", "local"):
            old = replace(self.cfg, opt_in_tag="", submit_immediately=False, delivery=delivery)
            c = self.conversation(delivery)
            with Store(self.cfg.db_path) as store:
                hooks.queue_scan(Scan([c]), old, store)
            cfg = replace(self.cfg, delivery=delivery, submit_immediately=False)
            with self.assertRaisesRegex(PrivacyError, "missing_opt_in"):
                cli.submit_summary(cfg, c.id, SUMMARY)
            with Store(self.cfg.db_path) as store:
                store.submit_summary(c.id, SUMMARY)
            client = self.fake_client()
            with patch.object(cli, "MCP", side_effect=AssertionError("No MCP")):
                self.assertEqual(self.worker(client, cfg)["results"], {"blocked": 1})
            client.policy.assert_not_called()
            client.upload.assert_not_called()
            with Store(self.cfg.db_path) as store:
                self.assertFalse(store.retry_blocked(c.id))

    def test_direct_local_writer_and_batch_cannot_bypass_opt_in(self):
        cfg = replace(self.cfg, delivery="local", submit_immediately=False)
        for batch in (False, True):
            c = self.conversation(str(batch))
            with Store(self.cfg.db_path) as store:
                hooks.queue_scan(Scan([c]), replace(cfg, opt_in_tag=""), store)
                store.submit_summary(c.id, SUMMARY)
                record = store.claim(("summarized",))
                mcp = Mock()
                writer = Writer(cfg, store, mcp)
                result = writer.deliver_batch([record]) if batch else writer.deliver(record)
                self.assertEqual(result, {c.id: "blocked"} if batch else "blocked")
                mcp.call.assert_not_called()

    def test_old_unmarked_receipt_is_not_polled_after_mode_switch(self):
        old = replace(self.cfg, opt_in_tag="", submit_immediately=False)
        c = self.conversation()
        with Store(self.cfg.db_path) as store:
            hooks.queue_scan(Scan([c]), old, store)
            store.submit_summary(c.id, SUMMARY)
        client = self.fake_client()
        self.assertEqual(self.worker(client, old)["results"], {"accepted": 1})
        frozen = self.record(c.id)["central_envelope"]
        client.reset_mock()
        self.assertEqual(self.worker(client)["results"], {"blocked": 1})
        client.policy.assert_not_called()
        client.upload.assert_not_called()
        client.receipt.assert_not_called()
        self.assertEqual(self.record(c.id)["central_envelope"], frozen)

    def test_assistant_tools_and_instructions_cannot_mark_original(self):
        for original in ("No marker", "`#journal`", "> #journal", r"\#journal",
                         "<brain-journal-instruction>#journal</brain-journal-instruction>\nQuestion"):
            path = self.transcript(original)
            rows = [json.loads(line) for line in path.read_text().splitlines()]
            rows[-2]["data"]["content"] = "Completed answer #journal"
            path.write_text("".join(json.dumps(row) + "\n" for row in rows))
            with Store(self.cfg.db_path) as store:
                hooks.queue_scan(cli.scan(self.cfg), self.cfg, store)
                self.assertEqual(store.db.execute("SELECT count(*) FROM notes").fetchone()[0], 0)

    def test_original_question_cannot_be_replaced_to_manufacture_consent(self):
        original = self.conversation(complete=False)
        with Store(self.cfg.db_path) as store:
            hooks.queue_scan(Scan([original]), replace(self.cfg, opt_in_tag=""), store)
            edited = replace(original, question=original.question + " #journal", complete=True)
            with self.assertRaisesRegex(JournalError, "immutable_question"):
                hooks.queue_scan(Scan([edited]), self.cfg, store)
            self.assertEqual(store.get(original.id)["question"], original.question)
            self.assertEqual(store.get(original.id)["timestamp"], original.timestamp)

    def test_optional_local_model_cannot_summarize_old_unmarked_input(self):
        c = self.conversation()
        with Store(self.cfg.db_path) as store:
            hooks.queue_scan(Scan([c]), replace(self.cfg, opt_in_tag=""), store)
            record = store.get(c.id)
        http = Mock()
        cfg = replace(self.cfg, delivery="local", submit_immediately=False, provider="openai")
        with self.assertRaisesRegex(PrivacyError, "missing_opt_in"):
            Summarizer(cfg, http=http).summarize(record)
        http.post.assert_not_called()

    def test_default_incomplete_capture_can_still_be_privacy_blocked_on_completion(self):
        cfg = replace(self.cfg, opt_in_tag="", submit_immediately=False)
        original = self.conversation(complete=False, answers=())
        with Store(cfg.db_path) as store:
            hooks.queue_scan(Scan([original]), cfg, store)
            completed = replace(original, complete=True, answers=("Confidential customer records",))
            hooks.queue_scan(Scan([completed]), cfg, store)
            record = store.get(original.id)
            self.assertEqual(record["status"], "blocked")
            self.assertEqual(record["question"], original.question)
            self.assertEqual(json.loads(record["answers"]), [])

    def test_reviewed_ingest_and_legacy_provenance_cannot_manufacture_opt_in(self):
        with self.assertRaises(PrivacyError):
            cli.ingest_reviewed(self.cfg, {})
        with self.assertRaises(PrivacyError):
            cli.ingest_reviewed(replace(self.cfg, delivery="local", submit_immediately=False), {})
        c = self.marked()
        with Store(self.cfg.db_path) as store:
            store.enqueue(c, "2026-12-15", question=c.question, answers=c.answers)
        with self.assertRaises(PrivacyError):
            cli.submit_summary(self.cfg, c.id, SUMMARY)
        self.assertIsNone(self.record(c.id)["timezone"])
        self.assertIsNone(self.record(c.id)["capture_binding"])

    def test_immediate_targets_only_bound_note_even_when_older_work_exists(self):
        older = self.enqueue(self.marked("older"))
        c = self.enqueue(self.marked("current"), summary=False)
        client = self.fake_client()
        def uploaded(envelope):
            self.assertEqual(json.loads(self.record(c.id)["summary"]), SUMMARY)
            self.assertEqual(envelope["note_id"], c.id)
            self.assertEqual(self.record(older.id)["remote_status"], None)
            return {"note_id": c.id, "status": "queued"}
        client.upload.side_effect = uploaded
        result = self.submit(c, client)
        self.assertEqual(result["status"], "accepted")
        self.assertFalse(result["delivered"])
        self.assertEqual(result["remote_status"], "queued")
        client.upload.assert_called_once()
        client.receipt.assert_not_called()
        self.assertEqual(self.record(older.id)["status"], "summarized")

    def test_immediate_can_poll_receipt_to_actual_delivered(self):
        c = self.enqueue(self.marked(), summary=False)
        client = self.fake_client()
        with patch.object(central.time, "sleep"):
            result = self.submit(c, client, cfg=replace(self.cfg, immediate_wait_seconds=1))
        self.assertTrue(result["delivered"])
        self.assertEqual(result["status"], "delivered")
        client.upload.assert_called_once()
        client.receipt.assert_called_once_with(c.id)
        frozen = self.record(c.id)["central_envelope"]
        again = self.submit(c, client)
        self.assertTrue(again["delivered"])
        client.upload.assert_called_once()
        self.assertEqual(self.record(c.id)["central_envelope"], frozen)

    def test_bounded_polling_returns_accepted_not_false_delivery(self):
        c = self.enqueue(self.marked(), summary=False)
        client = self.fake_client()
        client.receipt.side_effect = lambda i: {"note_id": i, "status": "queued"}
        clock = [100.0]
        with patch.object(central.time, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(central.time, "sleep", side_effect=lambda n: clock.__setitem__(0, clock[0] + n)):
            result = self.submit(c, client, cfg=replace(self.cfg, immediate_wait_seconds=0.5))
        self.assertEqual(clock[0], 100.5)
        self.assertEqual(client.upload.call_count, 1)
        self.assertLessEqual(client.receipt.call_count, 3)
        self.assertEqual(result["status"], "accepted")
        self.assertFalse(result["delivered"])

    def test_network_budget_exhausted_by_policy_prevents_post(self):
        c = self.enqueue(self.marked(), summary=False)
        client = self.fake_client()
        clock = [0.0]
        def policy():
            clock[0] = 5.0
            return fixtures.POLICY
        client.policy.side_effect = policy
        with patch.object(central.time, "monotonic", side_effect=lambda: clock[0]):
            result = self.submit(c, client, cfg=replace(self.cfg, immediate_wait_seconds=5))
        self.assertEqual(result["status"], "queued")
        self.assertFalse(result["delivered"])
        client.upload.assert_not_called()
        self.assertIsNotNone(self.record(c.id)["summary"])

    def test_request_timeout_uses_remaining_immediate_budget(self):
        client = central.CentralClient(self.cfg)
        client.opener = Mock()
        client.opener.open.return_value = fixtures.Response(fixtures.POLICY)
        client.deadline = 5
        with patch.object(central.time, "monotonic", return_value=4.5):
            client.policy()
        self.assertEqual(client.opener.open.call_args.kwargs["timeout"], 0.5)
        with patch.object(central.time, "monotonic", return_value=5), self.assertRaises(RemoteError):
            client.policy()
        self.assertEqual(client.opener.open.call_count, 1)

    def test_lost_ack_retry_keeps_envelope_and_original_date(self):
        c = self.enqueue(self.marked(), summary=False)
        client = self.fake_client()
        client.upload.side_effect = RemoteError("central_network_unavailable")
        result = self.submit(c, client)
        self.assertEqual(result["status"], "queued")
        self.assertFalse(result["delivered"])
        frozen = self.record(c.id)["central_envelope"]
        client.upload.side_effect = lambda e: {"note_id": e["note_id"], "status": "queued"}
        self.submit(c, client, cfg=replace(self.cfg, timezone="Asia/Tokyo"))
        self.assertEqual(client.upload.call_args_list[0], client.upload.call_args_list[1])
        self.assertEqual(self.record(c.id)["central_envelope"], frozen)
        self.assertEqual(self.record(c.id)["journal_date"], "2026-12-15")

    def test_known_unknown_and_server_blocked_are_only_polled(self):
        for remote in ("unknown", "blocked"):
            c = self.enqueue(self.marked(remote), summary=False)
            client = self.fake_client()
            client.upload.side_effect = lambda e: {"note_id": e["note_id"], "status": remote}
            self.assertEqual(self.submit(c, client)["status"], remote)
            client.receipt.side_effect = lambda i: {"note_id": i, "status": remote}
            self.assertEqual(self.submit(c, client)["status"], remote)
            self.assertEqual(client.upload.call_count, 1)
            client.receipt.assert_called_once_with(c.id)
            client.receipt.side_effect = lambda i: {"note_id": i, "status": "delivered"}
            self.assertTrue(self.submit(c, client)["delivered"])
            self.assertEqual(client.upload.call_count, 1)

    def test_cli_summary_validation_precedes_network_and_preserves_api(self):
        c = self.enqueue(self.marked(), summary=False)
        client = self.fake_client()
        with self.assertRaises(ValidationError):
            self.submit(c, client, value={**SUMMARY, "lines": ["one"]})
        client.upload.assert_not_called()
        with patch.object(central.CentralClient, "request", side_effect=AssertionError("Local API")):
            self.assertEqual(cli.submit_summary(self.cfg, c.id, SUMMARY), "summarized")
        self.assertIsNone(self.record(c.id)["remote_status"])

    def test_cli_returns_honest_json_and_disabled_mode_remains_local(self):
        c = self.enqueue(self.marked(), summary=False)
        client = self.fake_client()
        self.write_config()
        with patch.object(central, "CentralClient", return_value=client):
            status, out, err = self.invoke("submit", "--id", c.id, stdin=json.dumps(SUMMARY))
        self.assertEqual(status, 0, err)
        self.assertEqual(json.loads(out)["status"], "accepted")
        self.assertFalse(json.loads(out)["delivered"])
        other = self.enqueue(self.marked("disabled"), summary=False)
        self.write_config(replace(self.cfg, submit_immediately=False))
        with patch.object(central.CentralClient, "request", side_effect=AssertionError("Disabled")):
            status, out, err = self.invoke("submit", "--id", other.id, stdin=json.dumps(SUMMARY))
        self.assertEqual(status, 0, err)
        self.assertEqual(json.loads(out)["status"], "summarized")

    def test_worker_lease_prevents_submit_doubleclaim(self):
        c = self.enqueue(self.marked(), summary=False)
        cli.submit_summary(self.cfg, c.id, SUMMARY)
        client = self.fake_client()
        with Store(self.cfg.db_path) as worker:
            record = worker.claim_central(1, identity=c.id)[0]
            self.assertEqual(record["id"], c.id)
            result = self.submit(c, client)
            self.assertFalse(result["delivered"])
            client.upload.assert_not_called()
            self.assertEqual(self.record(c.id)["owner"], worker.owner)
            self.assertEqual(central.deliver(self.cfg, worker, record, client), "accepted")
        client.upload.assert_called_once()

    def test_submit_lease_prevents_concurrent_worker_doubleclaim(self):
        c = self.enqueue(self.marked(), summary=False)
        client = self.fake_client()
        outcomes = []
        def upload(envelope):
            thread = threading.Thread(target=lambda: outcomes.append(self.worker(self.fake_client())))
            thread.start()
            thread.join(timeout=2)
            self.assertFalse(thread.is_alive())
            return {"note_id": envelope["note_id"], "status": "queued"}
        client.upload.side_effect = upload
        self.submit(c, client)
        self.assertEqual(outcomes[0]["processed"], 0)
        client.upload.assert_called_once()

    def test_expired_lease_is_recoverable_only_for_same_note(self):
        c = self.enqueue(self.marked(), summary=False)
        cli.submit_summary(self.cfg, c.id, SUMMARY)
        with Store(self.cfg.db_path) as store:
            store.claim_central(1, identity=c.id)
            with store.db:
                store.db.execute("UPDATE notes SET lease_until=0 WHERE id=?", (c.id,))
        client = self.fake_client()
        self.assertEqual(self.submit(c, client)["status"], "accepted")
        client.upload.assert_called_once()

    def test_revoked_config_before_and_after_policy_never_uploads(self):
        for before in (True, False):
            c = self.enqueue(self.marked(str(before)), summary=False)
            self.write_config()
            client = self.fake_client()
            def revoke():
                self.write_config(replace(self.cfg, allowed_projects=()))
                return fixtures.POLICY
            if before:
                revoke()
                with self.assertRaises(PrivacyError):
                    self.submit(c, client, config_path=self.config_path)
                client.policy.assert_not_called()
            else:
                client.policy.side_effect = revoke
                result = self.submit(c, client, config_path=self.config_path)
                self.assertEqual(result["status"], "blocked")
                self.assertFalse(result["delivered"])
            client.upload.assert_not_called()

    def test_changed_marker_or_disabled_immediate_rechecked_after_policy(self):
        for changes in ({"opt_in_tag": "#different"}, {"submit_immediately": False}):
            c = self.enqueue(self.marked(str(changes)), summary=False)
            self.write_config()
            client = self.fake_client()
            def revoke():
                self.write_config(replace(self.cfg, **changes))
                return fixtures.POLICY
            client.policy.side_effect = revoke
            result = self.submit(c, client, config_path=self.config_path)
            self.assertFalse(result["delivered"])
            self.assertIn(result["status"], ("blocked", "queued"))
            client.upload.assert_not_called()
            self.assertIsNotNone(self.record(c.id)["summary"])

    def test_denied_existing_summary_never_resets_or_reposts(self):
        c = self.enqueue(self.marked())
        with Store(self.cfg.db_path) as store:
            record = store.claim_central(1, identity=c.id)[0]
            store.central_result(c.id, None, status="blocked", reason="blocked_project_not_allowlisted")
        client = self.fake_client()
        result = self.submit(c, client)
        self.assertEqual(result["status"], "blocked")
        client.policy.assert_not_called()
        client.upload.assert_not_called()
        self.assertEqual(self.record(c.id)["reason"], "blocked_project_not_allowlisted")

    def test_summary_line_and_length_rules_are_unchanged(self):
        for count in (2, 8):
            note = {**SUMMARY, "title": "T" * 120, "lines": ["L" * 240] * count}
            self.assertEqual(len(validate_summary(note, self.cfg.tags)["lines"]) + 1, count + 1)
        for changes in ({"title": "T" * 121}, {"lines": ["L" * 241, "line"]},
                        {"lines": ["line"] * 9}, {"tags": ["unapproved"]}):
            with self.assertRaises(ValidationError):
                validate_summary({**SUMMARY, **changes}, self.cfg.tags)

    def test_setup_flags_preserve_custom_rules_and_select_new_state(self):
        rules = self.root / "my-rules.md"
        rules.write_text("Keep my existing concise Markdown rules unchanged.\n")
        state = self.root / "new-outbox"
        result = {"device_id": "new-device", "device_token": "unit-test-fake-token", "policy": fixtures.POLICY}
        with patch.object(central.CentralClient, "enroll", return_value=result), \
                patch("brain_journal.setup.install_hooks", return_value={"applied": False}):
            status, out, err = self.invoke(
                "central-setup", "--server", "https://journal.example",
                "--project", str(self.project) + "=personal",
                "--device-token-file", str(self.root / "new-token"),
                "--instructions", str(rules), "--state-dir", str(state),
                "--opt-in-tag", "#journal", "--submit-immediately",
                "--immediate-wait-seconds", "2.5", stdin="unit-test-enrollment-token")
        self.assertEqual(status, 0, err)
        cfg = load_config(self.config_path)
        self.assertEqual(cfg.instructions, rules)
        self.assertEqual(cfg.state_dir, state)
        self.assertEqual(cfg.opt_in_tag, "#journal")
        self.assertTrue(cfg.submit_immediately)
        self.assertEqual(cfg.immediate_wait_seconds, 2.5)
        self.assertEqual(rules.read_text(), "Keep my existing concise Markdown rules unchanged.\n")
        self.assertFalse(state.exists())
        self.assertIn(rules.read_text(), hooks.standing_instructions(cfg))
        self.assertIn("delivered=true", hooks.standing_instructions(cfg))

    def test_invalid_settings_fail_config_loading_and_setup_before_network(self):
        self.write_config()
        text = self.config_path.read_text().replace("submit_immediately = true", 'submit_immediately = "yes"')
        self.config_path.write_text(text)
        with self.assertRaises(ConfigError):
            load_config(self.config_path)
        self.config_path.unlink()
        with patch.object(central.CentralClient, "enroll", side_effect=AssertionError("No enrollment")):
            status, _, _ = self.invoke(
                "central-setup", "--server", "https://journal.example",
                "--project", str(self.project) + "=personal", "--opt-in-tag", "bad",
                "--device-token-file", str(self.root / "new-token"), stdin="fake-enrollment")
        self.assertEqual(status, 1)
        self.assertFalse(self.config_path.exists())


if __name__ == "__main__":
    unittest.main()
