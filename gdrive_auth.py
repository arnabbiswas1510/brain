"""Bootstrap read-only Google Drive OAuth credentials in the private runtime directory."""
from __future__ import annotations
import os
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from google_auth_oauthlib.flow import InstalledAppFlow
SCOPES = ['https://www.googleapis.com/auth/drive.readonly']
DATA_DIR = Path(os.environ.get('DATA_DIR', Path(__file__).resolve().parent / 'data'))
GDRIVE_DIR = DATA_DIR / 'gdrive'
CREDS_FILE = GDRIVE_DIR / 'oauth_credentials.json'
TOKEN_FILE = GDRIVE_DIR / 'token.json'

def main() -> int:
    GDRIVE_DIR.mkdir(parents=True, exist_ok=True)
    if not CREDS_FILE.exists():
        print(f'ERROR: Missing OAuth client JSON at {CREDS_FILE}')
        print('Download a Desktop App OAuth 2.0 Client JSON from Google Cloud Console and save it there.')
        return 1
    flow = InstalledAppFlow.from_client_secrets_file(str(CREDS_FILE), scopes=SCOPES, redirect_uri='http://localhost:8099/')
    auth_url, _state = flow.authorization_url(access_type='offline', include_granted_scopes='true', prompt='consent')
    print('\n1. Open this URL in any browser and approve read-only Google Drive access:\n')
    print(auth_url)
    print("\n2. After clicking Allow, your browser will redirect to http://localhost:8099/?code=... (page won't load — that's normal).")
    print("3. Copy the FULL redirect URL from your browser's address bar and paste it below:\n")
    redirected = input('Paste full redirect URL (or just the code): ').strip()
    if redirected.startswith('http'):
        qs = parse_qs(urlparse(redirected).query)
        code = (qs.get('code') or [''])[0]
    else:
        code = redirected
    if not code:
        print('ERROR: Could not extract authorization code.')
        return 1
    flow.fetch_token(code=code)
    creds = flow.credentials
    TOKEN_FILE.write_text(creds.to_json(), encoding='utf-8')
    os.chmod(TOKEN_FILE, 384)
    print(f'\nSUCCESS! Saved refreshable OAuth token to {TOKEN_FILE}')
    return 0
if __name__ == '__main__':
    raise SystemExit(main())
