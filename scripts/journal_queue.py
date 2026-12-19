#!/usr/bin/env python3
"""Explicit operator-only queue inspection and safe recovery; never modifies note text."""
from __future__ import annotations

import argparse
import getpass
import json
from pathlib import Path
import re
import sys

if __package__:
    from .enroll_device import operator_request, private_token
else:
    from enroll_device import operator_request, private_token


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server", required=True, help="HTTPS origin of the Brain service")
    parser.add_argument("--operator-token-file", type=Path)
    parser.add_argument("action", choices=("notes", "devices", "health", "retry", "reconcile", "revoke"))
    parser.add_argument("--id", help="Exact note ID, or device ID for revoke")
    args = parser.parse_args(argv)
    action_path = "/journal/v1/admin/" + args.action
    method, body = "GET", None
    if args.action in ("retry", "reconcile", "revoke"):
        if not args.id or not re.fullmatch(r"[a-f0-9]{32}", args.id):
            parser.error("This action requires the exact 32-character hexadecimal --id.")
        if args.action == "revoke":
            action_path, method = "/journal/v1/admin/devices/" + args.id, "DELETE"
        else:
            action_path = "/journal/v1/admin/notes/" + args.id + "/" + args.action
            method, body = "POST", {}
    elif args.id:
        parser.error("--id is only valid for retry, reconcile and revoke.")
    try:
        token = private_token(args.operator_token_file) if args.operator_token_file else getpass.getpass("Brain operator token: ")
        result = operator_request(args.server, token, method, action_path, body)
    except (OSError, ValueError, EOFError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
