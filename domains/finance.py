import json
from config import DATA_DIR

def _load_assets():
    assets_file = DATA_DIR / 'assets.json'
    if not assets_file.exists():
        return {'error': 'Financial data is not configured.'}
    try:
        data = json.loads(assets_file.read_text(encoding='utf-8'))
        if not isinstance(data, dict):
            raise ValueError
        return data
    except (OSError, ValueError, TypeError):
        return {'error': 'Financial data could not be loaded. Check private runtime configuration.'}

def finance_get_summary():
    data = _load_assets()
    if 'error' in data:
        return data['error']
    accounts = data.get('accounts', [])
    real_estate = data.get('real_estate', [])
    insurance = data.get('insurance_policies', [])
    output = ['# Financial Accounts and Assets', f"*Last updated: {data.get('last_updated', 'N/A')}*", '', f'### Accounts ({len(accounts)}):']
    for acc in accounts:
        output.append(f"- **{acc.get('institution')} ({acc.get('account_type')})**: `{acc.get('account_mask')}` [{acc.get('owner')}] — {acc.get('purpose', '')}")
    if real_estate:
        output.append(f'\n### Real Estate ({len(real_estate)}):')
        for r in real_estate:
            output.append(f"- **{r.get('property')}**: {r.get('status')} ({r.get('notes', '')})")
    if insurance:
        output.append(f'\n### Insurance Policies ({len(insurance)}):')
        for i in insurance:
            output.append(f"- **{i.get('type')}** ({i.get('provider')}): `{i.get('policy_mask', '')}` — {i.get('notes', '')}")
    return '\n'.join(output)

def finance_list_accounts(account_type: str=''):
    data = _load_assets()
    if 'error' in data:
        return data['error']
    accounts = data.get('accounts', [])
    if account_type:
        accounts = [a for a in accounts if account_type.lower() in a.get('account_type', '').lower()]
    if not accounts:
        return f"No accounts found matching '{account_type}'."
    return json.dumps(accounts, indent=2)

def finance_add_account(institution: str, account_type: str, account_mask: str, owner: str, purpose: str='', notes: str='') -> str:
    assets_file = DATA_DIR / 'assets.json'
    data = _load_assets()
    if 'error' in data:
        return data['error']
    accounts = data.get('accounts', [])
    new_acc = {'id': f"{institution.lower().replace(' ', '-')}-{account_type.lower().replace(' ', '-')}", 'institution': institution, 'account_type': account_type, 'account_mask': account_mask, 'owner': owner, 'purpose': purpose, 'notes': notes}
    accounts.append(new_acc)
    data['accounts'] = accounts
    assets_file.write_text(json.dumps(data, indent=2), encoding='utf-8')
    assets_file.chmod(0o600)
    return f'Successfully recorded new account: {institution} ({account_type}) for {owner}.'
