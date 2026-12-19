from __future__ import annotations

import json
import re
from pathlib import Path

from . import __version__
from .config import Config
from .errors import ConfigError, ProtocolError, RemoteError
from .http import HTTP, decode_json, transport

PROTOCOL_VERSION = "2025-03-26"
READ_TOOLS = {"logseq_read_page", "logseq_search", "logseq_list_tags", "logseq_status"}
WRITE_TOOLS = {"logseq_append_to_journal", "logseq_set_block_property",
               "logseq_batch_set_block_properties"}
SETUP_TOOLS = {"logseq_create_tag"}
UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"


def load_endpoint(path: Path, name: str) -> tuple[str, dict[str, str]]:
    try:
        cfg = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        raise ConfigError("mcp_config_unreadable_or_invalid") from None
    try:
        server = cfg["mcpServers"][name]
        url, kind = server["url"], server["type"]
        headers = server.get("headers", {})
    except (KeyError, TypeError):
        raise ConfigError("mcp_server_config_missing") from None
    if kind != "http" or not isinstance(url, str):
        raise ConfigError("mcp_requires_http_server")
    if not isinstance(headers, dict) or any(
        not isinstance(k, str) or not isinstance(v, str) or "\n" in k + v or "\r" in k + v
        for k, v in headers.items()
    ):
        raise ConfigError("mcp_headers_invalid")
    if any(k.lower() in {"host", "content-type", "accept", "mcp-session-id", "mcp-protocol-version"}
           for k in headers):
        raise ConfigError("mcp_reserved_header_override")
    return url, headers


