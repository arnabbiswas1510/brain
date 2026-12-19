"""
Read + Write Logseq DB (E2EE) integration for the Brain MCP Server.

Reads:
  Uses a locally synced read-only SQLite snapshot of the active Logseq DB graph
  (synced from logseq-selfhost-sync into DATA_DIR/logseq_db/), unwraps the
  per-graph AES-256-GCM key using the user's Logseq E2EE passphrase (matching
  Logseq DB's exact PBKDF2-SHA256 + AES-GCM + RSA-OAEP-4096-SHA256 scheme),
  walks the DataScript EAVT B-tree, and caches the decrypted graph in memory
  with automatic reload whenever db.sqlite updates.

Writes & Live Metadata:
  Calls logseq-selfhost-sync's official Logseq Server API v1 (/api/v1/graphs/{id}/...)
  with client-side E2EE Transit AES-256-GCM encryption. Because all writes go through
  logseq-sync's own DataScript transaction & validation engine, schema integrity,
  rolling checksums, and WebSocket synchronization remain the responsibility of
  the Logseq server.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import sqlite3
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from config import DATA_DIR

LOGSEQ_DB_DIR = Path(os.environ.get("LOGSEQ_DB_DIR", str(DATA_DIR / "logseq_db")))
LOGSEQ_GRAPH_ID = os.environ.get("LOGSEQ_GRAPH_ID", "").strip()
PASSPHRASE_FILE = DATA_DIR / "logseq_e2ee_passphrase.txt"
RAW_AES_KEY_FILE = DATA_DIR / "logseq_graph_aes_key.txt"

LOGSEQ_SYNC_URLS = [
    u.strip().rstrip("/")
    for u in [
        os.environ.get("LOGSEQ_SYNC_URL", "http://127.0.0.1:8787"),
        os.environ.get("LOGSEQ_SYNC_FALLBACK_URL", ""),
        os.environ.get("LOGSEQ_SYNC_PUBLIC_URL", ""),
    ]
    if u and u.strip()
]
LOGSEQ_API_TOKEN = os.environ.get("LOGSEQ_API_TOKEN", "").strip()
LOGSEQ_COGNITO_ISSUER = os.environ.get(
    "LOGSEQ_COGNITO_ISSUER",
    "https://cognito-idp.us-east-1.amazonaws.com/us-east-1_dtagLnju8",
)
LOGSEQ_COGNITO_CLIENT_ID = os.environ.get(
    "LOGSEQ_COGNITO_CLIENT_ID",
    "69cs1lgme7p8kbgld8n5kseii6",
)
LOGSEQ_TIMEZONE = os.environ.get("LOGSEQ_TIMEZONE", "America/New_York")

_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")

# ==================== TRANSIT-JSON DECODER ====================

_BASE_CHAR = 48
_CACHE_CODE_DIGITS = 44
_MAX_CACHE_SIZE = 44 * 44


def _is_cacheable(s: str, as_map_key: bool) -> bool:
    if len(s) < 4:
        return False
    if as_map_key:
        return True
    return s.startswith("~:") or s.startswith("~$") or s.startswith("~#")


def _decode_cache_idx(code: str) -> int:
    if len(code) == 2:
        return ord(code[1]) - _BASE_CHAR
    return (ord(code[1]) - _BASE_CHAR) * _CACHE_CODE_DIGITS + (ord(code[2]) - _BASE_CHAR)


def _transit_loads(raw_json: str) -> Any:
    raw = json.loads(raw_json)
    cache: list[str] = []

    def read_str(val: str, as_map_key: bool) -> str:
        if not val:
            return val
        if val[0] == "^" and val != "^ ":
            return cache[_decode_cache_idx(val)]
        if _is_cacheable(val, as_map_key):
            if len(cache) == _MAX_CACHE_SIZE:
                cache.clear()
            cache.append(val)
        return val

    def walk(node: Any, as_map_key: bool = False) -> Any:
        if isinstance(node, str):
            return read_str(node, as_map_key)
        if isinstance(node, list):
            if node and node[0] == "^ ":
                out = {}
                for i in range(1, len(node), 2):
                    k = walk(node[i], True)
                    v = walk(node[i + 1], False)
                    out[k] = v
                return out
            if len(node) == 2 and isinstance(node[0], str) and node[0].startswith("~#"):
                tag = read_str(node[0], True)
                return (tag, walk(node[1], False))
            return [walk(x, False) for x in node]
        if isinstance(node, dict):
            return {walk(k, True): walk(v, False) for k, v in node.items()}
        return node

    return walk(raw)


def _b64_transit(s: str) -> bytes:
    if s.startswith("~b"):
        s = s[2:]
    return base64.b64decode(s)


def _unwrap_transit_scalar(text: str) -> str:
    """Unwrap canonical Logseq Transit scalar quote ["~#'","<text>"] -> <text>."""
    if text.startswith('["~#\'",'):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list) and len(parsed) == 2 and parsed[0] == "~#'" and isinstance(parsed[1], str):
                return parsed[1]
        except Exception:
            pass
    return text


def _encrypt_e2ee_text(aes_key: bytes, text: str) -> str:
    """Encrypt plaintext string into Logseq's canonical Transit E2EE package."""
    iv = os.urandom(12)
    pt = json.dumps(["~#'", text], separators=(",", ":")).encode("utf-8")
    ct = AESGCM(aes_key).encrypt(iv, pt, None)
    return json.dumps(
        [
            "~b" + base64.b64encode(iv).decode("ascii"),
            "~b" + base64.b64encode(ct).decode("ascii"),
        ],
        separators=(",", ":"),
    )


def _decrypt_e2ee_text(aesgcm: AESGCM | None, val: Any) -> Any:
    """Decrypt a canonical Transit E2EE package and unwrap ["~#'", text]."""
    if aesgcm is None or not isinstance(val, str) or not val.startswith('["~b'):
        return val
    try:
        pair = json.loads(val)
        if isinstance(pair, list) and len(pair) == 2 and isinstance(pair[0], str) and isinstance(pair[1], str):
            iv = _b64_transit(pair[0])
            ct = _b64_transit(pair[1])
            decoded = aesgcm.decrypt(iv, ct, None).decode("utf-8", errors="replace")
            return _unwrap_transit_scalar(decoded)
    except Exception:
        return val
    return val


def _decrypt_json_recursive(aesgcm: AESGCM | None, obj: Any) -> Any:
    if aesgcm is None:
        return obj
    if isinstance(obj, str):
        return _decrypt_e2ee_text(aesgcm, obj)
    if isinstance(obj, list):
        return [_decrypt_json_recursive(aesgcm, x) for x in obj]
    if isinstance(obj, dict):
        return {k: _decrypt_json_recursive(aesgcm, v) for k, v in obj.items()}
    return obj


# ==================== E2EE KEY UNWRAPPING ====================


def _get_passphrase_or_raw_key() -> tuple[str | None, bytes | None]:
    raw_b64 = os.environ.get("LOGSEQ_GRAPH_AES_KEY", "").strip()
    if not raw_b64 and RAW_AES_KEY_FILE.exists():
        raw_b64 = RAW_AES_KEY_FILE.read_text(encoding="utf-8").strip()
    if raw_b64:
        return None, base64.b64decode(raw_b64)

    pw = os.environ.get("LOGSEQ_E2EE_PASSPHRASE", "")
    if pw:
        pw = pw.rstrip("\r\n")
    elif PASSPHRASE_FILE.exists():
        pw = PASSPHRASE_FILE.read_text(encoding="utf-8").rstrip("\r\n")
    return (pw if pw else None), None


def _unwrap_graph_aes_key(index_db_path: Path, graph_id: str | None) -> tuple[bytes, dict[str, Any]]:
    pw, raw_key = _get_passphrase_or_raw_key()

    con = sqlite3.connect(f"file:{index_db_path}?mode=ro", uri=True)
    try:
        if graph_id:
            g_row = con.execute(
                "SELECT graph_id, graph_name, user_id, schema_version, graph_e2ee, updated_at "
                "FROM graphs WHERE graph_id = ?",
                (graph_id,),
            ).fetchone()
        else:
            g_row = con.execute(
                "SELECT graph_id, graph_name, user_id, schema_version, graph_e2ee, updated_at "
                "FROM graphs ORDER BY updated_at DESC LIMIT 1"
            ).fetchone()

        if not g_row:
            raise RuntimeError("No Logseq graph found in index.sqlite.")

        u_row = con.execute(
            "SELECT username, email FROM users WHERE id = ?",
            (g_row[2],),
        ).fetchone()

        meta = {
            "graph_id": g_row[0],
            "graph_name": g_row[1],
            "user_id": g_row[2],
            "username": (u_row[0] if u_row and u_row[0] else os.environ.get("LOGSEQ_API_USERNAME", "")),
            "email": (u_row[1] if u_row and u_row[1] else os.environ.get("LOGSEQ_API_EMAIL", "")),
            "schema_version": g_row[3],
            "graph_e2ee": bool(g_row[4]),
            "updated_at": g_row[5],
        }

        if not meta["graph_e2ee"]:
            return b"", meta

        if raw_key is not None:
            return raw_key, meta

        if not pw:
            raise PermissionError(
                "Logseq E2EE passphrase is not configured yet. "
                f"Save your Logseq sync encryption password to {PASSPHRASE_FILE} (chmod 600) "
                "or set the LOGSEQ_E2EE_PASSPHRASE environment variable."
            )

        rsa_row = con.execute(
            "SELECT encrypted_private_key FROM user_rsa_keys WHERE user_id = ?",
            (meta["user_id"],),
        ).fetchone()
        aes_row = con.execute(
            "SELECT encrypted_aes_key FROM graph_aes_keys WHERE graph_id = ? AND user_id = ?",
            (meta["graph_id"], meta["user_id"]),
        ).fetchone()
    finally:
        con.close()

    if not rsa_row or not aes_row:
        raise RuntimeError("Missing user_rsa_keys or graph_aes_keys in index.sqlite.")

    epk = json.loads(rsa_row[0])
    if len(epk) == 4:
        version_str, salt_s, iv_s, ct_s = epk
        iterations = 600_000 if str(version_str) >= "20251210" else 100_000
    elif len(epk) == 3:
        salt_s, iv_s, ct_s = epk
        iterations = 100_000
    else:
        raise RuntimeError(f"Unsupported encrypted_private_key format (len={len(epk)}).")

    salt = _b64_transit(salt_s)
    iv = _b64_transit(iv_s)
    ct = _b64_transit(ct_s)

    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=iterations,
    )
    kek = kdf.derive(pw.encode("utf-8"))

    try:
        pkcs8_der = AESGCM(kek).decrypt(iv, ct, None)
    except InvalidTag as exc:
        raise PermissionError(
            "Failed to decrypt Logseq RSA private key — the E2EE passphrase does not match."
        ) from exc

    rsa_priv = serialization.load_der_private_key(pkcs8_der, password=None)

    eak_raw = aes_row[0]
    try:
        eak_parsed = json.loads(eak_raw)
        if isinstance(eak_parsed, list) and len(eak_parsed) == 2:
            enc_aes = _b64_transit(eak_parsed[1])
        elif isinstance(eak_parsed, str):
            enc_aes = _b64_transit(eak_parsed)
        else:
            raise ValueError("Unexpected encrypted_aes_key JSON shape")
    except json.JSONDecodeError:
        enc_aes = base64.b64decode(eak_raw)

    graph_aes_key = rsa_priv.decrypt(
        enc_aes,
        padding.OAEP(
            mgf=padding.MGF1(algorithm=hashes.SHA256()),
            algorithm=hashes.SHA256(),
            label=None,
        ),
    )
    return graph_aes_key, meta


