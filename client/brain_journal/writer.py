from __future__ import annotations

import json
import re
from datetime import date as Date

from .config import Config, load_config, validate_submission_config
from .errors import ConfigError, JournalError, PrivacyError, ProtocolError, RemoteError
from .mcp import MCP, UUID, native_journal, parse_tags
from .models import validate_summary
from .privacy import project_allowed, require_record_consent, safe_summary
from .store import Store


def marker(identity: str) -> str:
    if not re.fullmatch(r"[a-f0-9]{32}", identity):
        raise ProtocolError("note_identity_invalid")
    return f"[brain-journal:{identity}]"


def _date(value: str) -> str:
    try:
        parsed = Date.fromisoformat(value)
    except (ValueError, TypeError):
        raise ProtocolError("journal_date_invalid") from None
    if parsed.isoformat() != value:
        raise ProtocolError("journal_date_invalid")
    return value


def parse_append(text: str, date: str, journal_id: str, title: str, count: int = 1) -> str:
    if text.startswith(f"Journal page for `{date}` does not exist yet"):
        raise RemoteError("blocked_missing_journal")
    header = (rf"Appended {count} top-level block\(s\) to journal \*\*[^\n]+\*\* "
              rf"\(`{re.escape(journal_id)}`\):\n")
    if not re.match(header, text):
        raise ProtocolError("append_acknowledgement_unrecognized")
    matches = re.findall(rf"^- {re.escape(title)} `\[uuid:({UUID})\]`\s*$", text, re.M)
    if len(matches) != 1:
        raise ProtocolError("append_root_id_missing_or_ambiguous")
    return matches[0].lower()


def readback_matches(text: str, identity: str, root_id: str, summary: dict) -> bool:
    title = f"{summary['title']} {marker(identity)}"
    # Positive proof only: the exact owned title and UUID must be on the same
    # root line, and every expected child must occur inside its subtree.
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if title not in line or root_id.lower() not in line.lower():
            continue
        indent = len(line) - len(line.lstrip())
        subtree = []
        for child in lines[i + 1:]:
            if child.strip() and len(child) - len(child.lstrip()) <= indent:
                break
            subtree.append(child)
        return all(any(expected in child for child in subtree) for expected in summary["lines"])
    return False


