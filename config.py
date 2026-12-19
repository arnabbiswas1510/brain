"""Public defaults; credentials and private paths are supplied at deployment."""

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("DATA_DIR", BASE_DIR / "data"))

HOROSCOPE_PATH = Path(os.environ.get("HOROSCOPE_PATH", DATA_DIR / "horoscope.html"))
LOGSEQ_PATH = Path(os.environ.get("LOGSEQ_PATH", DATA_DIR / "logseq"))

SIYUAN_URL = os.environ.get("SIYUAN_URL", "http://127.0.0.1:6806")
SIYUAN_FALLBACK_URL = os.environ.get("SIYUAN_FALLBACK_URL", "")
SIYUAN_TOKEN = os.environ.get("SIYUAN_TOKEN", "")
SIYUAN_NOTEBOOK_ID = os.environ.get("SIYUAN_NOTEBOOK_ID", "")

SERVER_PORT = int(os.environ.get("PORT", 8086))
SERVER_HOST = os.environ.get("HOST", "0.0.0.0")
AUTH_TOKEN = os.environ.get("MCP_AUTH_TOKEN", "")
