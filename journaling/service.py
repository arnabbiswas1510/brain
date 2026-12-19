"""HTTP/device MCP isolation. Legacy network routes require the operator token."""
from __future__ import annotations

import asyncio
import hmac
import logging
import os
import re
import time
from collections import deque
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from urllib.parse import parse_qs

from mcp.server.fastmcp import Context, FastMCP
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from .store import Store
from .validation import JournalError, MAX_BODY, NOTE_ID, shape, strict_json
from .writer import Writer

LOG = logging.getLogger(__name__)


def safe_sdk_logging():
    """SDK validation failures may include input values; retain only event severity."""
    factory = logging.getLogRecordFactory()
    if getattr(factory, "_journal_safe", False):
        return

    def sanitized(*args, **kwargs):
        record = factory(*args, **kwargs)
        if record.name == "mcp" or record.name.startswith("mcp."):
            record.msg, record.args = "mcp_protocol_event", ()
            record.exc_info = record.exc_text = record.stack_info = None
        return record

    sanitized._journal_safe = True
    logging.setLogRecordFactory(sanitized)


def operator_token() -> str:
    token = os.environ.get("MCP_AUTH_TOKEN", "")
    if (len(token) < 32 or len(token) > 512 or not re.fullmatch(r"[A-Za-z0-9._~+/-]+={0,2}", token)
            or len(set(token)) < 8
            or re.search(r"(?i)changeme|change-me|replace|placeholder|example|your[_-]", token)):
        raise JournalError("operator_token_not_configured", 503)
    return token


def bearer(scope: dict) -> str:
    headers = [value for key, value in scope.get("headers", []) if key.lower() == b"authorization"]
    if len(headers) != 1:
        raise JournalError("unauthorized", 401)
    try:
        value = headers[0].decode("ascii")
    except UnicodeError:
        raise JournalError("unauthorized", 401) from None
    if not re.fullmatch(r"(?i:Bearer) [A-Za-z0-9._~+/-]{32,512}={0,2}", value):
        raise JournalError("unauthorized", 401)
    return value.split(" ", 1)[1]


def restricted_call(message: dict):
    """Prevent SDK argument errors from reflecting submitted private values."""
    if message.get("method") != "tools/call":
        return
    params = message.get("params")
    if not isinstance(params, dict):
        raise JournalError("invalid_tool_arguments")
    name = params.get("name")
    fields = {
        "journal_policy": set(), "journal_submit": {"envelope"}, "journal_status": {"note_id"},
    }
    if not isinstance(name, str) or name not in fields:
        raise JournalError("tool_not_allowed", 403)
    arguments = params.get("arguments", {})
    shape(arguments, fields[name])
    if name == "journal_submit" and not isinstance(arguments["envelope"], dict):
        raise JournalError("invalid_tool_arguments")
    if name == "journal_status" and (
        not isinstance(arguments["note_id"], str) or not NOTE_ID.fullmatch(arguments["note_id"])
    ):
        raise JournalError("invalid_note_id")


async def error(send, code: str, status: int):
    response = JSONResponse({"error": code}, status_code=status,
                            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})
    await response({"type": "http"}, None, send)