class MCP:
    def __init__(self, cfg: Config, *, allow_write: bool = False, allow_setup: bool = False,
                 http: HTTP | None = None):
        url, self.credentials = load_endpoint(cfg.mcp_config, cfg.mcp_server)
        self.http = http or transport(url, cfg.timeout, cfg.http_transport)
        self.allow_write = allow_write
        self.allow_setup = allow_setup
        self.session = None
        self.sequence = 0
        self.initialized = False
        self.available: set[str] = set()

    def _rpc(self, method: str, params: dict | None = None, *, notification=False):
        self.sequence += 1
        payload: dict = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        if not notification:
            payload["id"] = self.sequence
        headers = {
            **self.credentials, "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": PROTOCOL_VERSION,
        }
        if self.session:
            headers["Mcp-Session-Id"] = self.session
        body, response_headers, status = self.http.post(payload, headers)
        lowered = {k.lower(): v for k, v in response_headers.items()}
        session = lowered.get("mcp-session-id")
        if session:
            if self.session and self.session != session:
                raise ProtocolError("mcp_session_changed")
            if not re.fullmatch(r"[\x21-\x7e]{1,512}", session):
                raise ProtocolError("mcp_session_invalid")
            self.session = session
        if notification:
            if status not in (200, 202, 204):
                raise ProtocolError("mcp_notification_rejected")
            return None
        if "text/event-stream" in lowered.get("content-type", ""):
            try:
                text = body.decode("utf-8").replace("\r\n", "\n")
            except UnicodeError:
                raise ProtocolError("mcp_sse_encoding_invalid") from None
            matches = []
            for event in text.split("\n\n"):
                data = "\n".join(line[5:].lstrip(" ") for line in event.splitlines()
                                 if line.startswith("data:"))
                if not data:
                    continue
                message = decode_json(data.encode("utf-8"))
                if message.get("id") == self.sequence:
                    matches.append(message)
            if len(matches) != 1:
                raise ProtocolError("mcp_sse_missing_or_duplicate_response")
            message = matches[0]
        else:
            message = decode_json(body)
        if message.get("jsonrpc") != "2.0" or message.get("id") != self.sequence:
            raise ProtocolError("mcp_response_id_mismatch")
        if "error" in message:
            raise RemoteError("mcp_rpc_error")
        if "result" not in message or not isinstance(message["result"], dict):
            raise ProtocolError("mcp_result_invalid")
        return message["result"]

    def connect(self):
        if self.initialized:
            return
        result = self._rpc("initialize", {
            "protocolVersion": PROTOCOL_VERSION, "capabilities": {},
            "clientInfo": {"name": "brain-journal", "version": __version__},
        })
        if result.get("protocolVersion") != PROTOCOL_VERSION:
            raise ProtocolError("mcp_protocol_version_mismatch")
        self._rpc("notifications/initialized", notification=True)
        cursor = None
        seen = set()
        for _ in range(100):
            result = self._rpc("tools/list", {"cursor": cursor} if cursor else {})
            tools = result.get("tools")
            if not isinstance(tools, list):
                raise ProtocolError("mcp_tools_list_invalid")
            for tool in tools:
                if not isinstance(tool, dict) or not isinstance(tool.get("name"), str):
                    raise ProtocolError("mcp_tool_descriptor_invalid")
                self.available.add(tool["name"])
            cursor = result.get("nextCursor")
            if not cursor:
                self.initialized = True
                return
            if not isinstance(cursor, str) or cursor in seen:
                raise ProtocolError("mcp_tools_pagination_invalid")
            seen.add(cursor)
        raise ProtocolError("mcp_tools_pagination_limit")

    def call(self, name: str, arguments: dict) -> str:
        allowed = READ_TOOLS | (WRITE_TOOLS if self.allow_write else set())
        allowed |= SETUP_TOOLS if self.allow_setup else set()
        if name not in allowed:
            raise ConfigError("mcp_tool_not_allowed")
        self.connect()
        if name not in self.available:
            raise ConfigError("mcp_required_tool_missing")
        result = self._rpc("tools/call", {"name": name, "arguments": arguments})
        if result.get("isError") is True:
            raise RemoteError("mcp_tool_reported_error")
        structured = result.get("structuredContent")
        if isinstance(structured, dict) and isinstance(structured.get("result"), str):
            return structured["result"]
        content = result.get("content")
        if not isinstance(content, list):
            raise ProtocolError("mcp_tool_content_missing")
        texts = [part["text"] for part in content if isinstance(part, dict)
                 and part.get("type") == "text" and isinstance(part.get("text"), str)]
        if len(texts) != 1:
            raise ProtocolError("mcp_tool_content_invalid")
        # isError:false is NOT a success contract. Every caller must parse this text.
        return texts[0]


def native_journal(text: str, date: str) -> str:
    if re.match(r"Logseq page or journal `[^`]+` not found\.", text):
        raise RemoteError("blocked_missing_journal")
    match = re.search(rf"^\*UUID: `({UUID})` \| Journal: {re.escape(date)} \| Updated: [^\n]+\*$",
                      text, re.M)
    canonical = f"00000001-{date[:4]}-{date[5:7]}{date[8:10]}-0000-000000000000"
    if match:
        if match.group(1).lower() != canonical:
            raise ProtocolError("blocked_journal_date_uuid_mismatch")
        return canonical
    live = re.search(rf"^UUID: `({UUID})` \| \*Live from logseq-sync\*\s*$", text, re.M)
    if live and live.group(1).lower() == canonical:
        return canonical
    raise ProtocolError("blocked_not_verified_native_journal")


def parse_tags(text: str, title: str) -> str | None:
    if text.strip() == f"No tags found matching `{title}`.":
        return None
    if not re.match(r"^# Logseq Tags \(\d+ of \d+\)\n", text):
        raise ProtocolError("mcp_tag_list_unrecognized")
    matches = re.findall(rf"^- \*\*#{re.escape(title)}\*\* `\[uuid:({UUID})\]` \(`[^`\n]+`\)\s*$",
                         text, re.M)
    if len(matches) != 1:
        raise ProtocolError("mcp_tag_missing_or_ambiguous")
    return matches[0].lower()
