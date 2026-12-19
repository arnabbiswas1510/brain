from config import SIYUAN_FALLBACK_URL, SIYUAN_NOTEBOOK_ID, SIYUAN_TOKEN, SIYUAN_URL
import os
import re
import json
import logging
import urllib.request
import urllib.error
from datetime import datetime
import zoneinfo
logger = logging.getLogger(__name__)
HEADERS = {'Authorization': f'Token {SIYUAN_TOKEN}', 'Content-Type': 'application/json'}

def _siyuan_request(endpoint: str, payload: dict | None=None) -> dict:
    if not SIYUAN_TOKEN:
        raise RuntimeError('Note service credentials are not configured.')
    data = json.dumps(payload).encode('utf-8') if payload is not None else None
    urls = [SIYUAN_URL, SIYUAN_FALLBACK_URL]
    last_err = None
    for base_url in urls:
        if not base_url:
            continue
        url = f"{base_url.rstrip('/')}{endpoint}"
        req = urllib.request.Request(url, data=data, headers=HEADERS, method='POST')
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return json.loads(resp.read().decode('utf-8'))
        except Exception as e:
            last_err = e
            continue
    raise RuntimeError('Note service request failed; check private configuration and connectivity.') from None

def _get_today_date_str() -> str:
    try:
        tz = zoneinfo.ZoneInfo('America/New_York')
        now = datetime.now(tz)
    except Exception:
        now = datetime.now()
    return now.strftime('%Y_%m_%d')

def _format_markdown_blocks(text: str) -> str:
    lines = [l.rstrip() for l in text.strip().splitlines() if l.strip()]
    if not lines:
        return ''
    if all((l.strip().startswith('-') or l.startswith('\t') or l.startswith('  ') for l in lines)):
        return '\n'.join(lines)
    formatted = [f'- {lines[0]}']
    for sub in lines[1:]:
        if sub.startswith('- '):
            formatted.append(f'  {sub}')
        else:
            formatted.append(f'  - {sub}')
    return '\n'.join(formatted)

def search_second_brain(query: str, limit: int=8) -> str:
    """
    Search across personal second brain notes (SiYuan journals, topics, study decks, architecture docs).
    """
    safe_q = query.replace("'", "''").strip()
    if not safe_q:
        return 'Please provide a search query.'
    stmt = f"SELECT id, root_id, parent_id, type, content, hpath FROM blocks WHERE (content LIKE '%{safe_q}%' OR name LIKE '%{safe_q}%') AND type NOT IN ('d', 'col', 'row') LIMIT {limit * 4}"
    try:
        res = _siyuan_request('/api/query/sql', {'stmt': stmt})
        blocks = res.get('data') or []
    except Exception as e:
        return f'Error searching SiYuan second brain: {e}'
    if not blocks:
        return f"No second brain notes found matching '{query}'."
    grouped = {}
    for b in blocks:
        root_id = b.get('root_id') or b.get('id')
        hpath = b.get('hpath', '')
        content = b.get('content', '').strip()
        if not content:
            continue
        if root_id not in grouped:
            title = hpath.strip('/').split('/')[-1] if hpath else 'Untitled'
            is_journal = '/journals/' in hpath
            grouped[root_id] = {'title': title, 'type': 'Journal' if is_journal else 'Page', 'hpath': hpath, 'snippets': []}
        if len(grouped[root_id]['snippets']) < 3:
            for line in content.splitlines():
                if query.lower() in line.lower() and len(line.strip()) > 3:
                    grouped[root_id]['snippets'].append(line.strip())
                    break
            else:
                grouped[root_id]['snippets'].append(content[:140])
    output = [f"# Second Brain Search Results for '{query}':"]
    for doc in list(grouped.values())[:limit]:
        output.append(f"### {doc['title']} ({doc['type']}) — `{doc['hpath']}`")
        for s in doc['snippets']:
            output.append(f'> {s}')
        output.append('')
    return '\n'.join(output)

def read_note(page_or_journal_name: str) -> str:
    """
    Read the full content of a specific note or journal in your second brain.
    Example names: 'Authentication Explained', '2026_10_15', 'System Design'
    """
    clean = page_or_journal_name.lower().replace('.md', '').strip().replace("'", "''")
    if not clean:
        return 'Please specify a note or journal name.'
    stmt = f"SELECT id, content, hpath FROM blocks WHERE type = 'd' AND (lower(content) = '{clean}' OR lower(hpath) = '/journals/{clean}' OR lower(hpath) = '/pages/{clean}'      OR lower(content) LIKE '%{clean}%' OR lower(hpath) LIKE '%{clean}%') ORDER BY CASE WHEN lower(content) = '{clean}' THEN 0 ELSE 1 END, length(content) ASC LIMIT 1"
    try:
        res = _siyuan_request('/api/query/sql', {'stmt': stmt})
        rows = res.get('data') or []
        if not rows:
            return f"Note '{page_or_journal_name}' not found in second brain."
        doc = rows[0]
        doc_id = doc['id']
        exp_res = _siyuan_request('/api/export/exportMdContent', {'id': doc_id})
        exp_data = exp_res.get('data') or {}
        content = exp_data.get('content', '')
        hpath = exp_data.get('hPath', doc.get('hpath', ''))
        return f"# {doc.get('content', page_or_journal_name)}\n*Source: {hpath}*\n\n{content}"
    except Exception as e:
        return f"Error reading note '{page_or_journal_name}' from SiYuan: {e}"

