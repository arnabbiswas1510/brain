from __future__ import annotations

import json
import hashlib
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from .models import Conversation

MAX_EVENT_BYTES = 4 * 1024 * 1024
WRAPPERS = (
    "current_datetime", "system_reminder", "system-reminder", "skill-context",
    "environment_context", "ide_context", "available_skills",
    "system_notification", "brain-journal-instruction",
)


def clean_user(text: str, *, preserve_whitespace: bool = False) -> str:
    for tag in WRAPPERS:
        # Remove known UI-injected wrappers only; unknown XML remains untrusted user text.
        text = re.sub(rf"<{tag}\b[^>]*>.*?</{tag}>", "", text, flags=re.S | re.I)
        text = re.sub(rf"<{tag}\b[^>]*>.*$", "", text, flags=re.S | re.I)
    return text if preserve_whitespace else text.strip()


@dataclass
class Scan:
    conversations: list[Conversation] = field(default_factory=list)
    counts: Counter = field(default_factory=Counter)

    def merge(self, other: "Scan") -> None:
        self.conversations.extend(other.conversations)
        self.counts.update(other.counts)


def _rows(path: Path, scan: Scan):
    try:
        with path.open("rb") as stream:
            while True:
                raw = stream.readline(MAX_EVENT_BYTES + 1)
                if not raw:
                    break
                if len(raw) > MAX_EVENT_BYTES:
                    while raw and not raw.endswith(b"\n"):
                        raw = stream.readline(MAX_EVENT_BYTES + 1)
                    scan.counts["error_event_too_large"] += 1
                    continue
                # A writer may currently be halfway through its last JSONL record.
                if not raw.endswith(b"\n"):
                    scan.counts["deferred_partial_line"] += 1
                    break
                try:
                    row = json.loads(raw)
                except (ValueError, UnicodeError):
                    scan.counts["error_invalid_json"] += 1
                    continue
                if not isinstance(row, dict):
                    scan.counts["error_event_not_object"] += 1
                    continue
                scan.counts["events_seen"] += 1
                yield row
    except OSError:
        scan.counts["error_transcript_unreadable"] += 1


