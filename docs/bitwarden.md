# Bitwarden-managed deployment secrets

Brain uses the same explicit, project-scoped secret-resolution pattern as the
trading bot. It does not share the trading bot's application credentials.

1. Create a Bitwarden Secrets Manager project named `brain`. Grant a deployment
   machine account access to that project only where practical.
2. Add required secrets using their exact environment-variable names:
   `MCP_AUTH_TOKEN` (a new random token of at least 32 characters) and
   `LOGSEQ_E2EE_PASSPHRASE`, plus `LOGSEQ_GRAPH_ID` for the intended existing graph.
   The persistent queue is bound to that graph; changing the destination is not
   an ordinary restart. Add optional integration credentials only when used.
   Existing defaults embedded in the old source are not safe credentials and
   must not be reused in the public source.
3. Install the official `bws` CLI on the deployment host. It may be on `PATH`,
   at `~/bin/bws`, or selected using `BWS_BIN`.
4. Store the machine-account `BWS_ACCESS_TOKEN` assignment in
   `~/.config/brain/bws.env`, owned by the deployment user with mode `600`.
   This is the small bootstrap secret that allows access to Bitwarden. Do not
   put it in Git, the image, the application environment or a chat.
5. Configure nonsecret integration URLs in the deployment's `.env.template`,
   then run `bash scripts/render_env.sh`. Use `ENV_TEMPLATE` for a private
   deployment-specific template if it differs from the committed example.
6. Review settings locally without printing credential values into logs.
   Recreate the application only as an explicitly authorized deployment.

The renderer also accepts the shared `~/.config/bws/bws.env` bootstrap location,
or an explicit `BWS_ENV_FILE`. The default Bitwarden project is always `brain`,
not a project named in a shared bootstrap. `BWS_PROJECT_NAME` or an explicit
environment `BWS_PROJECT_ID` selects another project deliberately. Secret
retrieval is scoped to that one project; duplicate conflicting keys fail.

Every `KEY=@bws` requires a nonempty matching secret. A missing CLI, denied vault
access, unknown project, missing secret or invalid value aborts and leaves the
existing `.env` untouched. Successful rendering atomically replaces `.env`
with an owner-only file. It does not restart containers, run on every startup,
or depend on Bitwarden remaining online during ordinary journaling.

The generated file is Docker Compose dotenv syntax, not a shell script: do not
source it. Values are single-quoted to prevent Compose interpolation of secret
dollar signs. Multiline or control-character credentials must use private
mounted files rather than being inserted into a dotenv file.

Bitwarden is for credentials, not a substitute for excluding personal data from
Git. Keep household profiles, legal templates, account records, OAuth files,
Logseq database snapshots, encryption-key files and the journal queue under the
private runtime data directory. Neither Docker build nor Git includes that
directory. Device credentials issued by the journaling service are stored only
as hashes on the server and privately on the respective clients.

The example `compose.yaml` uses `.env` and requires an explicit existing
`BRAIN_DATA_DIR`. It binds HTTP to loopback for a same-host HTTPS reverse proxy.
An existing Cloudflare or private-network deployment must preserve its actual
network routing; do not replace the host's unrelated Compose services.

## Existing production installation

Installing code alone does not configure Bitwarden access on another host.
A machine account used on one machine is not automatically available on the
Brain host. Provision that host's own authorized bootstrap before rendering.

The previous service mounted Python files from the host over the image. Such
mounts hide upgraded image code. During a separately authorized deployment,
back up private data, complete the private-runtime migration, remove or update
those source-file mounts deliberately, and preserve the existing data mount.
Do not remove volumes or overwrite the host's private `.env` as part of a code
copy. Existing clients must supply the configured operator token for legacy
HTTP MCP access; enrollment/device tokens are limited to journal ingestion.
