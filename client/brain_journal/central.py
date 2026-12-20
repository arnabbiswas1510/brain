"""Summary-only journal protocol. No Logseq, MCP, or model credentials are used."""
from __future__ import annotations

import json
import os
import re
import socket
import ssl
import stat
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .config import Config, load_config, validate_submission_config
from .errors import ConfigError, JournalError, PrivacyError, ProtocolError, RemoteError
from .http import NoRedirect, decode_json
from .models import Conversation, note_id, question_date, validate_summary
from .privacy import check_conversation, safe_summary
from .store import Store

MAX_BYTES = 16 * 1024
STATES = {"queued", "delivered", "blocked", "unknown", "skipped"}
ALIAS = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")


def endpoint(value: str, allow_loopback: bool = False) -> str:
    try:
        parts = urllib.parse.urlsplit(value)
        port = parts.port
        valid = (
            isinstance(allow_loopback, bool) and bool(parts.hostname)
            and not any(c.isspace() or ord(c) < 32 for c in value)
            and not any(c in value for c in ("?", "#", "\\"))
            and parts.username is None and parts.password is None
            and parts.path.rstrip("/") in ("", "/journal/v1")
            and (port is None or 1 <= port <= 65535)
            and (parts.scheme == "https" or (
                allow_loopback and parts.scheme == "http"
                and parts.hostname in ("localhost", "127.0.0.1", "::1")))
        )
    except (ValueError, TypeError, AttributeError):
        valid = False
    if not valid:
        raise ConfigError("central_https_endpoint_invalid")
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, "/journal/v1", "", ""))


def validate_central_config(cfg: Config) -> None:
    validate_submission_config(cfg)
    if cfg.delivery != "central":
        raise ConfigError("central_delivery_disabled")
    endpoint(cfg.central_url, cfg.central_allow_loopback_http)
    if cfg.provider != "active":
        raise ConfigError("central_requires_active_assistant")
    if not isinstance(cfg.central_device_id, str) or not ALIAS.fullmatch(cfg.central_device_id):
        raise ConfigError("central_device_id_invalid")
    if not isinstance(cfg.central_token_file, Path):
        raise ConfigError("central_token_file_required")
    if (not isinstance(cfg.central_projects, dict) or not cfg.central_projects
            or any(not isinstance(k, str) or not Path(k).is_absolute()
                   or not isinstance(v, str) or not ALIAS.fullmatch(v)
                   for k, v in cfg.central_projects.items())):
        raise ConfigError("central_projects_invalid")
    if bool(cfg.central_cf_id_file) != bool(cfg.central_cf_secret_file):
        raise ConfigError("central_cloudflare_files_require_pair")
    if cfg.central_ca_file is not None and not isinstance(cfg.central_ca_file, Path):
        raise ConfigError("central_ca_file_invalid")


def _inside_repository(path: Path) -> bool:
    return any((parent / ".git").exists() for parent in path.parents)


def secret_location(path: Path) -> None:
    """Credentials may not live in a checkout, even if ignored by git."""
    if path.is_symlink():
        raise ConfigError("central_secret_symlink_refused")
    resolved = path.expanduser().resolve()
    if _inside_repository(resolved):
        raise ConfigError("central_secret_must_be_outside_repository")


def _token(value: object) -> str:
    if (not isinstance(value, str) or not 1 <= len(value) <= 4096
            or any(not 33 <= ord(c) <= 126 for c in value)):
        raise ConfigError("central_credential_invalid")
    return value


def read_secret(path: Path) -> str:
    secret_location(path)
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "r", encoding="utf-8") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
                    or info.st_uid != os.getuid()):
                raise ConfigError("central_secret_requires_owner_mode_0600")
            return _token(stream.read(4098).strip())
    except (OSError, UnicodeError):
        raise ConfigError("central_secret_unreadable") from None


