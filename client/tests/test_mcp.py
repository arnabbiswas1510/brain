import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace

from brain_journal.config import Config
from brain_journal.errors import ConfigError, RemoteError
from brain_journal.http import CurlHTTP, HTTP
from brain_journal.mcp import MCP


class FakeHTTP:
    def __init__(self, sse=False, *, tools=("logseq_read_page",)):
        self.calls = []
        self.sse = sse
        self.tools = tools

    def post(self, payload, headers):
        self.calls.append((payload, headers))
        if "id" not in payload:
            return b"", {}, 202
        if payload["method"] == "initialize":
            result = {"protocolVersion": "2025-03-26"}
        elif payload["method"] == "tools/list":
            result = {"tools": [{"name": name} for name in self.tools]}
        else:
            result = {"isError": False, "structuredContent": {"result": "No page found"}}
        body = json.dumps({"jsonrpc": "2.0", "id": payload["id"], "result": result})
        if self.sse:
            body = ": keepalive\n\nevent: message\ndata: " + body + "\n\n"
        return body.encode(), {
            "Content-Type": "text/event-stream" if self.sse else "application/json",
            "Mcp-Session-Id": "test-session",
        }, 200


class MCPTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        config_path = Path(self.tmp.name) / "mcp.json"
        config_path.write_text(json.dumps({"mcpServers": {"brain": {
            "type": "http", "url": "https://example.invalid/mcp",
        }}}))
        self.cfg = Config(mcp_config=config_path)

    def test_json_and_sse_initialize_session(self):
        for sse in (False, True):
            http = FakeHTTP(sse)
            client = MCP(self.cfg, http=http)
            self.assertEqual(client.call("logseq_read_page", {"page_or_journal": "2026-12-14"}),
                             "No page found")
            self.assertEqual(http.calls[1][1]["Mcp-Session-Id"], "test-session")
            self.assertEqual(http.calls[-1][0]["method"], "tools/call")

    def test_tools_cannot_replace_or_delete_journals(self):
        client = MCP(self.cfg, allow_write=True, http=FakeHTTP())
        for tool in ("logseq_delete_page", "logseq_update_page", "logseq_update_block",
                     "logseq_move_blocks", "logseq_create_page"):
            with self.assertRaises(ConfigError):
                client.call(tool, {})

    def test_only_explicit_write_permission(self):
        client = MCP(self.cfg, http=FakeHTTP())
        with self.assertRaises(ConfigError):
            client.call("logseq_append_to_journal", {})

    def test_advertised_retired_creation_is_forbidden_even_with_write_and_setup_permission(self):
        http = FakeHTTP(tools=("logseq_read_page", "logseq_ensure_journal"))
        client = MCP(self.cfg, allow_write=True, allow_setup=True, http=http)
        client.connect()
        self.assertIn("logseq_ensure_journal", client.available)
        count = len(http.calls)
        with self.assertRaisesRegex(ConfigError, "mcp_tool_not_allowed"):
            client.call("logseq_ensure_journal", {"date": "2026-12-14"})
        self.assertEqual(len(http.calls), count)

    def test_transport_requires_https(self):
        for url in ("http://example.invalid/mcp", "https://user:pass@example.invalid/mcp"):
            with self.assertRaises(ConfigError):
                HTTP(url, 10)

    @patch("brain_journal.http.shutil.which", return_value="/usr/bin/curl")
    @patch("brain_journal.http.subprocess.run")
    def test_curl_sends_credentials_and_content_only_on_stdin(self, run, which):
        run.return_value = SimpleNamespace(returncode=0, stdout=(
            b"HTTP/1.1 200 Connection established\r\n\r\n"
            b"HTTP/2 200\r\nContent-Type: application/json\r\n\r\n{}"))
        client = CurlHTTP("https://example.invalid/mcp", 10)
        body, headers, status = client.post({"content": "private test text"}, {"Authorization": "Bearer fixture"})
        self.assertEqual((body, status), (b"{}", 200))
        self.assertEqual(headers["content-type"], "application/json")
        args = " ".join(run.call_args.args[0])
        self.assertNotIn("private test text", args)
        self.assertNotIn("Bearer fixture", args)
        self.assertNotIn("--insecure", args)
        self.assertIn(b"private test text", run.call_args.kwargs["input"])

    @patch("brain_journal.http.shutil.which", return_value="/usr/bin/curl")
    @patch("brain_journal.http.subprocess.run")
    def test_curl_does_not_follow_redirect_or_retry(self, run, which):
        run.return_value = SimpleNamespace(returncode=0, stdout=(
            b"HTTP/2 302\r\nLocation: https://untrusted.invalid/\r\n\r\n"))
        with self.assertRaises(RemoteError):
            CurlHTTP("https://example.invalid/mcp", 10).post({}, {})
        self.assertEqual(run.call_count, 1)
        self.assertNotIn("--location", run.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
