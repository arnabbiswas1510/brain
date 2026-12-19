from private_config import private_text, render_private_template, private_api
import json
import re
import uuid
from datetime import datetime
from pathlib import Path
from bs4 import BeautifulSoup
from config import DATA_DIR
TAX_FILE = DATA_DIR / 'tax_data.json'
UPLOAD_DIR = DATA_DIR / 'tax_uploads'
TAX_PORTAL_FILE = DATA_DIR / 'private' / 'tax_portal.html'

def ensure_upload_dir() -> Path:
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    return UPLOAD_DIR

def load_tax_data() -> dict:
    if not TAX_FILE.exists():
        return {'error': 'Tax data is not configured.', 'expenses': [], 'amendments': [], 'returns_1040': {}, 'returns_1120s': {}, 'uploads': []}
    try:
        data = json.loads(TAX_FILE.read_text(encoding='utf-8'))
        if not isinstance(data, dict):
            raise ValueError
        if 'uploads' not in data:
            data['uploads'] = []
        return data
    except (OSError, ValueError, TypeError):
        return {'error': 'Tax data could not be loaded. Check private runtime configuration.', 'expenses': [], 'amendments': [], 'uploads': []}

def save_tax_data(data: dict) -> None:
    data['last_updated'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    TAX_FILE.parent.mkdir(parents=True, exist_ok=True)
    TAX_FILE.write_text(json.dumps(data, indent=2), encoding='utf-8')
    TAX_FILE.chmod(0o600)

def add_tax_expense(date: str, year: int, entity: str, category: str, vendor: str, amount: float, notes: str='') -> dict:
    data = load_tax_data()
    if 'error' in data:
        return {'error': data['error']}
    expenses = data.get('expenses', [])
    item = {'id': f'exp-{uuid.uuid4().hex[:8]}', 'date': date, 'year': int(year), 'entity': entity, 'category': category, 'vendor': vendor, 'amount': round(float(amount), 2), 'notes': notes}
    expenses.insert(0, item)
    data['expenses'] = expenses
    save_tax_data(data)
    return item

def delete_tax_expense(expense_id: str) -> bool:
    data = load_tax_data()
    expenses = data.get('expenses', [])
    filtered = [e for e in expenses if e.get('id') != expense_id]
    if len(filtered) == len(expenses):
        return False
    data['expenses'] = filtered
    save_tax_data(data)
    return True

def update_amendment_status(amend_id: str, status: str) -> bool:
    data = load_tax_data()
    for a in data.get('amendments', []):
        if a.get('id') == amend_id:
            a['status'] = status
            save_tax_data(data)
            return True
    return False

def record_uploaded_doc(filename: str, doc_type: str, year: int, size_bytes: int, notes: str='') -> dict:
    data = load_tax_data()
    if 'error' in data:
        return {'error': data['error']}
    uploads = data.get('uploads', [])
    entry = {'id': f'doc-{uuid.uuid4().hex[:8]}', 'uploaded_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'), 'filename': filename, 'doc_type': doc_type, 'year': int(year), 'size_bytes': int(size_bytes), 'notes': notes}
    uploads.insert(0, entry)
    data['uploads'] = uploads
    save_tax_data(data)
    return entry

def _extract_portal_html() -> str:
    try:
        return TAX_PORTAL_FILE.read_text(encoding='utf-8')
    except (OSError, ValueError):
        return ''

def _html_node_to_markdown(node) -> str:
    lines = []
    for el in node.find_all(['h2', 'h3', 'h4', 'p', 'li', 'table', 'pre'], recursive=True):
        if el.name in ('p', 'li') and el.find_parent('table'):
            continue
        if el.name == 'h2':
            lines.append(f"\n## {el.get_text(' ', strip=True)}")
        elif el.name == 'h3':
            lines.append(f"\n### {el.get_text(' ', strip=True)}")
        elif el.name == 'h4':
            lines.append(f"\n#### {el.get_text(' ', strip=True)}")
        elif el.name == 'p':
            txt = el.get_text(' ', strip=True)
            if txt:
                lines.append(txt)
        elif el.name == 'li':
            txt = el.get_text(' ', strip=True)
            if txt:
                lines.append(f'- {txt}')
        elif el.name == 'pre':
            lines.append(f'```\n{el.get_text()}\n```')
        elif el.name == 'table':
            rows = el.find_all('tr')
            for idx, r in enumerate(rows):
                cols = [c.get_text(' ', strip=True) for c in r.find_all(['th', 'td'])]
                if cols:
                    lines.append('| ' + ' | '.join(cols) + ' |')
                    if idx == 0:
                        lines.append('| ' + ' | '.join(['---'] * len(cols)) + ' |')
            lines.append('')
    return '\n'.join(lines).strip()