def parse_copilot(path: Path, *, stopped: bool = False,
                  preserve_user_whitespace: bool = False, original_answer_only: bool = False) -> Scan:
    scan = Scan()
    session, project = None, None
    current: dict | None = None
    seen = set()
    turn_id = None
    candidates: list[str] = []
    delegated = set()
    # This IDE stores child-agent prompts in its parent's event file. Match
    # explicit delegation payloads, not parentAgentTaskId (humans have that too).
    provenance = Scan()
    for row in _rows(path, provenance):
        data = row.get("data")
        if not isinstance(data, dict):
            continue
        requests = []
        if row.get("type") == "tool.execution_start":
            requests.append({"name": data.get("toolName"), "arguments": data.get("arguments")})
        elif row.get("type") == "assistant.message":
            requests = data.get("toolRequests") or []
        for request in requests if isinstance(requests, list) else []:
            if not isinstance(request, dict):
                continue
            name = request.get("name", "").split(".")[-1]
            args = request.get("arguments", {})
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except ValueError:
                    continue
            if not isinstance(args, dict):
                continue
            text = args.get("prompt") if name == "task" else args.get("message") if name == "write_agent" else None
            if isinstance(text, str) and text.strip():
                delegated.add(hashlib.sha256(text.strip().encode()).digest())

    def finish(interrupted: bool = False) -> None:
        nonlocal current, candidates
        if current:
            scan.conversations.append(Conversation(
                "copilot", session or "", current["id"], current["timestamp"], project,
                current["question"], tuple(current["answers"]), current["complete"],
                interrupted or (current["complete"] and not current["answers"]),
            ))
        current, candidates = None, []

    for row in _rows(path, scan):
        kind, data = row.get("type"), row.get("data")
        if not isinstance(kind, str) or not isinstance(data, dict):
            scan.counts["error_copilot_event_shape"] += 1
            continue
        eid = row.get("id")
        if isinstance(eid, str) and eid in seen:
            scan.counts["duplicate_events"] += 1
            continue
        if isinstance(eid, str):
            seen.add(eid)
        if kind == "session.start":
            value = data.get("sessionId")
            ctx = data.get("context", {})
            if not isinstance(value, str) or not value or not isinstance(ctx, dict):
                scan.counts["error_session_start_shape"] += 1
                continue
            if session and value != session:
                scan.counts["error_mixed_sessions"] += 1
                finish(True)
            session = value
            project = ctx.get("gitRoot") or ctx.get("cwd")
            if not isinstance(project, str):
                project = None
        elif kind == "user.message":
            text = data.get("content")
            if not isinstance(text, str) or not isinstance(eid, str) or not eid or not session:
                scan.counts["error_user_event_shape"] += 1
                continue
            if hashlib.sha256(text.strip().encode()).digest() in delegated:
                scan.counts["ignored_delegated_prompt"] += 1
                continue
            text = clean_user(text, preserve_whitespace=preserve_user_whitespace)
            if not text.strip():
                scan.counts["ignored_empty_user"] += 1
                continue
            finish(interrupted=bool(current and not current["complete"]))
            current = {
                "id": eid, "timestamp": row.get("timestamp"), "question": text,
                "answers": [], "complete": False, "interaction": data.get("interactionId"),
            }
            turn_id = None
        elif (original_answer_only and kind.startswith("assistant.") and current
              and current["complete"] and current["answers"]):
            scan.counts["ignored_post_answer_continuation"] += 1
        elif kind == "assistant.turn_start":
            if current:
                interaction = data.get("interactionId")
                if interaction and current["interaction"] and interaction != current["interaction"]:
                    scan.counts["ignored_unmatched_turn"] += 1
                    continue
                turn_id = data.get("turnId")
                candidates = []
        elif kind == "assistant.message":
            if not current:
                scan.counts["ignored_orphan_assistant"] += 1
                continue
            if (data.get("interactionId") and current["interaction"]
                    and data["interactionId"] != current["interaction"]):
                scan.counts["ignored_unmatched_assistant"] += 1
                continue
            if data.get("turnId") and turn_id and data["turnId"] != turn_id:
                scan.counts["ignored_unmatched_assistant"] += 1
                continue
            text = data.get("content")
            if data.get("phase") not in (None, "final_answer") or data.get("toolRequests"):
                scan.counts["ignored_nonfinal_assistant"] += 1
                continue
            if not isinstance(text, str):
                scan.counts["error_assistant_content_shape"] += 1
                continue
            text = re.sub(r"<think\b[^>]*>.*?(?:</think>|$)", "", text, flags=re.S | re.I)
            if text.strip():
                candidates.append(text.strip())
                current["complete"] = False
        elif kind == "assistant.turn_end":
            if current and (not turn_id or not data.get("turnId") or data["turnId"] == turn_id):
                current["answers"].extend(candidates[-1:] if original_answer_only else candidates)
                candidates = []
                current["complete"] = True
        elif kind == "abort":
            if current and not current["complete"]:
                finish(interrupted=True)
        else:
            scan.counts["ignored_nonconversation_events"] += 1
    if current and stopped:
        current["answers"].extend(candidates[-1:] if original_answer_only else candidates)
        current["complete"] = True
    finish()
    return scan


