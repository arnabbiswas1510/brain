from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .config import Config
from .models import Conversation

SECRET_PATTERNS = (
    re.compile(r"-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)", re.S),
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
OPT_OUT = re.compile(
    r"^\s*(?:\[no-journal\]|/no-journal\b|(?:please\s+)?(?:do not|don't)\s+"
    r"(?:journal|log|save)\s+(?:this|our|my)\b)", re.I
)


@dataclass(frozen=True)
class PrivacyResult:
    allowed: bool
    reason: str | None
    question: str = ""
    answers: tuple[str, ...] = ()
    redactions: int = 0


def redact_secrets(text: str) -> tuple[str, int]:
    count = 0
    for pattern in SECRET_PATTERNS:
        text, found = pattern.subn("[REDACTED]", text)
        count += found
    return text, count


def _within(path: Path, parent: Path) -> bool:
    return path == parent or parent in path.parents


def project_allowed(project: str | None, cfg: Config) -> bool:
    if not project:
        return False
    path = Path(project).expanduser().resolve()
    if any(_within(path, p.resolve()) for p in cfg.excluded_projects):
        return False
    # Exact matching is deliberate: approving a parent must not approve every work repository.
    return any(path == p.resolve() for p in cfg.allowed_projects)


def check_conversation(conversation: Conversation, cfg: Config) -> PrivacyResult:
    if OPT_OUT.search(conversation.question):
        return PrivacyResult(False, "blocked_user_opt_out")
    if not project_allowed(conversation.project, cfg):
        return PrivacyResult(False, "blocked_project_not_allowlisted")
    combined = "\n".join((conversation.question, *conversation.answers))
    if len(combined) > cfg.max_input_chars:
        return PrivacyResult(False, "blocked_input_too_large")
    if CONFIDENTIAL.search(combined):
        return PrivacyResult(False, "blocked_confidential_content")
    question, n = redact_secrets(conversation.question)
    answers = []
    for answer in conversation.answers:
        redacted, found = redact_secrets(answer)
        answers.append(redacted)
        n += found
    if n:
        # Redaction is diagnostic, not permission to leak the surrounding secret context.
        return PrivacyResult(False, "blocked_secret_detected", redactions=n)
    return PrivacyResult(True, None, question, tuple(answers))


def safe_summary(summary: dict) -> bool:
    text = "\n".join([summary["title"], *summary["lines"]])
    return not CONFIDENTIAL.search(text) and redact_secrets(text)[1] == 0
