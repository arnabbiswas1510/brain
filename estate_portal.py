from private_config import read_private_text, private_profile
import os
import sys
import json
import uuid
import base64
import secrets
import hashlib
from datetime import datetime, timezone
from pathlib import Path
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Route
from starlette.requests import Request
import uvicorn
from config import DATA_DIR
from domains.estate import _load_estate, _save_estate, _load_assets, compute_plan_hash, get_active_pending_proposals, estate_propose_change, apply_approved_proposal, reject_proposal, mark_notarized, compile_legal_document, PASSKEYS_FILE
_CHALLENGES = {}
AUTHORIZED_EDITORS = private_profile().get('authorized_editors', {})

def _load_passkeys() -> dict:
    if not PASSKEYS_FILE.exists():
        return {'credentials': {}}
    try:
        return json.loads(PASSKEYS_FILE.read_text(encoding='utf-8'))
    except Exception:
        return {'credentials': {}}

def _save_passkeys(data: dict):
    PASSKEYS_FILE.parent.mkdir(parents=True, exist_ok=True)
    PASSKEYS_FILE.write_text(json.dumps(data, indent=2), encoding='utf-8')
    PASSKEYS_FILE.chmod(0o600)

async def api_state(request: Request):
    estate = _load_estate()
    if 'error' in estate:
        return JSONResponse(estate, status_code=503)
    assets = _load_assets()
    passkeys = _load_passkeys()
    plan_hash = compute_plan_hash(estate)
    active_proposals = get_active_pending_proposals(estate)
    registered_editors = {}
    for editor_id, info in AUTHORIZED_EDITORS.items():
        creds = [{'credential_id': cid, 'label': c.get('label', 'Passkey'), 'type': c.get('type', 'webauthn'), 'created_at': c.get('created_at')} for cid, c in passkeys.get('credentials', {}).items() if c.get('user_id') == editor_id]
        registered_editors[editor_id] = {**info, 'has_passkey': len(creds) > 0, 'passkeys': creds}
    return JSONResponse({'estate': estate, 'assets': assets, 'plan_sha256': plan_hash, 'active_proposals': active_proposals, 'editors': registered_editors})

async def api_document(request: Request):
    doc_type = request.query_params.get('type', 'will_primary')
    md_text = compile_legal_document(doc_type)
    return JSONResponse({'doc_type': doc_type, 'markdown': md_text})

async def api_passkey_challenge(request: Request):
    body = await request.json()
    user_id = body.get('user_id', '').lower().strip()
    if user_id not in AUTHORIZED_EDITORS:
        return JSONResponse({'error': 'Private configuration is required.'}, status_code=403)
    challenge_bytes = secrets.token_bytes(32)
    challenge_b64 = base64.urlsafe_b64encode(challenge_bytes).decode('ascii').rstrip('=')
    challenge_id = uuid.uuid4().hex
    _CHALLENGES[challenge_id] = {'user_id': user_id, 'challenge_b64': challenge_b64, 'created_at': datetime.now(timezone.utc).timestamp()}
    passkeys = _load_passkeys()
    user_creds = [cid for cid, c in passkeys.get('credentials', {}).items() if c.get('user_id') == user_id]
    return JSONResponse({'challenge_id': challenge_id, 'challenge': challenge_b64, 'user': AUTHORIZED_EDITORS[user_id], 'existing_credential_ids': user_creds})

