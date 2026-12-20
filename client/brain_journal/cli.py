from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import time
from collections import Counter
from pathlib import Path

from .capture import Scan, parse_claude, parse_copilot, transcript_paths
from .config import Config, DEFAULT_TAGS, load_config, validate_submission_config
from .errors import ConfigError, JournalError, PrivacyError, ValidationError
from .hooks import (
    handle_hook, install_hooks, load_instructions, note_instructions, queue_scan,
)
from .mcp import MCP, READ_TOOLS, WRITE_TOOLS, parse_tags
from .models import Conversation, question_date, validate_summary
from .privacy import project_allowed, require_record_consent, safe_summary
from .store import Store
from .writer import Writer, setup_tags

MAX_JSON_CHARS = 128 * 1024


def _json_input(stream) -> object:
    text = stream.read(MAX_JSON_CHARS + 1)
    if len(text) > MAX_JSON_CHARS:
        raise ValidationError("json_input_too_large")
    try:
        return json.loads(text)
    except (ValueError, UnicodeError):
        raise ValidationError("invalid_json_input") from None


def _print(value: object) -> None:
    print(json.dumps(value, ensure_ascii=False, sort_keys=True))


def _identity(value: str) -> str:
    if not re.fullmatch(r"[a-f0-9]{32}", value):
        raise argparse.ArgumentTypeError("expected a 32-character lowercase note ID")
    return value


def _positive(value: str) -> int:
    number = int(value)
    if not 1 <= number <= 10000:
        raise argparse.ArgumentTypeError("expected a limit from 1 to 10000")
    return number


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="brain-journal",
        description="Queue permission-gated summaries from your active assistant; append via Logseq MCP.",
    )
    p.add_argument("--config", type=Path, default=Path.home() / ".config/brain-journal/config.toml")
    commands = p.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init", help="Create config and Markdown rules without overwriting files")
    init.add_argument("--instructions", type=Path)
    central = commands.add_parser("central-setup", help="Enroll this small client; --apply installs existing hooks")
    central.add_argument("--server", required=True, help="HTTPS origin or /journal/v1 base, without query/userinfo")
    central.add_argument("--project", action="append", required=True, metavar="PATH=ALIAS")
    central.add_argument("--timezone", default="America/New_York")
    central.add_argument("--instructions", type=Path, help="Keep using this existing Markdown rules file")
    central.add_argument("--state-dir", type=Path, help="Explicit private outbox location for a cutover")
    central.add_argument("--opt-in-tag", default="", help="Capture only this standalone original-user marker")
    central.add_argument("--submit-immediately", action="store_true", help="Bound submit sends this note now")
    central.add_argument("--immediate-wait-seconds", type=float, default=5.0, help="Receipt wait budget, 0..10 seconds")
    central.add_argument("--tag", action="append", help="Explicit allowed tag; default is known tags intersected with policy")
    central.add_argument("--source", choices=("copilot", "claude", "all"), default="all")
    central.add_argument("--enrollment-token-file", type=Path)
    central.add_argument("--device-token-file", type=Path)
    central.add_argument("--cf-id-file", type=Path)
    central.add_argument("--cf-secret-file", type=Path)
    central.add_argument("--ca-file", type=Path, help="Explicit trusted CA bundle for verified HTTPS in all runtimes")
    central.add_argument("--allow-loopback-http", action="store_true", help="Loopback development only")
    central.add_argument("--apply", action="store_true", help="Explicitly install additive runtime hooks")
    central.add_argument("--service-file", type=Path, help="Generate, never activate, a retry service")
    central.add_argument("--service-kind", choices=("auto", "launchd", "systemd"), default="auto")
    imp = commands.add_parser("import", help="Inspect supported transcripts; dry run unless --enqueue")
    imp.add_argument("--source", choices=("copilot", "claude", "all"), default="all")
    imp.add_argument("--session", help="Import only this exact source session ID")
    mode = imp.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--enqueue", action="store_true")
    hook = commands.add_parser("hook", help="Local-only hook handler; JSON on stdin")
    hook.add_argument("--source", choices=("copilot", "claude"), required=True)
    hook.add_argument("--event", choices=("start", "prompt", "stop"), required=True)
    instructions = commands.add_parser("instructions", help="Print loaded rules and a bound safe turn")
    instructions.add_argument("--id", type=_identity, required=True)
    submit = commands.add_parser("submit", help="Validate an active assistant's JSON from stdin")
    submit.add_argument("--id", type=_identity, required=True)
    reviewed = commands.add_parser("ingest-reviewed-note", help="Queue an explicitly reviewed historical JSON note")
    reviewed.add_argument("--file", type=Path, required=True)
    worker = commands.add_parser("worker", help="Deliver ready notes; active mode never calls an LLM")
    worker_mode = worker.add_mutually_exclusive_group(required=True)
    worker_mode.add_argument("--once", action="store_true")
    worker_mode.add_argument("--watch", action="store_true")
    worker.add_argument("--limit", type=_positive, default=100)
    watch = commands.add_parser("watch", help="Foreground capture/delivery loop; no automatic active summarization")
    watch.add_argument("--limit", type=_positive, default=100)
    status = commands.add_parser("status", help="Counts/reasons only; never question or answer text")
    status.add_argument("--pending", action="store_true", help="Also list complete pending note IDs")
    retry = commands.add_parser("retry-blocked", help="Retry a known nonwrite, never an uncertain write")
    retry_target = retry.add_mutually_exclusive_group(required=True)
    retry_target.add_argument("--id", type=_identity)
    retry_target.add_argument("--missing-journals", action="store_true",
                              help="Requeue missing-journal nonwrites after creating native dates in Logseq")
    reconcile = commands.add_parser("reconcile", help="Read-only verification of an uncertain write")
    reconcile.add_argument("--id", type=_identity, required=True)
    commands.add_parser("setup-tags", help="Explicitly create missing approved native Logseq tags")
    install = commands.add_parser("install-hooks", help="Preview additive user hooks; --apply installs")
    install.add_argument("--source", choices=("copilot", "claude", "all"), default="all")
    install.add_argument("--apply", action="store_true")
    service = commands.add_parser("service-config", help="Generate launchd/systemd user retry service; never starts it")
    service.add_argument("--file", type=Path, required=True)
    service.add_argument("--kind", choices=("auto", "launchd", "systemd"), default="auto")
    doctor = commands.add_parser("doctor", help="Local checks; --remote explicitly probes MCP read readiness")
    doctor.add_argument("--remote", action="store_true")
    export = commands.add_parser("export", help="Export content-free coverage counts")
    export.add_argument("kind", choices=("coverage",), nargs="?", default="coverage")
    export.add_argument("--file", type=Path, help="Create a new file; never overwrite")
    return p


