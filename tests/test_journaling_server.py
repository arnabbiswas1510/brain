"""Public server contracts and isolated startup without private runtime data."""
import ast
import inspect
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import textwrap
from types import SimpleNamespace
from typing import Any
import unittest
from unittest.mock import Mock
import uuid


SOURCE = Path(__file__).resolve().parents[1] / "server.py"
PUBLIC_TOOLS = {
    "horoscope_list_family", "horoscope_get_reading", "horoscope_get_remedies",
    "horoscope_search", "horoscope_get_chapter", "second_brain_search",
    "second_brain_read_note", "second_brain_recent_journals", "second_brain_append_to_journal",
    "second_brain_create_or_append_page", "second_brain_add_todo",
    "finance_summary", "finance_accounts", "finance_add_account", "family_overview",
    "family_member_profile", "family_add_note", "estate_overview", "estate_get_document",
    "estate_propose_bequest", "estate_propose_fiduciary_update", "estate_propose_living_will_update",
    "tax_overview", "tax_get_section", "tax_add_expense", "tax_update_amendment_status",
    "logseq_status", "logseq_search", "logseq_read_page", "logseq_recent_journals",
    "logseq_list_pages", "logseq_get_backlinks", "logseq_list_tags", "logseq_list_properties",
    "logseq_list_tasks", "logseq_append_to_journal", "logseq_create_or_append_page",
    "logseq_create_page", "logseq_update_page", "logseq_delete_page", "logseq_insert_blocks",
    "logseq_update_block", "logseq_delete_block", "logseq_move_blocks", "logseq_create_task",
    "logseq_set_block_property", "logseq_delete_block_property",
    "logseq_batch_set_block_properties", "logseq_batch_delete_block_properties",
    "logseq_create_tag", "logseq_update_tag", "logseq_delete_tag", "logseq_create_property",
    "logseq_update_property", "logseq_delete_property", "gdrive_status", "gdrive_search",
    "gdrive_list_folder", "gdrive_get_metadata", "gdrive_read_file",
}