def validate_policy(value: object) -> dict:
    if (not isinstance(value, dict) or set(value) != {"version", "projects", "sources", "tags"}
            or type(value["version"]) is not int or value["version"] != 1):
        raise ProtocolError("central_policy_invalid")
    projects, sources, tags = value["projects"], value["sources"], value["tags"]
    if (not isinstance(projects, list) or not projects or len(projects) > 1000
            or any(not isinstance(v, str) or not ALIAS.fullmatch(v) for v in projects)
            or len(projects) != len(set(projects))
            or not isinstance(sources, list) or not sources
            or any(not isinstance(v, str) or v not in ("copilot", "claude") for v in sources)
            or len(sources) != len(set(sources))
            or not isinstance(tags, dict) or not tags or len(tags) > 100
            or any(not isinstance(k, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", k)
                   or not isinstance(v, str) or not v.strip() or len(v) > 500
                   for k, v in tags.items())):
        raise ProtocolError("central_policy_invalid")
    return value


def cloudflare_headers(cfg: Config) -> dict:
    if cfg.central_cf_id_file and cfg.central_cf_secret_file:
        identity, secret = read_secret(cfg.central_cf_id_file), read_secret(cfg.central_cf_secret_file)
    elif cfg.central_cf_id_file or cfg.central_cf_secret_file:
        raise ConfigError("central_cloudflare_files_require_pair")
    else:
        identity = os.environ.get("CF_ACCESS_CLIENT_ID")
        secret = os.environ.get("CF_ACCESS_CLIENT_SECRET")
    if not identity and not secret:
        return {}
    if not identity or not secret:
        raise ConfigError("central_cloudflare_credentials_require_pair")
    return {"CF-Access-Client-Id": _token(identity), "CF-Access-Client-Secret": _token(secret)}


class CentralClient:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.base = endpoint(cfg.central_url, cfg.central_allow_loopback_http)
        handlers = [NoRedirect()]
        if cfg.central_ca_file is not None:
            try:
                context = ssl.create_default_context(cafile=str(cfg.central_ca_file))
            except (OSError, ValueError):
                raise ConfigError("central_ca_bundle_unavailable") from None
            handlers.append(urllib.request.HTTPSHandler(context=context))
        self.opener = urllib.request.build_opener(*handlers)
        self.deadline: float | None = None

    def request(self, method: str, path: str, *, payload: dict | None = None,
                enrollment_token: str | None = None) -> dict:
        body = (json.dumps(payload, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":")).encode() if payload is not None else None)
        if body is not None and len(body) > MAX_BYTES:
            raise ProtocolError("central_payload_too_large")
        token = (_token(enrollment_token) if enrollment_token is not None
                 else read_secret(self.cfg.central_token_file))
        headers = {"Authorization": "Bearer " + token, "Accept": "application/json",
                   "Content-Type": "application/json", **cloudflare_headers(self.cfg)}
        try:
            request = urllib.request.Request(self.base + path, data=body, method=method, headers=headers)
            timeout = min(self.cfg.timeout, 25)
            if self.deadline is not None:
                timeout = min(timeout, self.deadline - time.monotonic())
                if timeout <= 0:
                    raise RemoteError("central_network_unavailable")
            with self.opener.open(request, timeout=timeout) as response:
                expected = {202} if method == "POST" and path == "/notes" else {200, 201}
                if response.status not in expected:
                    raise ProtocolError("central_response_status_invalid")
                raw = response.read(MAX_BYTES + 1)
                if len(raw) > MAX_BYTES:
                    raise ProtocolError("central_response_too_large")
                return decode_json(raw)
        except urllib.error.HTTPError as exc:
            exc.close()
            raise RemoteError(f"central_http_{exc.code}") from None
        except (urllib.error.URLError, TimeoutError, socket.timeout, ssl.SSLError,
                ConnectionError, OSError):
            raise RemoteError("central_network_unavailable") from None
        except (ValueError, UnicodeError):
            raise ProtocolError("central_request_invalid") from None

    def enroll(self, token: str) -> dict:
        result = self.request("POST", "/enroll", payload={}, enrollment_token=token)
        if (set(result) != {"device_id", "device_token", "policy"}
                or not isinstance(result["device_id"], str) or not ALIAS.fullmatch(result["device_id"])):
            raise ProtocolError("central_enrollment_invalid")
        _token(result["device_token"])
        validate_policy(result["policy"])
        return result

    def policy(self) -> dict:
        return validate_policy(self.request("GET", "/policy"))

    def receipt(self, identity: str) -> dict:
        if not re.fullmatch(r"[a-f0-9]{32}", identity):
            raise ProtocolError("central_note_id_invalid")
        return self._receipt(self.request("GET", "/notes/" + identity), identity)

    @staticmethod
    def _receipt(value: dict, identity: str, *, posted: bool = False) -> dict:
        expected = {"note_id", "status", "duplicate"} if posted else {"note_id", "status", "reason"}
        if (not isinstance(value, dict) or not {"note_id", "status"} <= set(value)
                or set(value) - expected or value["note_id"] != identity
                or not isinstance(value["status"], str) or value["status"] not in STATES
                or (posted and type(value.get("duplicate")) is not bool)
                or ("reason" in value and value["reason"] is not None
                    and not isinstance(value["reason"], str))):
            raise ProtocolError("central_receipt_invalid")
        # Never expose untrusted server reason text: it might contain a credential,
        # transcript fragment, or reverse-proxy page.
        return {"note_id": identity, "status": value["status"]}

    def upload(self, envelope: dict) -> dict:
        result = self.request("POST", "/notes", payload=envelope)
        return self._receipt(result, envelope["note_id"], posted=True)


