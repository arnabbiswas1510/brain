"""Explicit enrollment and service generation; never starts a background process."""
from __future__ import annotations

import getpass
import json
import os
import plistlib
import shlex
import sys
from dataclasses import replace
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .central import ALIAS, CentralClient, endpoint, read_secret, secret_location
from .config import Config, DEFAULT_TAGS, validate_submission_config
from .errors import ConfigError
from .hooks import install_hooks, load_instructions


def write_private(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        raise ConfigError("output_already_exists") from None
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())


def service_config(cfg: Config, config_path: Path, path: Path, kind: str = "auto") -> dict:
    if kind == "auto":
        kind = "launchd" if sys.platform == "darwin" else "systemd" if sys.platform == "linux" else ""
    if kind not in ("launchd", "systemd"):
        raise ConfigError("service_requires_macos_or_linux")
    path = path.expanduser().absolute()
    args = [sys.executable, "-m", "brain_journal", "--config", str(config_path),
            "worker", "--once" if kind == "launchd" else "--watch", "--limit", "20"]
    if any(any(ord(c) < 32 for c in v) for v in args + [str(path)]):
        raise ConfigError("service_path_invalid")
    if kind == "launchd":
        if path.suffix != ".plist":
            raise ConfigError("service_requires_plist_extension")
        cfg.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        service = {"Label": "org.brain.journal", "ProgramArguments": args,
                   "StartInterval": 60, "RunAtLoad": True,
                   "ProcessType": "Background",
                   "StandardOutPath": str(cfg.state_dir / "worker.log"),
                   "StandardErrorPath": str(cfg.state_dir / "worker-error.log")}
        text = plistlib.dumps(service).decode()
        destination = Path.home() / "Library/LaunchAgents" / path.name
        activate = f"launchctl bootstrap gui/$(id -u) {shlex.quote(str(destination))}"
    else:
        if path.suffix != ".service":
            raise ConfigError("service_requires_service_extension")
        escaped = [json.dumps(arg.replace("%", "%%").replace("$", "$$")) for arg in args]
        text = (
            "[Unit]\nDescription=Brain Journal durable outbox retry\n\n"
            "[Service]\nType=simple\nExecStart=" + " ".join(escaped)
            + "\nRestart=on-failure\nRestartSec=60\nUMask=0077\n\n"
            "[Install]\nWantedBy=default.target\n"
        )
        destination = Path.home() / ".config/systemd/user" / path.name
        activate = ("systemctl --user daemon-reload && systemctl --user enable --now "
                    + shlex.quote(path.name))
    write_private(path, text)
    install = ""
    if path != destination:
        install = (f"mkdir -p {shlex.quote(str(destination.parent))} && "
                   f"install -m 600 {shlex.quote(str(path))} {shlex.quote(str(destination))} && ")
    return {"created": str(path), "started": False, "activation_command": install + activate,
            "retry": "Runs after login while this user service/session is active."}


