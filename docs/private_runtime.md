# Private runtime configuration

The public repository contains application logic, not a household profile.
Personal identities, legal templates, tax records, account details, private
network locations, and OAuth state belong in operator-owned runtime storage,
outside Git. Missing or malformed private configuration produces an explicit
not-configured response; it does not select a built-in family.

## Secrets

Supply `MCP_AUTH_TOKEN` and `SIYUAN_TOKEN` through the deployment's Bitwarden
Secrets Manager integration. There are no secret fallback values in `config.py`
or `domains/notes.py`. `MCP_AUTH_TOKEN` may be empty during imports; the HTTP
server must reject startup without a configured token.

Set `SIYUAN_URL`, optional `SIYUAN_FALLBACK_URL`, and `SIYUAN_NOTEBOOK_ID`
privately. Configure `DATA_DIR`, `HOROSCOPE_PATH`, and `LOGSEQ_PATH` for the
deployment. Public path defaults stay under `DATA_DIR`; no operator home
directory, personal hostname, or notebook identifier is built into the source.

Set `LOGSEQ_SYNC_URL` and any deliberate fallback URLs explicitly. The Logseq
adapter no longer embeds a private LAN address, hostname or account identity.
It prefers `LOGSEQ_API_TOKEN` when configured. Its existing self-hosted identity
envelope can use snapshot metadata or private `LOGSEQ_API_USERNAME` /
`LOGSEQ_API_EMAIL` values. That unsigned envelope is not an authentication
credential for an authenticated upstream; configure a real API token there.

Google Drive credentials are read from private runtime credential files under
`DATA_DIR/gdrive` (or the integration's environment overrides). Provision their
contents privately from Bitwarden; never commit OAuth client secrets, refresh
tokens, or service-account JSON. `gdrive_auth.py` retains the interactive
read-only OAuth bootstrap and writes the resulting token with mode `0600`.
Do not include tokens in diagnostic output.

## Runtime files

Retain the existing private data files:

| Path relative to `DATA_DIR` | Purpose |
| --- | --- |
| `family.json` | Family membership and profile notes |
| `assets.json` | Accounts, property, and insurance data |
| `estate_plan.json` | Current estate plan, approvals, and audit history |
| `estate_passkeys.json` | Registered portal credential records |
| `tax_data.json` | Household tax data and expense records |
| `tax_uploads/` | Uploaded supporting documents |
| `private/profile.json` | Private identities, compatibility mappings, and form defaults |
| `private/estate_strings.json` | Complete private legal text, templates, and legacy schema keys |
| `private/tax_strings.json` | Private tax report templates and legacy schema keys |
| `private/estate_portal.html` | Complete original private estate portal |
| `private/tax_portal.html` | Complete original private tax portal |

The two HTML files retain the original interactive portal features. The
private string registries retain complete template text; public Python supplies
the current plan values through `render_private_template`. The numbered keys
are a compatibility contract with the matching source version, not example
household data. Preserve each registry intact when migrating. Do not substitute
an empty registry to make a deployment appear configured.

The legal renderer still supports privately recorded legacy document identifiers.
The public identifiers `trust`, `assignment`, `will_primary`, `will_partner`,
`living_will_primary`, `living_will_partner`, `poa`, `memo`, and `guide` are mapped
to those legacy identifiers through `profile.json`'s `document_aliases` object.
No family-specific identifier needs to appear in public source or tool examples.

The profile also supports `horoscope_prefixes`, `horoscope_catalog`,
`authorized_editors`, `bequest_defaults`, and `tax_defaults`. For example, a wholly fictitious
horoscope-only configuration is:

```json
{
  "horoscope_prefixes": {"alex": "a"},
  "horoscope_catalog": {
    "family_members": [{"name": "Alex Example", "key": "alex"}]
  }
}
```

This example does not configure legal documents or editor permissions.
Existing production editor IDs and passkey records must remain paired:
copy the private profile without renaming IDs, and preserve the existing
`estate_passkeys.json`. Portal processes read their HTML/editor configuration
at import; restart them after updating those files.

`tax_defaults` can contain `date`, `year`, `entity`, and `upload_year` for
backward-compatible private form defaults. Without these values, the API
requires the caller to supply the corresponding date, entity, and tax year.
It never substitutes the former household or a historical fixed date.

`bequest_defaults` can contain `primary_recipient` and `contingent_recipient`.
Omitted or empty bequest recipients resolve from these private values;
explicit nonempty tool arguments take precedence. Without a primary recipient
in either place, the proposal is rejected without changing the estate plan.

`living_will_subjects` maps generic subject keys such as `primary` and `partner`
to private `aliases`, `section`, and `label` values. The server resolves the
person argument through `resolve_living_will_subject`; an absent, unknown, or
ambiguous alias returns no subject rather than silently editing another person's
directive. The original private section IDs are preserved during migration.
The domain wrappers `estate_propose_bequest` and
`estate_propose_living_will_update` apply these private defaults/routing before
building the approval proposal. Server tools can forward their public arguments
without embedding personal identities or duplicating these decisions.

## Migration and publication

1. Privately copy the extracted `private/` directory into the production
   `DATA_DIR`. Existing production data, including account records and passkeys,
   stays in place. No live data or credential files were copied during source
   sanitization.
2. Use mode `0700` for private directories and `0600` for private files.
   Mount runtime data separately from the public source tree. Confirm Git
   ignores runtime paths before staging anything.
3. Populate secret values separately in Bitwarden. The extracted personal
   runtime sidecar is not a secret-provisioning bundle.
4. Set the original private service locations through environment variables,
   then validate privately before switching production to the public build.
5. Publish only the sanitized tree, never the production source's prior
   history or a diff against that source: both could reveal deleted secrets.

For the database sync helper, set `LOGSEQ_SYNC_REMOTE`,
`LOGSEQ_SYNC_REMOTE_DATA_DIR`, `LOGSEQ_SYNC_GRAPH_ID`, and
`LOGSEQ_SYNC_LOCAL_DIR` privately. The destination contains `index.sqlite` and
`db.sqlite`; set the reader's `LOGSEQ_DB_DIR` to that same directory. The helper uses
SQLite's backup API and SSH, never a committed remote address or graph ID.
Do not run it during source-only validation.

## Offline tests

With the project's existing dependencies installed, run:

```bash
python3 -m unittest discover -s tests -p 'test_public_config.py'
```

Tests use fictitious names and local disposable files under the project tree,
without a service process or real API calls. Missing optional test dependencies
are reported explicitly.
