from __future__ import annotations

import io
import json
import os
import plistlib
import shutil
import sqlite3
import unittest
import urllib.error
import uuid
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from brain_journal import central, cli, hooks
from brain_journal.capture import Scan
from brain_journal.config import Config, load_config
from brain_journal.errors import ConfigError, JournalError, PrivacyError, ProtocolError, RemoteError
from brain_journal.models import Conversation, question_date
from brain_journal.setup import service_config, write_private
from brain_journal.store import Store

POLICY = {"version": 1, "projects": ["personal"], "sources": ["copilot", "claude"],
          "tags": {"tech": "Permitted public technical learning."}}
SUMMARY = {"title": "Public Python learning", "lines": [
    "The user asked about a public Python feature.",
    "The assistant explained a possible approach."
], "tags": ["tech"]}


class Response:
    def __init__(self, value, status=200):
        self.body = json.dumps(value).encode()
        self.status = status

    def read(self, size):
        return self.body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass


class CentralTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(__file__).resolve().parent / (".central-fixture-" + uuid.uuid4().hex)
        self.root.mkdir()
        self.addCleanup(shutil.rmtree, self.root)
        # Synthetic credentials stay inside this disposable fixture, even when
        # the suite itself runs from a git checkout. Model only fixture repos.
        repo_check = patch.object(
            central, "_inside_repository",
            side_effect=lambda p: any((parent / ".git").exists() for parent in p.parents
                                      if parent.is_relative_to(self.root)))
        repo_check.start()
        self.addCleanup(repo_check.stop)
        self.project = self.root / "project"
        self.project.mkdir()
        self.token = self.root / "private/device-token"
        write_private(self.token, "unit-test-device-token\n")
        self.cfg = Config(
            delivery="central", central_url="https://journal.example/journal/v1",
            central_device_id="device-one", central_token_file=self.token,
            central_projects={str(self.project): "personal"}, allowed_projects=(self.project,),
            state_dir=self.root / "state", copilot_root=self.root / "copilot/session-state",
            claude_root=self.root / "claude/projects", tags=POLICY["tags"])
        self.config_path = self.root / "config.toml"

    def conversation(self, user="user-one", **values):
        return replace(Conversation("copilot", "session-one", user, "2026-12-16T01:00:00+00:00",
                                    str(self.project), "ORIGINAL QUESTION NOT FOR NETWORK",
                                    ("ORIGINAL ANSWER NOT FOR NETWORK",), True), **values)

    def enqueue(self, c=None, summary=True):
        c = c or self.conversation()
        with Store(self.cfg.db_path) as store:
            hooks.queue_scan(Scan([c]), self.cfg, store)
            if summary and store.get(c.id)["status"] == "pending":
                store.submit_summary(c.id, SUMMARY)
        return c

    def record(self, identity):
        with Store(self.cfg.db_path, readonly=True) as store:
            return store.get(identity)

    def fake_client(self, **overrides):
        client = Mock()
        client.base = self.cfg.central_url
        client.policy.return_value = POLICY
        client.upload.side_effect = lambda e: {"note_id": e["note_id"], "status": "queued"}
        client.receipt.side_effect = lambda i: {"note_id": i, "status": "delivered"}
        for name, value in overrides.items():
            setattr(client, name, value)
        return client

    def worker(self, client, cfg=None):
        with patch.object(central, "CentralClient", return_value=client), \
                patch.object(cli, "MCP", side_effect=AssertionError("central must not use MCP")), \
                patch("brain_journal.summarize.Summarizer",
                      side_effect=AssertionError("central must not use an external model")):
            return cli.run_worker(cfg or self.cfg, 20)

    def write_config(self, cfg=None):
        cfg = cfg or self.cfg
        values = {
            "delivery": cfg.delivery, "provider": cfg.provider,
            "central_url": cfg.central_url, "central_device_id": cfg.central_device_id,
            "central_token_file": str(cfg.central_token_file), "timezone": cfg.timezone,
            "state_dir": str(cfg.state_dir), "allowed_projects": [str(p) for p in cfg.allowed_projects],
            "excluded_projects": [str(p) for p in cfg.excluded_projects],
            "copilot_root": str(cfg.copilot_root), "claude_root": str(cfg.claude_root),
        }
        text = "".join(f"{k} = {json.dumps(v)}\n" for k, v in values.items())
        text += "\n[central_projects]\n"
        text += "".join(f"{json.dumps(k)} = {json.dumps(v)}\n" for k, v in cfg.central_projects.items())
        self.config_path.write_text(text)

    def invoke(self, *args, stdin=""):
        out, err = io.StringIO(), io.StringIO()
        with patch("sys.stdin", io.StringIO(stdin)), redirect_stdout(out), redirect_stderr(err):
            status = cli.main(["--config", str(self.config_path), *args])
        return status, out.getvalue(), err.getvalue()

    def test_https_origin_validation_and_explicit_loopback_only(self):
        for value in ("http://example.com", "https://u:p@example.com", "https://example.com?x=1",
                      "https://example.com?", "https://example.com/#", "https://example.com/mcp",
                      "https://example.com:bad", "https://example.com\\evil", "https://example.com/\n"):
            with self.subTest(value=value), self.assertRaises(ConfigError):
                central.endpoint(value)
        self.assertEqual(central.endpoint("https://example.com/"), "https://example.com/journal/v1")
        with self.assertRaises(ConfigError):
            central.endpoint("http://127.0.0.1:8080")
        self.assertEqual(central.endpoint("http://127.0.0.1:8080", True),
                         "http://127.0.0.1:8080/journal/v1")
        with self.assertRaises(ConfigError):
            central.endpoint("http://example.com", True)

    def test_secret_permissions_symlink_repo_and_header_injection_refused(self):
        self.assertEqual(central.read_secret(self.token), "unit-test-device-token")
        self.token.chmod(0o644)
        with self.assertRaisesRegex(ConfigError, "0600"):
            central.read_secret(self.token)
        self.token.chmod(0o600)
        link = self.token.with_name("link")
        link.symlink_to(self.token)
        with self.assertRaisesRegex(ConfigError, "symlink"):
            central.read_secret(link)
        repo = self.root / "repo"
        (repo / ".git").mkdir(parents=True)
        bad = repo / "device-token"
        write_private(bad, "fake")
        with self.assertRaisesRegex(ConfigError, "outside_repository"):
            central.read_secret(bad)
        self.token.write_text("token\nInjected: secret")
        with self.assertRaisesRegex(ConfigError, "credential_invalid"):
            central.read_secret(self.token)

    def test_enroll_exact_empty_body_bearer_and_no_token_output(self):
        client = central.CentralClient(self.cfg)
        opener = Mock()
        opener.open.return_value = Response(
            {"device_id": "device-one", "device_token": "new-private-device", "policy": POLICY}, 201)
        client.opener = opener
        with patch.object(central, "cloudflare_headers", return_value={}):
            value = client.enroll("one-use-private")
        request = opener.open.call_args.args[0]
        self.assertEqual(request.full_url, self.cfg.central_url + "/enroll")
        self.assertEqual(request.data, b"{}")
        self.assertEqual(request.get_header("Authorization"), "Bearer one-use-private")
        self.assertEqual(value["policy"], POLICY)
        self.assertLessEqual(opener.open.call_args.kwargs["timeout"], 25)

    def test_policy_rejects_malformed_scopes_version_and_tags(self):
        variants = [{}, {**POLICY, "version": True}, {**POLICY, "version": 2},
                    {**POLICY, "sources": ["desktop"]}, {**POLICY, "projects": ["/local/path"]},
                    {**POLICY, "projects": ["personal", "personal"]},
                    {**POLICY, "tags": {"#tag": "bad"}}, {**POLICY, "tags": []},
                    {**POLICY, "broaden": True}, {**POLICY, "sources": [{}]}]
        for value in variants:
            with self.subTest(value=value), self.assertRaises(ProtocolError):
                central.validate_policy(value)

    def test_cloudflare_files_and_environment_not_in_url_or_body(self):
        identity, secret = self.root / "cf-id", self.root / "cf-secret"
        write_private(identity, "cf-id-fixture")
        write_private(secret, "cf-secret-fixture")
        cfg = replace(self.cfg, central_cf_id_file=identity, central_cf_secret_file=secret)
        client = central.CentralClient(cfg)
        client.opener = Mock()
        client.opener.open.return_value = Response(POLICY)
        client.policy()
        request = client.opener.open.call_args.args[0]
        self.assertEqual(request.get_header("Cf-access-client-secret"), "cf-secret-fixture")
        self.assertEqual(request.get_header("Authorization"), "Bearer unit-test-device-token")
        self.assertIsNone(request.data)
        self.assertNotIn("fixture", request.full_url)
        with patch.dict(os.environ, {"CF_ACCESS_CLIENT_ID": "id-env", "CF_ACCESS_CLIENT_SECRET": "secret-env"}):
            self.assertEqual(central.cloudflare_headers(self.cfg)["CF-Access-Client-Secret"], "secret-env")

    def test_redirects_and_http_errors_never_leak_response_or_fallback(self):
        client = central.CentralClient(self.cfg)
        client.opener = Mock()
        client.opener.open.side_effect = urllib.error.HTTPError(
            "https://private", 401, "secret response", {}, None)
        with self.assertRaises(RemoteError) as error:
            client.policy()
        self.assertEqual(error.exception.code, "central_http_401")
        with self.assertRaisesRegex(RemoteError, "redirect_refused"):
            central.NoRedirect().redirect_request(None, None, 302, "", {}, "http://elsewhere")

    def test_wire_envelope_has_only_summary_and_original_binding(self):
        c = self.enqueue()
        client = self.fake_client()
        self.assertEqual(self.worker(client)["results"], {"accepted": 1})
        envelope = client.upload.call_args.args[0]
        self.assertEqual(set(envelope), {
            "schema_version", "note_id", "source", "session_id", "user_id", "timestamp",
            "timezone", "journal_date", "project_ref", "policy_version", "summary"})
        self.assertEqual(envelope["journal_date"], "2026-12-15")
        self.assertEqual(envelope["timestamp"], c.timestamp)
        self.assertEqual(envelope["note_id"], c.id)
        self.assertEqual(envelope["project_ref"], "personal")
        serialized = json.dumps(envelope)
        for forbidden in (c.question, c.answers[0], str(self.project), "device-one", "unit-test-device-token"):
            self.assertNotIn(forbidden, serialized)
        record = self.record(c.id)
        self.assertEqual(record["status"], "summarized")
        self.assertEqual(record["remote_status"], "queued")
        self.assertEqual(self.worker(client)["results"], {"delivered": 1})
        self.assertEqual(client.upload.call_count, 1)
        self.assertEqual(self.record(c.id)["status"], "delivered")

    def test_lost_ack_retries_identical_envelope_after_restart_and_timezone_change(self):
        c = self.enqueue()
        client = self.fake_client()
        client.upload.side_effect = RemoteError("central_network_unavailable")
        self.assertEqual(self.worker(client)["results"], {"queued": 1})
        frozen = self.record(c.id)["central_envelope"]
        changed = replace(self.cfg, timezone="Asia/Tokyo")
        with Store(changed.db_path) as store:
            hooks.queue_scan(Scan([c]), changed, store)
        client.upload.side_effect = lambda e: {"note_id": e["note_id"], "status": "queued"}
        self.assertEqual(self.worker(client, changed)["results"], {"accepted": 1})
        self.assertEqual(client.upload.call_args_list[0], client.upload.call_args_list[1])
        self.assertEqual(self.record(c.id)["central_envelope"], frozen)
        self.assertEqual(self.record(c.id)["timezone"], "America/New_York")
        self.assertEqual(self.record(c.id)["journal_date"], "2026-12-15")

    def test_unknown_is_only_polled_never_reposted_or_redated(self):
        c = self.enqueue()
        client = self.fake_client()
        client.upload.side_effect = lambda e: {"note_id": e["note_id"], "status": "unknown"}
        self.assertEqual(self.worker(client)["results"], {"unknown": 1})
        client.receipt.side_effect = lambda i: {"note_id": i, "status": "unknown"}
        self.assertEqual(self.worker(client, replace(self.cfg, timezone="UTC"))["results"], {"unknown": 1})
        client.receipt.side_effect = RemoteError("central_network_unavailable")
        self.assertEqual(self.worker(client)["results"], {"unknown": 1})
        self.assertEqual(client.upload.call_count, 1)
        self.assertEqual(self.record(c.id)["journal_date"], "2026-12-15")
        with Store(self.cfg.db_path) as store:
            self.assertFalse(store.retry_blocked(c.id))

    def test_receipt_terminal_states_and_revoked_credentials(self):
        for state in ("skipped", "delivered"):
            c = self.enqueue(self.conversation(state))
            client = self.fake_client()
            client.upload.side_effect = lambda e, state=state: {"note_id": e["note_id"], "status": state}
            self.assertEqual(self.worker(client)["results"], {state: 1})
            self.assertEqual(self.record(c.id)["status"], state)
        for code in ("central_http_401", "central_http_403"):
            c = self.enqueue(self.conversation(code))
            client = self.fake_client()
            client.policy.side_effect = RemoteError(code)
            self.assertEqual(self.worker(client)["results"], {"blocked": 1})
            self.assertFalse(client.upload.called)
            self.assertEqual(self.record(c.id)["reason"], code)

    def test_remote_blocked_receipt_can_be_polled_after_server_operator_repair(self):
        c = self.enqueue()
        client = self.fake_client()
        client.upload.side_effect = lambda e: {"note_id": e["note_id"], "status": "blocked"}
        self.assertEqual(self.worker(client)["results"], {"blocked": 1})
        self.assertEqual(self.record(c.id)["reason"], "central_remote_blocked")
        client.receipt.side_effect = RemoteError("central_network_unavailable")
        self.assertEqual(self.worker(client)["results"], {"blocked": 1})
        client.receipt.side_effect = lambda i: {"note_id": i, "status": "delivered"}
        self.assertEqual(self.worker(client)["results"], {"delivered": 1})
        self.assertEqual(client.upload.call_count, 1)

    def test_conflicting_envelope_or_target_never_rebinds(self):
        for change in ("alias", "device"):
            c = self.enqueue(self.conversation(change))
            client = self.fake_client()
            client.upload.side_effect = RemoteError("central_network_unavailable")
            self.worker(client)
            original = self.record(c.id)["central_envelope"]
            cfg = (replace(self.cfg, central_projects={str(self.project): "second"})
                   if change == "alias" else replace(self.cfg, central_device_id="second"))
            client.policy.return_value = {**POLICY, "projects": ["personal", "second"]}
            self.assertEqual(self.worker(client, cfg)["results"], {"blocked": 1})
            self.assertEqual(client.upload.call_count, 1)
            self.assertEqual(self.record(c.id)["central_envelope"], original)

    def test_denied_topics_never_store_raw_content_or_upload(self):
        for question in ("[no-journal] do this", "Confidential customer records",
                         "password=abcdefghi"):
            c = self.enqueue(self.conversation(uuid.uuid4().hex, question=question))
            self.assertEqual(self.record(c.id)["status"], "blocked")
            self.assertEqual(self.record(c.id)["question"], "")
        client = self.fake_client()
        self.assertEqual(self.worker(client)["processed"], 0)
        self.assertFalse(client.policy.called)
        self.assertFalse(client.upload.called)

    def test_allowlist_removed_or_project_excluded_before_upload(self):
        for cfg in (replace(self.cfg, allowed_projects=()),
                    replace(self.cfg, excluded_projects=(self.project,))):
            c = self.enqueue(self.conversation(uuid.uuid4().hex))
            client = self.fake_client()
            self.assertEqual(self.worker(client, cfg)["results"], {"blocked": 1})
            self.assertFalse(client.policy.called)
            self.assertFalse(client.upload.called)
            self.assertEqual(self.record(c.id)["reason"], "blocked_project_not_allowlisted")

    def test_permission_reloaded_after_policy_before_upload(self):
        c = self.enqueue()
        self.write_config()
        client = self.fake_client()
        def revoke():
            self.write_config(replace(self.cfg, allowed_projects=()))
            return POLICY
        client.policy.side_effect = revoke
        with patch.object(central, "CentralClient", return_value=client):
            result = cli.run_worker(self.cfg, 20, self.config_path)
        self.assertEqual(result["results"], {"blocked": 1})
        self.assertFalse(client.upload.called)
        self.assertEqual(self.record(c.id)["reason"], "blocked_project_not_allowlisted")

    def test_server_policy_cannot_broaden_local_consent_and_denial_blocks(self):
        for changes in ({"projects": ["other"]}, {"sources": ["claude"]},
                        {"tags": {"lifestyle": "Lifestyle"}}):
            self.enqueue(self.conversation(uuid.uuid4().hex))
            client = self.fake_client()
            client.policy.return_value = {**POLICY, **changes}
            self.assertEqual(self.worker(client)["results"], {"blocked": 1})
            self.assertFalse(client.upload.called)
        self.assertEqual(self.cfg.allowed_projects, (self.project,))

    def test_immutable_capture_fields_conflict(self):
        c = self.enqueue(summary=False)
        with Store(self.cfg.db_path) as store:
            with self.assertRaisesRegex(JournalError, "immutable_metadata_conflict"):
                hooks.queue_scan(Scan([replace(c, timestamp="2026-12-16T02:00:00+00:00")]), self.cfg, store)
            with self.assertRaisesRegex(JournalError, "immutable_metadata_conflict"):
                hooks.queue_scan(Scan([replace(c, project=str(self.root))]), self.cfg, store)
        self.assertEqual(self.record(c.id)["timestamp"], c.timestamp)

    def test_legacy_rows_keep_date_and_cannot_invent_timezone_or_provenance(self):
        c = self.conversation()
        with Store(self.cfg.db_path) as store:
            store.enqueue(c, "2026-12-15", question=c.question, answers=c.answers, summary=SUMMARY)
        client = self.fake_client()
        self.assertEqual(self.worker(client)["results"], {"blocked": 1})
        self.assertFalse(client.policy.called)
        row = self.record(c.id)
        self.assertIsNone(row["timezone"])
        self.assertIsNone(row["capture_binding"])
        self.assertEqual(row["journal_date"], "2026-12-15")

    def test_schema_migration_leaves_historical_metadata_unknown(self):
        db = self.root / "old.sqlite3"
        with sqlite3.connect(db) as connection:
            connection.execute("""
                CREATE TABLE notes (
                    id TEXT PRIMARY KEY, source TEXT, session_id TEXT, user_id TEXT, timestamp TEXT,
                    journal_date TEXT, project TEXT, question TEXT, answers TEXT, complete INTEGER,
                    status TEXT, reason TEXT, summary TEXT, root_id TEXT, tags_applied INTEGER,
                    owner TEXT, lease_until REAL, created_at REAL, updated_at REAL)
            """)
            connection.execute("INSERT INTO notes(id,journal_date,timestamp) VALUES(?,?,?)",
                               ("old", "2025-01-01", "2025-01-02T01:00:00Z"))
        connection.close()
        with Store(db) as store:
            row = store.get("old")
            self.assertEqual(row["journal_date"], "2025-01-01")
            self.assertEqual(row["timestamp"], "2025-01-02T01:00:00Z")
            self.assertIsNone(row["timezone"])
            self.assertIsNone(row["capture_binding"])

    def test_submit_is_local_only_bound_json_and_reviewed_escape_hatch_denied(self):
        c = self.enqueue(summary=False)
        with patch.object(central.CentralClient, "request", side_effect=AssertionError("submit is local")):
            self.assertEqual(cli.submit_summary(self.cfg, c.id, SUMMARY), "summarized")
        with self.assertRaises(PrivacyError):
            cli.ingest_reviewed(self.cfg, {})
        with self.assertRaises(JournalError):
            cli.submit_summary(self.cfg, c.id, {**SUMMARY, "timestamp": "new"})

    def test_summary_cannot_smuggle_source_project_path(self):
        c = self.enqueue(summary=False)
        summary = {**SUMMARY, "lines": ["Path: " + str(self.project), SUMMARY["lines"][1]]}
        with self.assertRaisesRegex(PrivacyError, "source_path"):
            cli.submit_summary(self.cfg, c.id, summary)

    def test_central_provider_never_falls_back_to_external_model(self):
        with self.assertRaisesRegex(ConfigError, "active_assistant"):
            cli.run_worker(replace(self.cfg, provider="openai"), 20)

    def test_setup_tag_and_reconcile_commands_never_call_mcp(self):
        self.write_config()
        with patch.object(cli, "MCP", side_effect=AssertionError("no MCP")):
            self.assertEqual(self.invoke("setup-tags")[0], 1)
            self.assertEqual(self.invoke("reconcile", "--id", "a" * 32)[0], 1)
            self.assertEqual(self.invoke("doctor")[0], 0)

    def test_central_rows_cannot_fall_through_to_local_writer_after_config_change(self):
        self.enqueue()
        client = self.fake_client()
        self.worker(client)
        with patch.object(cli, "MCP", side_effect=AssertionError("no MCP fallback")):
            self.assertEqual(cli.run_worker(replace(self.cfg, delivery="local"), 20)["results"], {"blocked": 1})

    def test_receipt_validation_and_payload_limit(self):
        for result in ({"note_id": "wrong", "status": "queued", "duplicate": False},
                       {"note_id": "a" * 32, "status": "accepted", "duplicate": False},
                       {"note_id": "a" * 32, "status": "delivered"},
                       {"note_id": "a" * 32, "status": "queued", "duplicate": "yes"}):
            with self.assertRaises(ProtocolError):
                central.CentralClient._receipt(result, "a" * 32, posted=True)
        value = central.CentralClient._receipt(
            {"note_id": "a" * 32, "status": "blocked", "reason": "DO NOT ECHO secret"}, "a" * 32)
        self.assertNotIn("reason", value)
        client = central.CentralClient(self.cfg)
        with self.assertRaisesRegex(ProtocolError, "payload_too_large"):
            client.request("POST", "/notes", payload={"huge": "x" * central.MAX_BYTES})

    def test_setup_writes_private_config_token_and_previews_hooks_by_default(self):
        target = self.root / "new-private/token"
        enrollment = self.root / "enrollment"
        write_private(enrollment, "one-use-private\n")
        result = {"device_id": "new-device", "device_token": "never-print-this-device", "policy": POLICY}
        with patch.object(central.CentralClient, "enroll", return_value=result) as enroll, \
                patch.dict(os.environ, {"COPILOT_HOME": str(self.cfg.copilot_root.parent)}), \
                patch("brain_journal.setup.install_hooks", return_value={"applied": False}) as install:
            status, out, err = self.invoke(
                "central-setup", "--server", "https://journal.example",
                "--project", str(self.project) + "=personal", "--device-token-file", str(target),
                "--enrollment-token-file", str(enrollment))
        self.assertEqual(status, 0, err)
        enroll.assert_called_once_with("one-use-private")
        self.assertNotIn(result["device_token"], out + err + self.config_path.read_text())
        self.assertEqual(target.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.config_path.stat().st_mode & 0o777, 0o600)
        cfg = load_config(self.config_path)
        self.assertEqual(cfg.delivery, "central")
        self.assertEqual(cfg.allowed_projects, (self.project,))
        self.assertTrue(all(call.kwargs["apply"] is False for call in install.call_args_list))
        self.assertEqual(cfg.tags, POLICY["tags"])

    def test_setup_apply_uses_existing_additive_idempotent_hooks(self):
        target = self.root / "new-private/token"
        result = {"device_id": "new-device", "device_token": "never-print-this-device", "policy": POLICY}
        cfg = replace(self.cfg, central_device_id="new-device", central_token_file=target)
        claude = cfg.claude_root.parent / "settings.json"
        claude.parent.mkdir(parents=True)
        original = {"permissions": {"deny": ["Bash(rm *)"]},
                    "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "foreign-hook"}]}]}}
        claude.write_text(json.dumps(original))
        real_config = Config
        # Setup defaults are redirected only inside the fixture, never this user's hooks.
        def fixture_config(**kwargs):
            return real_config(**kwargs, copilot_root=cfg.copilot_root, claude_root=cfg.claude_root,
                               state_dir=cfg.state_dir)
        with patch.object(central.CentralClient, "enroll", return_value=result), \
                patch("brain_journal.setup.Config", side_effect=fixture_config), \
                patch.dict(os.environ, {"COPILOT_HOME": str(cfg.copilot_root.parent)}):
            status, out, err = self.invoke(
                "central-setup", "--server", "https://journal.example", "--apply",
                "--project", str(self.project) + "=personal", "--device-token-file", str(target),
                stdin="one-use-private\n")
            self.assertEqual(status, 0, err)
            first = claude.read_bytes()
            hooks.install_hooks(cfg, self.config_path, "all", apply=True)
        self.assertEqual(first, claude.read_bytes())
        self.assertEqual(json.loads(first)["permissions"], original["permissions"])
        self.assertIn("foreign-hook", first.decode())
        self.assertNotIn("never-print-this-device", out + err + first.decode())

    def test_setup_malformed_policy_does_not_write_credentials_or_config(self):
        client_response = {"device_id": "new-device", "device_token": "never-print", "policy": {}}
        target = self.root / "new-private/token"
        with patch.object(central.CentralClient, "request", return_value=client_response):
            status, out, err = self.invoke(
                "central-setup", "--server", "https://journal.example",
                "--project", str(self.project) + "=personal", "--device-token-file", str(target),
                stdin="one-use-private\n")
        self.assertEqual(status, 1)
        self.assertNotIn("never-print", out + err)
        self.assertFalse(target.exists())
        self.assertFalse(self.config_path.exists())

    def test_service_generation_has_no_secrets_and_requires_explicit_activation(self):
        for kind, suffix in (("launchd", ".plist"), ("systemd", ".service")):
            path = self.root / ("retry" + suffix)
            result = service_config(self.cfg, self.config_path, path, kind)
            self.assertFalse(result["started"])
            self.assertIn("activation_command", result)
            text = path.read_text()
            self.assertNotIn("unit-test-device-token", text)
            self.assertNotIn(str(self.token), text)
            self.assertIn(str(self.config_path), text)
            if kind == "launchd":
                data = plistlib.loads(path.read_bytes())
                self.assertIn("--once", data["ProgramArguments"])
                self.assertEqual(data["Label"], "org.brain.journal")
            else:
                self.assertIn("--watch", text)
                self.assertIn("UMask=0077", text)

    def test_stop_hook_captures_timezone_without_network_and_keeps_exact_binding(self):
        path = self.cfg.copilot_root / "session-one/events.jsonl"
        path.parent.mkdir(parents=True)
        c = self.conversation()
        events = [
            {"type": "session.start", "id": "start", "data": {
                "sessionId": c.session_id, "context": {"cwd": str(self.project)}}},
            {"type": "user.message", "id": c.user_id, "timestamp": c.timestamp,
             "data": {"content": c.question, "interactionId": c.user_id}},
            {"type": "assistant.turn_start", "id": "turn", "data": {
                "turnId": c.user_id, "interactionId": c.user_id}},
            {"type": "assistant.message", "id": "answer", "data": {
                "content": c.answers[0], "phase": "final_answer",
                "interactionId": c.user_id, "turnId": c.user_id}},
            {"type": "assistant.turn_end", "id": "end", "data": {"turnId": c.user_id}},
        ]
        path.write_text("".join(json.dumps(e) + "\n" for e in events))
        payload = {"sessionId": c.session_id, "cwd": str(self.project), "transcriptPath": str(path)}
        with patch.object(central.CentralClient, "request", side_effect=AssertionError("hooks offline")), \
                patch.object(cli, "MCP", side_effect=AssertionError("hooks never call MCP")):
            response = hooks.handle_hook(self.cfg, self.config_path, "copilot", "stop", payload)
            again = hooks.handle_hook(self.cfg, self.config_path, "copilot", "stop", payload)
        self.assertEqual(response["decision"], "block")
        self.assertIn(hooks.command(self.config_path, "submit", "--id", c.id), response["reason"])
        self.assertEqual(again, {})
        self.assertEqual(self.record(c.id)["timezone"], "America/New_York")
        self.assertEqual(self.record(c.id)["capture_binding"], "transcript")


if __name__ == "__main__":
    unittest.main()