class Boundary:
    """Pure ASGI, not BaseHTTPMiddleware: request scope survives MCP task spawning.

    Stateless MCP carries the Starlette Request in Context.request_context.request.
    Tools obtain the authenticated ID from that request's scope, not a shared
    session or a tool argument; every operation also rechecks current revocation.
    """

    def __init__(self, app, store: Store, token: str):
        self.app, self.store, self.operator = app, store, token
        self.rates: dict[str, deque] = {}

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            return await self.app(scope, receive, send)
        if scope["type"] != "http":
            await send({"type": "websocket.close", "code": 1008})
            return
        response_state = {"started": False, "finished": False}
        safe_send = self._safe_send(send, response_state)
        try:
            query = parse_qs(scope.get("query_string", b"").decode("ascii"), keep_blank_values=True)
            if any(k.lower() in {"token", "access_token", "device_token", "enrollment_token", "authorization"}
                   for k in query):
                raise JournalError("token_query_forbidden")
            if scope["path"] == "/healthz" and scope["method"] == "GET":
                # Process liveness only: no queue, graph, credential or worker
                # state is consulted or exposed by this unauthenticated probe.
                await JSONResponse({"status": "alive"})(scope, receive, safe_send)
                return
            token = bearer(scope)
            path = scope["path"]
            api = path == "/journal/v1" or path.startswith("/journal/v1/")
            journal_mcp = path in {"/journal/mcp", "/journal/mcp/"}
            admin = path == "/journal/v1/admin" or path.startswith("/journal/v1/admin/")
            enroll = path == "/journal/v1/enroll"
            scope = dict(scope)
            if admin or not (api or journal_mcp):
                if not hmac.compare_digest(token, self.operator):
                    raise JournalError("unauthorized", 401)
                principal = "operator"
            elif enroll:
                # Only Store.enroll can consume this credential; never treat it as a device.
                await asyncio.to_thread(self.store.authenticate_enrollment, token)
                scope["journal_enrollment_token"] = token
                principal = "enrollment"
            else:
                principal = await asyncio.to_thread(self.store.authenticate, token)
                scope["journal_device_id"] = principal
            if api or journal_mcp:
                self._rate(principal)
                async def read_body():
                    data = bytearray()
                    while True:
                        message = await receive()
                        if message["type"] == "http.disconnect":
                            raise JournalError("request_disconnected", 400)
                        data.extend(message.get("body", b""))
                        if len(data) > MAX_BODY:
                            raise JournalError("request_too_large", 413)
                        if not message.get("more_body", False):
                            return bytes(data)

                try:
                    raw = await asyncio.wait_for(read_body(), timeout=15)
                except TimeoutError:
                    raise JournalError("request_timeout", 408) from None
                # Validate even MCP JSON here: duplicate keys, NaN and Infinity
                # otherwise get normalized before the tool sees the envelope.
                if raw:
                    message = strict_json(raw)
                    if journal_mcp:
                        restricted_call(message)
                iterator = iter([{"type": "http.request", "body": raw, "more_body": False}])

                async def replay():
                    try:
                        return next(iterator)
                    except StopIteration:
                        return await receive()

                await self.app(scope, replay, safe_send)
            else:
                await self.app(scope, receive, safe_send)
        except JournalError as exc:
            if not response_state["started"]:
                await error(send, exc.code, exc.status)
        except (UnicodeError, ValueError):
            if not response_state["started"]:
                await error(send, "invalid_request", 400)
        except Exception:
            LOG.error("journal_request_failed")
            if not response_state["started"]:
                await error(send, "service_unavailable", 503)

    @staticmethod
    def _safe_send(send, state):
        async def wrapped(message):
            if message["type"] == "http.response.start":
                # SDK SSE sends its stream directly, then returns an empty
                # Starlette Response on disconnect. It must not start twice.
                if state["started"]:
                    return
                state["started"] = True
                message = dict(message)
                message["headers"] = [*message.get("headers", []),
                                      (b"cache-control", b"no-store"),
                                      (b"x-content-type-options", b"nosniff")]
            elif message["type"] == "http.response.body":
                if state["finished"]:
                    return
                state["finished"] = not message.get("more_body", False)
            await send(message)
        return wrapped

    def _rate(self, principal: str):
        now = time.monotonic()
        # Authentication limits the set to at most 1000 active devices. Prune
        # inactive entries so repeated enroll/revoke cycles cannot grow this map.
        for key in list(self.rates):
            if not self.rates[key] or self.rates[key][-1] <= now - 60:
                del self.rates[key]
        bucket = self.rates.setdefault(principal, deque())
        while bucket and bucket[0] <= now - 60:
            bucket.popleft()
        if len(bucket) >= 120:
            raise JournalError("rate_limited", 429)
        bucket.append(now)


