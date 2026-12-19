from private_config import (
    private_text, render_private_template, private_api, private_profile,
    resolve_living_will_subject,
)
import json
import uuid
import hashlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from config import DATA_DIR
ESTATE_FILE = DATA_DIR / 'estate_plan.json'
ASSETS_FILE = DATA_DIR / 'assets.json'
PASSKEYS_FILE = DATA_DIR / 'estate_passkeys.json'
APPROVAL_WINDOW_SECONDS = 600

def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec='seconds')

def _load_estate() -> dict:
    if not ESTATE_FILE.exists():
        return {'error': 'Estate data is not configured.'}
    try:
        data = json.loads(ESTATE_FILE.read_text(encoding='utf-8'))
        if not isinstance(data, dict):
            return {'error': 'Estate data is not configured correctly.'}
        _expire_stale_proposals(data)
        return data
    except (OSError, ValueError, TypeError):
        return {'error': 'Estate data could not be loaded. Check private runtime configuration.'}

def _save_estate(data: dict):
    ESTATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    ESTATE_FILE.write_text(json.dumps(data, indent=2), encoding='utf-8')
    ESTATE_FILE.chmod(0o600)

def _load_assets() -> dict:
    if not ASSETS_FILE.exists():
        return {'accounts': [], 'real_estate': [], 'insurance_policies': []}
    try:
        return json.loads(ASSETS_FILE.read_text(encoding='utf-8'))
    except Exception:
        return {'accounts': [], 'real_estate': [], 'insurance_policies': []}