class Writer:
    def __init__(self, cfg: Config, store: Store, mcp: MCP, *, config_path=None):
        self.cfg, self.store, self.mcp = cfg, store, mcp
        self.config_path = config_path

    def _consent(self, record: dict) -> None:
        if self.config_path:
            self.cfg = load_config(self.config_path)
        validate_submission_config(self.cfg)
        if self.cfg.delivery != "local" or record.get("central_envelope") or record.get("remote_status"):
            raise PrivacyError("central_note_requires_central_delivery")
        if self.cfg.db_path.resolve() != self.store.path.resolve():
            raise PrivacyError("state_directory_changed")
        require_record_consent(record, self.cfg)

    def _read(self, date: str) -> str:
        text = self.mcp.call("logseq_read_page", {
            "page_or_journal": date, "max_blocks": 5000, "include_uuids": True,
        })
        native_journal(text, date)
        return text

    def deliver_batch(self, records: list[dict]) -> dict[str, str]:
        """Append one small same-date group; never rewrite a journal snapshot."""
        if not records:
            return {}
        if len(records) > 20 or len({r["journal_date"] for r in records}) != 1:
            raise ConfigError("batch_requires_one_date_at_most_20_notes")
        outcomes, summaries, titles, tag_map = {}, {}, {}, {}
        pending = list(records)
        attempted = False
        appended = False
        try:
            date = _date(records[0]["journal_date"])
            for record in records:
                try:
                    self._consent(record)
                except PrivacyError as exc:
                    self.store.update(record["id"], status="blocked",
                                      reason=exc.code, release=True)
                    outcomes[record["id"]] = "blocked"
                    pending.remove(record)
            if not pending:
                return outcomes
            page = self._read(date)
            journal_id = native_journal(page, date)
            for record in list(pending):
                identity = record["id"]
                summary = validate_summary(json.loads(record["summary"]), self.cfg.tags)
                if not safe_summary(summary):
                    raise PrivacyError("blocked_summary_privacy")
                if marker(identity) in page:
                    self.store.update(identity, status="skipped", reason="existing_marker_no_write", release=True)
                    outcomes[identity] = "skipped"
                    pending.remove(record)
                    continue
                summaries[identity] = summary
                titles[identity] = f"{summary['title']} {marker(identity)}"
                for tag in summary["tags"]:
                    if tag not in tag_map:
                        found = parse_tags(self.mcp.call("logseq_list_tags", {"query": tag, "limit": 100}), tag)
                        if not found:
                            raise ConfigError("blocked_native_tag_missing_run_setup")
                        tag_map[tag] = found
            if not pending:
                return outcomes
            for record in pending:
                self._consent(record)
                self.store.update(record["id"], status="writing")
            attempted = True
            result = self.mcp.call("logseq_append_to_journal", {
                "date": date,
                "blocks": [
                    {"title": titles[r["id"]],
                     "children": [{"title": line} for line in summaries[r["id"]]["lines"]]}
                    for r in pending
                ],
            })
            roots = {r["id"]: parse_append(result, date, journal_id, titles[r["id"]], len(pending))
                     for r in pending}
            if len(set(roots.values())) != len(roots):
                raise ProtocolError("batch_duplicate_root_ids")
            appended = True
            for record in pending:
                self.store.update(record["id"], status="writing", root_id=roots[record["id"]])
            result = self.mcp.call("logseq_batch_set_block_properties", {
                "entries": [
                    {"block_id": roots[r["id"]], "property_id": "tags",
                     "value": [tag_map[tag] for tag in summaries[r["id"]]["tags"]]}
                    for r in pending
                ],
                "reset_existing_values": False,
            })
            if result.strip() != f"Batch-set {len(pending)} property value(s) successfully.":
                raise ProtocolError("batch_tag_acknowledgement_unrecognized")
            for record in pending:
                self.store.update(record["id"], status="writing", tags_applied=True)
            page = self._read(date)
            for record in pending:
                identity = record["id"]
                visible = readback_matches(page, identity, roots[identity], summaries[identity])
                state = "delivered" if visible else "unknown"
                self.store.update(identity, status=state,
                                  reason=None if visible else "append_not_visible_in_readback", release=True)
                outcomes[identity] = state
            return outcomes
        except JournalError as exc:
            rejected = attempted and not appended and exc.code == "blocked_missing_journal"
            state = "unknown" if attempted and not rejected else "blocked"
            for record in pending:
                if record["id"] not in outcomes:
                    self.store.update(record["id"], status=state, reason=exc.code, release=True)
                    outcomes[record["id"]] = state
            return outcomes

    def deliver(self, record: dict) -> str:
        identity = record["id"]
        attempted = False
        appended = False
        try:
            self._consent(record)
            if not project_allowed(record.get("project"), self.cfg):
                raise PrivacyError("blocked_project_not_allowlisted")
            date = _date(record["journal_date"])
            summary = validate_summary(json.loads(record["summary"]), self.cfg.tags)
            if not safe_summary(summary):
                raise PrivacyError("blocked_summary_privacy")
            if not self.cfg.property_success_pattern:
                raise ConfigError("blocked_native_tag_success_contract_not_configured")
            page = self._read(date)
            journal_id = native_journal(page, date)
            note_marker = marker(identity)
            search = self.mcp.call("logseq_search", {"query": note_marker, "limit": 10})
            if note_marker in page or (
                search.strip() != f"No Logseq notes found matching `{note_marker}`."
                and note_marker in search
            ):
                # Another machine may have written it. Never take ownership of its block.
                self.store.update(identity, status="skipped", reason="existing_marker_no_write", release=True)
                return "skipped"
            if search.strip() != f"No Logseq notes found matching `{note_marker}`.":
                raise ProtocolError("search_response_unrecognized")
            tag_ids = []
            for tag in summary["tags"]:
                found = parse_tags(self.mcp.call("logseq_list_tags", {"query": tag, "limit": 100}), tag)
                if not found:
                    raise ConfigError("blocked_native_tag_missing_run_setup")
                tag_ids.append(found)
            title = f"{summary['title']} {note_marker}"
            # This commit MUST happen before sending the non-idempotent request.
            self._consent(record)
            self.store.update(identity, status="writing")
            attempted = True
            result = self.mcp.call("logseq_append_to_journal", {
                "date": date, "blocks": [{"title": title,
                                         "children": [{"title": line} for line in summary["lines"]]}],
            })
            root_id = parse_append(result, date, journal_id, title)
            appended = True
            self.store.update(identity, status="writing", root_id=root_id)
            # Only the root ID returned by THIS append may ever receive a property.
            result = self.mcp.call("logseq_set_block_property", {
                "block_id": root_id, "property_id_or_name": "tags", "value": tag_ids,
            })
            pattern = self.cfg.property_success_pattern.replace("{block_id}", re.escape(root_id))
            if not re.fullmatch(pattern, result.strip()):
                raise ProtocolError("native_tag_acknowledgement_unrecognized")
            self.store.update(identity, status="writing", tags_applied=True)
            page = self._read(date)
            if not readback_matches(page, identity, root_id, summary):
                raise ProtocolError("append_not_visible_in_readback")
            self.store.update(identity, status="delivered", release=True)
            return "delivered"
        except JournalError as exc:
            # A precise documented missing-journal rejection proves no append.
            rejected = attempted and not appended and exc.code == "blocked_missing_journal"
            state = "unknown" if attempted and not rejected else "blocked"
            self.store.update(identity, status=state, reason=exc.code, release=True)
            return state
        except (ValueError, TypeError, KeyError):
            state = "unknown" if attempted else "blocked"
            self.store.update(identity, status=state, reason="stored_summary_invalid", release=True)
            return state

    def reconcile(self, identity: str) -> str:
        record = self.store.get(identity)
        if not record or record["status"] != "unknown":
            raise ConfigError("reconcile_requires_unknown_note")
        self._consent(record)
        # Never replay an append or modify a block found by marker search.
        page = self._read(_date(record["journal_date"]))
        if record["root_id"] and record["tags_applied"] and readback_matches(
            page, identity, record["root_id"], json.loads(record["summary"]),
        ):
            self.store.reconcile_delivered(identity)
            return "delivered"
        return "unknown"


def setup_tags(cfg: Config, mcp: MCP) -> dict:
    counts = {"existing": 0, "created": 0}
    for title in cfg.tags:
        existing = parse_tags(mcp.call("logseq_list_tags", {"query": title, "limit": 100}), title)
        if existing:
            counts["existing"] += 1
            continue
        result = mcp.call("logseq_create_tag", {"title": title})
        pattern = rf"Created tag \*\*#{re.escape(title)}\*\* `\[uuid:({UUID})\]` \(`[^`\n]*`\)\."
        if not re.fullmatch(pattern, result.strip()):
            raise ProtocolError("tag_creation_acknowledgement_unrecognized")
        created_id = re.fullmatch(pattern, result.strip()).group(1).lower()
        if parse_tags(mcp.call("logseq_list_tags", {"query": title, "limit": 100}), title) != created_id:
            raise ProtocolError("tag_creation_not_visible_in_readback")
        counts["created"] += 1
    return counts