def local_envelope(cfg: Config, record: dict) -> dict:
    validate_central_config(cfg)
    if record.get("capture_binding") != "transcript" or not record.get("timezone"):
        raise PrivacyError("central_original_provenance_or_timezone_missing")
    if record["id"] != note_id(record["source"], record["session_id"], record["user_id"]):
        raise PrivacyError("central_original_identity_invalid")
    if record["journal_date"] != question_date(record["timestamp"], record["timezone"]):
        raise PrivacyError("central_original_date_mismatch")
    conversation = Conversation(record["source"], record["session_id"], record["user_id"],
                                record["timestamp"], record["project"], record["question"],
                                tuple(json.loads(record["answers"])), bool(record["complete"]))
    checked = check_conversation(conversation, cfg)
    if not checked.allowed:
        raise PrivacyError(checked.reason)
    if not conversation.complete or not conversation.answers:
        raise PrivacyError("central_original_answer_missing")
    alias = cfg.central_projects.get(str(Path(record["project"]).resolve()))
    if not alias:
        raise PrivacyError("central_project_alias_missing")
    summary = validate_summary(json.loads(record["summary"]), cfg.tags)
    if not safe_summary(summary):
        raise PrivacyError("blocked_summary_privacy")
    result = {
        "schema_version": 1, "note_id": record["id"], "source": record["source"],
        "session_id": record["session_id"], "user_id": record["user_id"],
        "timestamp": record["timestamp"], "timezone": record["timezone"],
        "journal_date": record["journal_date"], "project_ref": alias,
        "policy_version": 1, "summary": summary,
    }
    strings = [result[key] for key in ("source", "session_id", "user_id", "timestamp",
                                       "timezone", "journal_date", "project_ref")]
    strings += [summary["title"], *summary["lines"], *summary["tags"]]
    if any(path in text for path in (record["project"], str(Path(record["project"]).resolve()))
           for text in strings):
        raise PrivacyError("central_envelope_contains_source_path")
    if len(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode()) > MAX_BYTES:
        raise PrivacyError("central_payload_too_large")
    return result


