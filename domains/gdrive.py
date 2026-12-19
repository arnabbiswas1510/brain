"""Read-only Google Drive access using operator-provided private runtime credentials."""
from __future__ import annotations
import io
import os
import threading
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any
from google.auth.transport.requests import Request
from google.oauth2 import service_account
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaIoBaseDownload
from config import DATA_DIR
GDRIVE_DIR = Path(os.environ.get('GDRIVE_DIR', str(DATA_DIR / 'gdrive')))
SERVICE_ACCOUNT_FILE = Path(os.environ.get('GDRIVE_SERVICE_ACCOUNT_FILE', str(GDRIVE_DIR / 'service_account.json')))
OAUTH_TOKEN_FILE = Path(os.environ.get('GDRIVE_TOKEN_FILE', str(GDRIVE_DIR / 'token.json')))
OAUTH_CREDS_FILE = Path(os.environ.get('GDRIVE_OAUTH_CREDS_FILE', str(GDRIVE_DIR / 'oauth_credentials.json')))
GDRIVE_ROOT_FOLDER_ID = os.environ.get('GDRIVE_ROOT_FOLDER_ID', '').strip()
SCOPES = ['https://www.googleapis.com/auth/drive.readonly']
MAX_DOWNLOAD_BYTES = 25 * 1024 * 1024
_MIME_SHORTCUTS = {'doc': 'application/vnd.google-apps.document', 'docs': 'application/vnd.google-apps.document', 'sheet': 'application/vnd.google-apps.spreadsheet', 'sheets': 'application/vnd.google-apps.spreadsheet', 'slide': 'application/vnd.google-apps.presentation', 'slides': 'application/vnd.google-apps.presentation', 'folder': 'application/vnd.google-apps.folder', 'pdf': 'application/pdf', 'markdown': 'text/markdown', 'md': 'text/markdown', 'text': 'text/plain', 'csv': 'text/csv', 'docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document', 'xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'}
_FRIENDLY_MIME = {'application/vnd.google-apps.folder': 'Folder', 'application/vnd.google-apps.document': 'Google Doc', 'application/vnd.google-apps.spreadsheet': 'Google Sheet', 'application/vnd.google-apps.presentation': 'Google Slides', 'application/vnd.google-apps.form': 'Google Form', 'application/vnd.google-apps.drawing': 'Google Drawing', 'application/pdf': 'PDF', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document': 'Word (.docx)', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet': 'Excel (.xlsx)', 'text/plain': 'Text', 'text/markdown': 'Markdown', 'text/csv': 'CSV', 'application/json': 'JSON'}
_LOCK = threading.Lock()

def _load_credentials() -> tuple[Any, str]:
    """Load credentials, preferring OAuth token.json if present, else service_account.json."""
    if OAUTH_TOKEN_FILE.exists():
        creds = Credentials.from_authorized_user_file(str(OAUTH_TOKEN_FILE), SCOPES)
        if creds and creds.expired and creds.refresh_token:
            with _LOCK:
                creds.refresh(Request())
                OAUTH_TOKEN_FILE.write_text(creds.to_json(), encoding='utf-8')
        if creds and creds.valid:
            return (creds, f'OAuth 2.0 (`{OAUTH_TOKEN_FILE.name}`)')
        raise PermissionError('Google Drive credentials are not configured or need renewal; run gdrive_auth.py privately.')
    if SERVICE_ACCOUNT_FILE.exists():
        creds = service_account.Credentials.from_service_account_file(str(SERVICE_ACCOUNT_FILE), scopes=SCOPES)
        return (creds, f'Service Account (`{SERVICE_ACCOUNT_FILE.name}`)')
    raise PermissionError('Google Drive credentials are not configured or need renewal; run gdrive_auth.py privately.')

def _get_service():
    creds, mode = _load_credentials()
    service = build('drive', 'v3', credentials=creds, cache_discovery=False)
    return (service, mode)

def _escape_q(s: str) -> str:
    return s.replace('\\', '\\\\').replace("'", "\\'")

def _human_size(size_val: Any) -> str:
    if not size_val:
        return '-'
    try:
        n = int(size_val)
    except (TypeError, ValueError):
        return '-'
    for unit in ('B', 'KB', 'MB', 'GB'):
        if n < 1024:
            return f'{n:.0f} {unit}' if unit == 'B' else f'{n:.1f} {unit}'
        n /= 1024
    return f'{n:.1f} TB'