async def api_passkey_register(request: Request):
    body = await request.json()
    challenge_id = body.get('challenge_id')
    user_id = body.get('user_id', '').lower().strip()
    credential_id = body.get('credential_id')
    public_key_jwk = body.get('public_key_jwk')
    attestation_object = body.get('attestation_object')
    client_data_json = body.get('client_data_json')
    cred_type = body.get('type', 'webauthn')
    label = body.get('label', f"{AUTHORIZED_EDITORS.get(user_id, {}).get('name', user_id)} Passkey")
    if user_id not in AUTHORIZED_EDITORS:
        return JSONResponse({'error': 'Private configuration is required.'}, status_code=403)
    ch = _CHALLENGES.pop(challenge_id, None)
    if not ch or ch['user_id'] != user_id:
        return JSONResponse({'error': 'Invalid or expired passkey registration challenge.'}, status_code=400)
    passkeys = _load_passkeys()
    now_str = datetime.now().astimezone().isoformat(timespec='seconds')
    passkeys.setdefault('credentials', {})[credential_id] = {'credential_id': credential_id, 'user_id': user_id, 'user_name': AUTHORIZED_EDITORS[user_id]['name'], 'type': cred_type, 'label': label, 'public_key_jwk': public_key_jwk, 'attestation_object': attestation_object, 'client_data_json': client_data_json, 'created_at': now_str}
    _save_passkeys(passkeys)
    estate = _load_estate()
    estate.setdefault('audit_log', []).append({'timestamp': now_str, 'version': estate.get('version', 1), 'actor': AUTHORIZED_EDITORS[user_id]['name'], 'action': 'REGISTER_PASSKEY', 'passkey_credential_id': credential_id, 'summary': f"Registered {cred_type.upper()} Passkey ({label}) for {AUTHORIZED_EDITORS[user_id]['name']}"})
    _save_estate(estate)
    return JSONResponse({'status': 'REGISTERED', 'credential_id': credential_id, 'user': AUTHORIZED_EDITORS[user_id]})

def _verify_ecdsa_jwk_signature(public_key_jwk: dict, message_bytes: bytes, signature_b64: str) -> bool:
    try:
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

        def _b64u_decode(s: str) -> bytes:
            pad = '=' * ((4 - len(s) % 4) % 4)
            return base64.urlsafe_b64decode(s + pad)
        x = int.from_bytes(_b64u_decode(public_key_jwk['x']), 'big')
        y = int.from_bytes(_b64u_decode(public_key_jwk['y']), 'big')
        pub_numbers = ec.EllipticCurvePublicNumbers(x, y, ec.SECP256R1())
        pub_key = pub_numbers.public_key()
        sig_raw = _b64u_decode(signature_b64)
        if len(sig_raw) == 64:
            r = int.from_bytes(sig_raw[:32], 'big')
            s = int.from_bytes(sig_raw[32:], 'big')
            der_sig = encode_dss_signature(r, s)
        else:
            der_sig = sig_raw
        pub_key.verify(der_sig, message_bytes, ec.ECDSA(hashes.SHA256()))
        return True
    except Exception:
        return False

