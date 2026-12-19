from __future__ import annotations

import json
import socket
import ssl
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request

from .errors import ConfigError, ProtocolError, RemoteError

MAX_RESPONSE_BYTES = 4 * 1024 * 1024


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise RemoteError("http_redirect_refused")


class HTTP:
    def __init__(self, url: str, timeout: float, *, allow_loopback_http: bool = False):
        parts = urllib.parse.urlsplit(url)
        if (parts.scheme != "https"
                and not (allow_loopback_http and parts.scheme == "http"
                         and parts.hostname in ("127.0.0.1", "::1", "localhost"))):
            raise ConfigError("https_endpoint_required")
        if not parts.hostname or parts.username or parts.password or parts.fragment:
            raise ConfigError("endpoint_invalid")
        if not 1 <= timeout <= 120:
            raise ConfigError("timeout_out_of_range")
        self.url = url
        self.timeout = timeout
        self.opener = urllib.request.build_opener(NoRedirect())

    def post(self, payload: dict, headers: dict[str, str]) -> tuple[bytes, dict, int]:
        try:
            request = urllib.request.Request(
                self.url, data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json", **headers}, method="POST",
            )
            with self.opener.open(request, timeout=self.timeout) as response:
                body = response.read(MAX_RESPONSE_BYTES + 1)
                if len(body) > MAX_RESPONSE_BYTES:
                    raise ProtocolError("http_response_too_large")
                return body, dict(response.headers.items()), response.status
        except urllib.error.HTTPError as exc:
            # Never include reason strings, request URLs, headers or response bodies.
            raise RemoteError(f"http_status_{exc.code}") from None
        except (urllib.error.URLError, TimeoutError, socket.timeout, ssl.SSLError,
                ConnectionError, OSError):
            raise RemoteError("http_connection_failed_or_timed_out") from None
        except (ValueError, UnicodeError):
            raise ProtocolError("http_request_invalid") from None


class CurlHTTP(HTTP):
    """Use curl's system trust store; never disable TLS or retry a write."""

    def __init__(self, url: str, timeout: float, *, allow_loopback_http: bool = False):
        super().__init__(url, timeout, allow_loopback_http=allow_loopback_http)
        self.binary = shutil.which("curl")
        if not self.binary:
            raise ConfigError("curl_transport_unavailable")

    def post(self, payload: dict, headers: dict[str, str]) -> tuple[bytes, dict, int]:
        if any("\r" in k + v or "\n" in k + v for k, v in headers.items()):
            raise ProtocolError("http_header_invalid")
        # Both message content and credentials travel on stdin, not argv or disk.
        config = "url = " + json.dumps(self.url) + "\n"
        config += "data-binary = " + json.dumps(json.dumps(payload)) + "\n"
        config += "".join(
            "header = " + json.dumps(k + ": " + v) + "\n"
            for k, v in {"Content-Type": "application/json", **headers}.items()
        )
        try:
            result = subprocess.run(
                [self.binary, "-q", "--silent", "--show-error", "--include",
                 "--max-time", str(self.timeout), "--max-filesize", str(MAX_RESPONSE_BYTES),
                 "--config", "-"],
                input=config.encode(), capture_output=True, timeout=self.timeout + 5,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise RemoteError("http_connection_failed_or_timed_out") from None
        if result.returncode:
            raise RemoteError("http_connection_failed_or_timed_out")
        raw = result.stdout
        if len(raw) > MAX_RESPONSE_BYTES + 65536:
            raise ProtocolError("http_response_too_large")
        status, response_headers = 0, {}
        try:
            while raw.startswith(b"HTTP/"):
                head, separator, raw = raw.partition(b"\r\n\r\n")
                if not separator:
                    raise ProtocolError("http_response_invalid")
                lines = head.decode("iso-8859-1").splitlines()
                status = int(lines[0].split()[1])
                response_headers = dict(
                    (k.strip().lower(), v.strip())
                    for line in lines[1:] if ":" in line
                    for k, v in [line.split(":", 1)]
                )
        except (ValueError, UnicodeError, IndexError):
            raise ProtocolError("http_response_invalid") from None
        if not 200 <= status < 300:
            raise RemoteError(f"http_status_{status}")
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ProtocolError("http_response_too_large")
        return raw, response_headers, status


def transport(url: str, timeout: float, kind: str = "urllib") -> HTTP:
    if kind == "curl":
        return CurlHTTP(url, timeout)
    if kind == "urllib":
        return HTTP(url, timeout)
    raise ConfigError("config_http_transport_invalid")


def decode_json(body: bytes) -> dict:
    try:
        value = json.loads(body)
    except (ValueError, UnicodeError):
        raise ProtocolError("response_invalid_json") from None
    if not isinstance(value, dict):
        raise ProtocolError("response_not_object")
    return value