def _claude_text(content: object, scan: Scan, *, user: bool,
                 preserve_user_whitespace: bool = False) -> str | None:
    if isinstance(content, str):
        return clean_user(content, preserve_whitespace=preserve_user_whitespace) if user else content.strip()
    if not isinstance(content, list):
        scan.counts["error_claude_content_shape"] += 1
        return None
    texts = []
    for block in content:
        if not isinstance(block, dict):
            scan.counts["error_claude_content_block"] += 1
            continue
        if block.get("type") == "text":
            if not isinstance(block.get("text"), str):
                scan.counts["error_claude_text_shape"] += 1
                continue
            text = block["text"]
            if not user:
                text = re.sub(r"<think\b[^>]*>.*?(?:</think>|$)", "", text, flags=re.S | re.I)
            texts.append(text)
        else:
            scan.counts["ignored_nontext_blocks"] += 1
    result = "\n".join(texts)
    return clean_user(result, preserve_whitespace=preserve_user_whitespace) if user else result.strip()


def parse_claude(path: Path, *, stopped: bool = False,
                 preserve_user_whitespace: bool = False, original_answer_only: bool = False) -> Scan:
    scan = Scan()
    current: dict | None = None
    seen = set()
    session = None
    project = None

    def finish(completed: bool = False) -> None:
        nonlocal current
        if current:
            complete = current["complete"] or completed
            scan.conversations.append(Conversation(
                "claude", current["session"], current["id"], current["timestamp"],
                current["project"], current["question"], tuple(current["answers"]),
                complete, not current["answers"] and completed,
            ))
        current = None

    for row in _rows(path, scan):
        if row.get("isSidechain"):
            scan.counts["ignored_sidechain"] += 1
            continue
        kind = row.get("type")
        if kind not in ("user", "assistant"):
            scan.counts["ignored_nonconversation_events"] += 1
            continue
        eid = row.get("uuid")
        if not isinstance(eid, str) or not eid:
            scan.counts["error_claude_event_id"] += 1
            continue
        if eid in seen:
            scan.counts["duplicate_events"] += 1
            continue
        seen.add(eid)
        msg = row.get("message")
        if not isinstance(msg, dict) or msg.get("role") != kind:
            scan.counts["error_claude_message_shape"] += 1
            continue
        sid = row.get("sessionId")
        if not isinstance(sid, str) or not sid:
            scan.counts["error_claude_session_id"] += 1
            continue
        if session and sid != session:
            scan.counts["error_mixed_sessions"] += 1
            finish()
        session = sid
        cwd = row.get("cwd")
        if isinstance(cwd, str) and cwd:
            project = cwd
        text = _claude_text(msg.get("content"), scan, user=kind == "user",
                            preserve_user_whitespace=preserve_user_whitespace)
        if not text or not text.strip():
            scan.counts["ignored_empty_or_tool_message"] += 1
            continue
        if kind == "user":
            finish(completed=True)
            current = {
                "id": eid, "session": session, "timestamp": row.get("timestamp"),
                "project": project, "question": text, "answers": [], "complete": False,
            }
        elif current:
            if original_answer_only and current["complete"]:
                scan.counts["ignored_post_answer_continuation"] += 1
                continue
            current["answers"].append(text)
            # Only explicit end_turn, a subsequent real user turn, or a Stop hook
            # closes a Claude answer. File age alone never implies completion.
            current["complete"] = msg.get("stop_reason") == "end_turn"
        else:
            scan.counts["ignored_orphan_assistant"] += 1
    finish(completed=stopped)
    return scan


def transcript_paths(copilot_root: Path, claude_root: Path):
    for path in sorted(copilot_root.glob("*/events.jsonl")):
        if not path.is_symlink() and path.parent.resolve().parent == copilot_root.resolve():
            yield "copilot", path
    for path in sorted(claude_root.glob("*/*.jsonl")):
        if (not path.name.startswith("agent-") and not path.is_symlink()
                and path.parent.resolve().parent == claude_root.resolve()):
            yield "claude", path


def scan_sources(copilot_root: Path, claude_root: Path) -> Scan:
    total = Scan()
    for source, path in transcript_paths(copilot_root, claude_root):
        total.counts[f"{source}_files"] += 1
        total.merge(parse_copilot(path) if source == "copilot" else parse_claude(path))
    return total