def list_recent_journals(count: int=7) -> str:
    """
    List the most recent daily journal entries in your second brain.
    """
    stmt = f"SELECT id, content, hpath FROM blocks WHERE type = 'd' AND hpath LIKE '/journals/%' ORDER BY content DESC LIMIT {count}"
    try:
        res = _siyuan_request('/api/query/sql', {'stmt': stmt})
        rows = res.get('data') or []
        if not rows:
            return 'No journals found in SiYuan second brain.'
        items = []
        for r in rows:
            doc_id = r['id']
            p_stmt = f"SELECT content FROM blocks WHERE root_id = '{doc_id}' AND type != 'd' AND content != '' ORDER BY sort ASC LIMIT 1"
            p_res = _siyuan_request('/api/query/sql', {'stmt': p_stmt})
            p_rows = p_res.get('data') or []
            preview = p_rows[0]['content'].strip() if p_rows else 'Empty journal'
            preview = ' '.join(preview.splitlines())
            items.append(f"- **{r['content']}**: {preview[:120]}")
        return '# Recent Second Brain Journals:\n' + '\n'.join(items)
    except Exception as e:
        return f'Error listing recent journals from SiYuan: {e}'

def append_to_journal(content: str, date: str='') -> str:
    """
    Append a new thought, note, or entry to your daily SiYuan journal.
    If date is omitted or 'today', writes to today's journal (e.g. '2026_10_24').
    Accepts multiline text and formats it automatically as markdown outline blocks.
    """
    date_clean = date.strip().replace('-', '_').replace('.md', '') if date else ''
    if not date_clean or date_clean.lower() == 'today':
        date_clean = _get_today_date_str()
    target_hpath = f'/journals/{date_clean}'
    formatted_block = _format_markdown_blocks(content)
    try:
        stmt = f"SELECT id FROM blocks WHERE type = 'd' AND hpath = '{target_hpath}' LIMIT 1"
        res = _siyuan_request('/api/query/sql', {'stmt': stmt})
        rows = res.get('data') or []
        if rows:
            doc_id = rows[0]['id']
            append_res = _siyuan_request('/api/block/appendBlock', {'dataType': 'markdown', 'data': formatted_block, 'parentID': doc_id})
            if append_res.get('code') != 0:
                return f"Failed to append to journal: {append_res.get('msg')}"
            action = 'appended note to'
        else:
            create_res = _siyuan_request('/api/filetree/createDocWithMd', {'notebook': SIYUAN_NOTEBOOK_ID, 'path': target_hpath, 'markdown': formatted_block})
            if create_res.get('code') != 0:
                return f"Failed to create journal: {create_res.get('msg')}"
            action = 'created new journal and added note to'
        return f'Successfully {action} SiYuan journal: `{date_clean}`.\n\nPreview:\n{formatted_block}'
    except Exception as e:
        return f'Error appending to SiYuan journal: {e}'

def create_or_append_page(page_name: str, content: str) -> str:
    """
    Create a new topic page or append notes to an existing page in your SiYuan Second Brain.
    Example page_name: 'Kubernetes Tips', 'Book Recommendations', 'Meeting Notes'
    """
    safe_name = page_name.strip().replace('.md', '').strip('/').replace("'", "''")
    target_hpath = f'/pages/{safe_name}'
    formatted_block = _format_markdown_blocks(content)
    try:
        stmt = f"SELECT id FROM blocks WHERE type = 'd' AND (hpath = '{target_hpath}' OR lower(content) = lower('{safe_name}')) LIMIT 1"
        res = _siyuan_request('/api/query/sql', {'stmt': stmt})
        rows = res.get('data') or []
        if rows:
            doc_id = rows[0]['id']
            append_res = _siyuan_request('/api/block/appendBlock', {'dataType': 'markdown', 'data': formatted_block, 'parentID': doc_id})
            if append_res.get('code') != 0:
                return f"Failed to append to page: {append_res.get('msg')}"
            action = 'Appended'
        else:
            create_res = _siyuan_request('/api/filetree/createDocWithMd', {'notebook': SIYUAN_NOTEBOOK_ID, 'path': target_hpath, 'markdown': formatted_block})
            if create_res.get('code') != 0:
                return f"Failed to create page: {create_res.get('msg')}"
            action = 'Created new page and added'
        return f'Successfully {action} note in SiYuan page: `{target_hpath}`.\n\nPreview:\n{formatted_block}'
    except Exception as e:
        return f'Error creating/appending page in SiYuan: {e}'

def add_todo(todo: str, priority: str='B', page_or_journal: str='today') -> str:
    """
    Add an actionable TODO item with priority (A, B, or C) to your SiYuan journal or a specific page.
    Automatically formats with task checkbox syntax: '- [ ] TODO [#A] Task description'.
    """
    p_clean = priority.strip().upper()
    if p_clean not in ('A', 'B', 'C'):
        p_clean = 'B'
    todo_clean = todo.strip()
    if todo_clean.startswith('- '):
        todo_clean = todo_clean[2:]
    if todo_clean.startswith('[ ] '):
        todo_clean = todo_clean[4:]
    if todo_clean.startswith('TODO '):
        todo_clean = todo_clean[5:]
    block = f'- [ ] TODO [#{p_clean}] {todo_clean}'
    if not page_or_journal or page_or_journal.lower() in ('today', 'journal'):
        return append_to_journal(block, 'today')
    else:
        return create_or_append_page(page_or_journal, block)
