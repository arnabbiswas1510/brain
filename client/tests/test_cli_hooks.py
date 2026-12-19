from __future__ import annotations

import io
import json
import os
import plistlib
import shutil
import sys
import unittest
import uuid
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from brain_journal import cli, hooks
from brain_journal.config import Config, load_config
from brain_journal.errors import ValidationError
from brain_journal.models import Conversation, question_date
from brain_journal.store import Store


SUMMARY = {"title": "Public Python learning", "lines": [
    "The user asked how a public Python feature works.",
    "The assistant suggested an approach; no implementation was confirmed.",
], "tags": ["tech"]}


class FakeMCP:
    """Strict in-process Logseq contract, with no HTTP or server side effects."""

    calls = []
    appended = None
    root = "11111111-1111-1111-1111-111111111111"
    tag = "22222222-2222-2222-2222-222222222222"
    journal = "00000001-2026-1215-0000-000000000000"

    def __init__(self, cfg, *, allow_write=False, allow_setup=False):
        self.allow_write = allow_write
        self.available = cli.READ_TOOLS | cli.WRITE_TOOLS

    def connect(self):
        return None

    def call(self, name, arguments):
        type(self).calls.append((name, arguments))
        if name == "logseq_read_page":
            text = f"*UUID: `{self.journal}` | Journal: 2026-12-15 | Updated: now*\n"
            if self.appended:
                text += f"- {self.appended['title']} `[uuid:{self.root}]`\n"
                text += "".join(f"  - {c['title']}\n" for c in self.appended["children"])
            return text
        if name == "logseq_search":
            return f"No Logseq notes found matching `{arguments['query']}`."
        if name == "logseq_list_tags":
            return f"# Logseq Tags (1 of 1)\n- **#tech** `[uuid:{self.tag}]` (`tag`)"
        if name == "logseq_append_to_journal":
            assert self.allow_write
            type(self).appended = arguments["blocks"][0]
            return (f"Appended 1 top-level block(s) to journal **Dec 15th, 2026** "
                    f"(`{self.journal}`):\n- {self.appended['title']} `[uuid:{self.root}]`")
        if name == "logseq_set_block_property":
            assert self.allow_write and arguments["block_id"] == self.root
            return (f"Set property `block/tags` (`{self.tag}`) = `['{self.tag}']` "
                    f"on `[uuid:{self.root}]`.")
        raise AssertionError("Unexpected tool: " + name)