@private_api('tax')
def tax_get_overview() -> str:
    data = load_tax_data()
    if 'error' in data:
        return data['error']
    hh = data.get(private_text('tax', 'text_0001'), {})
    scorp = hh.get(private_text('tax', 'text_0002'), {})
    r1040 = data.get(private_text('tax', 'text_0003'), {})
    r1120s = data.get(private_text('tax', 'text_0004'), {})
    amends = data.get(private_text('tax', 'text_0005'), [])
    expenses = data.get(private_text('tax', 'text_0006'), [])
    uploads = data.get(private_text('tax', 'text_0007'), [])
    total_refund = sum((a.get(private_text('tax', 'text_0008'), 0) for a in amends))
    out = [private_text('tax', 'text_0009'), render_private_template('tax', 'text_0012', field_0=data.get(private_text('tax', 'text_0010'), private_text('tax', 'text_0011'))), render_private_template('tax', 'text_0014', field_0=hh.get(private_text('tax', 'text_0013'))), render_private_template('tax', 'text_0021', field_0=hh.get(private_text('tax', 'text_0015'), {}).get(private_text('tax', 'text_0016')), field_1=hh.get(private_text('tax', 'text_0017'), {}).get(private_text('tax', 'text_0018')), field_2=hh.get(private_text('tax', 'text_0019'), {}).get(private_text('tax', 'text_0020'), 0)), render_private_template('tax', 'text_0026', field_0=hh.get(private_text('tax', 'text_0022'), {}).get(private_text('tax', 'text_0023')), field_1=hh.get(private_text('tax', 'text_0024'), {}).get(private_text('tax', 'text_0025'))), render_private_template('tax', 'text_0032', field_0=scorp.get(private_text('tax', 'text_0027')), field_1=scorp.get(private_text('tax', 'text_0028')), field_2=scorp.get(private_text('tax', 'text_0029')), field_3=scorp.get(private_text('tax', 'text_0030')), field_4=scorp.get(private_text('tax', 'text_0031'))), '', render_private_template('tax', 'text_0033', field_0=total_refund)]
    for a in amends:
        out.append(render_private_template('tax', 'text_0041', field_0=a.get(private_text('tax', 'text_0034')), field_1=a.get(private_text('tax', 'text_0035')), field_2=a.get(private_text('tax', 'text_0036')), field_3=a.get(private_text('tax', 'text_0037')), field_4=a.get(private_text('tax', 'text_0038'), 0), field_5=a.get(private_text('tax', 'text_0039')), field_6=a.get(private_text('tax', 'text_0040'))))
    out.append(private_text('tax', 'text_0042'))
    out.append(private_text('tax', 'text_0043'))
    out.append(private_text('tax', 'text_0044'))
    for yr in sorted(r1040.keys()):
        y = r1040[yr]
        out.append(render_private_template('tax', 'text_0056', field_0=yr, field_1=y.get(private_text('tax', 'text_0045'), 0), field_2=y.get(private_text('tax', 'text_0046'), 0), field_3=y.get(private_text('tax', 'text_0047'), 0), field_4=y.get(private_text('tax', 'text_0048'), 0), field_5=y.get(private_text('tax', 'text_0049'), 0), field_6=y.get(private_text('tax', 'text_0050'), 0), field_7=y.get(private_text('tax', 'text_0051'), ''), field_8=y.get(private_text('tax', 'text_0052'), 0), field_9=y.get(private_text('tax', 'text_0053'), 0), field_10=y.get(private_text('tax', 'text_0054'), 0), field_11=y.get(private_text('tax', 'text_0055'), '')))
    out.append(private_text('tax', 'text_0057'))
    out.append(private_text('tax', 'text_0058'))
    out.append(private_text('tax', 'text_0059'))
    for yr in sorted(r1120s.keys()):
        s = r1120s[yr]
        out.append(render_private_template('tax', 'text_0068', field_0=yr, field_1=s.get(private_text('tax', 'text_0060'), 0), field_2=s.get(private_text('tax', 'text_0061'), 0), field_3=s.get(private_text('tax', 'text_0062'), 0), field_4=s.get(private_text('tax', 'text_0063'), 0), field_5=s.get(private_text('tax', 'text_0064'), 0), field_6=s.get(private_text('tax', 'text_0065'), 0), field_7=s.get(private_text('tax', 'text_0066'), 0), field_8=s.get(private_text('tax', 'text_0067'), 0)))
    out.append(render_private_template('tax', 'text_0069', field_0=len(expenses)))
    for e in expenses:
        out.append(render_private_template('tax', 'text_0078', field_0=e.get(private_text('tax', 'text_0070')), field_1=e.get(private_text('tax', 'text_0071')), field_2=e.get(private_text('tax', 'text_0072')), field_3=e.get(private_text('tax', 'text_0073')), field_4=e.get(private_text('tax', 'text_0074')), field_5=e.get(private_text('tax', 'text_0075'), 0), field_6=e.get(private_text('tax', 'text_0076')), field_7=e.get(private_text('tax', 'text_0077'), '')))
    if uploads:
        out.append(render_private_template('tax', 'text_0079', field_0=len(uploads)))
        for u in uploads:
            out.append(render_private_template('tax', 'text_0085', field_0=u.get(private_text('tax', 'text_0080')), field_1=u.get(private_text('tax', 'text_0081')), field_2=u.get(private_text('tax', 'text_0082')), field_3=u.get(private_text('tax', 'text_0083')), field_4=u.get(private_text('tax', 'text_0084'), '')))
    return private_text('tax', 'text_0086').join(out)