def compute_plan_hash(data: dict) -> str:
    clean = {k: v for k, v in data.items() if k not in ('pending_proposals', 'audit_log')}
    canonical = json.dumps(clean, sort_keys=True, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(canonical).hexdigest()

def _expire_stale_proposals(data: dict) -> bool:
    proposals = data.get('pending_proposals', [])
    now = datetime.now(timezone.utc)
    changed = False
    for p in proposals:
        if p.get('status') == 'PENDING_PASSKEY_APPROVAL':
            try:
                exp = datetime.fromisoformat(p['expires_at'])
                if exp.tzinfo is None:
                    exp = exp.replace(tzinfo=timezone.utc)
                if now > exp:
                    p['status'] = 'EXPIRED'
                    changed = True
            except Exception:
                pass
    if changed:
        _save_estate(data)
    return changed

def get_active_pending_proposals(data: dict=None) -> list:
    if data is None:
        data = _load_estate()
    _expire_stale_proposals(data)
    now = datetime.now(timezone.utc)
    active = []
    for p in data.get('pending_proposals', []):
        if p.get('status') == 'PENDING_PASSKEY_APPROVAL':
            try:
                exp = datetime.fromisoformat(p['expires_at'])
                if exp.tzinfo is None:
                    exp = exp.replace(tzinfo=timezone.utc)
                remaining_sec = max(0, int((exp - now).total_seconds()))
                p_copy = dict(p)
                p_copy['remaining_seconds'] = remaining_sec
                active.append(p_copy)
            except Exception:
                active.append(p)
    return active

@private_api('estate', mapping=False)
def estate_get_overview() -> str:
    data = _load_estate()
    if 'error' in data:
        return data['error']
    plan_hash = compute_plan_hash(data)
    active_proposals = get_active_pending_proposals(data)
    notary = data.get('notarization_status', {})
    trust = data.get('minors_trust_and_guardianship', {})
    guard = trust.get('guardian_of_minor_children', {})
    fids = data.get('fiduciaries', {})
    memo = data.get('dynamic_memorandum_njsa_3b_3_11', {})
    probate = data.get('probate_avoidance_architecture', {})
    lines = [f"# {data.get('title', private_text('estate', 'text_0001'))}", f"- **Version**: `v{data.get('version', 2)}` | **SHA-256 Integrity Hash**: `{plan_hash[:16]}...`", f"- **Last Updated**: {data.get('last_updated')}", f"- **Jurisdiction**: State of New Jersey ({data.get('jurisdiction', {}).get('county', private_text('estate', 'text_0156'))})", render_private_template('estate', 'text_0002'), '', private_text('estate', 'text_0003'), f"- **Architecture Mode**: `{probate.get('mode', 'COMPLETE_ZERO_PROBATE_LIVING_TRUST_ARCHITECTURE')}`", f"- **Primary Non-Probate Vehicle**: **{probate.get('trust_name', private_text('estate', 'text_0004'))}** (`N.J.S.A. 3B:31-1 et seq.`)", f"- **All Hard & Digital Assets**: {probate.get('hard_assets_mechanism')}", f"- **All Homes & Real Estate**: {probate.get('real_estate_mechanism')}", f"- **All Financial Accounts**: {probate.get('financial_accounts_mechanism')}", render_private_template('estate', 'text_0005'), '', '### 1. Access Control & Roles', private_text('estate', 'text_0006'), private_text('estate', 'text_0007'), private_text('estate', 'text_0008'), private_text('estate', 'text_0009'), '', private_text('estate', 'text_0010'), private_text('estate', 'text_0011'), private_text('estate', 'text_0012'), "- **Children's Sub-Trust Terms**:", f"  - **Immediate HEMS Access**: {trust.get('hems_standard')}"]
    for m in trust.get('milestone_distributions', []):
        lines.append(f"  - **Age {m['age']}**: {m['fraction']} ({m['purpose']})")
    lines.extend(['', '### 3. Guardianship & Fiduciaries', private_text('estate', 'text_0013'), private_text('estate', 'text_0014'), render_private_template('estate', 'text_0015', field_0=guard.get('successor_guardian_if_both_parents_deceased')), f"- **Successor Trustee / Executor**: {fids.get('executor', {}).get('successor_executor')}", '', '### 4. Legal & Notarization Status', render_private_template('estate', 'text_0016', field_0=notary.get('revocable_trust_status', 'READY_FOR_INITIAL_NOTARIZATION')), render_private_template('estate', 'text_0017', field_0=notary.get('hard_asset_assignment_status', 'ACTIVE_IMMEDIATE_BLANKET_ASSIGNMENT')), render_private_template('estate', 'text_0018', field_0=notary.get('core_wills_status')), render_private_template('estate', 'text_0019', field_0=notary.get('living_wills_status')), render_private_template('estate', 'text_0020', field_0=notary.get('dynamic_memorandum_status'), field_1=len(memo.get('specific_bequests', [])))])
    if active_proposals:
        lines.append(f'\n### ⚠️ Pending 10-Minute Approval Proposals ({len(active_proposals)})')
        for p in active_proposals:
            mins = p['remaining_seconds'] // 60
            secs = p['remaining_seconds'] % 60
            lines.append(render_private_template('estate', 'text_0021', field_0=p['proposal_id'], field_1=p['change_category'], field_2=p['summary'], field_3=mins, field_4=secs))
    else:
        lines.append(private_text('estate', 'text_0022'))
    return '\n'.join(lines)

@private_api('estate', mapping=True)
def estate_propose_change(section: str, summary: str, proposed_changes: dict, requested_by: str='') -> dict:
    data = _load_estate()
    if 'error' in data:
        return data
    if section == 'dynamic_memorandum' and isinstance(proposed_changes.get('add_bequest'), dict):
        bequest = dict(proposed_changes['add_bequest'])
        defaults = private_profile().get('bequest_defaults', {})
        for field in ('primary_recipient', 'contingent_recipient'):
            if not bequest.get(field):
                value = defaults.get(field, '')
                bequest[field] = value if isinstance(value, str) else ''
        if not bequest['primary_recipient']:
            return {'error': 'A primary recipient is required; private bequest defaults are not configured.'}
        proposed_changes = {**proposed_changes, 'add_bequest': bequest}
    now = datetime.now().astimezone()
    expires = now + timedelta(seconds=APPROVAL_WINDOW_SECONDS)
    proposal_id = f"PROP-{now.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6].upper()}"
    requires_notary = section != 'dynamic_memorandum'
    change_category = private_text('estate', 'text_0023') if not requires_notary else private_text('estate', 'text_0024')
    proposal = {'proposal_id': proposal_id, 'created_at': now.isoformat(timespec='seconds'), 'expires_at': expires.isoformat(timespec='seconds'), 'requested_by': requested_by, 'section': section, 'change_category': change_category, 'requires_notary': requires_notary, 'summary': summary, 'proposed_changes': proposed_changes, 'status': 'PENDING_PASSKEY_APPROVAL', 'approvals': []}
    if 'pending_proposals' not in data:
        data['pending_proposals'] = []
    data['pending_proposals'].insert(0, proposal)
    data.setdefault('audit_log', []).append({'timestamp': now.isoformat(timespec='seconds'), 'version': data.get('version', 2), 'actor': requested_by, 'action': 'PROPOSE_CHANGE_10MIN_WINDOW', 'proposal_id': proposal_id, 'summary': f"Proposed change ({section}): {summary} [Expires at {expires.strftime('%H:%M:%S')}]"})
    _save_estate(data)
    return {'status': 'PENDING_PASSKEY_APPROVAL', 'proposal_id': proposal_id, 'expires_at': expires.isoformat(timespec='seconds'), 'approval_window_minutes': 10, 'requires_notary': requires_notary, 'change_category': change_category, 'portal_urls': [private_text('estate', 'text_0157'), private_text('estate', 'text_0158'), private_text('estate', 'text_0159'), private_text('estate', 'text_0160')], 'message': render_private_template('estate', 'text_0025', field_0=proposal_id, field_1=expires.strftime('%I:%M:%S %p'))}

def estate_propose_bequest(
    item: str, primary_recipient: str = '', contingent_recipient: str = '',
    notes: str = '',
) -> dict:
    """Propose a bequest using explicit recipients or private runtime defaults."""
    defaults = private_profile().get('bequest_defaults', {})
    primary_recipient = primary_recipient or defaults.get('primary_recipient', '')
    contingent_recipient = contingent_recipient or defaults.get('contingent_recipient', '')
    if not isinstance(primary_recipient, str) or not primary_recipient.strip():
        return {'error': 'A primary recipient is required; private bequest defaults are not configured.'}
    if not isinstance(contingent_recipient, str):
        return {'error': 'Private bequest defaults are not configured correctly.'}
    return estate_propose_change(
        section='dynamic_memorandum',
        summary=f'Add bequest of {item} to {primary_recipient}',
        proposed_changes={'add_bequest': {
            'item': item,
            'primary_recipient': primary_recipient,
            'contingent_recipient': contingent_recipient,
            'notes': notes,
        }},
    )


def estate_propose_living_will_update(
    person: str, terminal_or_permanently_unconscious_preference: str = '',
    pain_and_comfort_care: str = '', artificial_nutrition_hydration: str = '',
    organ_donation: str = '', alternate_healthcare_representative: str = '',
) -> dict:
    """Propose changes only for an unambiguously configured private subject."""
    subject = resolve_living_will_subject(person)
    if subject is None:
        return {'error': 'Living-will subject is not configured or the alias is unknown or ambiguous.'}
    changes = {key: value for key, value in {
        'terminal_or_permanently_unconscious_preference': terminal_or_permanently_unconscious_preference,
        'pain_and_comfort_care': pain_and_comfort_care,
        'artificial_nutrition_hydration': artificial_nutrition_hydration,
        'organ_donation': organ_donation,
        'alternate_healthcare_representative': alternate_healthcare_representative,
    }.items() if value}
    return estate_propose_change(
        section=subject['section'],
        summary=f"Update living-will directive for {subject['label']}",
        proposed_changes=changes,
    )


@private_api('estate', mapping=True)
def apply_approved_proposal(proposal_id: str, approver_id: str, approver_name: str, passkey_credential_id: str, signature_hex: str) -> dict:
    data = _load_estate()
    if 'error' in data:
        return data
    _expire_stale_proposals(data)
    target = None
    for p in data.get('pending_proposals', []):
        if p.get('proposal_id') == proposal_id:
            target = p
            break
    if not target:
        return {'error': f"Proposal '{proposal_id}' not found."}
    if target['status'] == 'EXPIRED':
        return {'error': render_private_template('estate', 'text_0026', field_0=proposal_id)}
    if target['status'] != 'PENDING_PASSKEY_APPROVAL':
        return {'error': f"Proposal '{proposal_id}' is already in status '{target['status']}'."}
    now_str = _now_iso()
    approval_record = {'approver_id': approver_id, 'approver_name': approver_name, 'passkey_credential_id': passkey_credential_id, 'signature_proof': signature_hex[:64], 'approved_at': now_str}
    target.setdefault('approvals', []).append(approval_record)
    section = target.get('section')
    changes = target.get('proposed_changes', {})
    if section == 'dynamic_memorandum':
        memo = data.setdefault('dynamic_memorandum_njsa_3b_3_11', {})
        if 'add_bequest' in changes:
            b = changes['add_bequest']
            if 'id' not in b:
                b['id'] = f'bequest-{uuid.uuid4().hex[:6]}'
            memo.setdefault('specific_bequests', []).append(b)
        if 'specific_bequests' in changes:
            memo['specific_bequests'] = changes['specific_bequests']
        if 'digital_executor_instructions' in changes:
            memo['digital_executor_instructions'] = changes['digital_executor_instructions']
        data['notarization_status']['dynamic_memorandum_status'] = f'ACTIVE_PASSKEY_SIGNED_BY_{approver_id.upper()}'
    elif section == 'guardians_and_fiduciaries':
        guard = data.setdefault('minors_trust_and_guardianship', {}).setdefault('guardian_of_minor_children', {})
        fids = data.setdefault('fiduciaries', {})
        if 'successor_guardian' in changes and changes['successor_guardian']:
            guard['successor_guardian_if_both_parents_deceased'] = changes['successor_guardian']
        if 'alternate_guardian' in changes and changes['alternate_guardian']:
            guard['alternate_successor_guardian'] = changes['alternate_guardian']
        if 'successor_executor' in changes and changes['successor_executor']:
            fids.setdefault('executor', {})['successor_executor'] = changes['successor_executor']
        if 'successor_trustee' in changes and changes['successor_trustee']:
            fids.setdefault('trustee_of_childrens_trust', {})['successor_trustee'] = changes['successor_trustee']
        if 'successor_poa_agent' in changes and changes['successor_poa_agent']:
            fids.setdefault('durable_financial_poa', {})['successor_agent'] = changes['successor_poa_agent']
        data['notarization_status']['core_wills_status'] = 'UPDATED_READY_FOR_10MIN_ONLINE_NOTARY'
        data['notarization_status']['revocable_trust_status'] = 'UPDATED_READY_FOR_10MIN_ONLINE_NOTARY'
    elif section == 'trust_milestones':
        trust = data.setdefault('minors_trust_and_guardianship', {})
        if 'milestone_distributions' in changes:
            trust['milestone_distributions'] = changes['milestone_distributions']
        if 'hems_standard' in changes and changes['hems_standard']:
            trust['hems_standard'] = changes['hems_standard']
        data['notarization_status']['core_wills_status'] = 'UPDATED_READY_FOR_10MIN_ONLINE_NOTARY'
        data['notarization_status']['revocable_trust_status'] = 'UPDATED_READY_FOR_10MIN_ONLINE_NOTARY'
    elif section == private_text('estate', 'text_0027'):
        lw = data.setdefault('living_will_healthcare_directive', {}).setdefault(private_text('estate', 'text_0028'), {})
        lw.update(changes)
        data['notarization_status']['living_wills_status'] = 'UPDATED_READY_FOR_2_WITNESSES_OR_NOTARY'
    elif section == private_text('estate', 'text_0029'):
        lw = data.setdefault('living_will_healthcare_directive', {}).setdefault(private_text('estate', 'text_0030'), {})
        lw.update(changes)
        data['notarization_status']['living_wills_status'] = 'UPDATED_READY_FOR_2_WITNESSES_OR_NOTARY'
    target['status'] = 'APPROVED_AND_APPLIED'
    target['applied_at'] = now_str
    data['version'] = data.get('version', 2) + 1
    data['last_updated'] = now_str
    new_hash = compute_plan_hash(data)
    data.setdefault('audit_log', []).append({'timestamp': now_str, 'version': data['version'], 'actor': f'{approver_name} ({approver_id})', 'action': 'PASSKEY_APPROVE_PROPOSAL', 'proposal_id': proposal_id, 'passkey_credential_id': passkey_credential_id, 'plan_sha256': new_hash, 'summary': f"Approved & applied {proposal_id}: {target.get('summary')}"})
    _save_estate(data)
    return {'status': 'APPROVED_AND_APPLIED', 'version': data['version'], 'plan_sha256': new_hash, 'proposal': target}

@private_api('estate', mapping=True)
def reject_proposal(proposal_id: str, actor_name: str) -> dict:
    data = _load_estate()
    if 'error' in data:
        return data
    for p in data.get('pending_proposals', []):
        if p.get('proposal_id') == proposal_id:
            p['status'] = 'REJECTED'
            p['rejected_at'] = _now_iso()
            p['rejected_by'] = actor_name
            data.setdefault('audit_log', []).append({'timestamp': _now_iso(), 'version': data.get('version', 2), 'actor': actor_name, 'action': 'REJECT_PROPOSAL', 'proposal_id': proposal_id, 'summary': f"Rejected proposal {proposal_id}: {p.get('summary')}"})
            _save_estate(data)
            return {'status': 'REJECTED', 'proposal_id': proposal_id}
    return {'error': f'Proposal {proposal_id} not found.'}

@private_api('estate', mapping=True)
def mark_notarized(actor_name: str, notary_reference: str, doc_scope: str='ALL') -> dict:
    data = _load_estate()
    if 'error' in data:
        return data
    now_str = _now_iso()
    ns = data.setdefault('notarization_status', {})
    if doc_scope in ('ALL', 'TRUST'):
        ns['revocable_trust_status'] = 'NOTARIZED_AND_ACTIVE_ZERO_PROBATE'
        ns['hard_asset_assignment_status'] = 'NOTARIZED_AND_ACTIVE_ZERO_PROBATE'
    if doc_scope in ('ALL', 'WILLS'):
        ns['core_wills_status'] = 'NOTARIZED_AND_SELF_PROVING_ACTIVE'
    if doc_scope in ('ALL', 'LIVING_WILLS'):
        ns['living_wills_status'] = 'NOTARIZED_AND_ACTIVE'
    ns['last_notarized_at'] = now_str
    ns['notary_reference'] = notary_reference
    plan_hash = compute_plan_hash(data)
    data.setdefault('audit_log', []).append({'timestamp': now_str, 'version': data.get('version', 2), 'actor': actor_name, 'action': 'RECORD_NOTARIZATION', 'plan_sha256': plan_hash, 'summary': f'Recorded NJ Notarization ({doc_scope}) — Ref: {notary_reference}'})
    _save_estate(data)
    return {'status': 'NOTARIZED', 'notarization_status': ns, 'plan_sha256': plan_hash}

@private_api('estate', mapping=False)
def compile_legal_document(doc_type: str) -> str:
    """Render privately supplied legal templates with the current plan values."""
    data = _load_estate()
    if 'error' in data:
        return data['error']
    assets = _load_assets()
    plan_hash = compute_plan_hash(data)
    version = data.get(private_text('estate', 'text_0031'), 2)
    county = data.get(private_text('estate', 'text_0032'), {}).get(private_text('estate', 'text_0033'), private_text('estate', 'text_0034'))
    trust = data.get(private_text('estate', 'text_0035'), {})
    guard = trust.get(private_text('estate', 'text_0036'), {})
    fids = data.get(private_text('estate', 'text_0037'), {})
    memo = data.get(private_text('estate', 'text_0038'), {})
    doc_type = doc_type.lower().strip()
    doc_type = private_profile().get('document_aliases', {}).get(doc_type, doc_type)
    milestones_text = private_text('estate', 'text_0039').join((render_private_template('estate', 'text_0043', field_0=m[private_text('estate', 'text_0040')], field_1=m[private_text('estate', 'text_0041')], field_2=m[private_text('estate', 'text_0042')]) for m in trust.get(private_text('estate', 'text_0044'), [])))
    if doc_type in (private_text('estate', 'text_0045'), private_text('estate', 'text_0046'), private_text('estate', 'text_0047')):
        succ_trustee = fids.get(private_text('estate', 'text_0048'), {}).get(private_text('estate', 'text_0049'), private_text('estate', 'text_0050'))
        return render_private_template('estate', 'text_0052', field_0=county, field_1=version, field_2=plan_hash, field_3=county, field_4=trust.get(private_text('estate', 'text_0051')), field_5=milestones_text, field_6=succ_trustee, field_7=county.upper(), field_8=succ_trustee)
    elif doc_type in (private_text('estate', 'text_0053'), private_text('estate', 'text_0054'), private_text('estate', 'text_0055')):
        real_estate = assets.get(private_text('estate', 'text_0056'), [])
        re_summary = private_text('estate', 'text_0057').join((r.get(private_text('estate', 'text_0058'), private_text('estate', 'text_0059')) for r in real_estate)) or private_text('estate', 'text_0060')
        return render_private_template('estate', 'text_0061', field_0=version, field_1=plan_hash, field_2=county, field_3=re_summary, field_4=county, field_5=county, field_6=county, field_7=county, field_8=county.upper())
    elif doc_type in (private_text('estate', 'text_0062'), private_text('estate', 'text_0063'), private_text('estate', 'text_0064')):
        is_primary = doc_type == private_text('estate', 'text_0065')
        testator = private_text('estate', 'text_0066') if is_primary else private_text('estate', 'text_0067')
        testator_short = private_text('estate', 'text_0068') if is_primary else private_text('estate', 'text_0069')
        testator_dob = private_text('estate', 'text_0070') if is_primary else private_text('estate', 'text_0071')
        spouse = private_text('estate', 'text_0072') if is_primary else private_text('estate', 'text_0073')
        spouse_short = private_text('estate', 'text_0074') if is_primary else private_text('estate', 'text_0075')
        pronoun_spouse = private_text('estate', 'text_0076') if is_primary else private_text('estate', 'text_0077')
        return render_private_template('estate', 'text_0085', field_0=testator, field_1=county, field_2=version, field_3=plan_hash, field_4=testator_short, field_5=testator_dob, field_6=county, field_7=spouse_short, field_8=pronoun_spouse, field_9=spouse_short, field_10=pronoun_spouse, field_11=pronoun_spouse, field_12=spouse_short, field_13=spouse_short, field_14=pronoun_spouse, field_15=spouse_short, field_16=trust.get(private_text('estate', 'text_0078')), field_17=milestones_text, field_18=spouse_short, field_19=guard.get(private_text('estate', 'text_0079')), field_20=guard.get(private_text('estate', 'text_0080')), field_21=pronoun_spouse, field_22=spouse_short, field_23=pronoun_spouse, field_24=fids.get(private_text('estate', 'text_0081'), {}).get(private_text('estate', 'text_0082')), field_25=fids.get(private_text('estate', 'text_0083'), {}).get(private_text('estate', 'text_0084')), field_26=testator_short, field_27=testator, field_28=testator_short, field_29=county.upper(), field_30=testator_short, field_31=testator, field_32=testator_short)
    elif doc_type in (private_text('estate', 'text_0086'), private_text('estate', 'text_0087'), private_text('estate', 'text_0088')):
        is_primary = doc_type == private_text('estate', 'text_0089')
        lw = data.get(private_text('estate', 'text_0090'), {}).get(private_text('estate', 'text_0091') if is_primary else private_text('estate', 'text_0092'), {})
        declarant = private_text('estate', 'text_0093') if is_primary else private_text('estate', 'text_0094')
        declarant_dob = private_text('estate', 'text_0095') if is_primary else private_text('estate', 'text_0096')
        proxy = private_text('estate', 'text_0097') if is_primary else private_text('estate', 'text_0098')
        return render_private_template('estate', 'text_0106', field_0=declarant, field_1=declarant_dob, field_2=version, field_3=plan_hash, field_4=declarant, field_5=county, field_6=lw.get(private_text('estate', 'text_0099'), proxy), field_7=lw.get(private_text('estate', 'text_0100')), field_8=lw.get(private_text('estate', 'text_0101')), field_9=lw.get(private_text('estate', 'text_0102')), field_10=lw.get(private_text('estate', 'text_0103')), field_11=lw.get(private_text('estate', 'text_0104')), field_12=lw.get(private_text('estate', 'text_0105')), field_13=declarant, field_14=declarant)
    elif doc_type == private_text('estate', 'text_0107'):
        poa = fids.get(private_text('estate', 'text_0108'), {})
        return render_private_template('estate', 'text_0110', field_0=version, field_1=plan_hash, field_2=poa.get(private_text('estate', 'text_0109')))
    elif doc_type == private_text('estate', 'text_0111'):
        bequests = memo.get(private_text('estate', 'text_0112'), [])
        instructions = memo.get(private_text('estate', 'text_0113'), [])
        accounts = assets.get(private_text('estate', 'text_0114'), [])
        real_estate = assets.get(private_text('estate', 'text_0115'), [])
        insurance = assets.get(private_text('estate', 'text_0116'), [])
        b_lines = private_text('estate', 'text_0117').join((render_private_template('estate', 'text_0123', field_0=b.get(private_text('estate', 'text_0118')), field_1=b.get(private_text('estate', 'text_0119')), field_2=b.get(private_text('estate', 'text_0120')), field_3=b.get(private_text('estate', 'text_0121')), field_4=b.get(private_text('estate', 'text_0122'), '')) for b in bequests))
        acc_lines = private_text('estate', 'text_0124').join((render_private_template('estate', 'text_0130', field_0=a.get(private_text('estate', 'text_0125')), field_1=a.get(private_text('estate', 'text_0126')), field_2=a.get(private_text('estate', 'text_0127')), field_3=a.get(private_text('estate', 'text_0128')), field_4=a.get(private_text('estate', 'text_0129'), '')) for a in accounts))
        re_lines = private_text('estate', 'text_0131').join((render_private_template('estate', 'text_0135', field_0=r.get(private_text('estate', 'text_0132')), field_1=r.get(private_text('estate', 'text_0133')), field_2=r.get(private_text('estate', 'text_0134'), '')) for r in real_estate))
        ins_lines = private_text('estate', 'text_0136').join((render_private_template('estate', 'text_0141', field_0=i.get(private_text('estate', 'text_0137')), field_1=i.get(private_text('estate', 'text_0138')), field_2=i.get(private_text('estate', 'text_0139')), field_3=i.get(private_text('estate', 'text_0140'), '')) for i in insurance))
        inst_lines = private_text('estate', 'text_0142').join((render_private_template('estate', 'text_0143', field_0=line) for line in instructions))
        return render_private_template('estate', 'text_0149', field_0=data.get(private_text('estate', 'text_0144'), {}).get(private_text('estate', 'text_0145')), field_1=version, field_2=data.get(private_text('estate', 'text_0146')), field_3=plan_hash, field_4=b_lines, field_5=acc_lines, field_6=re_lines or private_text('estate', 'text_0147'), field_7=ins_lines or private_text('estate', 'text_0148'), field_8=inst_lines, field_9=plan_hash)
    elif doc_type == private_text('estate', 'text_0150'):
        return render_private_template('estate', 'text_0154', field_0=version, field_1=plan_hash[:16], field_2=guard.get(private_text('estate', 'text_0151')), field_3=fids.get(private_text('estate', 'text_0152'), {}).get(private_text('estate', 'text_0153')))
    return render_private_template('estate', 'text_0155', field_0=doc_type)