class JournalService:
    def __init__(self, store: Store, adapter, *, start_worker: bool = True):
        self.store, self.writer = store, Writer(store, adapter)
        self.start_worker = start_worker
        safe_sdk_logging()
        # This app uses the existing externally-bound listener. Authentication
        # happens before SDK dispatch; do not inherit its localhost-only default.
        self.mcp = FastMCP("Brain Journal", host="0.0.0.0", stateless_http=True, json_response=True,
                          streamable_http_path="/journal/mcp")

        def device(ctx: Context) -> str:
            request = ctx.request_context.request
            if request is None or not request.scope.get("journal_device_id"):
                raise JournalError("unauthorized", 401)
            return request.scope["journal_device_id"]

        async def invoke(ctx, fn, *args):
            try:
                return await asyncio.to_thread(fn, device(ctx), *args)
            except JournalError as exc:
                return {"error": exc.code}
            except Exception:
                LOG.error("journal_tool_failed")
                return {"error": "service_unavailable"}

        @self.mcp.tool()
        async def journal_policy(ctx: Context) -> dict:
            """Return this device's approved summary scope; no transcript access."""
            return await invoke(ctx, store.policy)

        @self.mcp.tool()
        async def journal_submit(envelope: dict, ctx: Context) -> dict:
            """Durably queue one consent-checked summary, never a raw conversation."""
            return await invoke(ctx, store.submit, envelope)

        @self.mcp.tool()
        async def journal_status(note_id: str, ctx: Context) -> dict:
            """Return delivery status only for a note this device submitted."""
            if not NOTE_ID.fullmatch(note_id):
                return {"error": "invalid_note_id"}
            return await invoke(ctx, store.status, note_id)

    async def endpoint(self, request: Request):
        try:
            value = {}
            if request.method == "POST":
                if request.headers.get("content-type", "").split(";", 1)[0].lower() != "application/json":
                    raise JournalError("json_required", 415)
                value = strict_json(await request.body())
            path, device = request.url.path, request.scope.get("journal_device_id")
            if path.endswith("/admin/enrollments"):
                result = await asyncio.to_thread(self.store.create_enrollment, value)
                status = 201
            elif path == "/journal/v1/enroll":
                shape(value, set())
                result = await asyncio.to_thread(self.store.enroll, request.scope["journal_enrollment_token"])
                status = 201
            elif path == "/journal/v1/policy":
                result, status = await asyncio.to_thread(self.store.policy, device), 200
            elif path == "/journal/v1/notes":
                result, status = await asyncio.to_thread(self.store.submit, device, value), 202
            elif path.startswith("/journal/v1/notes/"):
                identity = request.path_params["note_id"]
                if not NOTE_ID.fullmatch(identity):
                    raise JournalError("invalid_note_id")
                result, status = await asyncio.to_thread(self.store.status, device, identity), 200
            elif path == "/journal/v1/admin/notes":
                limit, offset = self._pagination(request)
                rows = await asyncio.to_thread(self.store.notes, limit, offset, request.query_params.get("status"))
                result, status = {"notes": rows, "worker": self.writer.health()}, 200
            elif path.startswith("/journal/v1/admin/notes/"):
                shape(value, set())
                identity = request.path_params["note_id"]
                if not NOTE_ID.fullmatch(identity):
                    raise JournalError("invalid_note_id")
                if path.endswith("/retry"):
                    result = await asyncio.to_thread(self.store.retry_blocked, identity)
                else:
                    state = await asyncio.to_thread(self.writer.reconcile, identity)
                    result = {"note_id": identity, "status": state}
                status = 200
            elif path == "/journal/v1/admin/devices":
                limit, offset = self._pagination(request)
                result = {"devices": await asyncio.to_thread(self.store.devices, limit, offset)}
                status = 200
            elif path.startswith("/journal/v1/admin/devices/"):
                await asyncio.to_thread(self.store.revoke, request.path_params["device_id"])
                result, status = {"revoked": True}, 200
            elif path == "/journal/v1/admin/health":
                health = self.writer.health()
                result = {"worker": health}
                status = 200 if health["alive"] and health["state"] == "running" else 503
            else:
                raise JournalError("not_found", 404)
            return JSONResponse(result, status_code=status)
        except JournalError as exc:
            return JSONResponse({"error": exc.code}, status_code=exc.status)
        except Exception:
            LOG.error("journal_request_failed")
            return JSONResponse({"error": "service_unavailable"}, status_code=503)

    @staticmethod
    def _pagination(request):
        try:
            limit = int(request.query_params.get("limit", "100"))
            offset = int(request.query_params.get("offset", "0"))
            if not 1 <= limit <= 200 or not 0 <= offset <= 1000000:
                raise ValueError
            return limit, offset
        except ValueError:
            raise JournalError("invalid_pagination") from None

    def app(self, legacy=None):
        token = operator_token()
        journal_http = self.mcp.streamable_http_app()
        legacy_sse = legacy.sse_app() if legacy else None
        legacy_http = legacy.streamable_http_app() if legacy else None

        @asynccontextmanager
        async def lifespan(app):
            async with AsyncExitStack() as stack:
                if self.start_worker:
                    await asyncio.to_thread(self.writer.start)
                    stack.push_async_callback(asyncio.to_thread, self.writer.stop)
                if legacy_sse is not None:
                    await stack.enter_async_context(legacy_sse.router.lifespan_context(legacy_sse))
                if legacy_http is not None:
                    await stack.enter_async_context(legacy_http.router.lifespan_context(legacy_http))
                await stack.enter_async_context(journal_http.router.lifespan_context(journal_http))
                yield

        routes = [
            Route("/journal/v1/admin/enrollments", self.endpoint, methods=["POST"]),
            Route("/journal/v1/enroll", self.endpoint, methods=["POST"]),
            Route("/journal/v1/policy", self.endpoint, methods=["GET"]),
            Route("/journal/v1/notes", self.endpoint, methods=["POST"]),
            Route("/journal/v1/notes/{note_id}", self.endpoint, methods=["GET"]),
            Route("/journal/v1/admin/devices", self.endpoint, methods=["GET"]),
            Route("/journal/v1/admin/devices/{device_id}", self.endpoint, methods=["DELETE"]),
            Route("/journal/v1/admin/notes", self.endpoint, methods=["GET"]),
            Route("/journal/v1/admin/notes/{note_id}/retry", self.endpoint, methods=["POST"]),
            Route("/journal/v1/admin/notes/{note_id}/reconcile", self.endpoint, methods=["POST"]),
            Route("/journal/v1/admin/health", self.endpoint, methods=["GET"]),
            *journal_http.routes,
        ]
        if legacy:
            routes.extend(legacy_sse.routes)
            routes.extend(legacy_http.routes)
        app = Starlette(debug=False, routes=routes, lifespan=lifespan)
        app.state.journal_service = self
        return Boundary(app, self.store, token)


def create_app(legacy, domain, data_dir):
    from .writer import LogseqAdapter

    operator_token()  # Fail closed before creating queue files or starting workers.
    graph = domain.LOGSEQ_GRAPH_ID
    if not isinstance(graph, str) or not graph.strip() or graph == "@bws":
        raise JournalError("graph_not_configured", 503)
    path = Path(os.environ.get("JOURNAL_DB_PATH") or Path(data_dir) / "journal" / "queue.sqlite3")
    # One operator/graph per database. A changed target must use a separate queue;
    # a device never chooses either the principal or the destination graph.
    target = f"operator:{domain.LOGSEQ_GRAPH_ID}:{domain.LOGSEQ_DB_DIR}"
    store = Store(path, target=target)
    return JournalService(store, LogseqAdapter(domain)).app(legacy)