@private_api('tax')
def tax_get_portal_section(section: str | None = None) -> str:
    if section is None:
        section = private_text('tax', 'text_0087')
    html = _extract_portal_html()
    if not html:
        return tax_get_overview()
    soup = BeautifulSoup(html, private_text('tax', 'text_0088'))
    sec_map = {private_text('tax', 'text_0089'): private_text('tax', 'text_0098'), private_text('tax', 'text_0090'): private_text('tax', 'text_0099'), private_text('tax', 'text_0091'): private_text('tax', 'text_0100'), private_text('tax', 'text_0092'): private_text('tax', 'text_0101'), private_text('tax', 'text_0093'): private_text('tax', 'text_0102'), private_text('tax', 'text_0094'): private_text('tax', 'text_0103'), private_text('tax', 'text_0095'): private_text('tax', 'text_0104'), private_text('tax', 'text_0096'): private_text('tax', 'text_0105'), private_text('tax', 'text_0097'): private_text('tax', 'text_0106')}
    key = section.lower().strip()
    if key in sec_map:
        target_id = sec_map[key]
        node = soup.find(private_text('tax', 'text_0107'), id=target_id)
        if not node:
            return render_private_template('tax', 'text_0108', field_0=target_id)
        md = _html_node_to_markdown(node)
        if key in (private_text('tax', 'text_0109'), private_text('tax', 'text_0110'), private_text('tax', 'text_0111'), private_text('tax', 'text_0112')):
            md += private_text('tax', 'text_0113') + tax_get_overview()
        return md
    parts = [tax_get_overview(), private_text('tax', 'text_0114')]
    for tab_id in [private_text('tax', 'text_0115'), private_text('tax', 'text_0116'), private_text('tax', 'text_0117'), private_text('tax', 'text_0118'), private_text('tax', 'text_0119')]:
        node = soup.find(private_text('tax', 'text_0120'), id=tab_id)
        if node:
            parts.append(render_private_template('tax', 'text_0121', field_0=tab_id.upper()) + _html_node_to_markdown(node))
    return private_text('tax', 'text_0122').join(parts)