def deliver(cfg: Config, store: Store, record: dict, client: CentralClient,
            config_path: Path | None = None, *, immediate: bool = False) -> str:
    identity = record["id"]
    try:
        if config_path:
            cfg = load_config(config_path)
        if cfg.db_path.resolve() != store.path.resolve():
            raise PrivacyError("central_state_directory_changed")
        if immediate and not cfg.submit_immediately:
            raise ConfigError("central_immediate_disabled")
        envelope = local_envelope(cfg, record)
        client.cfg = cfg
        target = client.base + "|" + cfg.central_device_id
        if endpoint(cfg.central_url, cfg.central_allow_loopback_http) != client.base:
            raise PrivacyError("central_delivery_target_changed")
        if record["central_target"] and record["central_target"] != target:
            raise PrivacyError("central_delivery_target_changed")
        if immediate and time.monotonic() >= client.deadline:
            raise RemoteError("central_network_unavailable")
        if record["remote_status"] in ("queued", "unknown", "blocked") and record["central_envelope"]:
            receipt = client.receipt(identity)
        else:
            policy = client.policy()
            if (envelope["project_ref"] not in policy["projects"]
                    or envelope["source"] not in policy["sources"]
                    or not set(envelope["summary"]["tags"]) <= set(policy["tags"])):
                raise PrivacyError("central_policy_denied")
            # Re-evaluate personal permission after policy lookup, immediately
            # before the sole network operation that sends summary content.
            if config_path:
                cfg = load_config(config_path)
            if cfg.db_path.resolve() != store.path.resolve():
                raise PrivacyError("central_state_directory_changed")
            if immediate and not cfg.submit_immediately:
                raise ConfigError("central_immediate_disabled")
            envelope = local_envelope(cfg, store.get(identity))
            client.cfg = cfg
            if (endpoint(cfg.central_url, cfg.central_allow_loopback_http) + "|"
                    + cfg.central_device_id != target):
                raise PrivacyError("central_delivery_target_changed")
            if (envelope["project_ref"] not in policy["projects"]
                    or envelope["source"] not in policy["sources"]
                    or not set(envelope["summary"]["tags"]) <= set(policy["tags"])):
                raise PrivacyError("central_policy_denied")
            store.freeze_envelope(identity, envelope, target)
            if immediate and time.monotonic() >= client.deadline:
                raise RemoteError("central_network_unavailable")
            receipt = client.upload(envelope)
        remote = receipt["status"]
        state = "summarized" if remote == "queued" else remote
        reason = "central_accepted_remote_queued" if remote == "queued" else (
            "central_remote_" + remote if remote in ("blocked", "unknown", "skipped") else None)
        store.central_result(identity, remote, status=state, reason=reason)
        return "accepted" if remote == "queued" else state
    except JournalError as exc:
        current = store.get(identity)
        remote = current["remote_status"]
        retryable = (exc.code in ("central_network_unavailable", "central_http_429",
                                 "central_immediate_disabled")
                     or re.fullmatch(r"central_http_5\d\d", exc.code)
                     or isinstance(exc, ProtocolError))
        if retryable:
            # A lost acknowledgment retries only the frozen identical envelope.
            # A known queued/unknown receipt is polled, never appended again.
            state = remote if remote in ("unknown", "blocked") else "summarized"
            reason = ("central_remote_blocked" if remote == "blocked"
                      else "central_queued_for_retry_" + exc.code)
            store.central_result(identity, remote, status=state,
                                 reason=reason)
            return remote if remote in ("unknown", "blocked") else "queued"
        store.central_result(identity, remote or "blocked", status="blocked", reason=exc.code)
        return "blocked"


def submission_result(record: dict) -> dict:
    remote, state = record["remote_status"], record["status"]
    delivered = state == "delivered" and remote == "delivered"
    if state == "summarized":
        state = "accepted" if remote == "queued" else "queued"
    return {"id": record["id"], "status": state, "remote_status": remote,
            "delivered": delivered, "reason": record["reason"]}


def deliver_immediately(cfg: Config, identity: str, config_path: Path | None = None) -> dict:
    """Only claim the bound note; use exactly the worker's lease and receipt path."""
    validate_central_config(cfg)
    # Zero disables receipt waiting, not the initial upload. That attempt still
    # has a five-second total request budget (or a smaller configured timeout).
    wait = cfg.immediate_wait_seconds
    deadline = time.monotonic() + (wait if wait else min(cfg.timeout, 5))
    with Store(cfg.db_path) as store:
        client = CentralClient(cfg)
        client.deadline = deadline
        while True:
            records = store.claim_central(1, identity=identity)
            if records:
                result = deliver(cfg, store, records[0], client, config_path, immediate=True)
                if result != "accepted":
                    return submission_result(store.get(identity))
            current = store.get(identity)
            if (not wait or current["status"] in ("delivered", "blocked", "unknown", "skipped")
                    or time.monotonic() >= deadline):
                return submission_result(current)
            # Release between polls. A concurrent worker may finish this note;
            # every subsequent request must reclaim this same identity first.
            time.sleep(min(0.2, max(0, deadline - time.monotonic())))
            if time.monotonic() >= deadline:
                return submission_result(store.get(identity))


def run_worker(cfg: Config, limit: int, config_path: Path | None = None) -> dict:
    validate_central_config(cfg)
    counts: dict[str, int] = {}
    with Store(cfg.db_path) as store:
        client = CentralClient(cfg)
        seen = []
        for _ in range(limit):
            records = store.claim_central(1, exclude=tuple(seen))
            if not records:
                break
            record = records[0]
            seen.append(record["id"])
            result = deliver(cfg, store, record, client, config_path)
            counts[result] = counts.get(result, 0) + 1
    return {"processed": sum(counts.values()), "results": counts,
            "provider": "active", "delivery": "central"}
