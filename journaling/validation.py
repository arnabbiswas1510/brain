"""Strict wire contracts. A summary is not proof of transcript consent or truth.

Clients must check original conversation consent, project scope and sensitive-topic
explicitness before submitting. The server never requests or retains transcripts.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

MAX_BODY = 16 * 1024
TAGS = {
    "tech": "Personal technology learning, software ideas and completed technical work.",
    "lifestyle": "Explicit personal routines, practical plans and everyday experiences.",
    "spirituality": "Explicitly discussed spiritual practices or ideas; never infer beliefs.",
    "health": "Explicit health topics; never infer diagnoses or medical conditions.",
}
SOURCES = {"copilot", "claude"}
NOTE_ID = re.compile(r"[a-f0-9]{32}")
ALIAS = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
SECRET_PATTERNS = (
    re.compile(r"-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----", re.S),
    re.compile(r"\b(?:sk-(?:proj-)?[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9]{12,}|"
               r"github_pat_[A-Za-z0-9_]{12,}|AKIA[A-Z0-9]{16}|xox[baprs]-[A-Za-z0-9-]{12,})\b"),
    re.compile(r"(?i)\b(?:api[_ -]?key|secret|password|passwd|access[_ -]?token|"
               r"refresh[_ -]?token|authorization|client[_ -]?secret|supabase[_ -]?key)"
               r"\s*[=:]\s*[\"']?[^\s\"']{4,}"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]{8,}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b"),
    re.compile(r"https?://[^/\s:@]+:[^/\s@]+@", re.I),
)
CONFIDENTIAL = re.compile(
    r"\b(?:confidential|proprietary|internal[- ]only|trade secret|"
    r"customer (?:data|records)|patient (?:data|records)|do not (?:share|disclose))\b", re.I
)


class JournalError(Exception):
    """Only fixed internal codes may cross the service boundary."""

    def __init__(self, code: str, status: int = 400):
        self.code, self.status = code, status
        super().__init__(code)


def canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def strict_json(raw: bytes) -> dict:
    if len(raw) > MAX_BODY:
        raise JournalError("request_too_large", 413)

    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError
            result[key] = value
        return result

    def reject_constant(_):
        raise ValueError

    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs, parse_constant=reject_constant)
        if not isinstance(value, dict):
            raise ValueError
        stack = [(value, 0)]
        while stack:
            item, depth = stack.pop()
            if depth > 12:
                raise ValueError
            if isinstance(item, dict):
                stack.extend((child, depth + 1) for child in item.values())
            elif isinstance(item, list):
                stack.extend((child, depth + 1) for child in item)
        canonical(value).encode("utf-8")
        return value
    except (ValueError, UnicodeError, RecursionError):
        raise JournalError("invalid_json") from None


def shape(value: object, keys: set[str]) -> None:
    if not isinstance(value, dict) or set(value) != keys:
        raise JournalError("invalid_shape")


def text(value: object, limit: int) -> str:
    if (not isinstance(value, str) or not value or value != value.strip() or len(value) > limit
            or any(ord(c) < 32 or ord(c) == 127 or 0xD800 <= ord(c) <= 0xDFFF for c in value)
            or any(c in value for c in ("\u2028", "\u2029"))):
        raise JournalError("invalid_text")
    return value


def private_text(value: str) -> None:
    if CONFIDENTIAL.search(value) or any(pattern.search(value) for pattern in SECRET_PATTERNS):
        raise JournalError("privacy_rejected")


def note_identity(source: str, session_id: str, user_id: str) -> str:
    value = json.dumps([source, session_id, user_id], separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:32]


def enrollment(value: dict) -> tuple[str, dict]:
    shape(value, {"label", "projects", "sources", "tags"})
    label = text(value["label"], 80)
    private_text(label)
    for key, limit in (("projects", 100), ("sources", 2), ("tags", 4)):
        items = value[key]
        if (not isinstance(items, list) or not 1 <= len(items) <= limit
                or any(not isinstance(i, str) for i in items) or len(items) != len(set(items))):
            raise JournalError("invalid_scope")
        for item in items:
            private_text(text(item, 64))
    if (any(not ALIAS.fullmatch(i) for i in value["projects"])
            or not set(value["sources"]) <= SOURCES or not set(value["tags"]) <= TAGS.keys()):
        raise JournalError("invalid_scope")
    policy = {"version": 1, "projects": value["projects"], "sources": value["sources"],
              "tags": {tag: TAGS[tag] for tag in value["tags"]}}
    return label, policy


def envelope(value: dict, policy: dict) -> dict:
    shape(value, {"schema_version", "note_id", "source", "session_id", "user_id", "timestamp",
                  "timezone", "journal_date", "project_ref", "policy_version", "summary"})
    for field in ("schema_version", "policy_version"):
        if type(value[field]) is not int or value[field] != 1:
            raise JournalError("unsupported_version")
    for field, limit in (("note_id", 32), ("source", 16), ("session_id", 256), ("user_id", 256),
                         ("timestamp", 64), ("timezone", 64), ("journal_date", 10), ("project_ref", 64)):
        private_text(text(value[field], limit))
    if value["source"] not in policy["sources"] or value["project_ref"] not in policy["projects"]:
        raise JournalError("scope_denied", 403)
    if not NOTE_ID.fullmatch(value["note_id"]) or value["note_id"] != note_identity(
        value["source"], value["session_id"], value["user_id"]
    ):
        raise JournalError("invalid_note_id")
    try:
        stamp = datetime.fromisoformat(value["timestamp"].replace("Z", "+00:00"))
        if stamp.tzinfo is None or stamp.utcoffset() is None:
            raise ValueError
        day = stamp.astimezone(ZoneInfo(value["timezone"])).date().isoformat()
        if value["journal_date"] != day:
            raise ValueError
    except (ValueError, OverflowError, ZoneInfoNotFoundError):
        raise JournalError("invalid_journal_date") from None
    summary = value["summary"]
    shape(summary, {"title", "lines", "tags"})
    text(summary["title"], 120)
    if not isinstance(summary["lines"], list) or not 2 <= len(summary["lines"]) <= 8:
        raise JournalError("invalid_summary_lines")
    for line in [summary["title"], *summary["lines"]]:
        text(line, 240)
        private_text(line)
        if re.search(r"\[brain-journal:|::|(?:^|\s)#[\w/-]+|#\[\[", line, re.I):
            raise JournalError("summary_markup_rejected")
    tags = summary["tags"]
    if (not isinstance(tags, list) or not 1 <= len(tags) <= 3
            or any(not isinstance(tag, str) or tag not in policy["tags"] for tag in tags)
            or len(tags) != len(set(tags))):
        raise JournalError("scope_denied", 403)
    try:
        if len(canonical(value).encode("utf-8")) > MAX_BODY:
            raise JournalError("request_too_large", 413)
    except (ValueError, UnicodeError, RecursionError):
        raise JournalError("invalid_json") from None
    return value
