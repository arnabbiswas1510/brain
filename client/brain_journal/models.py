from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .errors import ValidationError


def note_id(source: str, session_id: str, user_id: str) -> str:
    value = json.dumps([source, session_id, user_id], separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:32]


def question_date(timestamp: str, timezone: str) -> str:
    try:
        dt = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        if dt.tzinfo is None or dt.utcoffset() is None:
            raise ValueError
        return dt.astimezone(ZoneInfo(timezone)).date().isoformat()
    except (ValueError, TypeError, AttributeError, ZoneInfoNotFoundError) as exc:
        raise ValidationError("source_timestamp_missing_or_invalid") from exc


@dataclass(frozen=True)
class Conversation:
    source: str
    session_id: str
    user_id: str
    timestamp: str
    project: str | None
    question: str
    answers: tuple[str, ...]
    complete: bool
    interrupted: bool = False

    @property
    def id(self) -> str:
        return note_id(self.source, self.session_id, self.user_id)


def _single_line(value: object, max_len: int) -> str:
    if (not isinstance(value, str) or not value.strip() or value != value.strip()
            or len(value) > max_len or any(ord(c) < 32 or ord(c) == 127 for c in value)
            or "\u2028" in value or "\u2029" in value):
        raise ValidationError("summary_invalid_line")
    # Blocks cannot smuggle properties, owned markers or native tag syntax.
    if re.search(r"\[brain-journal:|::|(?:^|\s)#[\w/-]+|#\[\[", value, re.I):
        raise ValidationError("summary_markup_not_allowed")
    return value


def validate_summary(value: object, approved_tags: dict[str, str]) -> dict:
    if not isinstance(value, dict) or set(value) != {"title", "lines", "tags"}:
        raise ValidationError("summary_invalid_shape")
    title = _single_line(value["title"], 120)
    lines, tags = value["lines"], value["tags"]
    if not isinstance(lines, list) or not 2 <= len(lines) <= 8:
        raise ValidationError("summary_requires_2_to_8_lines")
    lines = [_single_line(line, 240) for line in lines]
    if (not isinstance(tags, list) or not tags or len(tags) > min(3, len(approved_tags))
            or any(not isinstance(tag, str) or tag not in approved_tags for tag in tags)
            or len(tags) != len(set(tags))):
        raise ValidationError("summary_unapproved_or_duplicate_tags")
    return {"title": title, "lines": lines, "tags": list(tags)}


def summary_schema(tags: dict[str, str]) -> dict:
    return {
        "type": "object", "additionalProperties": False,
        "properties": {
            "title": {"type": "string", "minLength": 1, "maxLength": 120},
            "lines": {"type": "array", "minItems": 2, "maxItems": 8,
                      "items": {"type": "string", "minLength": 1, "maxLength": 240}},
            "tags": {"type": "array", "minItems": 1, "maxItems": min(3, len(tags)),
                     "items": {"type": "string", "enum": list(tags)}},
        },
        "required": ["title", "lines", "tags"],
    }
