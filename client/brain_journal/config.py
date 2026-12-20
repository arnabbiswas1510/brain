from __future__ import annotations

import os
import math
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .errors import ConfigError

DEFAULT_TAGS = {
    "tech": "Personal technology learning, software ideas and completed technical work.",
    "lifestyle": "Explicit personal routines, practical plans and everyday experiences.",
    "spirituality": "Explicitly discussed spiritual practices or ideas; never infer beliefs.",
    "health": "Explicit health topics; never infer diagnoses or medical conditions.",
}

def copilot_home() -> Path:
    return Path(os.environ.get("COPILOT_HOME", "~/.copilot")).expanduser()


@dataclass(frozen=True)
class Config:
    state_dir: Path = field(default_factory=lambda: Path.home() / ".local/state/brain-journal")
    timezone: str = "America/New_York"
    allowed_projects: tuple[Path, ...] = ()
    excluded_projects: tuple[Path, ...] = ()
    tags: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_TAGS))
    instructions: Path = field(default_factory=lambda: Path(__file__).with_name("instructions.md"))
    copilot_root: Path = field(default_factory=lambda: copilot_home() / "session-state")
    claude_root: Path = field(default_factory=lambda: Path.home() / ".claude/projects")
    model: str = ""
    provider: str = "active"
    api_key_env: str = "OPENAI_API_KEY"
    openai_url: str = "https://api.openai.com/v1/responses"
    mcp_config: Path = field(default_factory=lambda: copilot_home() / "mcp-config.json")
    mcp_server: str = "brain"
    timeout: float = 25.0
    http_transport: str = "urllib"
    scan_interval: float = 60.0
    max_input_chars: int = 24000
    delivery: str = "local"
    opt_in_tag: str = ""
    submit_immediately: bool = False
    immediate_wait_seconds: float = 5.0
    central_url: str = ""
    central_token_file: Path | None = None
    central_device_id: str = ""
    central_projects: dict[str, str] = field(default_factory=dict)
    central_allow_loopback_http: bool = False
    central_cf_id_file: Path | None = None
    central_cf_secret_file: Path | None = None
    central_ca_file: Path | None = None
    property_success_pattern: str = (
        r"Set property `block/tags` \(`[0-9a-fA-F-]{36}`\) = `\[[^\n`]+\]` "
        r"on `\[uuid:{block_id}\]`\."
    )

    @property
    def db_path(self) -> Path:
        return self.state_dir / "queue.sqlite3"


def validate_submission_config(cfg: Config) -> None:
    if (not isinstance(cfg.opt_in_tag, str)
            or (cfg.opt_in_tag and not re.fullmatch(r"#[A-Za-z][A-Za-z0-9_-]{0,31}", cfg.opt_in_tag))):
        raise ConfigError("config_opt_in_tag_invalid")
    if type(cfg.submit_immediately) is not bool:
        raise ConfigError("config_submit_immediately_must_be_bool")
    wait = cfg.immediate_wait_seconds
    if (isinstance(wait, bool) or not isinstance(wait, (int, float))
            or not math.isfinite(wait) or not 0 <= wait <= 10):
        raise ConfigError("config_immediate_wait_seconds_out_of_range")
    if cfg.submit_immediately and cfg.delivery != "central":
        raise ConfigError("config_immediate_requires_central")


def _path(value: str, base: Path) -> Path:
    path = Path(os.path.expandvars(value)).expanduser()
    return (base / path).resolve() if not path.is_absolute() else path.resolve()


def load_config(path: Path | None = None) -> Config:
    path = path or Path.home() / ".config/brain-journal/config.toml"
    if not path.exists():
        if path != Path.home() / ".config/brain-journal/config.toml":
            raise ConfigError("config_file_missing")
        return Config()
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError("config_unreadable_or_invalid") from exc
    known = set(Config.__dataclass_fields__)
    if set(data) - known:
        raise ConfigError("config_unknown_keys")
    kwargs = dict(data)
    for key in ("state_dir", "instructions", "copilot_root", "claude_root", "mcp_config",
                "central_token_file", "central_cf_id_file", "central_cf_secret_file", "central_ca_file"):
        if key in data:
            if not isinstance(data[key], str):
                raise ConfigError("config_path_must_be_string")
            kwargs[key] = _path(data[key], path.parent)
    for key in ("allowed_projects", "excluded_projects"):
        if key in data:
            if not isinstance(data[key], list) or not all(isinstance(v, str) for v in data[key]):
                raise ConfigError("config_projects_must_be_paths")
            kwargs[key] = tuple(_path(v, path.parent) for v in data[key])
    if "central_projects" in data:
        mapping = data["central_projects"]
        if not isinstance(mapping, dict) or any(not isinstance(k, str) or not isinstance(v, str)
                                                for k, v in mapping.items()):
            raise ConfigError("central_projects_invalid")
        kwargs["central_projects"] = {str(_path(k, path.parent)): v for k, v in mapping.items()}
    cfg = Config(**kwargs)
    validate_submission_config(cfg)
    if not isinstance(cfg.tags, dict) or not cfg.tags:
        raise ConfigError("config_tags_required")
    import re
    if any(not isinstance(k, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", k)
           or not isinstance(v, str) or not v.strip() or len(v) > 500
           for k, v in cfg.tags.items()):
        raise ConfigError("config_tags_invalid")
    try:
        ZoneInfo(cfg.timezone)
    except (ZoneInfoNotFoundError, TypeError, ValueError) as exc:
        raise ConfigError("config_timezone_invalid") from exc
    for key in ("model", "provider", "api_key_env", "openai_url", "mcp_server", "property_success_pattern"):
        if not isinstance(getattr(cfg, key), str):
            raise ConfigError("config_string_required")
    if cfg.provider not in ("active", "openai"):
        raise ConfigError("config_provider_invalid")
    if cfg.delivery not in ("local", "central"):
        raise ConfigError("config_delivery_invalid")
    if cfg.delivery == "central":
        from .central import validate_central_config
        validate_central_config(cfg)
    if cfg.http_transport not in ("urllib", "curl"):
        raise ConfigError("config_http_transport_invalid")
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", cfg.api_key_env):
        raise ConfigError("config_api_key_env_invalid")
    if cfg.property_success_pattern:
        try:
            re.compile(cfg.property_success_pattern)
        except re.error as exc:
            raise ConfigError("config_property_success_pattern_invalid") from exc
        if "{block_id}" not in cfg.property_success_pattern:
            raise ConfigError("config_property_pattern_requires_block_id")
    for key, lower, upper in (("timeout", 1, 120), ("scan_interval", 1, 86400),
                              ("max_input_chars", 100, 100000)):
        value = getattr(cfg, key)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not lower <= value <= upper:
            raise ConfigError("config_number_out_of_range")
    return cfg