def enroll(args, config_path: Path) -> dict:
    if config_path.exists() or config_path.is_symlink():
        raise ConfigError("config_already_exists_no_overwrite")
    base = endpoint(args.server, args.allow_loopback_http)
    try:
        ZoneInfo(args.timezone)
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        raise ConfigError("config_timezone_invalid") from None
    projects = {}
    for item in args.project:
        path, separator, alias = item.rpartition("=")
        if not separator or not path or not ALIAS.fullmatch(alias):
            raise ConfigError("central_project_requires_path_equals_alias")
        resolved = Path(path).expanduser().resolve()
        if not resolved.is_dir() or str(resolved) in projects:
            raise ConfigError("central_project_path_invalid_or_duplicate")
        projects[str(resolved)] = alias
    token_file = (args.device_token_file or config_path.parent / "device-token").expanduser().absolute()
    secret_location(token_file)
    if (token_file.exists() or token_file.is_symlink() or token_file == config_path
            or any(token_file.resolve().is_relative_to(Path(p)) for p in projects)):
        raise ConfigError("central_device_token_location_invalid_or_exists")
    if args.service_file and (args.service_file.exists() or args.service_file.is_symlink()
                              or args.service_file.absolute() in (config_path, token_file)):
        raise ConfigError("central_service_output_invalid_or_exists")
    if args.service_file:
        kind = args.service_kind
        if kind == "auto":
            kind = "launchd" if sys.platform == "darwin" else "systemd" if sys.platform == "linux" else ""
        suffix = {"launchd": ".plist", "systemd": ".service"}.get(kind)
        if suffix is None or args.service_file.suffix != suffix:
            raise ConfigError("central_service_kind_or_extension_invalid")
    cfg = Config(delivery="central", central_url=base, timezone=args.timezone,
                 central_token_file=token_file, central_projects=projects,
                 central_allow_loopback_http=args.allow_loopback_http,
                 allowed_projects=tuple(Path(p) for p in projects),
                 central_cf_id_file=args.cf_id_file, central_cf_secret_file=args.cf_secret_file,
                 central_ca_file=getattr(args, "ca_file", None))
    cfg = replace(cfg, opt_in_tag=args.opt_in_tag, submit_immediately=args.submit_immediately,
                  immediate_wait_seconds=args.immediate_wait_seconds)
    if args.instructions:
        cfg = replace(cfg, instructions=args.instructions.expanduser().resolve())
        if cfg.instructions in (config_path, token_file):
            raise ConfigError("config_and_instructions_must_differ")
    if args.state_dir:
        cfg = replace(cfg, state_dir=args.state_dir.expanduser().resolve())
    validate_submission_config(cfg)
    load_instructions(cfg)
    # No changes to hooks until all selected hook files have passed existing
    # additive install-hooks validation.
    if args.apply:
        install_hooks(cfg, config_path, args.source, apply=False)
    if args.enrollment_token_file:
        token = read_secret(args.enrollment_token_file.expanduser())
    elif sys.stdin.isatty():
        token = getpass.getpass("One-use enrollment token (hidden): ")
    else:
        token = sys.stdin.read(4098).strip()
    result = CentralClient(cfg).enroll(token)
    policy = result["policy"]
    if not set(projects.values()) <= set(policy["projects"]):
        raise ConfigError("central_enrolled_policy_does_not_allow_selected_projects")
    selected_tags = args.tag or [tag for tag in DEFAULT_TAGS if tag in policy["tags"]]
    if not selected_tags or not set(selected_tags) <= set(policy["tags"]):
        raise ConfigError("central_enrolled_policy_does_not_allow_selected_tags")
    sources = policy["sources"] if args.source == "all" else [args.source]
    if not set(sources) <= set(policy["sources"]):
        raise ConfigError("central_enrolled_policy_does_not_allow_selected_sources")
    cfg = replace(cfg, central_device_id=result["device_id"],
                  tags={tag: policy["tags"][tag] for tag in selected_tags})
    # Persist the credential before config so a failed disk write never leaves
    # a configured app pointing at an absent credential. Neither is overwritten.
    write_private(token_file, result["device_token"] + "\n")
    values = {
        "delivery": "central", "provider": "active", "central_url": base,
        "central_device_id": cfg.central_device_id, "central_token_file": str(token_file),
        "central_allow_loopback_http": cfg.central_allow_loopback_http,
        "timezone": cfg.timezone, "allowed_projects": list(projects), "excluded_projects": [],
        "opt_in_tag": cfg.opt_in_tag, "submit_immediately": cfg.submit_immediately,
        "immediate_wait_seconds": cfg.immediate_wait_seconds,
        "instructions": str(cfg.instructions), "state_dir": str(cfg.state_dir),
    }
    for name in ("central_cf_id_file", "central_cf_secret_file", "central_ca_file"):
        if getattr(cfg, name):
            values[name] = str(getattr(cfg, name).expanduser().absolute())
    lines = [f"{key} = {json.dumps(value, ensure_ascii=False)}" for key, value in values.items()]
    lines += ["", "[central_projects]"]
    lines += [f"{json.dumps(path, ensure_ascii=False)} = {json.dumps(alias)}"
              for path, alias in projects.items()]
    lines += ["", "[tags]"]
    lines += [f"{json.dumps(tag)} = {json.dumps(description, ensure_ascii=False)}"
              for tag, description in cfg.tags.items()]
    write_private(config_path, "\n".join(lines) + "\n")
    hooks = [install_hooks(cfg, config_path, source, apply=args.apply) for source in sources]
    output = {"enrolled": True, "device_id": cfg.central_device_id,
              "config": str(config_path), "hooks": hooks,
              "delivered": False, "service_started": False}
    if args.service_file:
        output["service"] = service_config(cfg, config_path, args.service_file, args.service_kind)
    else:
        output["next_step"] = "Generate service-config and explicitly run its activation_command for retries."
    return output
