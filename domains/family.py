import json
from config import DATA_DIR

def _load_family():
    family_file = DATA_DIR / 'family.json'
    if not family_file.exists():
        return {'error': 'Family data is not configured.'}
    try:
        data = json.loads(family_file.read_text(encoding='utf-8'))
        if not isinstance(data, dict):
            raise ValueError
        return data
    except (OSError, ValueError, TypeError):
        return {'error': 'Family data could not be loaded. Check private runtime configuration.'}

def family_get_overview():
    data = _load_family()
    if 'error' in data:
        return data['error']
    members = data.get('members', {})
    output = [f"# {data.get('family_name', 'Family')}", f"Location: {data.get('home_location', 'N/A')}", '', '### Members:']
    for key, m in members.items():
        output.append(f"- **{m.get('full_name')}** ({m.get('relationship')}): {m.get('notes', '')}")
    return '\n'.join(output)

def family_get_member_profile(name: str):
    data = _load_family()
    if 'error' in data:
        return data['error']
    members = data.get('members', {})
    n_lower = name.lower().strip()
    if not n_lower:
        return 'A member name is required.'
    for key, m in members.items():
        if key in n_lower or n_lower in m.get('full_name', '').lower():
            return json.dumps(m, indent=2)
    return f"Member '{name}' not found. Available members: {list(members.keys())}"

def family_add_note(name: str, note: str) -> str:
    family_file = DATA_DIR / 'family.json'
    data = _load_family()
    if 'error' in data:
        return data['error']
    members = data.get('members', {})
    n_lower = name.lower().strip()
    if not n_lower:
        return 'A member name is required.'
    target_key = None
    for key, m in members.items():
        if key in n_lower or n_lower in m.get('full_name', '').lower():
            target_key = key
            break
    if not target_key:
        return f"Member '{name}' not found. Available members: {list(members.keys())}"
    current_notes = members[target_key].get('notes', '')
    new_notes = f'{current_notes}; {note}' if current_notes else note
    members[target_key]['notes'] = new_notes
    family_file.write_text(json.dumps(data, indent=2), encoding='utf-8')
    family_file.chmod(0o600)
    return f"Updated profile notes for {members[target_key]['full_name']}: '{new_notes}'"
