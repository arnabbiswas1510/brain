from private_config import private_profile
import re
import html
from pathlib import Path
from config import HOROSCOPE_PATH
PREFIX_MAP = private_profile().get('horoscope_prefixes', {})
_chapters_cache = None

def get_chapters():
    global _chapters_cache
    if _chapters_cache is not None:
        return _chapters_cache
    if not HOROSCOPE_PATH.exists():
        return {}
    raw = HOROSCOPE_PATH.read_text(encoding='utf-8')
    pattern = re.compile('<section\\s+class="chap"\\s+id="([^"]+)"\\s+data-title="([^"]+)"[^>]*>(.*?)(?=(?:<section\\s+class="chap"|$))', re.DOTALL | re.IGNORECASE)
    chapters = {}
    for match in pattern.finditer(raw):
        cid = match.group(1).strip()
        title = html.unescape(match.group(2).strip())
        body_html = match.group(3)
        text = re.sub('<script.*?</script>', '', body_html, flags=re.DOTALL | re.IGNORECASE)
        text = re.sub('<style.*?</style>', '', text, flags=re.DOTALL | re.IGNORECASE)
        text = re.sub('<svg.*?</svg>', ' [Chart Graphic] ', text, flags=re.DOTALL | re.IGNORECASE)
        text = re.sub('</?(?:p|div|section|article|h[1-6]|tr)[^>]*>', '\n', text)
        text = re.sub('</?(?:td|th)[^>]*>', ' | ', text)
        text = re.sub('<br\\s*/?>', '\n', text)
        text = re.sub('<[^>]+>', '', text)
        text = html.unescape(text)
        lines = [line.strip() for line in text.split('\n') if line.strip()]
        clean_text = '\n'.join(lines)
        prefix = cid.split('-')[0]
        chapters[cid] = {'id': cid, 'prefix': prefix, 'title': title, 'content': clean_text}
    _chapters_cache = chapters
    return chapters

def horoscope_list_family():
    return private_profile().get('horoscope_catalog', {'error': 'Horoscope private configuration is not configured.'})

def horoscope_get_reading(person: str):
    chapters = get_chapters()
    p_lower = person.lower().strip()
    prefix = None
    for name, pfx in PREFIX_MAP.items():
        if name in p_lower:
            prefix = pfx
            break
    if not prefix:
        return f"Person '{person}Private configuration is required."
    person_chapters = [c for c in chapters.values() if c['prefix'] == prefix]
    if not person_chapters:
        return f'No readings found for {person}.'
    summary = []
    for c in person_chapters:
        summary.append(f"### {c['title']}\n{c['content'][:1500]}...\n")
    return f'# Horoscope Reading for {person.capitalize()}\nTotal chapters: {len(person_chapters)}\n\n' + '\n---\n'.join(summary)

def horoscope_get_chapter(chapter_id_or_title: str):
    chapters = get_chapters()
    cid_lower = chapter_id_or_title.lower().strip()
    if cid_lower in chapters:
        c = chapters[cid_lower]
        return f"# {c['title']} ({c['id']})\n\n{c['content']}"
    for c in chapters.values():
        if cid_lower in c['id'].lower() or cid_lower in c['title'].lower():
            return f"# {c['title']} ({c['id']})\n\n{c['content']}"
    return f"Chapter '{chapter_id_or_title}' not found."

def horoscope_get_remedies(person: str=''):
    chapters = get_chapters()
    remedy_chapters = [c for c in chapters.values() if c['prefix'] == 'h']
    if person:
        p_lower = person.lower().strip()
        matched = [c for c in remedy_chapters if p_lower in c['title'].lower() or p_lower in c['content'].lower()]
        if matched:
            return '\n\n---\n\n'.join((f"# {c['title']}\n\n{c['content']}" for c in matched))
    return '\n\n---\n\n'.join((f"# {c['title']}\n\n{c['content']}" for c in remedy_chapters))

def horoscope_search(query: str, person: str=''):
    chapters = get_chapters()
    q_lower = query.lower().strip()
    target_chapters = chapters.values()
    if person:
        p_lower = person.lower().strip()
        pfx = PREFIX_MAP.get(p_lower)
        if pfx:
            target_chapters = [c for c in target_chapters if c['prefix'] == pfx]
    matches = []
    for c in target_chapters:
        paragraphs = c['content'].split('\n')
        for p in paragraphs:
            if len(p) > 25 and q_lower in p.lower():
                matches.append(f"**[{c['title']} / {c['id']}]**\n{p.strip()}")
    if not matches:
        return f"No matches found for '{query}'" + (f' for {person}.' if person else '.')
    return f"Found {len(matches)} matches for '{query}':\n\n" + '\n\n---\n\n'.join(matches[:10])