# ==================== IN-MEMORY GRAPH INDEX ====================

_MULTI_ATTRS = {
    "~:block/tags",
    "~:block/refs",
    "~:logseq.property.class/extends",
}

_UUID_REF_RE = re.compile(r"(?:\(\(|\[\[)([0-9a-fA-F-]{36})(?:\)\)|\]\])")


class _LogseqGraphIndex:
    def __init__(self, db_path: Path, index_path: Path) -> None:
        aes_key, graph_meta = _unwrap_graph_aes_key(index_path, LOGSEQ_GRAPH_ID or None)
        self.meta = graph_meta
        self.aes_key = aes_key
        self.e2ee_enabled = graph_meta["graph_e2ee"]
        self.aesgcm = AESGCM(aes_key) if aes_key else None

        aesgcm = self.aesgcm

        def maybe_decrypt(val: Any) -> Any:
            return _decrypt_e2ee_text(aesgcm, val)

        entities: dict[int, dict[str, Any]] = defaultdict(dict)
        multi: dict[int, dict[str, list[Any]]] = defaultdict(lambda: defaultdict(list))

        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            row0 = con.execute("SELECT content FROM kvs WHERE addr = 0").fetchone()
            if not row0:
                raise RuntimeError("Invalid Logseq db.sqlite: missing root addr=0.")
            root_meta = _transit_loads(row0[0])
            eavt_root = root_meta["~:eavt"]

            stack = [eavt_root]
            datom_count = 0
            while stack:
                addr = stack.pop()
                row = con.execute("SELECT content, addresses FROM kvs WHERE addr = ?", (addr,)).fetchone()
                if not row:
                    continue
                content, addrs_json = row
                if addrs_json:
                    stack.extend(json.loads(addrs_json))
                else:
                    node = _transit_loads(content)
                    for datom in node.get("~:keys", []):
                        if len(datom) < 3:
                            continue
                        e, a, v = datom[0], datom[1], datom[2]
                        datom_count += 1
                        if a in _MULTI_ATTRS:
                            multi[e][a].append(v)
                        else:
                            entities[e][a] = maybe_decrypt(v)
        finally:
            con.close()

        self.datom_count = datom_count
        self.entities = entities
        self.multi = multi

        self.uuid_to_eid: dict[str, int] = {}
        self.eid_to_uuid: dict[int, str] = {}
        self.children: dict[int, list[int]] = defaultdict(list)
        self.backlinks: dict[int, set[int]] = defaultdict(set)
        self.pages: dict[int, dict[str, Any]] = {}
        self.journals: list[tuple[int, int]] = []  # (journal_day_int, eid)
        self.name_to_eid: dict[str, int] = {}
        self.title_lower_to_eid: dict[str, int] = {}

        for eid, attrs in entities.items():
            u = attrs.get("~:block/uuid")
            if isinstance(u, str):
                u_clean = (u[2:] if u.startswith("~u") else u).lower()
                self.uuid_to_eid[u_clean] = eid
                self.eid_to_uuid[eid] = u_clean

            parent = attrs.get("~:block/parent")
            if isinstance(parent, int) and parent != eid:
                self.children[parent].append(eid)

            for ref_eid in multi[eid].get("~:block/refs", []):
                if isinstance(ref_eid, int):
                    self.backlinks[ref_eid].add(eid)
            for tag_eid in multi[eid].get("~:block/tags", []):
                if isinstance(tag_eid, int):
                    self.backlinks[tag_eid].add(eid)

        for pid, kids in self.children.items():
            kids.sort(
                key=lambda k: (
                    str(entities[k].get("~:block/order", "zzzz")),
                    int(entities[k].get("~:block/created-at", 0) or 0),
                    k,
                )
            )

        for eid, attrs in entities.items():
            jday = attrs.get("~:block/journal-day")
            name = attrs.get("~:block/name")
            title = attrs.get("~:block/title")
            parent_page = attrs.get("~:block/page")
            is_builtin = bool(attrs.get("~:logseq.property/built-in?"))

            is_page = False
            if isinstance(jday, int):
                is_page = True
                self.journals.append((jday, eid))
            elif isinstance(name, str) and (parent_page is None or parent_page == eid):
                is_page = True

            if is_page:
                display_title = str(title or name or (self._format_jday(jday) if jday else f"Entity {eid}"))
                self.pages[eid] = {
                    "eid": eid,
                    "uuid": self.eid_to_uuid.get(eid, ""),
                    "title": display_title,
                    "name": str(name or display_title).lower(),
                    "journal_day": jday if isinstance(jday, int) else None,
                    "is_builtin": is_builtin,
                    "updated_at": int(attrs.get("~:block/updated-at", 0) or 0),
                    "created_at": int(attrs.get("~:block/created-at", 0) or 0),
                    "ident": attrs.get("~:db/ident"),
                }
                if isinstance(name, str):
                    self.name_to_eid[name.lower()] = eid
                self.title_lower_to_eid[display_title.lower()] = eid

        self.journals.sort(key=lambda x: x[0], reverse=True)
        self.max_page_updated_at: int = max(
            (p["updated_at"] for p in self.pages.values() if p["updated_at"] > 1_000_000_000_000),
            default=0,
        )

    @staticmethod
    def _format_jday(jday: int) -> str:
        s = str(jday)
        if len(s) == 8:
            return f"{s[0:4]}-{s[4:6]}-{s[6:8]}"
        return s

    def entity_title(self, eid: int) -> str:
        attrs = self.entities.get(eid, {})
        t = attrs.get("~:block/title") or attrs.get("~:block/name")
        if t:
            return str(t)
        ident = attrs.get("~:db/ident")
        if isinstance(ident, str):
            return ident.split("/")[-1]
        return f"#{eid}"

    def _resolve_inline_refs(self, text: str) -> str:
        def repl(m: re.Match[str]) -> str:
            target = self.uuid_to_eid.get(m.group(1).lower())
            if target is not None:
                return self.entity_title(target)
            return m.group(0)

        return _UUID_REF_RE.sub(repl, text)

    def _format_block_line(self, eid: int, include_uuids: bool = False) -> str:
        attrs = self.entities.get(eid, {})
        raw = str(attrs.get("~:block/title", "") or "").strip()
        text = self._resolve_inline_refs(raw)

        heading = attrs.get("~:logseq.property/heading")
        if isinstance(heading, int) and 1 <= heading <= 6 and text and not text.startswith("#"):
            text = f"{'#' * heading} {text}"

        status_eid = attrs.get("~:logseq.property/status")
        if isinstance(status_eid, int):
            st = self.entity_title(status_eid).upper()
            text = f"[{st}] {text}" if text else f"[{st}]"

        tag_eids = self.multi[eid].get("~:block/tags", [])
        tag_names = []
        for te in tag_eids:
            if isinstance(te, int):
                tname = self.entity_title(te)
                if tname and tname.lower() not in {"page", "block", "journal"}:
                    tag_names.append(f"#{tname}")
        if tag_names:
            text = f"{text}  {' '.join(tag_names)}" if text else " ".join(tag_names)

        prop_parts = []
        for k, v in attrs.items():
            if isinstance(k, str) and k.startswith("~:user.property/"):
                pname = k.split("/", 1)[1]
                pname = re.sub(r"-[A-Za-z0-9_-]{8}$", "", pname)
                if isinstance(v, int) and v in self.entities and "~:block/title" in self.entities[v]:
                    v_str = self.entity_title(v)
                else:
                    v_str = str(v)
                prop_parts.append(f"{pname}: {v_str}")
        if prop_parts:
            text = f"{text} ({', '.join(prop_parts)})" if text else f"({', '.join(prop_parts)})"

        if include_uuids:
            u = self.eid_to_uuid.get(eid, "")
            if u:
                text = f"{text} `[uuid:{u}]`" if text else f"`[uuid:{u}]`"

        return text

    def render_page(self, page_eid: int, max_blocks: int = 300, include_uuids: bool = False) -> str:
        pinfo = self.pages.get(page_eid)
        title = pinfo["title"] if pinfo else self.entity_title(page_eid)
        attrs = self.entities.get(page_eid, {})

        header_lines = [f"# {title}"]
        meta_bits = []
        page_uuid = self.eid_to_uuid.get(page_eid, "")
        if include_uuids and page_uuid:
            meta_bits.append(f"UUID: `{page_uuid}`")
        if pinfo and pinfo.get("journal_day"):
            meta_bits.append(f"Journal: {self._format_jday(pinfo['journal_day'])}")
        tag_eids = self.multi[page_eid].get("~:block/tags", [])
        tags = [
            self.entity_title(te)
            for te in tag_eids
            if isinstance(te, int) and self.entity_title(te).lower() not in {"page", "journal"}
        ]
        if tags:
            meta_bits.append("Tags: " + ", ".join(f"#{t}" for t in tags))
        upd = attrs.get("~:block/updated-at")
        if isinstance(upd, int) and upd > 1_000_000_000_000:
            dt = datetime.fromtimestamp(upd / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
            meta_bits.append(f"Updated: {dt}")
        if meta_bits:
            header_lines.append("*" + " | ".join(meta_bits) + "*")

        for k, v in attrs.items():
            if isinstance(k, str) and k.startswith("~:user.property/"):
                pname = re.sub(r"-[A-Za-z0-9_-]{8}$", "", k.split("/", 1)[1])
                v_str = (
                    self.entity_title(v)
                    if (isinstance(v, int) and v in self.entities and "~:block/title" in self.entities[v])
                    else str(v)
                )
                header_lines.append(f"- **{pname}:** {v_str}")

        body_lines: list[str] = []
        count = 0
        truncated = False
        visited: set[int] = {page_eid}

        def walk_children(parent_eid: int, depth: int) -> None:
            nonlocal count, truncated
            for cid in self.children.get(parent_eid, []):
                if cid in visited:
                    continue
                if count >= max_blocks:
                    truncated = True
                    return
                visited.add(cid)
                line = self._format_block_line(cid, include_uuids=include_uuids)
                if line:
                    indent = "  " * depth
                    sublines = line.splitlines()
                    body_lines.append(f"{indent}- {sublines[0]}")
                    for sl in sublines[1:]:
                        body_lines.append(f"{indent}  {sl}")
                    count += 1
                walk_children(cid, depth + 1)

        walk_children(page_eid, 0)

        if not body_lines:
            body_lines.append("*(No blocks on this page)*")
        if truncated:
            body_lines.append(f"\n*...truncated at {max_blocks} blocks (pass a higher max_blocks to read more).*")

        return "\n".join(header_lines) + "\n\n" + "\n".join(body_lines)

    def resolve_page(self, query: str, exact_only: bool = False) -> int | None:
        q = query.strip()
        if not q:
            return None

        if _UUID_RE.match(q):
            return self.uuid_to_eid.get(q.lower())

        digits = re.sub(r"[-_/]", "", q)
        if re.fullmatch(r"\d{8}", digits):
            jday = int(digits)
            for jd, eid in self.journals:
                if jd == jday:
                    return eid

        ql = q.lower()
        if ql in self.name_to_eid:
            return self.name_to_eid[ql]
        if ql in self.title_lower_to_eid:
            return self.title_lower_to_eid[ql]

        if exact_only:
            return None

        candidates = []
        for eid, pinfo in self.pages.items():
            if ql in pinfo["title"].lower() or ql in pinfo["name"]:
                candidates.append((pinfo["is_builtin"], len(pinfo["title"]), -pinfo["updated_at"], eid))
        if candidates:
            candidates.sort()
            return candidates[0][3]
        return None


# ==================== THREAD-SAFE CACHE ====================

_LOCK = threading.Lock()
_CACHED_KEY: tuple[int, int, str] | None = None
_CACHED_INDEX: _LogseqGraphIndex | None = None

# In-memory live registries so read-after-write works immediately before the
# 5-minute snapshot sync runs.
_LIVE_PAGES_BY_NAME: dict[str, tuple[str, str]] = {}  # lower_name -> (uuid, display_title)
_LIVE_DIRTY_PAGE_UUIDS: set[str] = set()
_LIVE_TAGS_BY_NAME: dict[str, dict[str, Any]] = {}
_LIVE_PROPS_BY_NAME: dict[str, dict[str, Any]] = {}


def _get_index() -> _LogseqGraphIndex:
    db_path = LOGSEQ_DB_DIR / "db.sqlite"
    index_path = LOGSEQ_DB_DIR / "index.sqlite"

    if not db_path.exists() or not index_path.exists():
        raise FileNotFoundError(
            f"Logseq DB snapshot not found in {LOGSEQ_DB_DIR}. "
            "Configure and run sync_logseq_db.sh to obtain a consistent private snapshot."
        )

    st = db_path.stat()
    pw, raw_key = _get_passphrase_or_raw_key()
    secret_bytes = raw_key if raw_key is not None else (pw or "").encode("utf-8")
    key_fp = hashlib.sha256(secret_bytes).hexdigest()[:16]
    cache_key = (st.st_mtime_ns, st.st_size, key_fp)

    global _CACHED_KEY, _CACHED_INDEX
    with _LOCK:
        if _CACHED_INDEX is not None and _CACHED_KEY == cache_key:
            return _CACHED_INDEX
        idx = _LogseqGraphIndex(db_path, index_path)
        _CACHED_INDEX = idx
        _CACHED_KEY = cache_key
        # New snapshot arrived; clear dirty markers that are now synced
        _LIVE_DIRTY_PAGE_UUIDS.clear()
        return idx


# ==================== LIVE LOGSEQ SERVER API V1 CLIENT ====================


def _b64u_json(obj: dict[str, Any]) -> str:
    return base64.urlsafe_b64encode(json.dumps(obj, separators=(",", ":")).encode("utf-8")).decode("ascii").rstrip("=")


def _build_auth_token(meta: dict[str, Any]) -> str:
    if LOGSEQ_API_TOKEN:
        return LOGSEQ_API_TOKEN
    hdr = {"alg": "none", "typ": "JWT"}
    pay = {
        "sub": meta["user_id"],
        "cognito:username": meta.get("username", os.environ.get("LOGSEQ_API_USERNAME", "")),
        "email": meta.get("email", os.environ.get("LOGSEQ_API_EMAIL", "")),
        "iss": LOGSEQ_COGNITO_ISSUER,
        "aud": LOGSEQ_COGNITO_CLIENT_ID,
        "client_id": LOGSEQ_COGNITO_CLIENT_ID,
        "token_use": "id",
        "scope": "logseq/read logseq/write *",
        "exp": 2147483647,
        "iat": 1700000000,
    }
    return f"{_b64u_json(hdr)}.{_b64u_json(pay)}.fakesig"


class _LogseqApiClient:
    """Thin client for logseq-selfhost-sync's Logseq Server API v1 with E2EE."""

    def __init__(self, idx: _LogseqGraphIndex) -> None:
        self.idx = idx
        self.meta = idx.meta
        self.graph_id = idx.meta["graph_id"]
        self.e2ee = idx.e2ee_enabled
        self.aes_key = idx.aes_key
        self.aesgcm = idx.aesgcm
        self.token = _build_auth_token(idx.meta)

    def enc(self, text: str) -> str:
        if not self.e2ee:
            return text
        return _encrypt_e2ee_text(self.aes_key, text)

    def named_payload(self, title: str, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        clean = title.strip()
        body: dict[str, Any] = {"title": self.enc(clean)}
        if self.e2ee:
            body["name"] = self.enc(clean.lower())
        if extra:
            body.update(extra)
        return body

    def encrypt_block_trees(self, trees: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for node in trees:
            title = str(node.get("title", "")).strip()
            if not title:
                continue
            item: dict[str, Any] = {"title": self.enc(title)}
            if node.get("uuid"):
                item["uuid"] = str(node["uuid"])
            children = node.get("children")
            if isinstance(children, list) and children:
                enc_kids = self.encrypt_block_trees(children)
                if enc_kids:
                    item["children"] = enc_kids
            out.append(item)
        return out

    def request(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        query: dict[str, Any] | None = None,
        timeout: int = 20,
    ) -> Any:
        rel = f"/api/v1/graphs/{self.graph_id}{path}"
        if query:
            qs = urllib.parse.urlencode({k: v for k, v in query.items() if v is not None and v != ""})
            if qs:
                rel = f"{rel}?{qs}"

        data = json.dumps(body, separators=(",", ":")).encode("utf-8") if body is not None else None
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/json",
        }
        if data is not None:
            headers["Content-Type"] = "application/json"

        last_err: Exception | None = None
        for base_url in LOGSEQ_SYNC_URLS:
            url = base_url + rel
            req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    raw = resp.read().decode("utf-8")
                    if not raw:
                        return {"ok": True, "status": resp.status}
                    parsed = json.loads(raw)
                    return _decrypt_json_recursive(self.aesgcm, parsed)
            except urllib.error.HTTPError as e:
                err_body = ""
                try:
                    err_body = e.read().decode("utf-8", errors="replace")
                except Exception:
                    pass
                # HTTP 4xx/5xx came from the live server — do not fail over to another URL
                raise RuntimeError(f"Logseq API {method.upper()} {path} failed (HTTP {e.code}): {err_body}") from e
            except Exception as e:
                retry_safe = method.upper() in ("GET", "HEAD")
                if not retry_safe:
                    raise RuntimeError(
                        "Logseq write outcome is unknown; no fallback URL was retried. "
                        "Read back the operation before submitting it again."
                    ) from e
                last_err = e
                continue

        raise RuntimeError(f"Could not reach Logseq sync API ({', '.join(LOGSEQ_SYNC_URLS)}): {last_err}")

    def list_all_tags(self) -> list[dict[str, Any]]:
        tags: list[dict[str, Any]] = []
        cursor = None
        for _ in range(20):
            res = self.request("GET", "/tags", query={"limit": 200, "cursor": cursor})
            batch = res.get("tags", [])
            tags.extend(batch)
            cursor = res.get("next-cursor")
            if not cursor or not batch:
                break
        with _LOCK:
            for t in tags:
                title = str(t.get("title", "")).strip()
                if title:
                    _LIVE_TAGS_BY_NAME[title.lower()] = t
                if t.get("ident"):
                    _LIVE_TAGS_BY_NAME[str(t["ident"]).lower()] = t
        return tags

    def list_all_properties(self) -> list[dict[str, Any]]:
        props: list[dict[str, Any]] = []
        cursor = None
        for _ in range(20):
            res = self.request("GET", "/properties", query={"limit": 200, "cursor": cursor})
            batch = res.get("properties", [])
            props.extend(batch)
            cursor = res.get("next-cursor")
            if not cursor or not batch:
                break
        with _LOCK:
            for p in props:
                title = str(p.get("title", "")).strip()
                if title:
                    _LIVE_PROPS_BY_NAME[title.lower()] = p
                if p.get("ident"):
                    _LIVE_PROPS_BY_NAME[str(p["ident"]).lower()] = p
        return props

    def find_page_live(self, name_or_uuid: str) -> dict[str, Any] | None:
        q = name_or_uuid.strip()
        if not q:
            return None
        if _UUID_RE.match(q):
            try:
                return self.request("GET", f"/pages/{q}")
            except Exception:
                return None

        ql = q.lower()
        # Only scan pages created/updated after our local SQLite snapshot (minus 10 min safety buffer)
        since_ms = max(0, self.idx.max_page_updated_at - 600_000) if self.idx.max_page_updated_at else None
        cursor = None
        for _ in range(5):
            qparams: dict[str, Any] = {"limit": 200, "cursor": cursor}
            if since_ms:
                qparams["updated-after"] = since_ms
            res = self.request("GET", "/pages", query=qparams)
            batch = res.get("blocks", res.get("pages", []))
            for p in batch:
                title = str(p.get("title", "")).strip()
                if title.lower() == ql:
                    with _LOCK:
                        _LIVE_PAGES_BY_NAME[ql] = (p["uuid"], title)
                    return p
            cursor = res.get("next-cursor")
            if not cursor or not batch:
                break
        return None


def _existing_native_journal(api: _LogseqApiClient, value: str) -> tuple[str, str, str] | None:
    """Resolve the exact native journal live using only the stock read API."""
    if not isinstance(value, str):
        raise ValueError("Journal date must be YYYY-MM-DD.")
    date = value.strip()
    if date == "today":
        date = datetime.now(ZoneInfo(LOGSEQ_TIMEZONE)).strftime("%Y-%m-%d")
    if not re.fullmatch(r"[1-9]\d{3}-\d{2}-\d{2}", date):
        raise ValueError("Journal date must be YYYY-MM-DD, years 1000-9999.")
    parsed = datetime.strptime(date, "%Y-%m-%d").date()
    if parsed.isoformat() != date:
        raise ValueError("Journal date must be YYYY-MM-DD.")
    expected = f"00000001-{parsed.year:04d}-{parsed.month:02d}{parsed.day:02d}-0000-000000000000"
    try:
        result = api.request("GET", f"/pages/{expected}")
    except RuntimeError as exc:
        cause = exc.__cause__
        if isinstance(cause, urllib.error.HTTPError) and cause.code == 404:
            return None
        raise
    if (not isinstance(result, dict) or result.get("uuid") != expected
            or not isinstance(result.get("title"), str) or not result["title"].strip()):
        raise RuntimeError("The live page response did not confirm the requested native journal.")
    title = result["title"]
    with _LOCK:
        _LIVE_PAGES_BY_NAME[date] = (expected, title)
        _LIVE_PAGES_BY_NAME[title.lower()] = (expected, title)
    return expected, title, date


# ==================== MARKDOWN & ENTITY RESOLUTION HELPERS ====================


def _parse_markdown_to_block_trees(content: str) -> list[dict[str, Any]]:
    """Parse indented Markdown bullets or plain paragraphs into recursive BlockTrees.

    Preserves fenced code blocks (``` ... ```) intact inside their parent block.
    """
    if not content or not content.strip():
        return []

    lines = content.replace("\r\n", "\n").split("\n")
    roots: list[dict[str, Any]] = []
    # stack of (indent_level, block_dict)
    stack: list[tuple[int, dict[str, Any]]] = []

    in_code_fence = False
    code_buf: list[str] = []
    code_indent = 0

    def attach(indent: int, text: str) -> dict[str, Any]:
        node: dict[str, Any] = {"title": text, "children": []}
        while stack and stack[-1][0] >= indent:
            stack.pop()
        if stack:
            stack[-1][1]["children"].append(node)
        else:
            roots.append(node)
        stack.append((indent, node))
        return node

    for raw_line in lines:
        expanded = raw_line.replace("\t", "  ")
        stripped = expanded.strip()

        if stripped.startswith("```"):
            if not in_code_fence:
                in_code_fence = True
                code_indent = len(expanded) - len(expanded.lstrip(" "))
                code_buf = [stripped]
            else:
                code_buf.append(stripped)
                in_code_fence = False
                block_text = "\n".join(code_buf)
                code_buf = []
                attach(code_indent, block_text)
            continue

        if in_code_fence:
            code_buf.append(raw_line)
            continue

        if not stripped:
            continue

        indent = len(expanded) - len(expanded.lstrip(" "))
        m = re.match(r"^[-*+]\s+(.*)$", stripped)
        if m:
            text = m.group(1).strip()
            if text:
                attach(indent, text)
        else:
            attach(indent, stripped)

    if in_code_fence and code_buf:
        attach(code_indent, "\n".join(code_buf))

    def prune_empty_children(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
        cleaned = []
        for n in nodes:
            item: dict[str, Any] = {"title": n["title"]}
            if n.get("children"):
                item["children"] = prune_empty_children(n["children"])
            cleaned.append(item)
        return cleaned

    return prune_empty_children(roots)


def _normalize_blocks_input(content: str = "", blocks: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    if blocks is not None:
        if not isinstance(blocks, list) or not blocks:
            raise ValueError("`blocks` must be a non-empty list of block objects ({'title': ..., 'children': [...]})")
        return blocks
    trees = _parse_markdown_to_block_trees(content)
    if not trees:
        raise ValueError("Provide either non-empty `content` or `blocks`.")
    return trees


def _resolve_page_uuid(
    idx: _LogseqGraphIndex,
    api: _LogseqApiClient,
    page_id_or_name: str,
    *,
    allow_live_scan: bool = True,
    exact_only: bool = True,
) -> tuple[str | None, str]:
    """Return (uuid, display_title) for a page/journal selector, checking live cache, local snapshot, and live API."""
    q = page_id_or_name.strip()
    if not q:
        return None, ""

    if _UUID_RE.match(q):
        eid = idx.uuid_to_eid.get(q.lower())
        title = idx.entity_title(eid) if eid is not None else q
        return q.lower(), title

    # Date keywords: today / yesterday
    ql = q.lower()
    if ql in ("today", "yesterday"):
        tz = ZoneInfo(LOGSEQ_TIMEZONE)
        now = datetime.now(tz)
        if ql == "yesterday":
            from datetime import timedelta
            now = now - timedelta(days=1)
        q = now.strftime("%Y-%m-%d")
        ql = q.lower()

    digits = re.sub(r"[-_/]", "", q)
    if re.fullmatch(r"\d{8}", digits):
        explicit = datetime.strptime(digits, "%Y%m%d").date().isoformat()
        native = _existing_native_journal(api, explicit)
        if native is None:
            return None, explicit
        return native[0], native[1]

    with _LOCK:
        if ql in _LIVE_PAGES_BY_NAME:
            return _LIVE_PAGES_BY_NAME[ql]

    eid = idx.resolve_page(q, exact_only=exact_only)
    if eid is not None:
        u = idx.eid_to_uuid.get(eid)
        if u:
            return u, idx.pages.get(eid, {}).get("title", idx.entity_title(eid))

    if allow_live_scan:
        # Also check formatted journal title like "Dec 15th, 2026" if date was given
        digits = re.sub(r"[-_/]", "", q)
        candidates = [q]
        if re.fullmatch(r"\d{8}", digits):
            dt = datetime.strptime(digits, "%Y%m%d")
            day = dt.day
            suffix = "th" if 11 <= day <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")
            candidates.append(dt.strftime(f"%b {day}{suffix}, %Y"))
            candidates.append(dt.strftime("%Y-%m-%d"))
        for cand in candidates:
            live = api.find_page_live(cand)
            if live and live.get("uuid"):
                return live["uuid"], str(live.get("title", cand))

    return None, q


def _resolve_property_id(api: _LogseqApiClient, prop_id_or_name: str) -> tuple[str, str]:
    """Resolve a property name/ident/UUID to (uuid, ident_or_uuid).

    Path endpoints (/blocks/:id/properties/:prop-id, /properties/:prop-id) require
    a slash-free UUID rather than a URL-encoded ident like block%2Ftags.
    """
    q = prop_id_or_name.strip()
    if not q:
        raise ValueError("property_id_or_name cannot be empty.")
    if _UUID_RE.match(q):
        return q.lower(), q.lower()

    builtins = {
        "tags": "block/tags",
        "tag": "block/tags",
        "status": "logseq.property/status",
        "priority": "logseq.property/priority",
        "scheduled": "logseq.property/scheduled",
        "deadline": "logseq.property/deadline",
        "alias": "block/alias",
        "icon": "logseq.property/icon",
        "heading": "logseq.property/heading",
        "description": "logseq.property/description",
        "url": "logseq.property/url",
    }
    ql = q.lower()
    lookup_key = builtins.get(ql, ql)

    with _LOCK:
        cached = _LIVE_PROPS_BY_NAME.get(lookup_key) or _LIVE_PROPS_BY_NAME.get(ql)
    if cached and cached.get("uuid"):
        return cached["uuid"], (cached.get("ident") or cached["uuid"])

    props = api.list_all_properties()
    for prop in props:
        ptitle = str(prop.get("title", "")).strip().lower()
        pident = str(prop.get("ident", "")).strip().lower()
        if lookup_key in (ptitle, pident) or ql in (ptitle, pident):
            return prop["uuid"], (prop.get("ident") or prop["uuid"])

    raise ValueError(f"Property `{prop_id_or_name}` not found. Use `logseq_list_properties` or `logseq_create_property`.")


def _resolve_tag_id(api: _LogseqApiClient, tag_id_or_name: str) -> str:
    q = tag_id_or_name.strip().lstrip("#")
    if not q:
        raise ValueError("tag_id_or_name cannot be empty.")
    if _UUID_RE.match(q) or "/" in q:
        return q
    ql = q.lower()
    with _LOCK:
        cached = _LIVE_TAGS_BY_NAME.get(ql)
    if cached:
        return cached["uuid"]
    tags = api.list_all_tags()
    for t in tags:
        if str(t.get("title", "")).strip().lower() == ql:
            return t["uuid"]
    raise ValueError(f"Tag `{tag_id_or_name}` not found. Use `logseq_list_tags` or `logseq_create_tag` first.")


def _resolve_property_value(idx: _LogseqGraphIndex, api: _LogseqApiClient, prop_id: str, value: Any) -> Any:
    """Resolve plaintext tag/page titles in ref property values to UUIDs on E2EE graphs."""
    if not api.e2ee:
        return value

    is_tags = prop_id in ("block/tags", "tags", "tag")

    def resolve_one(v: Any) -> Any:
        if not isinstance(v, str):
            return v
        s = v.strip()
        if not s or _UUID_RE.match(s) or "/" in s:
            return s
        if is_tags:
            sl = s.lstrip("#").lower()
            with _LOCK:
                cached = _LIVE_TAGS_BY_NAME.get(sl)
            if cached:
                return cached["uuid"]
            tags = api.list_all_tags()
            for t in tags:
                if str(t.get("title", "")).strip().lower() == sl:
                    return t["uuid"]
        return s

    if is_tags:
        if isinstance(value, list):
            return [resolve_one(x) for x in value]
        return resolve_one(value)
    return value


def _parse_date_to_epoch_ms(date_str: str) -> int | None:
    s = date_str.strip()
    if not s:
        return None
    if s.isdigit():
        n = int(s)
        return n if n > 10_000_000_000 else n * 1000
    tz = ZoneInfo(LOGSEQ_TIMEZONE)
    for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S"):
        try:
            dt = datetime.strptime(s, fmt).replace(tzinfo=tz)
            return int(dt.timestamp() * 1000)
        except ValueError:
            continue
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=tz)
        return int(dt.timestamp() * 1000)
    except ValueError as exc:
        raise ValueError(f"Could not parse date `{date_str}`. Use YYYY-MM-DD or ISO-8601.") from exc


def _collect_block_summary(blocks: list[dict[str, Any]], depth: int = 0) -> list[str]:
    lines: list[str] = []
    for b in blocks:
        u = b.get("uuid", "")
        t = str(b.get("title", "")).replace("\n", " / ")
        if len(t) > 140:
            t = t[:140] + "..."
        indent = "  " * depth
        lines.append(f"{indent}- {t} `[uuid:{u}]`")
        kids = b.get("children") or []
        if kids:
            lines.extend(_collect_block_summary(kids, depth + 1))
    return lines


def _render_live_page_blocks(page_title: str, page_uuid: str, blocks: list[dict[str, Any]], include_uuids: bool) -> str:
    header = [f"# {page_title}"]
    meta = ["*Live from logseq-sync*"]
    if include_uuids:
        meta.insert(0, f"UUID: `{page_uuid}`")
    header.append(" | ".join(meta))

    lines: list[str] = []

    def walk(nodes: list[dict[str, Any]], depth: int) -> None:
        for b in nodes:
            t = str(b.get("title", "") or "").strip()
            u = b.get("uuid", "")
            indent = "  " * depth
            suffix = f" `[uuid:{u}]`" if (include_uuids and u) else ""
            sublines = t.splitlines() if t else [""]
            lines.append(f"{indent}- {sublines[0]}{suffix}")
            for sl in sublines[1:]:
                lines.append(f"{indent}  {sl}")
            kids = b.get("children") or []
            if kids:
                walk(kids, depth + 1)

    walk(blocks, 0)
    if not lines:
        lines.append("*(No blocks on this page)*")
    return "\n".join(header) + "\n\n" + "\n".join(lines)


# ==================== PUBLIC MCP READ & DISCOVERY FUNCTIONS ====================


def logseq_status() -> str:
    db_path = LOGSEQ_DB_DIR / "db.sqlite"
    last_sync_file = LOGSEQ_DB_DIR / ".last_sync"
    last_sync = last_sync_file.read_text(encoding="utf-8").strip() if last_sync_file.exists() else "unknown"

    try:
        idx = _get_index()
    except Exception as e:
        return (
            "# Logseq DB Status: Not Ready\n"
            f"- **DB Snapshot:** `{db_path}` ({'present' if db_path.exists() else 'missing'})\n"
            f"- **Last Sync from tiny:** {last_sync}\n"
            f"- **Error:** {e}"
        )

    write_status = "Unavailable"
    try:
        api = _LogseqApiClient(idx)
        res = api.request("GET", "/pages", query={"limit": 1}, timeout=5)
        if isinstance(res, dict):
            write_status = f"Connected ({LOGSEQ_SYNC_URLS[0]}, E2EE Read+Write Ready)"
    except Exception as e:
        write_status = f"Error: {e}"

    user_pages = sum(1 for p in idx.pages.values() if not p["is_builtin"] and p["journal_day"] is None)
    latest_j = idx._format_jday(idx.journals[0][0]) if idx.journals else "none"
    return (
        "# Logseq DB Status: Connected (Read + Write)\n"
        f"- **Graph:** `{idx.meta['graph_name']}` (`{idx.meta['graph_id']}`)\n"
        f"- **E2EE Encryption:** {'Active (AES-256-GCM)' if idx.e2ee_enabled else 'Plaintext'}\n"
        f"- **Live Write API:** {write_status}\n"
        f"- **Last Local Snapshot Sync:** {last_sync}\n"
        f"- **Pages:** {user_pages} | **Journals:** {len(idx.journals)} (latest: {latest_j}) | **Datoms:** {idx.datom_count:,}"
    )


def logseq_search(query: str, limit: int = 10) -> str:
    try:
        idx = _get_index()
    except Exception as e:
        return f"Logseq DB unavailable: {e}"

    q = query.strip()
    if not q:
        return "Please provide a search query."

    terms = [t.lower() for t in q.split() if t.strip()]
    ql = q.lower()

    page_hits: list[tuple[int, int, int]] = []
    for eid, pinfo in idx.pages.items():
        if pinfo["is_builtin"]:
            continue
        tl = pinfo["title"].lower()
        if ql in tl:
            score = 100 if tl == ql else 50
            page_hits.append((score, pinfo["updated_at"], eid))
        elif len(terms) > 1 and all(t in tl for t in terms):
            page_hits.append((30, pinfo["updated_at"], eid))

    page_hits.sort(key=lambda x: (x[0], x[1]), reverse=True)

    blocks_by_page: dict[int, list[str]] = defaultdict(list)
    for eid, attrs in idx.entities.items():
        if eid in idx.pages:
            continue
        title = attrs.get("~:block/title")
        if not isinstance(title, str) or not title:
            continue
        tl = title.lower()
        if ql in tl or (len(terms) > 1 and all(t in tl for t in terms)):
            page_eid = attrs.get("~:block/page")
            if not isinstance(page_eid, int):
                page_eid = attrs.get("~:block/parent", eid)
            snippet = idx._resolve_inline_refs(title).strip()
            if len(snippet) > 220:
                snippet = snippet[:220] + "..."
            if len(blocks_by_page[page_eid]) < 4:
                blocks_by_page[page_eid].append(snippet)

    out = [f"# Logseq Search Results for `{q}`"]
    shown_pages: set[int] = set()
    results_count = 0

    for _score, _upd, peid in page_hits:
        if results_count >= limit:
            break
        pinfo = idx.pages[peid]
        shown_pages.add(peid)
        kind = f"Journal {idx._format_jday(pinfo['journal_day'])}" if pinfo["journal_day"] else "Page"
        out.append(f"\n### {pinfo['title']} ({kind}) — *Title Match* `[uuid:{pinfo['uuid']}]`")
        snippets = blocks_by_page.get(peid, [])
        if snippets:
            for s in snippets:
                out.append(f"> {s}")
        else:
            for cid in idx.children.get(peid, [])[:2]:
                line = idx._format_block_line(cid)
                if line:
                    out.append(f"> {line[:200]}")
        results_count += 1

    remaining_pages = [
        (idx.pages.get(peid, {}).get("updated_at", 0), peid, snips)
        for peid, snips in blocks_by_page.items()
        if peid not in shown_pages
    ]
    remaining_pages.sort(key=lambda x: x[0], reverse=True)

    for _upd, peid, snips in remaining_pages:
        if results_count >= limit:
            break
        pinfo = idx.pages.get(peid)
        ptitle = pinfo["title"] if pinfo else idx.entity_title(peid)
        puuid = pinfo["uuid"] if pinfo else idx.eid_to_uuid.get(peid, "")
        kind = f"Journal {idx._format_jday(pinfo['journal_day'])}" if (pinfo and pinfo.get("journal_day")) else "Page"
        out.append(f"\n### {ptitle} ({kind}) `[uuid:{puuid}]`")
        for s in snips:
            out.append(f"> {s}")
        results_count += 1

    if results_count == 0:
        return f"No Logseq notes found matching `{q}`."

    return "\n".join(out)


def logseq_read_page(page_or_journal: str, max_blocks: int = 300, include_uuids: bool = False) -> str:
    try:
        idx = _get_index()
    except Exception as e:
        return f"Logseq DB unavailable: {e}"

    api = _LogseqApiClient(idx)
    # Check if page was recently mutated via MCP or is missing from local snapshot
    page_uuid, page_title = _resolve_page_uuid(idx, api, page_or_journal, allow_live_scan=False, exact_only=True)
    if page_uuid and page_uuid in _LIVE_DIRTY_PAGE_UUIDS:
        try:
            res = api.request("GET", f"/pages/{page_uuid}/blocks", query={"limit": min(max_blocks, 500)})
            return _render_live_page_blocks(page_title, page_uuid, res.get("blocks", []), include_uuids)
        except Exception:
            pass

    eid = idx.resolve_page(page_or_journal)
    if eid is not None:
        return idx.render_page(eid, max_blocks=max(10, min(max_blocks, 1500)), include_uuids=include_uuids)

    # Fallback: live lookup on logseq-sync (e.g. newly created page before snapshot sync)
    live_uuid, live_title = _resolve_page_uuid(idx, api, page_or_journal, allow_live_scan=True, exact_only=True)
    if live_uuid:
        try:
            res = api.request("GET", f"/pages/{live_uuid}/blocks", query={"limit": min(max_blocks, 500)})
            return _render_live_page_blocks(live_title, live_uuid, res.get("blocks", []), include_uuids)
        except Exception as e:
            return f"Found live page `{live_title}` (`{live_uuid}`), but failed to fetch blocks: {e}"

    return f"Logseq page or journal `{page_or_journal}` not found. Try `logseq_list_pages` or `logseq_search`."


def logseq_recent_journals(count: int = 7) -> str:
    try:
        idx = _get_index()
    except Exception as e:
        return f"Logseq DB unavailable: {e}"

    count = max(1, min(count, 30))
    if not idx.journals:
        return "No journal entries found in Logseq DB."

    sections = [f"# Recent Logseq Journals (Latest {min(count, len(idx.journals))})"]
    for _jday, eid in idx.journals[:count]:
        sections.append("\n---\n" + idx.render_page(eid, max_blocks=120))
    return "\n".join(sections)


def logseq_list_pages(query: str = "", limit: int = 50) -> str:
    try:
        idx = _get_index()
    except Exception as e:
        return f"Logseq DB unavailable: {e}"

    ql = query.strip().lower()
    limit = max(1, min(limit, 200))

    items = []
    for eid, pinfo in idx.pages.items():
        if pinfo["is_builtin"] or pinfo["journal_day"] is not None:
            continue
        if ql and ql not in pinfo["title"].lower() and ql not in pinfo["name"]:
            continue
        block_cnt = len(idx.children.get(eid, []))
        bl_cnt = len(idx.backlinks.get(eid, set()))
        items.append((pinfo["updated_at"], block_cnt, bl_cnt, pinfo["title"], pinfo["uuid"]))

    items.sort(key=lambda x: x[0], reverse=True)
    if not items:
        return f"No Logseq pages found matching `{query}`." if ql else "No pages found."

    lines = [f"# Logseq Pages ({min(limit, len(items))} of {len(items)})"]
    for upd, bcnt, blcnt, title, puuid in items[:limit]:
        dt = datetime.fromtimestamp(upd / 1000, tz=timezone.utc).strftime("%Y-%m-%d") if upd > 1_000_000_000_000 else ""
        lines.append(
            f"- **{title}** `[uuid:{puuid}]` — {bcnt} top blocks, {blcnt} refs" + (f" (updated {dt})" if dt else "")
        )
    return "\n".join(lines)


def logseq_get_backlinks(page_name: str, limit: int = 25) -> str:
    try:
        idx = _get_index()
    except Exception as e:
        return f"Logseq DB unavailable: {e}"

    target_eid = idx.resolve_page(page_name)
    if target_eid is None:
        return f"Logseq page or tag `{page_name}` not found."

    target_title = idx.entity_title(target_eid)
    refs = list(idx.backlinks.get(target_eid, set()))
    if not refs:
        return f"No backlinks or tagged blocks found for `{target_title}`."

    refs.sort(key=lambda e: int(idx.entities.get(e, {}).get("~:block/updated-at", 0) or 0), reverse=True)
    limit = max(1, min(limit, 100))

    lines = [f"# Backlinks & Tagged Blocks for `{target_title}` ({min(limit, len(refs))} of {len(refs)})"]
    for reid in refs[:limit]:
        attrs = idx.entities.get(reid, {})
        peid = attrs.get("~:block/page")
        src_page = (
            idx.entity_title(peid)
            if isinstance(peid, int)
            else (idx.entity_title(reid) if reid in idx.pages else "Unknown")
        )
        snippet = idx._format_block_line(reid)
        if len(snippet) > 260:
            snippet = snippet[:260] + "..."
        lines.append(f"- **[{src_page}]** {snippet}")
    return "\n".join(lines)


def logseq_list_tags(query: str = "", limit: int = 100) -> str:
    try:
        idx = _get_index()
        api = _LogseqApiClient(idx)
        tags = api.list_all_tags()
    except Exception as e:
        return f"Failed to list Logseq tags: {e}"

    ql = query.strip().lower()
    filtered = [
        t for t in tags
        if not ql or ql in str(t.get("title", "")).lower() or ql in str(t.get("ident", "")).lower()
    ]
    limit = max(1, min(limit, 300))
    if not filtered:
        return f"No tags found matching `{query}`." if ql else "No tags found."

    lines = [f"# Logseq Tags ({min(limit, len(filtered))} of {len(filtered)})"]
    for t in filtered[:limit]:
        ident = f" (`{t['ident']}`)" if t.get("ident") else ""
        lines.append(f"- **#{t.get('title', '')}** `[uuid:{t.get('uuid', '')}]`{ident}")
    return "\n".join(lines)


def logseq_list_properties(query: str = "", limit: int = 100) -> str:
    try:
        idx = _get_index()
        api = _LogseqApiClient(idx)
        props = api.list_all_properties()
    except Exception as e:
        return f"Failed to list Logseq properties: {e}"

    ql = query.strip().lower()
    filtered = [
        p for p in props
        if not ql or ql in str(p.get("title", "")).lower() or ql in str(p.get("ident", "")).lower()
    ]
    limit = max(1, min(limit, 300))
    if not filtered:
        return f"No properties found matching `{query}`." if ql else "No properties found."

    lines = [f"# Logseq Properties ({min(limit, len(filtered))} of {len(filtered)})"]
    for p in filtered[:limit]:
        choices = p.get("choices") or []
        choice_str = ""
        if choices:
            cnames = [str(c.get("title", c.get("ident", ""))) for c in choices[:10]]
            choice_str = f" | choices: {', '.join(cnames)}"
        lines.append(
            f"- **{p.get('title', '')}** (`{p.get('ident', '')}`) `[uuid:{p.get('uuid', '')}]` "
            f"— type: `{p.get('type', 'default')}`, cardinality: `{p.get('cardinality', '')}`{choice_str}"
        )
    return "\n".join(lines)


def logseq_list_tasks(status: str = "", priority: str = "", limit: int = 50) -> str:
    try:
        idx = _get_index()
        api = _LogseqApiClient(idx)
        res = api.request(
            "GET",
            "/tasks",
            query={
                "limit": max(1, min(limit, 200)),
                "status": status.strip().lower() or None,
                "priority": priority.strip().lower() or None,
            },
        )
    except Exception as e:
        return f"Failed to list Logseq tasks: {e}"

    tasks = res.get("tasks", [])
    if not tasks:
        return "No matching tasks found in Logseq DB."

    lines = [f"# Logseq Tasks ({len(tasks)})"]
    for t in tasks:
        st = (t.get("status") or {}).get("title") or (t.get("status") or {}).get("ident") or "TODO"
        pr = (t.get("priority") or {}).get("title") or ""
        pr_str = f" [{pr}]" if pr else ""
        sched = ""
        if t.get("scheduled"):
            sched = f" | scheduled: {datetime.fromtimestamp(t['scheduled']/1000, tz=ZoneInfo(LOGSEQ_TIMEZONE)).strftime('%Y-%m-%d')}"
        dead = ""
        if t.get("deadline"):
            dead = f" | deadline: {datetime.fromtimestamp(t['deadline']/1000, tz=ZoneInfo(LOGSEQ_TIMEZONE)).strftime('%Y-%m-%d')}"
        title_str = idx._resolve_inline_refs(str(t.get('title', '')))
        lines.append(f"- **[{st}]{pr_str}** {title_str} `[uuid:{t.get('uuid', '')}]`{sched}{dead}")
    return "\n".join(lines)


# ==================== PUBLIC MCP WRITE FUNCTIONS ====================


def logseq_append_to_journal(
    content: str = "",
    date: str = "today",
    blocks: list[dict[str, Any]] | None = None,
) -> str:
    """Append Markdown notes or structured block trees to today's (or a specific date's) Logseq DB journal."""
    try:
        idx = _get_index()
        api = _LogseqApiClient(idx)
        trees = _normalize_blocks_input(content, blocks)
        enc_trees = api.encrypt_block_trees(trees)

        requested = (date or "today").strip()
        native = _existing_native_journal(api, requested)
        if native is None:
            if requested == "today":
                requested = datetime.now(ZoneInfo(LOGSEQ_TIMEZONE)).strftime("%Y-%m-%d")
            return (
                f"Journal page for `{requested}` does not exist yet in Logseq DB. "
                "Create that native journal using Logseq's calendar, save/sync it, then retry. "
                "No notes were written and no ordinary page or alternate date was used."
            )
        target_uuid, target_title, _ = native

        res = api.request(
            "POST",
            f"/blocks/{target_uuid}/children",
            body={"position": "append", "blocks": enc_trees},
        )
        created = res.get("blocks", [])
        _LIVE_DIRTY_PAGE_UUIDS.add(target_uuid)
        return (
            f"Appended {len(created)} top-level block(s) to journal **{target_title}** (`{target_uuid}`):\n"
            + "\n".join(_collect_block_summary(created))
        )
    except Exception as e:
        return f"Failed to append to Logseq journal: {e}"


def logseq_create_or_append_page(
    page_name: str,
    content: str = "",
    blocks: list[dict[str, Any]] | None = None,
    position: str = "append",
) -> str:
    """Create a page if it doesn't exist, and append/prepend Markdown notes or structured block trees to it."""
    try:
        idx = _get_index()
        api = _LogseqApiClient(idx)
        pname = page_name.strip()
        if not pname:
            return "Error: `page_name` cannot be empty."
        if position not in ("append", "prepend"):
            return "Error: `position` must be 'append' or 'prepend'."

        page_uuid, resolved_title = _resolve_page_uuid(idx, api, pname, allow_live_scan=True, exact_only=True)
        created_new = False
        if not page_uuid:
            res_p = api.request("POST", "/pages", body=api.named_payload(pname))
            page_uuid = res_p["uuid"]
            resolved_title = str(res_p.get("title", pname))
            created_new = True
            with _LOCK:
                _LIVE_PAGES_BY_NAME[pname.lower()] = (page_uuid, resolved_title)

        _LIVE_DIRTY_PAGE_UUIDS.add(page_uuid)

        if not content.strip() and not blocks:
            verb = "Created page" if created_new else "Page already exists"
            return f"{verb} **{resolved_title}** `[uuid:{page_uuid}]` (no blocks added)."

        trees = _normalize_blocks_input(content, blocks)
        enc_trees = api.encrypt_block_trees(trees)
        res_b = api.request(
            "POST",
            f"/blocks/{page_uuid}/children",
            body={"position": position, "blocks": enc_trees},
        )
        created = res_b.get("blocks", [])
        prefix = "Created page and added" if created_new else f"{position.capitalize()}ed"
        return (
            f"{prefix} {len(created)} top-level block(s) on **{resolved_title}** `[uuid:{page_uuid}]`:\n"
            + "\n".join(_collect_block_summary(created))
        )
    except Exception as e:
        return f"Failed to create/append Logseq page `{page_name}`: {e}"


def logseq_create_page(title: str) -> str:
    """Create a new page in the active Logseq DB graph."""
    try:
        idx = _get_index()
        api = _LogseqApiClient(idx)
        clean = title.strip()
        if not clean:
            return "Error: `title` cannot be empty."
        res = api.request("POST", "/pages", body=api.named_payload(clean))
        puuid = res["uuid"]
        ptitle = str(res.get("title", clean))
        with _LOCK:
            _LIVE_PAGES_BY_NAME[clean.lower()] = (puuid, ptitle)
            _LIVE_DIRTY_PAGE_UUIDS.add(puuid)
        return f"Created page **{ptitle}** `[uuid:{puuid}]`."
    except Exception as e:
        return f"Failed to create page `{title}`: {e}"


def logseq_update_page(page_id_or_name: str, new_title: str) -> str:
    """Rename an existing page in the active Logseq DB graph."""
    try:
        idx = _get_index()
        api = _LogseqApiClient(idx)
        clean_new = new_title.strip()
        if not clean_new:
            return "Error: `new_title` cannot be empty."
        page_uuid, old_title = _resolve_page_uuid(idx, api, page_id_or_name, allow_live_scan=True, exact_only=True)
        if not page_uuid:
            return f"Page `{page_id_or_name}` not found."
        res = api.request("PATCH", f"/pages/{page_uuid}", body=api.named_payload(clean_new))
        with _LOCK:
            _LIVE_PAGES_BY_NAME.pop(old_title.lower(), None)
            _LIVE_PAGES_BY_NAME[clean_new.lower()] = (page_uuid, clean_new)
            _LIVE_DIRTY_PAGE_UUIDS.add(page_uuid)
        return f"Renamed page `{old_title}` -> **{res.get('title', clean_new)}** `[uuid:{page_uuid}]`."
    except Exception as e:
        return f"Failed to rename page `{page_id_or_name}`: {e}"


def logseq_delete_page(page_id_or_name: str) -> str:
    """Delete a page and its entire block tree from the active Logseq DB graph."""
    try:
        idx = _get_index()
        api = _LogseqApiClient(idx)
        page_uuid, title = _resolve_page_uuid(idx, api, page_id_or_name, allow_live_scan=True, exact_only=True)
        if not page_uuid:
            return f"Page `{page_id_or_name}` not found."
        api.request("DELETE", f"/pages/{page_uuid}")
        with _LOCK:
            _LIVE_PAGES_BY_NAME.pop(title.lower(), None)
            _LIVE_DIRTY_PAGE_UUIDS.discard(page_uuid)
        return f"Deleted page **{title}** `[uuid:{page_uuid}]`."
    except Exception as e:
        return f"Failed to delete page `{page_id_or_name}`: {e}"


def logseq_insert_blocks(
    target_id_or_page: str,
    content: str = "",
    blocks: list[dict[str, Any]] | None = None,
    position: str = "append",
    as_children: bool = True,
) -> str:
    """Insert one or more recursive block trees as children or siblings of a target block or page."""
    try:
        idx = _get_index()
        api = _LogseqApiClient(idx)
        if position not in ("append", "prepend"):
            return "Error: `position` must be 'append' or 'prepend'."

        target_uuid = target_id_or_page.strip()
        if not _UUID_RE.match(target_uuid):
            resolved, _ = _resolve_page_uuid(idx, api, target_uuid, allow_live_scan=True, exact_only=True)
            if not resolved:
                return f"Target `{target_id_or_page}` not found (pass a valid block/page UUID or exact page title)."
            target_uuid = resolved

        trees = _normalize_blocks_input(content, blocks)
        enc_trees = api.encrypt_block_trees(trees)

        if as_children:
            res = api.request(
                "POST",
                f"/blocks/{target_uuid}/children",
                body={"position": position, "blocks": enc_trees},
            )
        else:
            res = api.request(
                "POST",
                "/block-trees",
                body={"target-id": target_uuid, "position": position, "blocks": enc_trees},
            )

        created = res.get("blocks", [])
        _LIVE_DIRTY_PAGE_UUIDS.add(target_uuid)
        mode = "as children of" if as_children else "relative to"
        return (
            f"Inserted {len(created)} top-level block(s) ({position} {mode} `{target_uuid}`):\n"
            + "\n".join(_collect_block_summary(created))
        )
    except Exception as e:
        return f"Failed to insert blocks: {e}"


def logseq_update_block(block_id: str, title: str, is_named_entity: bool = False) -> str:
    """Replace the text/title of an existing block by UUID."""
    try:
        idx = _get_index()
        api = _LogseqApiClient(idx)
        bid = block_id.strip()
        if not _UUID_RE.match(bid):
            return f"Error: `{block_id}` is not a valid block UUID."
        clean = title.strip()
        if not clean:
            return "Error: `title` cannot be empty."

        # Detect if this UUID is a page/tag/property so we include encrypted `name`
        eid = idx.uuid_to_eid.get(bid.lower())
        needs_name = is_named_entity or (eid is not None and eid in idx.pages)
        body = api.named_payload(clean) if needs_name else {"title": api.enc(clean)}
        res = api.request("PATCH", f"/blocks/{bid}", body=body)
        if eid is not None:
            peid = idx.entities.get(eid, {}).get("~:block/page")
            if isinstance(peid, int) and peid in idx.eid_to_uuid:
                _LIVE_DIRTY_PAGE_UUIDS.add(idx.eid_to_uuid[peid])
        return f"Updated block `[uuid:{bid}]` -> {res.get('title', clean)}"
    except Exception as e:
        return f"Failed to update block `{block_id}`: {e}"


def logseq_delete_block(block_id: str) -> str:
    """Delete a block and its descendants by UUID."""
    try:
        idx = _get_index()
        api = _LogseqApiClient(idx)
        bid = block_id.strip()
        if not _UUID_RE.match(bid):
            return f"Error: `{block_id}` is not a valid block UUID."
        eid = idx.uuid_to_eid.get(bid.lower())
        api.request("DELETE", f"/blocks/{bid}")
        if eid is not None:
            peid = idx.entities.get(eid, {}).get("~:block/page")
            if isinstance(peid, int) and peid in idx.eid_to_uuid:
                _LIVE_DIRTY_PAGE_UUIDS.add(idx.eid_to_uuid[peid])
        return f"Deleted block `[uuid:{bid}]` and its descendants."
    except Exception as e:
        return f"Failed to delete block `{block_id}`: {e}"


def logseq_move_blocks(block_ids: list[str], target_id: str, position: str = "last-child") -> str:
    """Move one or more blocks relative to a target block/page ('before', 'after', 'first-child', 'last-child')."""
    try:
        idx = _get_index()
        api = _LogseqApiClient(idx)
        if position not in ("before", "after", "first-child", "last-child"):
            return "Error: `position` must be one of: before, after, first-child, last-child."
        if not block_ids:
            return "Error: `block_ids` must be a non-empty list of UUIDs."
        tgt = target_id.strip()
        if not _UUID_RE.match(tgt):
            resolved, _ = _resolve_page_uuid(idx, api, tgt, allow_live_scan=True, exact_only=True)
            if not resolved:
                return f"Target `{target_id}` not found."
            tgt = resolved
        api.request(
            "POST",
            "/block-moves",
            body={"block-ids": [b.strip() for b in block_ids], "target-id": tgt, "position": position},
        )
        _LIVE_DIRTY_PAGE_UUIDS.add(tgt)
        return f"Moved {len(block_ids)} block(s) to `{position}` of `{tgt}`."
    except Exception as e:
        return f"Failed to move blocks: {e}"


def logseq_create_task(
    title: str,
    page_or_journal: str = "today",
    status: str = "todo",
    priority: str = "",
    scheduled: str = "",
    deadline: str = "",
) -> str:
    """Create a native Logseq DB Task object with typed status, priority, scheduled, and deadline properties."""
    try:
        idx = _get_index()
        api = _LogseqApiClient(idx)
        clean = title.strip()
        if not clean:
            return "Error: `title` cannot be empty."

        body: dict[str, Any] = {"title": api.enc(clean)}

        dest = (page_or_journal or "today").strip()
        if dest.lower() in ("", "today"):
            local_today = datetime.now(ZoneInfo(LOGSEQ_TIMEZONE)).strftime("%Y-%m-%d")
            puuid, _ = _resolve_page_uuid(idx, api, local_today, allow_live_scan=True, exact_only=True)
            if puuid:
                body["page-id"] = puuid
        else:
            puuid, _ = _resolve_page_uuid(idx, api, dest, allow_live_scan=True, exact_only=True)
            if not puuid:
                # Create destination page if it's not a date
                digits = re.sub(r"[-_/]", "", dest)
                if not re.fullmatch(r"\d{8}", digits):
                    res_p = api.request("POST", "/pages", body=api.named_payload(dest))
                    puuid = res_p["uuid"]
                    with _LOCK:
                        _LIVE_PAGES_BY_NAME[dest.lower()] = (puuid, str(res_p.get("title", dest)))
                else:
                    return f"Journal page for `{dest}` does not exist yet."
            body["page-id"] = puuid

        if status and status.strip():
            body["status"] = status.strip().lower()
        if priority and priority.strip():
            body["priority"] = priority.strip().lower()
        if scheduled and scheduled.strip():
            body["scheduled"] = _parse_date_to_epoch_ms(scheduled)
        if deadline and deadline.strip():
            body["deadline"] = _parse_date_to_epoch_ms(deadline)

        res = api.request("POST", "/tasks", body=body)
        if res.get("page-id"):
            _LIVE_DIRTY_PAGE_UUIDS.add(res["page-id"])
        st = (res.get("status") or {}).get("title") or status.upper()
        pr = (res.get("priority") or {}).get("title") or priority
        pr_str = f" [{pr}]" if pr else ""
        return (
            f"Created DB Task **[{st}]{pr_str}** {res.get('title', clean)} "
            f"`[uuid:{res.get('uuid', '')}]` (page: `{res.get('page-id', '')}`)."
        )
    except Exception as e:
        return f"Failed to create Logseq task: {e}"


def logseq_set_block_property(block_id: str, property_id_or_name: str, value: Any) -> str:
    """Set a typed property (including tags, status, priority, or custom properties) on a block or page."""
    try:
        idx = _get_index()
        api = _LogseqApiClient(idx)
        bid = block_id.strip()
        if not _UUID_RE.match(bid):
            resolved, _ = _resolve_page_uuid(idx, api, bid, allow_live_scan=True, exact_only=True)
            if not resolved:
                return f"Block or page `{block_id}` not found."
            bid = resolved

        prop_uuid, prop_ident = _resolve_property_id(api, property_id_or_name)
        resolved_val = _resolve_property_value(idx, api, prop_ident, value)
        api.request("PUT", f"/blocks/{bid}/properties/{prop_uuid}", body={"value": resolved_val})
        return f"Set property `{prop_ident}` (`{prop_uuid}`) = `{resolved_val}` on `[uuid:{bid}]`."
    except Exception as e:
        return f"Failed to set property `{property_id_or_name}` on `{block_id}`: {e}"


def logseq_delete_block_property(block_id: str, property_id_or_name: str) -> str:
    """Remove a typed property value from a block or page (without deleting the property definition)."""
    try:
        idx = _get_index()
        api = _LogseqApiClient(idx)
        bid = block_id.strip()
        if not _UUID_RE.match(bid):
            resolved, _ = _resolve_page_uuid(idx, api, bid, allow_live_scan=True, exact_only=True)
            if not resolved:
                return f"Block or page `{block_id}` not found."
            bid = resolved

        prop_uuid, prop_ident = _resolve_property_id(api, property_id_or_name)
        api.request("DELETE", f"/blocks/{bid}/properties/{prop_uuid}")
        return f"Removed property `{prop_ident}` (`{prop_uuid}`) from `[uuid:{bid}]`."
    except Exception as e:
        return f"Failed to delete property `{property_id_or_name}` from `{block_id}`: {e}"


def logseq_batch_set_block_properties(entries: list[dict[str, Any]], reset_existing_values: bool = False) -> str:
    """Atomically set multiple typed block properties in one transaction."""
    try:
        idx = _get_index()
        api = _LogseqApiClient(idx)
        if not entries:
            return "Error: `entries` must be a non-empty list."

        prepared = []
        for entry in entries:
            bid = str(entry.get("block_id") or entry.get("block-id") or "").strip()
            pid_raw = str(entry.get("property_id") or entry.get("property-id") or "").strip()
            val = entry.get("value")
            if not bid or not pid_raw:
                raise ValueError("Each entry requires `block_id`, `property_id`, and `value`.")
            if not _UUID_RE.match(bid):
                resolved, _ = _resolve_page_uuid(idx, api, bid, allow_live_scan=True, exact_only=True)
                if not resolved:
                    raise ValueError(f"Block or page `{bid}` not found.")
                bid = resolved
            prop_uuid, prop_ident = _resolve_property_id(api, pid_raw)
            resolved_val = _resolve_property_value(idx, api, prop_ident, val)
            prepared.append({"block-id": bid, "property-id": prop_uuid, "value": resolved_val})

        api.request(
            "POST",
            "/block-properties/batch-set",
            body={"isResetExistingValues": bool(reset_existing_values), "entries": prepared},
        )
        return f"Batch-set {len(prepared)} property value(s) successfully."
    except Exception as e:
        return f"Failed to batch-set block properties: {e}"


def logseq_batch_delete_block_properties(entries: list[dict[str, Any]]) -> str:
    """Atomically remove multiple block properties in one transaction."""
    try:
        idx = _get_index()
        api = _LogseqApiClient(idx)
        if not entries:
            return "Error: `entries` must be a non-empty list."

        prepared = []
        for entry in entries:
            bid = str(entry.get("block_id") or entry.get("block-id") or "").strip()
            pid_raw = str(entry.get("property_id") or entry.get("property-id") or "").strip()
            if not bid or not pid_raw:
                raise ValueError("Each entry requires `block_id` and `property_id`.")
            if not _UUID_RE.match(bid):
                resolved, _ = _resolve_page_uuid(idx, api, bid, allow_live_scan=True, exact_only=True)
                if not resolved:
                    raise ValueError(f"Block or page `{bid}` not found.")
                bid = resolved
            prop_uuid, _prop_ident = _resolve_property_id(api, pid_raw)
            prepared.append({"block-id": bid, "property-id": prop_uuid})

        api.request("POST", "/block-properties/batch-delete", body={"entries": prepared})
        return f"Batch-deleted {len(prepared)} property value(s) successfully."
    except Exception as e:
        return f"Failed to batch-delete block properties: {e}"


def logseq_create_tag(title: str) -> str:
    """Create a new tag/class in the active Logseq DB graph."""
    try:
        idx = _get_index()
        api = _LogseqApiClient(idx)
        clean = title.strip().lstrip("#")
        if not clean:
            return "Error: `title` cannot be empty."
        res = api.request("POST", "/tags", body=api.named_payload(clean))
        with _LOCK:
            _LIVE_TAGS_BY_NAME[clean.lower()] = res
        return f"Created tag **#{res.get('title', clean)}** `[uuid:{res.get('uuid', '')}]` (`{res.get('ident', '')}`)."
    except Exception as e:
        return f"Failed to create tag `{title}`: {e}"


def logseq_update_tag(tag_id_or_name: str, new_title: str) -> str:
    """Rename an existing tag/class in the active Logseq DB graph."""
    try:
        idx = _get_index()
        api = _LogseqApiClient(idx)
        clean = new_title.strip().lstrip("#")
        if not clean:
            return "Error: `new_title` cannot be empty."
        tid = _resolve_tag_id(api, tag_id_or_name)
        res = api.request("PATCH", f"/tags/{tid}", body=api.named_payload(clean))
        with _LOCK:
            _LIVE_TAGS_BY_NAME[clean.lower()] = res
        return f"Renamed tag `[uuid:{tid}]` -> **#{res.get('title', clean)}**."
    except Exception as e:
        return f"Failed to update tag `{tag_id_or_name}`: {e}"


def logseq_delete_tag(tag_id_or_name: str) -> str:
    """Delete a tag/class from the active Logseq DB graph."""
    try:
        idx = _get_index()
        api = _LogseqApiClient(idx)
        tid = _resolve_tag_id(api, tag_id_or_name)
        api.request("DELETE", f"/tags/{tid}")
        with _LOCK:
            _LIVE_TAGS_BY_NAME.pop(tag_id_or_name.strip().lstrip("#").lower(), None)
        return f"Deleted tag `[uuid:{tid}]`."
    except Exception as e:
        return f"Failed to delete tag `{tag_id_or_name}`: {e}"


def logseq_create_property(
    title: str,
    prop_type: str = "default",
    cardinality: str = "db.cardinality/one",
) -> str:
    """Create a typed property definition in the active Logseq DB graph."""
    try:
        idx = _get_index()
        api = _LogseqApiClient(idx)
        clean = title.strip()
        if not clean:
            return "Error: `title` cannot be empty."
        body = api.named_payload(clean, {"type": prop_type, "cardinality": cardinality})
        res = api.request("POST", "/properties", body=body)
        with _LOCK:
            _LIVE_PROPS_BY_NAME[clean.lower()] = res
        return (
            f"Created property **{res.get('title', clean)}** (`{res.get('ident', '')}`) "
            f"`[uuid:{res.get('uuid', '')}]` — type: `{res.get('type', prop_type)}`, cardinality: `{res.get('cardinality', cardinality)}`."
        )
    except Exception as e:
        return f"Failed to create property `{title}`: {e}"


def logseq_update_property(
    property_id_or_name: str,
    title: str = "",
    prop_type: str = "",
    cardinality: str = "",
) -> str:
    """Update a typed property definition's name, type, or cardinality."""
    try:
        idx = _get_index()
        api = _LogseqApiClient(idx)
        prop_uuid, _prop_ident = _resolve_property_id(api, property_id_or_name)
        body: dict[str, Any] = {}
        if title and title.strip():
            body.update(api.named_payload(title.strip()))
        if prop_type and prop_type.strip():
            body["type"] = prop_type.strip()
        if cardinality and cardinality.strip():
            body["cardinality"] = cardinality.strip()
        if not body:
            return "Error: provide at least one of `title`, `prop_type`, or `cardinality`."
        res = api.request("PATCH", f"/properties/{prop_uuid}", body=body)
        if title and title.strip():
            with _LOCK:
                _LIVE_PROPS_BY_NAME[title.strip().lower()] = res
        return (
            f"Updated property **{res.get('title', '')}** (`{res.get('ident', '')}`) "
            f"`[uuid:{res.get('uuid', '')}]` — type: `{res.get('type', '')}`, cardinality: `{res.get('cardinality', '')}`."
        )
    except Exception as e:
        return f"Failed to update property `{property_id_or_name}`: {e}"


def logseq_delete_property(property_id_or_name: str) -> str:
    """Delete a typed property definition from the active Logseq DB graph."""
    try:
        idx = _get_index()
        api = _LogseqApiClient(idx)
        prop_uuid, prop_ident = _resolve_property_id(api, property_id_or_name)
        api.request("DELETE", f"/properties/{prop_uuid}")
        with _LOCK:
            _LIVE_PROPS_BY_NAME.pop(property_id_or_name.strip().lower(), None)
        return f"Deleted property `{prop_ident}` (`{prop_uuid}`)."
    except Exception as e:
        return f"Failed to delete property `{property_id_or_name}`: {e}"
