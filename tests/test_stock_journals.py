import ast
import base64
import importlib.util
import json
import os
import sqlite3
import sys
import tempfile
import types
import unittest
import urllib.error
from datetime import datetime as RealDatetime, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("stock_journal_adapter", ROOT / "domains/logseq.py")
logseq = importlib.util.module_from_spec(SPEC)
with tempfile.TemporaryDirectory() as path:
    with patch.dict(sys.modules, {"config": types.SimpleNamespace(DATA_DIR=Path(path))}):
        SPEC.loader.exec_module(logseq)

PAGE = "00000001-2026-0907-0000-000000000000"


class API:
    def __init__(self, status=None):
        self.calls = []
        self.status = status

    def request(self, method, path, body=None):
        self.calls.append((method, path, body))
        if self.status:
            error = urllib.error.HTTPError("https://fixture.invalid", self.status, "fixture", {}, None)
            raise RuntimeError("fixture") from error
        if method == "GET":
            return {"uuid": PAGE, "title": "Sep 7th, 2026"}
        return {"blocks": []}

    def encrypt_block_trees(self, trees):
        return [{"title": "encrypted-fixture"} for _ in trees]


class StockJournalTests(unittest.TestCase):
    def setUp(self):
        logseq._LIVE_PAGES_BY_NAME.clear()
        logseq._LIVE_DIRTY_PAGE_UUIDS.clear()

    def test_exact_native_uuid_read_only(self):
        api = API()
        self.assertEqual(logseq._existing_native_journal(api, "2026-09-07"),
                         (PAGE, "Sep 7th, 2026", "2026-09-07"))
        self.assertEqual(api.calls, [("GET", "/pages/" + PAGE, None)])

    def test_only_404_is_missing(self):
        self.assertIsNone(logseq._existing_native_journal(API(404), "2026-09-07"))
        for status in (401, 403, 429, 500, 503):
            with self.subTest(status=status), self.assertRaises(RuntimeError):
                logseq._existing_native_journal(API(status), "2026-09-07")

    def test_invalid_date_never_calls_api(self):
        for value in ("2026-02-30", "2026-9-7", "0999-01-01", "../pages", "", None):
            api = API()
            with self.subTest(value=value), self.assertRaises(ValueError):
                logseq._existing_native_journal(api, value)
            self.assertEqual(api.calls, [])

    def test_today_uses_user_timezone_not_server_date(self):
        class Clock(RealDatetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 9, 8, 2, tzinfo=timezone.utc).astimezone(tz)
        api = API()
        with patch.object(logseq, "datetime", Clock), patch.object(logseq, "LOGSEQ_TIMEZONE", "America/New_York"):
            self.assertEqual(logseq._existing_native_journal(api, "today")[2], "2026-09-07")

    def test_missing_journal_is_explicit_nonwrite(self):
        api = API(404)
        with patch.object(logseq, "_get_index", return_value=object()), \
                patch.object(logseq, "_LogseqApiClient", return_value=api):
            result = logseq.logseq_append_to_journal(date="2026-09-07", blocks=[{"title": "Private text"}])
        self.assertTrue(result.startswith("Journal page for `2026-09-07` does not exist yet"))
        self.assertEqual(api.calls, [("GET", "/pages/" + PAGE, None)])

    def test_append_retains_encryption_and_existing_native_target(self):
        api = API()
        with patch.object(logseq, "_get_index", return_value=object()), \
                patch.object(logseq, "_LogseqApiClient", return_value=api):
            result = logseq.logseq_append_to_journal(date="2026-09-07", blocks=[{"title": "Private text"}])
        self.assertTrue(result.startswith("Appended"))
        self.assertEqual(api.calls, [
            ("GET", "/pages/" + PAGE, None),
            ("POST", "/blocks/" + PAGE + "/children",
             {"position": "append", "blocks": [{"title": "encrypted-fixture"}]}),
        ])

    def test_date_read_never_resolves_ordinary_page_by_title_or_stale_cache(self):
        logseq._LIVE_PAGES_BY_NAME["2026-09-07"] = ("ordinary-page", "Sep 7th, 2026")
        self.assertEqual(logseq._resolve_page_uuid(object(), API(404), "2026-09-07"),
                         (None, "2026-09-07"))
        self.assertEqual(logseq._resolve_page_uuid(object(), API(), "20260907"),
                         (PAGE, "Sep 7th, 2026"))

    def test_wrong_uuid_cannot_authorize_write(self):
        class Wrong(API):
            def request(self, *args, **kwargs):
                return {"uuid": "ordinary-page", "title": "Sep 7th, 2026"}
        with self.assertRaises(RuntimeError):
            logseq._existing_native_journal(Wrong(), "2026-09-07")

    def test_writes_never_fail_over_after_uncertain_transport(self):
        idx = types.SimpleNamespace(meta={"graph_id": "fixture"}, e2ee_enabled=False,
                                    aes_key=None, aesgcm=None)
        for method, expected in (("GET", 2), ("POST", 1), ("PUT", 1)):
            with self.subTest(method=method), \
                    patch.object(logseq, "_build_auth_token", return_value="fixture"), \
                    patch.object(logseq, "LOGSEQ_SYNC_URLS", ["https://first.invalid", "https://second.invalid"]), \
                    patch.object(logseq.urllib.request, "urlopen",
                                 side_effect=urllib.error.URLError("fixture")) as call:
                with self.assertRaises(RuntimeError):
                    logseq._LogseqApiClient(idx).request(method, "/pages/fixture")
                self.assertEqual(call.call_count, expected)

    def test_custom_tool_not_registered(self):
        tree = ast.parse((ROOT / "server.py").read_text())
        self.assertNotIn("logseq_ensure_journal", [
            node.name for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)
        ])

    def test_missing_snapshot_identity_never_selects_a_builtin_person(self):
        with tempfile.TemporaryDirectory() as path:
            database = Path(path) / "index.sqlite"
            with sqlite3.connect(database) as connection:
                connection.executescript(
                    "CREATE TABLE graphs (graph_id, graph_name, user_id, schema_version, graph_e2ee, updated_at);"
                    "CREATE TABLE users (id, username, email);"
                    "INSERT INTO graphs VALUES ('graph', 'Example', 'user', 1, 0, 1);")
            with patch.object(logseq, "_get_passphrase_or_raw_key", return_value=(None, None)), \
                    patch.dict(os.environ, {}, clear=True):
                _, metadata = logseq._unwrap_graph_aes_key(database, "graph")
            self.assertEqual(metadata["username"], "")
            self.assertEqual(metadata["email"], "")
            self.assertEqual(metadata["user_id"], "user")

    def test_self_hosted_identity_fields_use_explicit_private_configuration(self):
        with patch.object(logseq, "LOGSEQ_API_TOKEN", ""), patch.dict(
                os.environ, {"LOGSEQ_API_USERNAME": "fixture-user",
                             "LOGSEQ_API_EMAIL": "fixture@example.invalid"}, clear=True):
            token = logseq._build_auth_token({"user_id": "fixture"})
        payload = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        self.assertEqual(claims["cognito:username"], "fixture-user")
        self.assertEqual(claims["email"], "fixture@example.invalid")


if __name__ == "__main__":
    unittest.main()
