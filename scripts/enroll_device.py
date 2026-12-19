#!/usr/bin/env python3
"""Create a one-use device invitation without displaying any credential."""
from __future__ import annotations

import argparse
import getpass
import json
import os
from pathlib import Path
import ssl
import stat
import sys
import urllib.error
import urllib.parse
import urllib.request


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def outside_repository(path: Path) -> None:
    if any((parent / ".git").exists() for parent in path.resolve().parents):
        raise ValueError("Credential files must be outside Git repositories.")


def private_token(path: Path) -> str:
    outside_repository(path)
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
        raise ValueError("Credential file must be a regular file with owner-only permissions.")
    if hasattr(os, "getuid") and info.st_uid != os.getuid():
        raise ValueError("Credential file must belong to the current user.")
    if info.st_size > 8192:
        raise ValueError("Credential file is unexpectedly large.")
    return path.read_text(encoding="utf-8").strip()


def server_url(value: str) -> str:
    try:
        parsed = urllib.parse.urlsplit(value)
        port = parsed.port
    except ValueError:
        raise ValueError("Invalid HTTPS server origin.") from None
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username
            or parsed.password or parsed.query or parsed.fragment
            or parsed.path not in ("", "/") or "\\" in value
            or any(c.isspace() or ord(c) < 32 for c in value)
            or (port is not None and not 1 <= port <= 65535)):
        raise ValueError("Use an HTTPS server origin without credentials, path, query or fragment.")
    return value.rstrip("/")


def operator_request(server: str, token: str, method: str, path: str, payload: dict | None = None) -> dict:
    if len(token) < 32 or not token.isascii() or any(ord(c) <= 32 or ord(c) == 127 for c in token):
        raise ValueError("A valid operator token is required.")
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
    access_id = os.environ.get("CF_ACCESS_CLIENT_ID", "")
    access_secret = os.environ.get("CF_ACCESS_CLIENT_SECRET", "")
    if bool(access_id) != bool(access_secret):
        raise ValueError("Both Cloudflare Access service-token environment variables are required.")
    if access_id:
        if any(not value.isascii() or any(ord(c) <= 32 or ord(c) == 127 for c in value)
               for value in (access_id, access_secret)):
            raise ValueError("Cloudflare Access credentials contain invalid header characters.")
        headers["CF-Access-Client-Id"] = access_id
        headers["CF-Access-Client-Secret"] = access_secret
    request = urllib.request.Request(
        server_url(server) + path,
        data=json.dumps(payload).encode() if payload is not None else None,
        headers=headers, method=method)
    opener = urllib.request.build_opener(
        NoRedirect(), urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    try:
        with opener.open(request, timeout=20) as response:
            body = response.read(65537)
            if len(body) > 65536:
                raise ValueError("Server returned an oversized response.")
            result = json.loads(body)
    except urllib.error.HTTPError as exc:
        exc.close()
        if 300 <= exc.code < 400:
            raise ValueError("Redirect refused. Configure authorized Cloudflare Access credentials.") from None
        raise ValueError(f"Operator request was not confirmed (HTTP {exc.code}).") from None
    except urllib.error.URLError:
        raise ValueError("Operator request was not confirmed; check HTTPS connectivity.") from None
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise ValueError("Server did not return valid JSON.") from None
    if not isinstance(result, dict):
        raise ValueError("Server did not return a valid receipt.")
    return result


def enroll(server: str, token: str, payload: dict) -> dict:
    result = operator_request(server, token, "POST", "/journal/v1/admin/enrollments", payload)
    if (not isinstance(result, dict) or not isinstance(result.get("enrollment_token"), str)
            or len(result["enrollment_token"]) < 32
            or not result["enrollment_token"].isascii()
            or any(ord(c) <= 32 or ord(c) == 127 for c in result["enrollment_token"])):
        raise ValueError("Server did not return a valid enrollment credential.")
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server", required=True, help="HTTPS origin of the existing Brain service")
    parser.add_argument("--label", required=True, help="Nonsecret device label")
    parser.add_argument("--project", action="append", required=True, help="Allowed nonsecret project alias; repeatable")
    parser.add_argument("--source", action="append", choices=("copilot", "claude"))
    parser.add_argument("--tag", action="append", choices=("tech", "lifestyle", "spirituality", "health"))
    parser.add_argument("--operator-token-file", type=Path, help="Owner-only file; otherwise prompt privately")
    parser.add_argument("--out", type=Path, required=True, help="New private invitation file; never overwritten")
    args = parser.parse_args(argv)
    try:
        server_url(args.server)
        outside_repository(args.out)
        # Reserve before requesting an invitation: do not strand one over an existing file.
        descriptor = os.open(args.out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as destination:
            token = private_token(args.operator_token_file) if args.operator_token_file else getpass.getpass("Brain operator token: ")
            result = enroll(args.server, token, {
                "label": args.label, "projects": args.project,
                "sources": args.source or ["copilot", "claude"],
                "tags": args.tag or ["tech"],
            })
            destination.write(result["enrollment_token"] + "\n")
            destination.flush()
            os.fsync(destination.fileno())
    except (OSError, ValueError, EOFError) as exc:
        args.out.unlink()
        print(str(exc), file=sys.stderr)
        return 1
    print(f"Created a one-use invitation in {args.out}. Transfer it privately to that device.")
    print("The invitation expires after 15 minutes. No hooks or services were installed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
