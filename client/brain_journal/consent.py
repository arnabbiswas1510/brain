"""Deterministic recognition of an operator-configured marker, never LLM intent."""
from __future__ import annotations

import re

from .capture import clean_user


def prose(text: str) -> str:
    """Conservatively omit Markdown examples, quoted history and link targets."""
    text = clean_user(text, preserve_whitespace=True)
    text = re.sub(r"<!--.*?(?:-->|$)", "", text, flags=re.S)
    for tag in ("blockquote", "pre", "code", "q"):
        text = re.sub(rf"<{tag}\b[^>]*>.*?(?:</{tag}>|$)", "", text, flags=re.S | re.I)
    lines = []
    fence = None
    quoted = False
    for line in text.splitlines(keepends=True):
        stripped = line.lstrip()
        delimiter = re.match(r"(`{3,}|~{3,})", stripped)
        if fence:
            if (delimiter and delimiter[1][0] == fence[0]
                    and len(delimiter[1]) >= len(fence)
                    and not stripped[len(delimiter[1]):].strip()):
                fence = None
            lines.append("\n")
            continue
        if delimiter:
            fence = delimiter[1]
            lines.append("\n")
            continue
        if not stripped.strip():
            quoted = False
        if stripped.startswith(">"):
            quoted = True
        if quoted or line.startswith(("    ", "\t")):
            lines.append("\n")
        else:
            lines.append(line)
    text = "".join(lines)
    # Backtick spans can cross lines. An unclosed span is conservatively ignored
    # through end of input, rather than treating its contents as consent.
    output = []
    i = 0
    while i < len(text):
        if text[i] == "\\" and i + 1 < len(text):
            output.append("  ")
            i += 2
        elif text[i] == "`":
            end = i
            while end < len(text) and text[end] == "`":
                end += 1
            run = text[i:end]
            closing = re.search(r"(?<!`)" + re.escape(run) + r"(?!`)", text[end:])
            i = end + closing.end() if closing else len(text)
            output.append(" ")
        else:
            output.append(text[i])
            i += 1
    text = "".join(output)
    text = re.sub(r'''(?<!\w)(?:"[^"\n]*"|'[^'\n]*'|“[^”\n]*”|‘[^’\n]*’)''', " ", text)
    text = re.sub(r"\]\([^)\n]*\)|\]\[[^\]\n]*\]|<[^>\n]*>", " ", text)
    text = re.sub(r"(?im)^\s{0,3}\[[^\]\n]+\]:[^\n]*", " ", text)
    return re.sub(r"(?i)(?:[a-z][a-z0-9+.-]*://|www\.)[^\s<>]+", " ", text)


def has_opt_in(question: str, tag: str) -> bool:
    if not tag:
        return True
    return bool(re.search(
        r"(?<![\w#/@\\:=?&%.-])" + re.escape(tag)
        + r"(?![\w#/@\\=%-]|\.\w)", prose(question), re.I,
    ))
