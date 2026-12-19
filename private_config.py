"""Read operator-owned private runtime configuration without built-in identities."""

import json
import re
import logging
from functools import wraps
from pathlib import Path

from config import DATA_DIR

log = logging.getLogger(__name__)


class PrivateConfigurationError(ValueError):
    """Private runtime configuration is absent or invalid."""


def _private_path(filename: str) -> Path:
    if Path(filename).name != filename or filename in ("", ".", ".."):
        raise PrivateConfigurationError("Private configuration is not configured.")
    return DATA_DIR / "private" / filename


def load_private_json(filename: str) -> dict:
    try:
        data = json.loads(_private_path(filename).read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            log.warning("Private JSON configuration must contain an object.")
            return {}
        return data
    except (OSError, ValueError, TypeError) as exc:
        log.warning("Private JSON configuration unavailable (%s).", type(exc).__name__)
        return {}


def private_profile() -> dict:
    profile = load_private_json("profile.json")
    for field in (
        "horoscope_prefixes", "horoscope_catalog", "authorized_editors",
        "document_aliases", "tax_defaults", "bequest_defaults", "living_will_subjects",
    ):
        if field in profile and not isinstance(profile[field], dict):
            log.warning("Private profile contains an invalid configuration section.")
            return {}
    for field in ("horoscope_prefixes", "document_aliases"):
        if any(not isinstance(value, str) for value in profile.get(field, {}).values()):
            log.warning("Private profile contains an invalid alias mapping.")
            return {}
    if any(
        not isinstance(value, dict)
        for value in profile.get("authorized_editors", {}).values()
    ):
        log.warning("Private profile contains an invalid editor mapping.")
        return {}
    return profile


def resolve_living_will_subject(person: str) -> dict | None:
    """Resolve one private subject; never select a different person by default."""
    if not isinstance(person, str) or not person.strip():
        return None
    query = person.strip().casefold()
    matches = []
    for key, subject in private_profile().get("living_will_subjects", {}).items():
        if not isinstance(subject, dict):
            continue
        aliases = subject.get("aliases", [])
        if not isinstance(aliases, list):
            continue
        section, label = subject.get("section"), subject.get("label")
        if not isinstance(section, str) or not section or not isinstance(label, str):
            continue
        if any(
            isinstance(alias, str) and alias.strip()
            and re.search(r"(?<!\w)" + re.escape(alias.strip().casefold()) + r"(?!\w)", query)
            for alias in [key, *aliases]
        ):
            matches.append({"section": section, "label": label})
    return matches[0] if len(matches) == 1 else None


def read_private_text(filename: str) -> str:
    try:
        return _private_path(filename).read_text(encoding="utf-8")
    except (OSError, ValueError) as exc:
        log.warning("Private text configuration unavailable (%s).", type(exc).__name__)
        return ""


def private_text(namespace: str, key: str) -> str:
    value = load_private_json(f"{namespace}_strings.json").get(key)
    if not isinstance(value, str):
        raise PrivateConfigurationError("Private configuration is not configured.")
    return value


def render_private_template(namespace: str, key: str, **values) -> str:
    try:
        return private_text(namespace, key).format(**values)
    except (KeyError, IndexError, ValueError, AttributeError):
        raise PrivateConfigurationError(
            "Private template is not configured correctly."
        ) from None


def private_api(namespace: str, *, mapping: bool = False):
    """Keep absent or malformed private templates out of public API responses."""
    def decorate(func):
        @wraps(func)
        def wrapped(*args, **kwargs):
            message = f"{namespace.capitalize()} private configuration is not configured."
            if not load_private_json(f"{namespace}_strings.json"):
                return {"error": message} if mapping else message
            try:
                return func(*args, **kwargs)
            except PrivateConfigurationError:
                return {"error": message} if mapping else message
        return wrapped
    return decorate