async def api_passkey_verify_and_act(request: Request):
    body = await request.json()
    challenge_id = body.get('challenge_id')
    user_id = body.get('user_id', '').lower().strip()
    credential_id = body.get('credential_id')
    signature_b64 = body.get('signature', '')
    authenticator_data = body.get('authenticator_data', '')
    client_data_json = body.get('client_data_json', '')
    action = body.get('action', 'login')
    payload = body.get('payload', {})
    if user_id not in AUTHORIZED_EDITORS:
        return JSONResponse({'error': 'Private configuration is required.'}, status_code=403)
    ch = _CHALLENGES.pop(challenge_id, None)
    if not ch or ch['user_id'] != user_id:
        return JSONResponse({'error': 'Invalid or expired challenge.'}, status_code=400)
    passkeys = _load_passkeys()
    cred = passkeys.get('credentials', {}).get(credential_id)
    if not cred or cred.get('user_id') != user_id:
        return JSONResponse({'error': 'Passkey credential not recognized for this editor.'}, status_code=403)
    if cred.get('type') == 'webcrypto_p256' and cred.get('public_key_jwk'):
        msg_bytes = ch['challenge_b64'].encode('utf-8')
        if not _verify_ecdsa_jwk_signature(cred['public_key_jwk'], msg_bytes, signature_b64):
            return JSONResponse({'error': 'Cryptographic Passkey signature verification failed.'}, status_code=403)
        sig_hex = hashlib.sha256(signature_b64.encode('utf-8')).hexdigest()
    else:
        if not signature_b64 or not client_data_json:
            return JSONResponse({'error': 'Missing WebAuthn assertion signature.'}, status_code=403)
        sig_hex = hashlib.sha256((signature_b64 + authenticator_data + client_data_json).encode('utf-8')).hexdigest()
    editor_name = AUTHORIZED_EDITORS[user_id]['name']
    if action == 'login':
        return JSONResponse({'status': 'AUTHENTICATED', 'user': AUTHORIZED_EDITORS[user_id], 'credential_id': credential_id, 'signature_proof': sig_hex[:32]})
    elif action == 'approve_proposal':
        proposal_id = payload.get('proposal_id')
        res = apply_approved_proposal(proposal_id=proposal_id, approver_id=user_id, approver_name=editor_name, passkey_credential_id=credential_id, signature_hex=sig_hex)
        status_code = 400 if 'error' in res else 200
        return JSONResponse(res, status_code=status_code)
    elif action == 'reject_proposal':
        proposal_id = payload.get('proposal_id')
        res = reject_proposal(proposal_id=proposal_id, actor_name=editor_name)
        return JSONResponse(res)
    elif action == 'propose_and_approve':
        section = payload.get('section')
        summary = payload.get('summary')
        proposed_changes = payload.get('proposed_changes', {})
        prop = estate_propose_change(section=section, summary=summary, proposed_changes=proposed_changes, requested_by=f'{editor_name} (Direct Web Portal Edit)')
        if 'error' in prop:
            return JSONResponse(prop, status_code=400)
        res = apply_approved_proposal(proposal_id=prop['proposal_id'], approver_id=user_id, approver_name=editor_name, passkey_credential_id=credential_id, signature_hex=sig_hex)
        return JSONResponse(res)
    elif action == 'mark_notarized':
        notary_ref = payload.get('notary_reference', 'NJ Remote Online Notary')
        doc_scope = payload.get('doc_scope', 'ALL')
        res = mark_notarized(actor_name=editor_name, notary_reference=notary_ref, doc_scope=doc_scope)
        return JSONResponse(res)
    return JSONResponse({'error': f"Unknown action '{action}'"}, status_code=400)
PORTAL_HTML = read_private_text('estate_portal.html')

async def index_page(request: Request):
    if not PORTAL_HTML:
        return HTMLResponse('Estate portal private configuration is not configured.', status_code=503)
    return HTMLResponse(PORTAL_HTML)
app = Starlette(debug=False, routes=[Route('/', index_page), Route('/api/state', api_state), Route('/api/document', api_document), Route('/api/passkey/challenge', api_passkey_challenge, methods=['POST']), Route('/api/passkey/register', api_passkey_register, methods=['POST']), Route('/api/passkey/verify', api_passkey_verify_and_act, methods=['POST'])])

async def require_private_configuration(request, call_next):
    if not PORTAL_HTML or not AUTHORIZED_EDITORS:
        return JSONResponse({'error': 'Estate portal private configuration is not configured.'}, status_code=503)
    if 'error' in _load_estate():
        return JSONResponse({'error': 'Estate data is not configured.'}, status_code=503)
    return await call_next(request)

app.add_middleware(BaseHTTPMiddleware, dispatch=require_private_configuration)
if __name__ == '__main__':
    port = int(os.environ.get('ESTATE_PORT', 8087))
    ssl_keyfile = os.environ.get('ESTATE_SSL_KEY')
    ssl_certfile = os.environ.get('ESTATE_SSL_CERT')
    if ssl_keyfile and ssl_certfile and Path(ssl_keyfile).exists() and Path(ssl_certfile).exists():
        uvicorn.run(app, host='0.0.0.0', port=port, ssl_keyfile=ssl_keyfile, ssl_certfile=ssl_certfile, proxy_headers=True, forwarded_allow_ips='*')
    else:
        uvicorn.run(app, host='0.0.0.0', port=port, proxy_headers=True, forwarded_allow_ips='*')