def _friendly_type(mime: str) -> str:
    return _FRIENDLY_MIME.get(mime, mime)

def _download_bytes(request) -> bytes:
    buf = io.BytesIO()
    downloader = MediaIoBaseDownload(buf, request, chunksize=2 * 1024 * 1024)
    done = False
    while not done:
        _status, done = downloader.next_chunk()
        if buf.tell() > MAX_DOWNLOAD_BYTES:
            raise ValueError(f'File exceeds the {MAX_DOWNLOAD_BYTES // (1024 * 1024)} MB read limit.')
    return buf.getvalue()

def _extract_pdf_text(data: bytes, max_chars: int) -> str:
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(data))
    parts: list[str] = []
    total = 0
    for i, page in enumerate(reader.pages, start=1):
        txt = (page.extract_text() or '').strip()
        if txt:
            chunk = f'--- Page {i} ---\n{txt}\n'
            parts.append(chunk)
            total += len(chunk)
            if total >= max_chars:
                break
    return '\n'.join(parts) if parts else '*(PDF contains no extractable text — may be scanned images.)*'

def _extract_docx_text(data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        xml_bytes = zf.read('word/document.xml')
    root = ET.fromstring(xml_bytes)
    ns = {'w': 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'}
    paras = []
    for p in root.findall('.//w:p', ns):
        texts = [t.text for t in p.findall('.//w:t', ns) if t.text]
        if texts:
            paras.append(''.join(texts))
    return '\n\n'.join(paras)

def _extract_xlsx_text(data: bytes, max_chars: int) -> str:
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    parts: list[str] = []
    total = 0
    try:
        for name in wb.sheetnames:
            ws = wb[name]
            sheet_lines = [f'## Sheet: {name}']
            row_count = 0
            for row in ws.iter_rows(values_only=True):
                if all((v is None for v in row)):
                    continue
                vals = ['' if v is None else str(v).replace('\n', ' ').replace('|', '\\|') for v in row]
                sheet_lines.append('| ' + ' | '.join(vals) + ' |')
                if row_count == 0:
                    sheet_lines.append('| ' + ' | '.join(['---'] * len(vals)) + ' |')
                row_count += 1
                if sum((len(x) for x in sheet_lines)) + total > max_chars:
                    sheet_lines.append('*(sheet truncated)*')
                    break
            chunk = '\n'.join(sheet_lines)
            parts.append(chunk)
            total += len(chunk)
            if total >= max_chars:
                break
    finally:
        wb.close()
    return '\n\n'.join(parts)

def gdrive_status() -> str:
    try:
        service, mode = _get_service()
        about = service.about().get(fields='user(displayName,emailAddress),storageQuota(usage,limit)').execute()
        user = about.get('user', {})
        quota = about.get('storageQuota', {})
        usage = _human_size(quota.get('usage'))
        limit = _human_size(quota.get('limit')) if quota.get('limit') else 'Unlimited'
        lines = ['# Google Drive Status: Connected (Read-Only)', f'- **Auth Mode:** {mode}', f"- **Account:** {user.get('displayName', 'N/A')} (`{user.get('emailAddress', 'N/A')}`)", f'- **Storage Used:** {usage} / {limit}']
        if GDRIVE_ROOT_FOLDER_ID:
            lines.append(f'- **Scoped Root Folder ID:** `{GDRIVE_ROOT_FOLDER_ID}`')
        return '\n'.join(lines)
    except Exception as e:
        return '# Google Drive Status: Not Ready\nPrivate credentials are not configured or need renewal.'

def gdrive_search(query: str, mime_type: str='', folder_id: str='', limit: int=15) -> str:
    try:
        service, _ = _get_service()
    except Exception as e:
        return 'Google Drive is not configured or its credentials need renewal.'
    q = query.strip()
    if not q:
        return 'Please provide a search query.'
    limit = max(1, min(limit, 50))
    clauses = ['trashed = false']
    eq = _escape_q(q)
    clauses.append(f"(name contains '{eq}' or fullText contains '{eq}')")
    if mime_type.strip():
        mt = _MIME_SHORTCUTS.get(mime_type.strip().lower(), mime_type.strip())
        clauses.append(f"mimeType = '{_escape_q(mt)}'")
    effective_folder = folder_id.strip() or GDRIVE_ROOT_FOLDER_ID
    if effective_folder and effective_folder != 'root':
        clauses.append(f"'{_escape_q(effective_folder)}' in parents")
    drive_q = ' and '.join(clauses)
    try:
        resp = service.files().list(q=drive_q, pageSize=limit, orderBy='modifiedTime desc', includeItemsFromAllDrives=True, supportsAllDrives=True, fields='files(id, name, mimeType, modifiedTime, size, webViewLink, parents)').execute()
    except HttpError as e:
        return 'Google Drive search failed. Check private configuration and permissions.'
    files = resp.get('files', [])
    if not files:
        return f'No Google Drive files found matching `{q}`.'
    lines = [f'# Google Drive Search Results for `{q}` ({len(files)} shown)']
    for f in files:
        ftype = _friendly_type(f.get('mimeType', ''))
        mod = (f.get('modifiedTime') or '')[:10]
        size = _human_size(f.get('size'))
        link = f.get('webViewLink', '')
        lines.append(f"- **{f['name']}** ({ftype}, {size}, modified {mod})\n  - `file_id`: `{f['id']}`" + (f' | [Open in Drive]({link})' if link else ''))
    return '\n'.join(lines)

def gdrive_list_folder(folder_id: str='root', limit: int=50) -> str:
    try:
        service, _ = _get_service()
    except Exception as e:
        return 'Google Drive is not configured or its credentials need renewal.'
    limit = max(1, min(limit, 100))
    target = folder_id.strip() or GDRIVE_ROOT_FOLDER_ID or 'root'
    clauses = ['trashed = false']
    if target == 'shared':
        clauses.append('sharedWithMe = true')
    elif target == 'all':
        pass
    else:
        clauses.append(f"'{_escape_q(target)}' in parents")
    try:
        resp = service.files().list(q=' and '.join(clauses), pageSize=limit, orderBy='folder,modifiedTime desc', includeItemsFromAllDrives=True, supportsAllDrives=True, fields='files(id, name, mimeType, modifiedTime, size, webViewLink)').execute()
    except HttpError as e:
        return 'Google Drive folder listing failed. Check private configuration and permissions.'
    files = resp.get('files', [])
    if not files and target == 'root':
        try:
            resp = service.files().list(q='trashed = false', pageSize=limit, orderBy='folder,modifiedTime desc', includeItemsFromAllDrives=True, supportsAllDrives=True, fields='files(id, name, mimeType, modifiedTime, size, webViewLink)').execute()
            files = resp.get('files', [])
            if files:
                target = 'accessible files (shared)'
        except HttpError:
            pass
    if not files:
        return f'No files found in folder `{target}`.'
    lines = [f'# Google Drive Folder: `{target}` ({len(files)} items)']
    for f in files:
        ftype = _friendly_type(f.get('mimeType', ''))
        icon = '📁' if ftype == 'Folder' else '📄'
        mod = (f.get('modifiedTime') or '')[:10]
        size = _human_size(f.get('size'))
        lines.append(f"- {icon} **{f['name']}** ({ftype}, {size}, {mod}) — `id`: `{f['id']}`")
    return '\n'.join(lines)

def gdrive_get_metadata(file_id: str) -> str:
    try:
        service, _ = _get_service()
    except Exception as e:
        return 'Google Drive is not configured or its credentials need renewal.'
    fid = file_id.strip()
    if not fid:
        return 'Please provide a `file_id`.'
    try:
        f = service.files().get(fileId=fid, supportsAllDrives=True, fields='id, name, mimeType, description, size, createdTime, modifiedTime, owners(displayName,emailAddress), parents, webViewLink').execute()
    except HttpError as e:
        return 'Google Drive metadata request failed. Check private configuration and permissions.'
    owners = ', '.join((f"{o.get('displayName', '')} <{o.get('emailAddress', '')}>".strip() for o in f.get('owners', [])))
    lines = [f"# {f.get('name', fid)}", f"- **File ID:** `{f.get('id')}`", f"- **Type:** {_friendly_type(f.get('mimeType', ''))} (`{f.get('mimeType', '')}`)", f"- **Size:** {_human_size(f.get('size'))}", f"- **Created:** {f.get('createdTime', '-')}", f"- **Modified:** {f.get('modifiedTime', '-')}", f"- **Owners:** {owners or '-'}", f"- **Parents:** {', '.join(f.get('parents', [])) or '-'}"]
    if f.get('description'):
        lines.append(f"- **Description:** {f['description']}")
    if f.get('webViewLink'):
        lines.append(f"- **Link:** {f['webViewLink']}")
    return '\n'.join(lines)

def gdrive_read_file(file_id: str, max_chars: int=25000) -> str:
    try:
        service, _ = _get_service()
    except Exception as e:
        return 'Google Drive is not configured or its credentials need renewal.'
    fid = file_id.strip()
    if not fid:
        return 'Please provide a `file_id`.'
    max_chars = max(500, min(max_chars, 100000))
    try:
        meta = service.files().get(fileId=fid, supportsAllDrives=True, fields='id, name, mimeType, size, modifiedTime, webViewLink').execute()
    except HttpError as e:
        return 'Google Drive file request failed. Check private configuration and permissions.'
    name = meta.get('name', fid)
    mime = meta.get('mimeType', '')
    header = f"# {name}\n*Type: {_friendly_type(mime)} | Modified: {(meta.get('modifiedTime') or '')[:10]} | ID: `{fid}`*"
    if mime == 'application/vnd.google-apps.folder':
        return gdrive_list_folder(fid)
    try:
        content = ''
        if mime == 'application/vnd.google-apps.document':
            try:
                data = _download_bytes(service.files().export_media(fileId=fid, mimeType='text/markdown'))
            except HttpError:
                data = _download_bytes(service.files().export_media(fileId=fid, mimeType='text/plain'))
            content = data.decode('utf-8', errors='replace')
        elif mime == 'application/vnd.google-apps.spreadsheet':
            try:
                data = _download_bytes(service.files().export_media(fileId=fid, mimeType='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'))
                content = _extract_xlsx_text(data, max_chars)
            except Exception:
                data = _download_bytes(service.files().export_media(fileId=fid, mimeType='text/csv'))
                content = data.decode('utf-8', errors='replace')
        elif mime == 'application/vnd.google-apps.presentation':
            data = _download_bytes(service.files().export_media(fileId=fid, mimeType='text/plain'))
            content = data.decode('utf-8', errors='replace')
        elif mime.startswith('application/vnd.google-apps.'):
            return f"{header}\n\n*(Google Workspace file type `{mime}` cannot be exported as text. Link: {meta.get('webViewLink', '-')})*"
        elif mime == 'application/pdf':
            data = _download_bytes(service.files().get_media(fileId=fid, supportsAllDrives=True))
            content = _extract_pdf_text(data, max_chars)
        elif mime == 'application/vnd.openxmlformats-officedocument.wordprocessingml.document':
            data = _download_bytes(service.files().get_media(fileId=fid, supportsAllDrives=True))
            content = _extract_docx_text(data)
        elif mime == 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet':
            data = _download_bytes(service.files().get_media(fileId=fid, supportsAllDrives=True))
            content = _extract_xlsx_text(data, max_chars)
        elif mime.startswith('text/') or mime in {'application/json', 'application/xml', 'application/javascript', 'application/x-yaml'} or name.lower().endswith(('.md', '.txt', '.csv', '.json', '.yaml', '.yml', '.py', '.sh', '.sql', '.log', '.xml', '.html')):
            data = _download_bytes(service.files().get_media(fileId=fid, supportsAllDrives=True))
            content = data.decode('utf-8', errors='replace')
        else:
            return f"{header}\n\n*(Binary file type `{mime}`, size {_human_size(meta.get('size'))} is not text-readable directly. Link: {meta.get('webViewLink', '-')})*"
    except Exception as e:
        return 'Google Drive file content could not be read. Check its format and permissions.'
    truncated = False
    if len(content) > max_chars:
        content = content[:max_chars]
        truncated = True
    out = f'{header}\n\n{content.strip()}'
    if truncated:
        out += f'\n\n*...truncated at {max_chars:,} characters (pass a higher `max_chars` up to 100,000 to read more).*'
    return out