class PublicServerTests(unittest.TestCase):
    def setUp(self):
        self.tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
        self.tools = {n.name: n for n in self.tree.body
                      if isinstance(n, ast.FunctionDef) and n.decorator_list}

    def load_tool(self, name, domain):
        node = self.tools[name]
        node.decorator_list = []
        module = ast.Module(body=[node], type_ignores=[])
        scope = {"Any": Any, "_estate": lambda: domain, "_tax": lambda: domain}
        exec(compile(module, str(SOURCE), "exec"), scope)
        return scope[name]

    def test_legacy_tool_identifiers_preserved(self):
        self.assertEqual(set(self.tools), PUBLIC_TOOLS)
        self.assertEqual(len(self.tools), 60)
        self.assertTrue(all(ast.get_docstring(node) for node in self.tools.values()))

    def test_public_defaults_are_generic_not_private_identities(self):
        allowed = {"", "B", "today", "all", "append", "last-child", "todo",
                   "default", "db.cardinality/one", "root"}
        for node in self.tools.values():
            for default in node.args.defaults:
                if isinstance(default, ast.Constant) and isinstance(default.value, str):
                    self.assertIn(default.value, allowed, node.name)
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                self.assertFalse(re.search(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", node.value))

    def test_bequest_defaults_are_resolved_by_private_domain(self):
        domain = SimpleNamespace(estate_propose_bequest=Mock(return_value={"pending": True}))
        tool = self.load_tool("estate_propose_bequest", domain)
        self.assertEqual(inspect.signature(tool).parameters["primary_recipient"].default, "")
        self.assertEqual(inspect.signature(tool).parameters["contingent_recipient"].default, "")
        self.assertEqual(tool("test object"), {"pending": True})
        domain.estate_propose_bequest.assert_called_once_with("test object", "", "", "")
        tool("test object", "configured-primary", "configured-contingent", "explicit note")
        domain.estate_propose_bequest.assert_called_with(
            "test object", "configured-primary", "configured-contingent", "explicit note")

    def test_living_will_resolution_is_delegated_without_name_guessing(self):
        domain = SimpleNamespace(estate_propose_living_will_update=Mock(return_value={"pending": True}))
        tool = self.load_tool("estate_propose_living_will_update", domain)
        self.assertEqual(tool("configured-subject", pain_and_comfort_care="explicit choice"),
                         {"pending": True})
        domain.estate_propose_living_will_update.assert_called_once_with(
            "configured-subject", "", "explicit choice", "", "", "")

    def test_fiduciary_and_tax_result_contracts_preserved(self):
        domain = SimpleNamespace(estate_propose_change=Mock(return_value={}))
        self.load_tool("estate_propose_fiduciary_update", domain)(successor_executor="configured-person")
        args = domain.estate_propose_change.call_args.kwargs
        self.assertEqual(args["section"], "guardians_and_fiduciaries")
        self.assertEqual(args["proposed_changes"], {"successor_executor": "configured-person"})
        tax = SimpleNamespace(update_amendment_status=Mock(return_value=True))
        result = self.load_tool("tax_update_amendment_status", tax)("amendment-id", "completed")
        self.assertEqual(result, {"ok": True, "amend_id": "amendment-id", "status": "completed"})

    def test_real_server_import_and_http_startup_without_private_data(self):
        root = SOURCE.parent / "tests" / (".journal-import-" + uuid.uuid4().hex)
        root.mkdir(mode=0o700)
        self.addCleanup(shutil.rmtree, root)
        # A fresh interpreter prevents cached domains from hiding import-time
        # defaults. Isolated HOME/environment and socket guards prohibit access
        # to live credentials, data or services.
        environment = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(root / "empty-home"),
            "DATA_DIR": str(root / "empty-data"),
            "LOGSEQ_GRAPH_ID": "offline-test-graph",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        script = textwrap.dedent("""
            import os
            import secrets
            from unittest.mock import patch

            def no_network(*args, **kwargs):
                raise AssertionError("network_disabled")

            try:
                with patch("socket.socket.connect", no_network), \\
                     patch("socket.socket.connect_ex", no_network), \\
                     patch("socket.create_connection", no_network):
                    import server
                    from journaling.service import create_app
                    from journaling.validation import JournalError
                    from starlette.testclient import TestClient
                    assert not (server.DATA_DIR / "private").exists()
                    try:
                        create_app(server.mcp, server._mod_logseq, server.DATA_DIR)
                    except JournalError as exc:
                        assert exc.code == "operator_token_not_configured"
                    else:
                        raise AssertionError("missing_operator_token_accepted")
                    operator = secrets.token_urlsafe(32)
                    os.environ["MCP_AUTH_TOKEN"] = operator
                    app = create_app(server.mcp, server._mod_logseq, server.DATA_DIR)
                    with TestClient(app, base_url="http://localhost:8086") as client:
                        live = client.get("/healthz")
                        assert live.status_code == 200
                        assert live.json() == {"status": "alive"}
                        assert client.get("/journal/v1/admin/health").status_code == 401
                        health = client.get("/journal/v1/admin/health", headers={
                            "Authorization": "Bearer " + operator,
                        })
                        assert health.status_code == 200
                        assert health.json()["worker"]["alive"]
                        result = server.tax_get_section()
                        assert isinstance(result, str) and "not configured" in result.lower()
                    assert not (server.DATA_DIR / "private").exists()
                print("offline_startup_ok")
            except ModuleNotFoundError as exc:
                print("missing_dependency:" + str(exc.name))
                raise SystemExit(2)
            except Exception as exc:
                print("startup_failure:" + type(exc).__name__)
                raise SystemExit(3)
        """)
        result = subprocess.run(
            [sys.executable, "-c", script], cwd=SOURCE.parent, env=environment,
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout.strip())
        self.assertIn("offline_startup_ok", result.stdout)


if __name__ == "__main__":
    unittest.main()
