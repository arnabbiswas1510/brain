"""Tax portal API with operator-owned HTML and household data."""

import base64
import binascii
import os
import re

from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Route
import uvicorn

from private_config import private_profile, read_private_text
from domains.tax import (
    add_tax_expense, delete_tax_expense, ensure_upload_dir, load_tax_data,
    record_uploaded_doc, update_amendment_status,
)


async def api_get_data(request: Request):
    data = load_tax_data()
    return JSONResponse(data, status_code=503 if "error" in data else 200)


async def api_add_expense(request: Request):
    body = await request.json()
    defaults = private_profile().get("tax_defaults", {})
    date = body.get("date", defaults.get("date"))
    year = body.get("year", defaults.get("year"))
    entity = body.get("entity", defaults.get("entity"))
    if not date or not year or not entity:
        return JSONResponse({"error": "Date, year, and entity are required."}, status_code=400)
    try:
        item = add_tax_expense(
            date=date, year=int(year), entity=entity,
            category=body.get("category", "General Business Expense"),
            vendor=body.get("vendor", ""), amount=float(body.get("amount", 0)),
            notes=body.get("notes", ""),
        )
    except (ValueError, TypeError):
        return JSONResponse({"error": "Year and amount must be numeric."}, status_code=400)
    if "error" in item:
        return JSONResponse(item, status_code=503)
    return JSONResponse({"ok": True, "expense": item, "data": load_tax_data()})


async def api_delete_expense(request: Request):
    body = await request.json()
    ok = delete_tax_expense(body.get("id", ""))
    return JSONResponse({"ok": ok, "data": load_tax_data()})


async def api_update_amendment(request: Request):
    body = await request.json()
    ok = update_amendment_status(body.get("id", ""), body.get("status", "Ready to File"))
    return JSONResponse({"ok": ok, "data": load_tax_data()})


async def api_upload_doc(request: Request):
    data = load_tax_data()
    if "error" in data:
        return JSONResponse({"error": data["error"]}, status_code=503)
    body = await request.json()
    year = body.get("year", private_profile().get("tax_defaults", {}).get("upload_year"))
    if not year:
        return JSONResponse({"error": "A tax year is required."}, status_code=400)
    safe_name = re.sub("[^A-Za-z0-9._-]", "_", body.get("filename", "document.pdf"))
    try:
        year = int(year)
        raw_bytes = base64.b64decode(body.get("content_b64", ""), validate=True)
    except (ValueError, TypeError, binascii.Error):
        return JSONResponse({"error": "Invalid year or document encoding."}, status_code=400)
    dest = ensure_upload_dir() / f"{year}_{safe_name}"
    dest.write_bytes(raw_bytes)
    dest.chmod(0o600)
    entry = record_uploaded_doc(
        filename=dest.name, doc_type=body.get("doc_type", "Supporting Tax Document"),
        year=year, size_bytes=len(raw_bytes), notes=body.get("notes", ""),
    )
    return JSONResponse({"ok": True, "upload": entry, "data": load_tax_data()})


PORTAL_HTML = read_private_text("tax_portal.html")


async def homepage(request: Request):
    if not PORTAL_HTML:
        return HTMLResponse("Tax portal private configuration is not configured.", status_code=503)
    return HTMLResponse(PORTAL_HTML)


app = Starlette(routes=[
    Route("/", homepage, methods=["GET"]),
    Route("/api/tax/data", api_get_data, methods=["GET"]),
    Route("/api/tax/expenses", api_add_expense, methods=["POST"]),
    Route("/api/tax/expenses/delete", api_delete_expense, methods=["POST"]),
    Route("/api/tax/amendment", api_update_amendment, methods=["POST"]),
    Route("/api/tax/upload", api_upload_doc, methods=["POST"]),
])


async def require_private_configuration(request, call_next):
    if not PORTAL_HTML or "error" in load_tax_data():
        return JSONResponse({"error": "Tax portal private configuration is not configured."}, status_code=503)
    return await call_next(request)

app.add_middleware(BaseHTTPMiddleware, dispatch=require_private_configuration)


if __name__ == "__main__":
    port = int(os.environ.get("TAX_PORT", 8088))
    ssl_key = os.environ.get("TAX_SSL_KEY")
    ssl_cert = os.environ.get("TAX_SSL_CERT")
    if ssl_key and ssl_cert and os.path.exists(ssl_key) and os.path.exists(ssl_cert):
        uvicorn.run(app, host="0.0.0.0", port=port, ssl_keyfile=ssl_key, ssl_certfile=ssl_cert)
    else:
        uvicorn.run(app, host="0.0.0.0", port=port)
