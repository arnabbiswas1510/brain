#!/usr/bin/env bash
set -euo pipefail
umask 077

# Supply deployment-specific locations privately; none are publication defaults.
: "${LOGSEQ_SYNC_REMOTE:?Set LOGSEQ_SYNC_REMOTE}"
: "${LOGSEQ_SYNC_REMOTE_DATA_DIR:?Set LOGSEQ_SYNC_REMOTE_DATA_DIR}"
: "${LOGSEQ_SYNC_GRAPH_ID:?Set LOGSEQ_SYNC_GRAPH_ID}"
: "${LOGSEQ_SYNC_LOCAL_DIR:?Set LOGSEQ_SYNC_LOCAL_DIR}"

LOCAL_DIR="$LOGSEQ_SYNC_LOCAL_DIR"
mkdir -p "$LOCAL_DIR"
chmod 700 "$LOCAL_DIR"
LOCK_DIR="$LOCAL_DIR/.sync-lock"
if ! mkdir "$LOCK_DIR" 2>/dev/null; then
  echo "A sync is already running or an old lock needs operator review." >&2
  exit 1
fi
trap 'rm -f "$LOCK_DIR/snapshot.tar" "$LOCK_DIR/index.sqlite" "$LOCK_DIR/db.sqlite"; rmdir "$LOCK_DIR"' EXIT

REMOTE_META_COMMAND=$(python3 - <<'PY'
import os
import shlex
from pathlib import PurePosixPath
root = PurePosixPath(os.environ["LOGSEQ_SYNC_REMOTE_DATA_DIR"])
graph = os.environ["LOGSEQ_SYNC_GRAPH_ID"]
if PurePosixPath(graph).name != graph or graph in ("", ".", ".."):
    raise SystemExit("A graph identifier, not a path, is required.")
print(shlex.join([
    "sudo", "stat", "-c", "%Y %s",
    str(root / "index.sqlite"), str(root / "graphs" / graph / "db.sqlite"),
]))
PY
)
REMOTE_META=$(ssh -o BatchMode=yes -o ConnectTimeout=10 "$LOGSEQ_SYNC_REMOTE" "$REMOTE_META_COMMAND")
STATE_FILE="$LOCAL_DIR/.sync-meta"
if [ -f "$STATE_FILE" ] && [ -f "$LOCAL_DIR/index.sqlite" ] && [ -f "$LOCAL_DIR/db.sqlite" ]; then
  if [ "$(cat "$STATE_FILE")" = "$REMOTE_META" ]; then
    exit 0
  fi
fi

REMOTE_COMMAND=$(python3 - <<'PY'
import os
import shlex
print(shlex.join([
    "sudo", "python3", "-",
    os.environ["LOGSEQ_SYNC_REMOTE_DATA_DIR"],
    os.environ["LOGSEQ_SYNC_GRAPH_ID"],
]))
PY
)

ssh -o BatchMode=yes -o ConnectTimeout=10 "$LOGSEQ_SYNC_REMOTE" "$REMOTE_COMMAND" <<'PY' > "$LOCK_DIR/snapshot.tar"
import sqlite3
import sys
import tarfile
import tempfile
from pathlib import Path

root = Path(sys.argv[1]).resolve()
graph = sys.argv[2]
if Path(graph).name != graph or graph in ("", ".", ".."):
    raise SystemExit("A graph identifier, not a path, is required.")
scratch = root / ".brain-sync"
scratch.mkdir(mode=0o700, exist_ok=True)
with tempfile.TemporaryDirectory(prefix="snapshot-", dir=scratch) as directory:
    directory = Path(directory)
    for source, filename in (
        (root / "index.sqlite", "index.sqlite"),
        (root / "graphs" / graph / "db.sqlite", "db.sqlite"),
    ):
        src = sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)
        dst = sqlite3.connect(directory / filename)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
    with tarfile.open(fileobj=sys.stdout.buffer, mode="w|") as archive:
        for filename in ("index.sqlite", "db.sqlite"):
            archive.add(directory / filename, arcname=filename)
PY

tar -xf "$LOCK_DIR/snapshot.tar" -C "$LOCK_DIR" index.sqlite db.sqlite
chmod 600 "$LOCK_DIR/index.sqlite" "$LOCK_DIR/db.sqlite"
mv -f "$LOCK_DIR/index.sqlite" "$LOCAL_DIR/index.sqlite"
mv -f "$LOCK_DIR/db.sqlite" "$LOCAL_DIR/db.sqlite"
printf '%s\n' "$REMOTE_META" > "$STATE_FILE"
date -u '+%Y-%m-%dT%H:%M:%SZ' > "$LOCAL_DIR/last_sync.txt"