class CLITestCase(unittest.TestCase):
    def test_bulk_missing_journal_retry_does_not_unlock_unknown(self):
        cases = [
            ("missing", "blocked", "blocked_missing_journal", None, "summarized"),
            ("uncertain", "unknown", "blocked_missing_journal", None, "unknown"),
            ("unrelated", "blocked", "blocked_native_tag_missing_run_setup", None, "blocked"),
            ("private", "blocked", "blocked_project_not_allowlisted", None, "blocked"),
            ("has-root", "blocked", "blocked_missing_journal", FakeMCP.root, "blocked"),
            ("delivered", "delivered", None, FakeMCP.root, "delivered"),
            ("writing", "writing", "blocked_missing_journal", None, "writing"),
        ]
        expected = {}
        for user, state, reason, root_id, after in cases:
            c = self.enqueue(user, SUMMARY)
            expected[c.id] = after
            with Store(self.cfg.db_path) as store:
                record = store.claim(("summarized",))
                store.update(record["id"], status=state, reason=reason,
                             root_id=root_id, release=True)
        with patch.object(cli, "MCP", side_effect=AssertionError("Retry must be local-only")):
            status, out, err = self.invoke("retry-blocked", "--missing-journals")
        self.assertEqual(status, 0, err)
        self.assertEqual(json.loads(out)["retried"], 1)
        with Store(self.cfg.db_path, readonly=True) as store:
            self.assertEqual({identity: store.get(identity)["status"] for identity in expected},
                             expected)

    def test_missing_dates_reported_until_manual_creation_then_delivered_only_once(self):
        class MissingDateMCP(FakeMCP):
            missing = True

            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.available |= {"logseq_ensure_journal"}

            def call(self, name, args):
                if name == "logseq_read_page" and self.missing:
                    type(self).calls.append((name, args))
                    return "Logseq page or journal `2026-12-15` not found."
                return super().call(name, args)

        c = self.enqueue("manually-created", SUMMARY)
        with patch.object(cli, "MCP", MissingDateMCP):
            status, out, err = self.invoke("worker", "--once")
            self.assertEqual(status, 0, err)
            self.assertEqual(json.loads(out)["results"], {"blocked": 1})
            self.assertEqual([name for name, _ in MissingDateMCP.calls], ["logseq_read_page"])
            status, out, err = self.invoke("status")
            self.assertEqual(status, 0, err)
            self.assertEqual(json.loads(out)["missing_journals"], {"2026-12-15": 1})
            self.assertEqual(json.loads(out)["statuses"]["blocked"], 1)
            self.assertNotIn(c.question, out)
            self.assertNotIn(SUMMARY["title"], out)
            MissingDateMCP.missing = False
            self.assertEqual(self.invoke("retry-blocked", "--missing-journals")[0], 0)
            self.assertEqual(self.invoke("worker", "--once")[0], 0)
            self.assertEqual(self.invoke("worker", "--once")[0], 0)
            status, out, err = self.invoke("status")
            self.assertEqual(status, 0, err)
            self.assertEqual(json.loads(out)["missing_journals"], {})
            self.assertEqual(json.loads(out)["statuses"]["delivered"], 1)
        self.assertEqual(sum(name == "logseq_append_to_journal"
                             for name, _ in MissingDateMCP.calls), 1)

    def test_empty_status_reports_no_missing_journals_without_creating_queue(self):
        status, out, err = self.invoke("status")
        self.assertEqual(status, 0, err)
        self.assertEqual(json.loads(out)["missing_journals"], {})
        self.assertFalse(self.cfg.db_path.exists())

    def test_stop_from_repository_subdirectory_uses_recorded_root(self):
        path = self.transcript()
        subdirectory = self.project / "src"
        subdirectory.mkdir()
        result = hooks.handle_hook(self.cfg, self.config_path, "copilot", "stop",
                                   self.payload(path, cwd=str(subdirectory)))
        self.assertEqual(result["decision"], "block")

    def test_service_config_generates_portable_arguments_without_starting_service(self):
        target = self.root / "agent.plist"
        with patch.object(sys, "platform", "darwin"):
            status, out, err = self.invoke("service-config", "--file", str(target))
        self.assertEqual(status, 0, err)
        data = plistlib.loads(target.read_bytes())
        self.assertEqual(data["ProgramArguments"][:3], [sys.executable, "-m", "brain_journal"])
        self.assertIn(str(self.config_path.resolve()), data["ProgramArguments"])
        self.assertEqual(data["StartInterval"], 60)
        self.assertFalse(json.loads(out)["started"])

    def setUp(self):
        self.root = Path(__file__).resolve().parent / (".cli-fixture-" + uuid.uuid4().hex)
        self.root.mkdir()
        self.addCleanup(shutil.rmtree, self.root)
        self.project = self.root / "permitted"
        self.project.mkdir()
        self.config_path = self.root / "config.toml"
        self.rules = self.root / "rules.md"
        self.rules.write_text(Path(hooks.__file__).with_name("instructions.md").read_text())
        self.copilot = self.root / "copilot/session-state"
        self.claude = self.root / "claude/projects"
        self.cfg = Config(state_dir=self.root / "state", instructions=self.rules,
                          allowed_projects=(self.project,), copilot_root=self.copilot,
                          claude_root=self.claude, mcp_config=self.root / "mcp.json")
        self.write_config()
        self.home = patch.dict(os.environ, {"COPILOT_HOME": str(self.copilot.parent)})
        self.home.start()
        self.addCleanup(self.home.stop)
        FakeMCP.calls, FakeMCP.appended = [], None

    def write_config(self):
        values = {
            "state_dir": str(self.cfg.state_dir), "instructions": str(self.cfg.instructions),
            "allowed_projects": [str(self.project)], "copilot_root": str(self.copilot),
            "claude_root": str(self.claude), "mcp_config": str(self.cfg.mcp_config),
            "provider": "active",
        }
        self.config_path.write_text("".join(f"{k} = {json.dumps(v)}\n" for k, v in values.items()))

    def invoke(self, *args, stdin=""):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(sys, "stdin", io.StringIO(stdin)), redirect_stdout(out), redirect_stderr(err):
            status = cli.main(["--config", str(self.config_path), *args])
        return status, out.getvalue(), err.getvalue()

    def conversation(self, user="user-1"):
        return Conversation("copilot", "session-1", user, "2026-12-15T20:00:00-05:00",
                            str(self.project), "How does this public Python feature work?",
                            ("Here is a suggested approach.",), True)

    def enqueue(self, user="user-1", summary=None):
        c = self.conversation(user)
        with Store(self.cfg.db_path) as store:
            store.enqueue(c, question_date(c.timestamp, self.cfg.timezone),
                          question=c.question, answers=c.answers, summary=summary)
        return c

    def transcript(self, users=("user-1",), *, finish=True):
        path = self.copilot / "session-1/events.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        rows = [{"type": "session.start", "id": "session-start", "data": {
            "sessionId": "session-1", "context": {"cwd": str(self.project)}}}]
        for user in users:
            rows.extend([
                {"type": "user.message", "id": user, "timestamp": "2026-12-15T20:00:00-05:00",
                 "data": {"content": "How does this public Python feature work?", "interactionId": user}},
                {"type": "assistant.turn_start", "id": "start-" + user,
                 "data": {"turnId": user, "interactionId": user}},
                {"type": "assistant.message", "id": "answer-" + user, "data": {
                    "content": "Here is a suggested approach.", "phase": "final_answer",
                    "interactionId": user, "turnId": user}},
            ])
            if finish:
                rows.append({"type": "assistant.turn_end", "id": "end-" + user,
                             "data": {"turnId": user}})
        path.write_text("".join(json.dumps(row) + "\n" for row in rows))
        return path

    def payload(self, path=None, **overrides):
        result = {"sessionId": "session-1", "cwd": str(self.project),
                  "stop_hook_active": False, "stopReason": "end_turn"}
        if path:
            result["transcriptPath"] = str(path)
        return {**result, **overrides}

    def test_merge_copilot_twice_preserves_foreign_hooks(self):
        foreign = {"version": 1, "custom": True, "hooks": {
            "agentStop": [{"type": "command", "bash": "echo user-hook"}],
            "preToolUse": [{"type": "command", "bash": "user-safety-check"}],
        }}
        first = hooks.merge_hooks(foreign, "copilot", self.config_path)
        self.assertEqual(first, hooks.merge_hooks(first, "copilot", self.config_path))
        self.assertEqual(first["hooks"]["agentStop"][0], foreign["hooks"]["agentStop"][0])
        self.assertEqual(first["hooks"]["preToolUse"], foreign["hooks"]["preToolUse"])
        self.assertEqual(len(foreign["hooks"]["agentStop"]), 1)
        cmd = first["hooks"]["agentStop"][-1]["bash"]
        self.assertIn(str(self.config_path), cmd)
        self.assertIn(sys.executable, cmd)
        self.assertIn("-m brain_journal", cmd)

    def test_merge_claude_twice_preserves_permissions_and_mixed_group(self):
        own = hooks.merge_hooks({}, "claude", self.config_path)["hooks"]["Stop"][0]["hooks"][0]
        foreign_hook = {"type": "command", "command": "user-safety-check"}
        original = {"permissions": {"deny": ["Bash(rm *)"]}, "model": "unchanged",
                    "hooks": {"Stop": [{"matcher": "", "hooks": [foreign_hook, own]}]}}
        first = hooks.merge_hooks(original, "claude", self.config_path)
        self.assertEqual(first, hooks.merge_hooks(first, "claude", self.config_path))
        self.assertEqual(first["permissions"], original["permissions"])
        self.assertEqual(first["hooks"]["Stop"][0], {"matcher": "", "hooks": [foreign_hook]})
        self.assertEqual(first["model"], "unchanged")

    def test_install_default_dry_run_then_apply_idempotent(self):
        claude = self.claude.parent / "settings.json"
        claude.parent.mkdir(parents=True)
        original = {"permissions": {"allow": ["Read"]}}
        claude.write_text(json.dumps(original))
        status, out, _ = self.invoke("install-hooks")
        self.assertEqual(status, 0)
        self.assertFalse(json.loads(out)["applied"])
        self.assertEqual(json.loads(claude.read_text()), original)
        self.assertFalse((self.copilot.parent / "hooks").exists())
        self.assertEqual(self.invoke("install-hooks", "--apply")[0], 0)
        first = claude.read_bytes()
        self.assertEqual(self.invoke("install-hooks", "--apply")[0], 0)
        self.assertEqual(first, claude.read_bytes())
        self.assertEqual(json.loads(first)["permissions"], original["permissions"])
        self.assertTrue((self.copilot.parent / "hooks/brain-journal.json").is_file())

    def test_install_invalid_foreign_file_is_not_overwritten(self):
        path = self.claude.parent / "settings.json"
        path.parent.mkdir(parents=True)
        path.write_text("not-json")
        status, _, err = self.invoke("install-hooks", "--apply")
        self.assertEqual(status, 1)
        self.assertIn("hook_config_unreadable_or_invalid", err)
        self.assertEqual(path.read_text(), "not-json")
        self.assertFalse((self.copilot.parent / "hooks").exists())

    def test_hook_no_network_one_request_per_user_turn(self):
        path = self.transcript(finish=False)
        with patch("brain_journal.http.HTTP.post", side_effect=AssertionError("Network forbidden")):
            first = hooks.handle_hook(self.cfg, self.config_path, "copilot", "stop", self.payload(path))
            again = hooks.handle_hook(self.cfg, self.config_path, "copilot", "stop", self.payload(path))
            self.transcript(("user-1", "user-2"), finish=False)
            second = hooks.handle_hook(self.cfg, self.config_path, "copilot", "stop", self.payload(path))
        self.assertEqual(first["decision"], "block")
        self.assertEqual(again, {})
        self.assertEqual(second["decision"], "block")
        self.assertIn(self.conversation("user-2").id, second["reason"])
        self.assertNotEqual(first["reason"], second["reason"])
        with Store(self.cfg.db_path) as store:
            self.assertEqual(store.report()["statuses"]["pending"], 2)

    def test_stop_loop_guard_does_not_even_read_transcript(self):
        with patch.object(hooks, "parse_copilot", side_effect=AssertionError("Must not parse")):
            result = hooks.handle_hook(self.cfg, self.config_path, "copilot", "stop",
                                       self.payload(stop_hook_active=True))
        self.assertEqual(result, {})
        self.assertFalse(self.cfg.db_path.exists())

    def test_external_transcript_and_traversal_refused(self):
        external = self.root / "private.jsonl"
        external.write_text("not a transcript")
        with self.assertRaisesRegex(ValidationError, "outside_root"):
            hooks.handle_hook(self.cfg, self.config_path, "copilot", "stop", self.payload(external))
        with self.assertRaisesRegex(ValidationError, "session_invalid"):
            hooks.handle_hook(self.cfg, self.config_path, "copilot", "stop",
                              self.payload(sessionId="../private"))
        self.assertFalse(self.cfg.db_path.exists())

    def test_transcript_symlink_refused(self):
        external = self.root / "outside.jsonl"
        external.write_text("")
        path = self.copilot / "session-1/events.jsonl"
        path.parent.mkdir(parents=True)
        path.symlink_to(external)
        with self.assertRaisesRegex(ValidationError, "outside_root"):
            hooks.handle_hook(self.cfg, self.config_path, "copilot", "stop", self.payload(path))

    def test_prompt_hook_does_not_inject_unsupported_context(self):
        self.assertEqual(hooks.handle_hook(self.cfg, self.config_path, "copilot", "prompt",
                                          self.payload()), {})
        self.assertFalse(self.cfg.db_path.exists())

    def test_excluded_project_and_subagent_not_queued(self):
        path = self.transcript()
        cfg = replace(self.cfg, excluded_projects=(self.project,))
        self.assertEqual(hooks.handle_hook(cfg, self.config_path, "copilot", "stop", self.payload(path)), {})
        self.assertEqual(hooks.handle_hook(self.cfg, self.config_path, "copilot", "stop",
                                          self.payload(path, agentId="child")), {})
        self.assertFalse(self.cfg.db_path.exists())

    def test_claude_start_and_stop_contract(self):
        sid = "claude-session"
        path = self.claude / "project" / (sid + ".jsonl")
        path.parent.mkdir(parents=True)
        rows = [
            {"type": "user", "uuid": "user-1", "sessionId": sid, "cwd": str(self.project),
             "timestamp": "2026-12-15T20:00:00-05:00", "message": {"role": "user", "content": "Explain Python."}},
            {"type": "assistant", "uuid": "answer-1", "sessionId": sid, "cwd": str(self.project),
             "message": {"role": "assistant", "content": [{"type": "text", "text": "A public explanation."}]}},
        ]
        path.write_text("".join(json.dumps(row) + "\n" for row in rows))
        payload = {"session_id": sid, "cwd": str(self.project), "transcript_path": str(path),
                   "stop_hook_active": False}
        start = hooks.handle_hook(self.cfg, self.config_path, "claude", "start", payload)
        self.assertEqual(start["hookSpecificOutput"]["hookEventName"], "SessionStart")
        stop = hooks.handle_hook(self.cfg, self.config_path, "claude", "stop", payload)
        self.assertEqual(stop["decision"], "block")
        self.assertIn('"source": "claude"', stop["reason"])

    def test_import_dry_run_is_read_only_and_session_filter_works(self):
        self.transcript()
        status, out, _ = self.invoke("import", "--session", "session-1")
        self.assertEqual(status, 0)
        self.assertEqual(json.loads(out)["counts"]["eligible"], 1)
        self.assertFalse(self.cfg.db_path.exists())
        self.assertEqual(self.invoke("import", "--session", "missing", "--enqueue")[0], 0)
        with Store(self.cfg.db_path) as store:
            self.assertEqual(store.report()["statuses"]["pending"], 0)

    def test_import_does_not_guess_incomplete_historical_answer(self):
        self.transcript(finish=False)
        self.assertEqual(self.invoke("import", "--enqueue")[0], 0)
        with Store(self.cfg.db_path) as store:
            record = store.get(self.conversation().id)
            self.assertFalse(record["complete"])
        status, _, err = self.invoke("submit", "--id", self.conversation().id, stdin=json.dumps(SUMMARY))
        self.assertEqual(status, 1)
        self.assertIn("summary_requires_complete", err)

    def test_submit_invalid_is_refused_without_changing_queue(self):
        c = self.enqueue()
        for bad in ({**SUMMARY, "date": "2020-01-01"}, {**SUMMARY, "tags": ["unapproved"]},
                    {**SUMMARY, "lines": ["too short"]}, {**SUMMARY, "title": "secret=abcdefghijk"}):
            status, _, _ = self.invoke("submit", "--id", c.id, stdin=json.dumps(bad))
            self.assertEqual(status, 1)
        with Store(self.cfg.db_path) as store:
            self.assertEqual(store.get(c.id)["status"], "pending")

    def test_worker_claims_summarized_only_and_never_needs_model(self):
        pending = self.enqueue()
        ready = self.enqueue("ready", SUMMARY)
        with patch.object(cli, "MCP", FakeMCP), patch("brain_journal.summarize.Summarizer.summarize",
                                                     side_effect=AssertionError("No model")):
            status, out, err = self.invoke("worker", "--once")
        self.assertEqual(status, 0, err)
        self.assertEqual(json.loads(out)["results"], {"delivered": 1})
        with Store(self.cfg.db_path) as store:
            self.assertEqual(store.get(pending.id)["status"], "pending")
            self.assertEqual(store.get(ready.id)["status"], "delivered")

    def test_cli_end_to_end_fake_mcp(self):
        self.transcript()
        with patch.object(cli, "MCP", FakeMCP):
            self.assertEqual(self.invoke("import", "--enqueue")[0], 0)
            c = self.conversation()
            status, instructions, _ = self.invoke("instructions", "--id", c.id)
            self.assertEqual(status, 0)
            self.assertIn("submit --id " + c.id, instructions)
            self.assertEqual(self.invoke("submit", "--id", c.id, stdin=json.dumps(SUMMARY))[0], 0)
            self.assertEqual(self.invoke("worker", "--once")[0], 0)
            self.assertEqual(self.invoke("worker", "--once")[0], 0)
            status, out, err = self.invoke("status")
        self.assertEqual(status, 0, err)
        self.assertEqual(json.loads(out)["statuses"]["delivered"], 1)
        self.assertNotIn(c.question, out)
        self.assertNotIn(SUMMARY["title"], out)
        appends = [args for name, args in FakeMCP.calls if name == "logseq_append_to_journal"]
        self.assertEqual(len(appends), 1)
        self.assertEqual(appends[0]["date"], "2026-12-15")
        self.assertNotIn("logseq_create_page", [name for name, _ in FakeMCP.calls])

    def test_missing_config_is_clear_error(self):
        self.config_path.unlink()
        status, out, err = self.invoke("status")
        self.assertEqual(status, 1)
        self.assertEqual(out, "")
        self.assertIn("config_file_missing_run_init", err)

    def test_init_never_overwrites_config_or_existing_rules(self):
        before = self.config_path.read_bytes()
        self.assertEqual(self.invoke("init")[0], 1)
        self.assertEqual(self.config_path.read_bytes(), before)
        self.config_path.unlink()
        self.rules.write_text("Existing custom rules.")
        self.assertEqual(self.invoke("init", "--instructions", str(self.rules))[0], 0)
        self.assertEqual(self.rules.read_text(), "Existing custom rules.")
        cfg = load_config(self.config_path)
        self.assertEqual(cfg.provider, "active")
        self.assertEqual(cfg.allowed_projects, ())

    def test_reviewed_import_stores_only_summary_and_original_metadata(self):
        c = self.conversation()
        value = {"source": c.source, "session_id": c.session_id, "user_id": c.user_id,
                 "timestamp": c.timestamp, "project": c.project, "summary": SUMMARY}
        result = cli.ingest_reviewed(self.cfg, value)
        self.assertTrue(result["inserted"])
        with Store(self.cfg.db_path) as store:
            record = store.get(c.id)
            self.assertEqual(record["question"], "")
            self.assertEqual(json.loads(record["answers"]), [])
            self.assertEqual(record["journal_date"], "2026-12-15")
            self.assertEqual(record["status"], "summarized")
        self.assertFalse(cli.ingest_reviewed(self.cfg, value)["inserted"])
        for timestamp in ("2026-12-15T20:00:00", "not-a-date"):
            with self.assertRaises(ValidationError):
                cli.ingest_reviewed(self.cfg, {**value, "timestamp": timestamp})

    def test_doctor_is_local_by_default(self):
        self.cfg.mcp_config.write_text(json.dumps({"mcpServers": {"brain": {
            "type": "http", "url": "https://example.invalid/mcp"}}}))
        with patch("brain_journal.http.HTTP.post", side_effect=AssertionError("No network")):
            status, out, err = self.invoke("doctor")
        self.assertEqual(status, 0, err)
        self.assertFalse(json.loads(out)["remote_checked"])
        self.assertEqual(json.loads(out)["http_transport"], "urllib")
        self.assertEqual(json.loads(out)["journal_creation"], "manual_in_logseq")

    def test_remote_doctor_reports_manual_creation_and_never_proves_writes(self):
        class RetiredToolMCP(FakeMCP):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.available |= {"logseq_ensure_journal"}

        with patch.object(cli, "MCP", RetiredToolMCP):
            status, out, err = self.invoke("doctor", "--remote")
        self.assertEqual(status, 0, err)
        result = json.loads(out)
        self.assertEqual(result["journal_creation"], "manual_in_logseq")
        self.assertNotIn("native_journal_creation_available", result)
        self.assertFalse(result["write_verified"])
        self.assertTrue(any("remain blocked" in warning for warning in result["warnings"]))
        self.assertEqual([name for name, _ in FakeMCP.calls], ["logseq_list_tags"])

    def test_doctor_detects_missing_selected_curl_without_network(self):
        self.cfg.mcp_config.write_text(json.dumps({"mcpServers": {"brain": {
            "type": "http", "url": "https://example.invalid/mcp"}}}))
        with self.config_path.open("a") as stream:
            stream.write('http_transport = "curl"\n')
        with patch("brain_journal.http.shutil.which", return_value=None), \
                patch("brain_journal.http.HTTP.post", side_effect=AssertionError("No network")):
            status, out, err = self.invoke("doctor")
        self.assertEqual(status, 1)
        self.assertEqual(out, "")
        self.assertIn("curl_transport_unavailable", err)


if __name__ == "__main__":
    unittest.main()