def _write_new(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        raise ConfigError("output_already_exists") from None
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write(content)


def initialize(path: Path, instructions: Path | None = None) -> dict:
    target = (instructions or path.parent / "instructions.md").expanduser().resolve()
    if target == path:
        raise ConfigError("config_and_instructions_must_differ")
    if path.exists() or path.is_symlink():
        raise ConfigError("config_already_exists_no_overwrite")
    if target.is_symlink():
        raise ConfigError("instructions_symlink_refused")
    if not target.exists():
        _write_new(target, Path(__file__).with_name("instructions.md").read_text(encoding="utf-8"))
    lines = [
        "# Review the allowlist before importing; empty means deny every project.",
        'provider = "active"', f"instructions = {json.dumps(str(target))}",
        'timezone = "America/New_York"', "allowed_projects = []", "excluded_projects = []",
        "# Default Copilot paths honor COPILOT_HOME; configure mcp_config if needed.",
        'mcp_server = "brain"',
        '# Select "curl" explicitly if Python and system certificate trust differ.',
        'http_transport = "urllib"',
        "# Missing native journals must be created manually in Logseq before retrying.", "", "[tags]",
    ]
    lines.extend(f"{key} = {json.dumps(value)}" for key, value in DEFAULT_TAGS.items())
    _write_new(path, "\n".join(lines) + "\n")
    return {"created_config": str(path), "instructions": str(target),
            "next_step": "Review Markdown rules and allowlist exact permitted projects; nothing is installed."}


def scan(cfg: Config, source: str = "all", session: str | None = None) -> Scan:
    if session is not None and not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", session):
        raise ValidationError("session_id_invalid")
    result = Scan()
    for name, path in transcript_paths(cfg.copilot_root, cfg.claude_root):
        if source != "all" and source != name:
            continue
        path_session = path.parent.name if name == "copilot" else path.stem
        if session and path_session != session:
            continue
        parsed = (parse_copilot if name == "copilot" else parse_claude)(
            path, preserve_user_whitespace=bool(cfg.opt_in_tag),
            original_answer_only=bool(cfg.opt_in_tag))
        if session:
            parsed.conversations = [c for c in parsed.conversations if c.session_id == session]
        result.counts[name + "_files"] += 1
        result.merge(parsed)
    return result


def submit_summary(cfg: Config, identity: str, value: object) -> str:
    validate_submission_config(cfg)
    summary = validate_summary(value, cfg.tags)
    if not safe_summary(summary):
        raise PrivacyError("blocked_summary_privacy")
    with Store(cfg.db_path) as store:
        record = store.get(identity)
        if not record:
            raise ValidationError("note_not_found")
        if not project_allowed(record["project"], cfg):
            raise PrivacyError("blocked_project_not_allowlisted")
        require_record_consent(record, cfg)
        if cfg.delivery == "central":
            from .central import local_envelope
            local_envelope(cfg, {**record, "summary": json.dumps(summary)})
        store.submit_summary(identity, summary)
        return store.get(identity)["status"]


def submit_note(cfg: Config, identity: str, value: object,
                config_path: Path | None = None) -> dict:
    """CLI wrapper; the existing submit_summary API remains local and returns str."""
    if config_path:
        fresh = load_config(config_path)
        if fresh.db_path.resolve() != cfg.db_path.resolve():
            raise PrivacyError("central_state_directory_changed")
        cfg = fresh
    state = submit_summary(cfg, identity, value)
    if cfg.submit_immediately:
        from .central import deliver_immediately
        return deliver_immediately(cfg, identity, config_path)
    if cfg.delivery == "central":
        from .central import submission_result
        with Store(cfg.db_path, readonly=True) as store:
            record = store.get(identity)
            if record["remote_status"]:
                return submission_result(record)
    return {"id": identity, "status": state, "delivered": state == "delivered"
            and cfg.delivery == "local"}


def ingest_reviewed(cfg: Config, value: object) -> dict:
    if cfg.delivery == "central":
        raise PrivacyError("central_requires_captured_binding_no_reviewed_ingest")
    if cfg.opt_in_tag:
        raise PrivacyError("opt_in_requires_captured_binding_no_reviewed_ingest")
    keys = {"source", "session_id", "user_id", "timestamp", "project", "summary"}
    if not isinstance(value, dict) or set(value) != keys:
        raise ValidationError("reviewed_note_requires_exact_metadata_and_summary")
    if value["source"] not in ("copilot", "claude"):
        raise ValidationError("reviewed_note_source_invalid")
    for key in ("session_id", "user_id"):
        if not isinstance(value[key], str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value[key]):
            raise ValidationError("reviewed_note_identity_invalid")
    if not isinstance(value["project"], str) or not project_allowed(value["project"], cfg):
        raise PrivacyError("blocked_project_not_allowlisted")
    date = question_date(value["timestamp"], cfg.timezone)
    summary = validate_summary(value["summary"], cfg.tags)
    if not safe_summary(summary):
        raise PrivacyError("blocked_summary_privacy")
    c = Conversation(value["source"], value["session_id"], value["user_id"], value["timestamp"],
                     value["project"], "", (), True)
    with Store(cfg.db_path) as store:
        existing = store.get(c.id)
        if existing:
            if (existing["timestamp"] != c.timestamp or existing["project"] != c.project
                    or existing["journal_date"] != date):
                raise ValidationError("reviewed_note_metadata_conflict")
            if not existing["summary"] or json.loads(existing["summary"]) != summary:
                raise ValidationError("reviewed_note_already_queued_use_submit")
            return {"id": c.id, "status": existing["status"], "inserted": False}
        store.enqueue(c, date, summary=summary, timezone=cfg.timezone)
    return {"id": c.id, "status": "summarized", "inserted": True}


def run_worker(cfg: Config, limit: int, config_path: Path | None = None) -> dict:
    validate_submission_config(cfg)
    if cfg.delivery == "central":
        from .central import run_worker as central_worker
        return central_worker(cfg, limit, config_path)
    counts = Counter()
    statuses = ("summarized",) if cfg.provider == "active" else ("pending", "summarized")
    with Store(cfg.db_path) as store:
        store.retry_transient_nonwrites()
        for _ in range(limit):
            record = store.claim(statuses=statuses)
            if record is None:
                break
            try:
                if record.get("central_envelope") or record.get("remote_status"):
                    raise PrivacyError("central_note_requires_central_delivery")
                if not project_allowed(record["project"], cfg):
                    raise PrivacyError("blocked_project_not_allowlisted")
                if config_path:
                    cfg = load_config(config_path)
                if cfg.delivery != "local":
                    raise PrivacyError("central_note_requires_central_delivery")
                if cfg.db_path.resolve() != store.path.resolve():
                    raise PrivacyError("state_directory_changed")
                require_record_consent(record, cfg)
                if record["status"] == "pending":
                    # Only explicit provider="openai" can enter this optional path.
                    from .summarize import Summarizer
                    summary = Summarizer(cfg).summarize(record)
                    store.update(record["id"], status="summarized", summary=summary)
                    record = store.get(record["id"])
                client = MCP(cfg, allow_write=True)
                state = Writer(cfg, store, client, config_path=config_path).deliver(record)
            except JournalError as exc:
                store.update(record["id"], status="blocked", reason=exc.code, release=True)
                state = "blocked"
            counts[state] += 1
    return {"processed": sum(counts.values()), "results": dict(counts), "provider": cfg.provider}


def report(cfg: Config, *, pending: bool = False) -> dict:
    if not cfg.db_path.exists():
        return {"statuses": {}, "reasons": {}, "sources": {}, "latest_scan": {},
                "queue_exists": False, "pending_notes": [], "missing_journals": {}}
    with Store(cfg.db_path, readonly=True) as store:
        result = store.report()
        if pending:
            result["pending_notes"] = [dict(row) for row in store.db.execute(
                "SELECT id,source,session_id,user_id,journal_date FROM notes "
                "WHERE status='pending' AND complete=1 ORDER BY timestamp,id")]
        return result


def doctor(cfg: Config, *, remote: bool = False) -> dict:
    load_instructions(cfg)
    if cfg.delivery == "central":
        from .central import CentralClient, read_secret, validate_central_config
        validate_central_config(cfg)
        read_secret(cfg.central_token_file)
        result = {"config": "valid", "delivery": "central", "provider": "active",
                  "remote_checked": remote, "write_verified": False,
                  "allowlisted_projects": len(cfg.allowed_projects)}
        if remote:
            result["policy_version"] = CentralClient(cfg).policy()["version"]
        return result
    # Construction validates the endpoint and selected transport without a request.
    client = MCP(cfg)
    result = {
        "config": "valid", "instructions": "loaded", "provider": cfg.provider,
        "http_transport": cfg.http_transport,
        "allowlisted_projects": len(cfg.allowed_projects),
        "copilot_root_exists": cfg.copilot_root.is_dir(),
        "claude_root_exists": cfg.claude_root.is_dir(),
        "remote_checked": remote,
        "journal_creation": "manual_in_logseq",
        "warnings": [
            "A server's connected status text is not proof of live Logseq readiness.",
            "Missing native journals remain blocked until you create their actual dates in Logseq and sync.",
            "Use Logseq's journal calendar/date navigation, not ordinary date-titled pages.",
            "Doctor does not verify writes or every journal date.",
            "Hook support depends on the client runtime and its permission policies.",
        ],
    }
    if remote:
        client.connect()
        missing = (READ_TOOLS | WRITE_TOOLS) - client.available
        if missing:
            raise ConfigError("mcp_required_tool_missing")
        tag = next(iter(cfg.tags))
        found = parse_tags(client.call("logseq_list_tags", {"query": tag, "limit": 100}), tag)
        result["read_probe"] = "responded"
        result["probe_tag_exists"] = bool(found)
        result["write_verified"] = False
    return result


def dispatch(args: argparse.Namespace) -> int:
    config_path = args.config.expanduser().resolve()
    if args.command == "init":
        _print(initialize(config_path, args.instructions))
        return 0
    if args.command == "central-setup":
        from .setup import enroll
        _print(enroll(args, config_path))
        return 0
    # Library defaults do not constitute operator consent to a configured app.
    if not config_path.is_file():
        raise ConfigError("config_file_missing_run_init")
    cfg = load_config(config_path)
    if args.command == "import":
        captured = scan(cfg, args.source, args.session)
        if args.enqueue:
            with Store(cfg.db_path) as store:
                counts = queue_scan(captured, cfg, store)
        else:
            counts = queue_scan(captured, cfg)
        _print({"dry_run": not args.enqueue, "counts": counts})
    elif args.command == "hook":
        _print(handle_hook(cfg, config_path, args.source, args.event, _json_input(sys.stdin)))
    elif args.command == "instructions":
        if not cfg.db_path.exists():
            raise ValidationError("note_not_found")
        with Store(cfg.db_path, readonly=True) as store:
            record = store.get(args.id)
            if not record:
                raise ValidationError("note_not_found")
            print(note_instructions(cfg, config_path, record))
    elif args.command == "submit":
        _print(submit_note(cfg, args.id, _json_input(sys.stdin), config_path))
    elif args.command == "ingest-reviewed-note":
        with args.file.expanduser().open(encoding="utf-8") as stream:
            _print(ingest_reviewed(cfg, _json_input(stream)))
    elif args.command == "worker" and args.once:
        _print(run_worker(cfg, args.limit, config_path))
    elif args.command == "watch" or (args.command == "worker" and args.watch):
        try:
            while True:
                cfg = load_config(config_path)
                captured = {}
                if cfg.delivery != "central" or args.command == "watch":
                    with Store(cfg.db_path) as store:
                        captured = queue_scan(scan(cfg), cfg, store)
                _print({"capture": captured, "worker": run_worker(cfg, args.limit, config_path)})
                sys.stdout.flush()
                time.sleep(cfg.scan_interval)
        except KeyboardInterrupt:
            return 0
    elif args.command == "status":
        _print(report(cfg, pending=args.pending))
    elif args.command == "retry-blocked":
        with Store(cfg.db_path) as store:
            if args.missing_journals:
                ids = [row[0] for row in store.db.execute(
                    "SELECT id FROM notes WHERE status='blocked' AND reason='blocked_missing_journal'"
                )]
                retried = sum(store.retry_blocked(identity) for identity in ids)
                _print({"retried": retried, "scope": "missing_native_journals"})
                return 0
            retried = store.retry_blocked(args.id)
        _print({"id": args.id, "retried": retried})
        return 0 if retried else 1
    elif args.command == "reconcile":
        if cfg.delivery == "central":
            # The central worker polls existing queued/unknown receipts; it never
            # asks this device to repair a remote append through Logseq.
            raise ConfigError("central_reconcile_use_worker_receipt_polling")
        with Store(cfg.db_path) as store:
            state = Writer(cfg, store, MCP(cfg)).reconcile(args.id)
        _print({"id": args.id, "status": state, "write_attempted": False})
    elif args.command == "setup-tags":
        if cfg.delivery == "central":
            raise ConfigError("central_tags_are_server_managed")
        _print(setup_tags(cfg, MCP(cfg, allow_setup=True)))
    elif args.command == "install-hooks":
        load_instructions(cfg)
        _print(install_hooks(cfg, config_path, args.source, apply=args.apply))
    elif args.command == "service-config":
        from .setup import service_config
        _print(service_config(cfg, config_path, args.file, args.kind))
    elif args.command == "doctor":
        _print(doctor(cfg, remote=args.remote))
    elif args.command == "export":
        coverage = report(cfg)
        if args.file:
            _write_new(args.file.expanduser(), json.dumps(coverage, indent=2) + "\n")
            _print({"exported": "coverage"})
        else:
            _print(coverage)
    return 0


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        return dispatch(args)
    except JournalError as exc:
        print(json.dumps({"error": exc.code}), file=sys.stderr)
        return 1
    except (OSError, UnicodeError, sqlite3.Error):
        print('{"error": "local_io_failed"}', file=sys.stderr)
        return 1
    except (ValueError, TypeError):
        print('{"error": "invalid_input"}', file=sys.stderr)
        return 1
