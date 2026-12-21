# Brain: knowledge access and centralized journaling

Brain serves knowledge tools through the **Model Context Protocol (MCP)** and receives permitted AI-conversation
summaries in **one application and one container**. It does not observe arbitrary
machines or run another language model. Each supported client machine installs a
small connector once; the assistant already answering the question writes the
summary using the captured original conversation identity.

**New computer? Start with [New-machine setup](#new-machine-setup-tag-only-and-immediate).**
That guide installs only the small client, not another server/container.
For Gemini or Claude in a browser, read [Browser-app support](#browser-app-support)
first: the local installer does not automatically capture cloud chats.

## Boundaries

- The existing MCP tools are privileged knowledge-management tools. Network
  access requires the operator credential; local stdio is a trusted local path.
- Device credentials grant only journal admission and that device's delivery
  status, not general searches, edits, deletion or access to another device's notes.
- The server receives only validated summaries and the metadata needed to bind
  them to their original question. Raw transcripts, tool output and hidden
  reasoning stay off the server.
- A successful submission means **queued**, not delivered to Logseq.
- A persistent SQLite queue survives restarts. A background writer appends new
  blocks through the existing encrypted Logseq adapter and tags only the root it
  created. It never rewrites a shared journal.
- Native dated journals must already exist. Missing dates stay blocked rather
  than becoming ordinary pages or being reassigned to today's journal.
- A lost acknowledgment during a Logseq write is an uncertain outcome, not
  permission to append again. Atomic queue deduplication does not promise
  exactly-once delivery across external services or independent writers.

## Components

| Path | Purpose |
|---|---|
| `server.py`, `domains/` | Existing MCP and knowledge integrations |
| `journaling/` | Authenticated enrollment, durable admission and journal delivery |
| `client/` | Installable lightweight Copilot CLI / Claude Code connector |
| `scripts/render_env.sh` | Explicit Bitwarden-to-private-environment rendering |
| `compose.yaml` | Single-service deployment example, not a production override |
| `data/` (not committed) | Private profiles, templates, integration data and queue |

Client setup and supported applications are documented in [client/README.md](client/README.md).
Server status, revocation and safe recovery are in
[docs/journal-operations.md](docs/journal-operations.md).
For selective, immediate journaling, enroll with `--opt-in-tag '#journal'
--submit-immediately`. The marker can appear anywhere in original user prose;
code examples and quoted history do not authorize a note. Only that question and
its final completed answer are summarized, using the existing concise Markdown
rules. The bound submission uploads immediately and reports the actual receipt;
an outage still leaves a durable retryable note rather than claiming delivery.
Connecting an arbitrary AI application's MCP configuration alone does **not**
install a completion hook. Browser chats and IDE integrations that do not expose
the supported runtime hooks are not silently collected.

## New-machine setup: tag-only and immediate

This guide configures the same selective workflow: place `#journal` anywhere in
your original message, finish the answer, and submit a concise summary immediately.
Unmarked exchanges are not captured or uploaded. Code examples, quoted history,
escaped markers and URL fragments do not grant consent.

### 1. Prepare the new machine

You need **Python 3.11+, Git, and a locally installed/authenticated Copilot CLI or
Claude Code**. The client uses completion hooks: local callbacks that run after
the assistant finishes answering. macOS and Linux are supported. WSL supports sessions running inside
WSL, not Windows/browser conversations. Native Windows hooks, Gemini CLI and
arbitrary IDE/browser chat integrations do not have a shipped capture adapter.
An IDE works only when it actually exposes one of the supported runtimes' hooks
and local transcripts.

The existing Brain service must already be deployed and reachable over HTTPS.
The new machine does **not** need Docker, production SSH access, a Logseq API key,
a Bitwarden machine-account token or another model API key.

On the new machine, use your normal OS account, **not `sudo`**:

```sh
mkdir -p "$HOME/.config/brain-journal" "$HOME/PersonalAI"
chmod 700 "$HOME/.config/brain-journal"
python3 -m venv "$HOME/.local/share/brain-journal/venv"
"$HOME/.local/share/brain-journal/venv/bin/python" -m pip install \
  'git+https://github.com/arnabbiswas1510/brain.git@8e37f30677d1971b33a616249ac0357ac9477ce9#subdirectory=client'

BRAIN_URL="https://brain.example.com"
BJ="$HOME/.local/share/brain-journal/venv/bin/brain-journal"
BJ_CONFIG="$HOME/.config/brain-journal/config.toml"
```

Replace `BRAIN_URL` with your deployed Brain origin; the example is not a live
service address. The install is pinned to client **0.2.2**, which includes
explicit-tag capture, immediate submission and explicit CA-bundle support.
Use a reviewed newer release/commit when upgrading. Pip installs only the client
package; no persistent full repository checkout is required on this machine.
Re-set the three shell variables if you open another terminal.
Use the same terminal for the remaining client steps, including the OS-specific
service variables below.

`PersonalAI` is an example explicitly approved workspace for personal chats.
You can use an existing personal project instead. The assistant's working
directory must match an approved directory exactly; approving a parent does not
approve its children. Do not allowlist work/customer material just to make a
message pass. If this machine already has journal configuration or retry jobs,
follow [Existing installations](#existing-installations) before continuing.

### 2. Have the operator issue a device invitation

This step runs in the **operator's existing Brain checkout**, not on every client.
Choose a nonsecret device label and project alias. The alias `personal-ai` below
must match the client's setup command in the next step.

```sh
mkdir -p "$HOME/.config/brain-onboarding"
chmod 700 "$HOME/.config/brain-onboarding"
python3 scripts/enroll_device.py \
  --server https://brain.example.com \
  --label new-laptop \
  --project personal-ai \
  --source copilot --source claude \
  --tag tech --tag lifestyle --tag spirituality --tag health \
  --out "$HOME/.config/brain-onboarding/new-laptop.invite"
```

Replace the example hostname here too. The operator retrieves `MCP_AUTH_TOKEN`
from the private Bitwarden `brain` project and enters it at the hidden prompt,
or uses an owner-only `--operator-token-file` outside Git. Do not give that
privileged operator credential to an ordinary journaling device.

The command writes a **one-use invitation valid for 15 minutes** and never
prints its value. Transfer the invitation privately to the new machine as
`~/.config/brain-journal/enrollment-token`, using an approved password-manager
or encrypted file-transfer workflow. Keep it outside Git, owned by the account
running the client, and set mode `600`.
Do not paste invitations, device tokens or other credentials into chats, URLs,
screenshots or shell command arguments. Issue an invitation only when the new
machine is ready to enroll.

The operator can restrict sources/tags further. Topic tags do not grant blanket
permission for personal information or inferred sensitive attributes. Repeat
`--project ALIAS` for each separately approved workspace.

### 3. Enroll with the explicit tag-only flags

On the new machine, choose the service file for its operating system:

**macOS**

```sh
SERVICE_FILE="$HOME/.config/brain-journal/org.brain.journal.plist"
SERVICE_KIND=launchd
```

**Linux/WSL**

```sh
SERVICE_FILE="$HOME/.config/brain-journal/brain-journal.service"
SERVICE_KIND=systemd
```

Then enroll:

```sh
chmod 600 "$HOME/.config/brain-journal/enrollment-token"
"$BJ" --config "$BJ_CONFIG" central-setup \
  --server "$BRAIN_URL" \
  --project "$HOME/PersonalAI=personal-ai" \
  --timezone America/New_York \
  --state-dir "$HOME/.local/state/brain-journal-central" \
  --opt-in-tag '#journal' \
  --submit-immediately \
  --source all \
  --enrollment-token-file "$HOME/.config/brain-journal/enrollment-token" \
  --service-kind "$SERVICE_KIND" \
  --service-file "$SERVICE_FILE" \
  --apply
```

**Do not omit `--opt-in-tag` or `--submit-immediately` if you want this workflow.**
The code preserves older defaults for compatibility; these flags select
tag-only, immediate submission explicitly. Use `--source copilot` or
`--source claude` if you want hooks for only one supported application.
Repeat `--project "/exact/local/path=APPROVED_ALIAS"` for additional approved
workspaces; do not broaden the scope to work around a denial.

The command saves a private device credential and configuration, installs only
application-owned hooks while preserving unrelated hooks, and generates a retry
service file. **It does not start that service.** Remove the consumed invitation
file after successful enrollment. Do not copy another machine's device token,
queue database, service file or transcript history.

If you use a custom Markdown rules file, copy that configuration privately and
add `--instructions /private/path/instructions.md`. It is not overwritten. The
packaged rules retain the concise format: one title plus 2-8 child lines, with
approved tags; no transcript, tool output or internal reasoning is uploaded.
Choose the timezone deliberately: journal dates come from the original question,
not the time a retry finally succeeds.

#### Certificate or Cloudflare requirements

Add these options to the enrollment command **when required by your deployment**:

| Need | Setup option |
|---|---|
| An already approved custom CA bundle | `--ca-file /private/path/trusted-ca.pem` |
| Cloudflare Access machine authentication | `--cf-id-file /private/path/client-id --cf-secret-file /private/path/client-secret` |

Keep the CA bundle in stable local storage; do not assume a GUI app or background
service inherits an interactive `SSL_CERT_FILE`. Use only approved trust material
and never disable certificate/hostname verification. Cloudflare credential files
must be owner-only, mode `600`, outside Git. A normal browser login is not a
durable authentication setup for a background worker. These credentials are
additional to the scoped Brain device token; they are not production SSH keys.

### 4. Start the generated retry service once

Inspect the setup result's `activation_command`. The equivalent commands for
the filenames above are:

**macOS**

```sh
mkdir -p "$HOME/Library/LaunchAgents"
install -m 600 "$SERVICE_FILE" "$HOME/Library/LaunchAgents/org.brain.journal.plist"
launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/org.brain.journal.plist"
```

**Linux/WSL with a running user systemd manager**

```sh
mkdir -p "$HOME/.config/systemd/user"
install -m 600 "$SERVICE_FILE" "$HOME/.config/systemd/user/brain-journal.service"
systemctl --user daemon-reload
systemctl --user enable --now brain-journal.service
```

This service handles failed uploads and receipt polling. A marked, completed
exchange is submitted immediately through the assistant's bound submission
command; it does **not** wait for the periodic retry pass. Normal tool approval
still applies. A denied submission remains denied/pending.

User services cannot promise delivery while the machine is asleep, offline or
logged out. macOS runs a short job every 60 seconds, so an idle/not-running process
with a successful last exit is normal. Do not install a second copy of the retry
job or enable an older all-chat job alongside it.

### 5. Confirm readiness and send one genuine marked exchange

```sh
"$BJ" --config "$BJ_CONFIG" doctor --remote
"$BJ" --config "$BJ_CONFIG" status --pending
```

`doctor --remote` checks authenticated readiness without writing a note;
`write_verified: false` is expected there. If shell access works but a background
job fails, check the explicit CA/Cloudflare configuration rather than weakening
TLS. Before a live save, open the intended **native dated journal** through
Logseq's calendar and save/sync it. An ordinary date-named page is not equivalent.

Start a new supported assistant session from an approved directory:

```sh
cd "$HOME/PersonalAI"
copilot
# Or start Claude Code with: claude
```

In the assistant, send a normal message such as:

```text
Explain how Docker volumes preserve data. #journal
```

Only that original question and its final completed answer are summarized.
`#journal` inside code, quotes or pasted quoted history does not trigger a save.
Unmarked messages remain unjournaled. Privacy exclusions and approved-project
restrictions still apply even when the marker is present.

The immediate path waits briefly for a delivery receipt (five seconds by
default). **`accepted`/`queued` is not `delivered`.** A missing native journal or
other known nonwrite needs operator repair and the safe retry action.
An `unknown` write must not be retried under a new ID or date.
See [journal operations](docs/journal-operations.md) for status and recovery.

### Existing installations

The fresh-machine commands deliberately refuse to overwrite existing config,
credentials or service files. Preserve the old configuration and queue, disable
the previous application-owned retry job, and choose a fresh state directory
during an operator-managed cutover. Never copy a historical queue into the new
central outbox or clear it to make a health indication green.

After changing hooks, restart/reload the supported assistant runtime if it has
cached the old commands. If general Brain MCP reading is also needed, configure
that access separately: a journaling device token intentionally cannot access
the privileged legacy `/mcp` tools.

More detail: [client setup and migration](client/docs/central-journaling.md),
[privacy rules](client/brain_journal/instructions.md), and
[server operations](docs/journal-operations.md).

## Browser-app support

**The shipped installer does not journal Gemini web or Claude web conversations.**
Installing a client on your computer or registering an MCP server does not give
Brain automatic access to a browser application's completed turns.

The current capture adapters support local Copilot CLI and Claude Code. They
bind a summary to the original session, user event, timestamp and journal date.
Do not fabricate those fields for a cloud conversation or label it as a local
CLI turn to bypass the capture contract. Browser support needs its own explicitly
authorized integration; it is not activated by the setup commands above.

### What the cloud products support

Official documentation reviewed on **2026-12-20** describes custom remote MCP
connections in **both** consumer Gemini web and Claude web. That is a connection
capability, not proof that this repository's automatic journaling workflow is
compatible.

| Browser product | Documented capability | What remains for Brain journaling |
|---|---|---|
| Claude web | Custom remote MCP connectors; static credentials, including a bearer token sent with each request, as well as OAuth sign-in | A browser-appropriate, journal-only save workflow and actual account/transport validation |
| Gemini web | Custom MCP apps for currently eligible consumer accounts; documented OAuth setup and Streamable HTTP transport | Compatible authentication plus a browser save workflow; Google currently requires confirmation for write actions |

**Claude:** Lack of OAuth is not inherently a blocker. Its current connector
documentation supports static credentials in request headers. Plan/workspace
permissions and allowed-header rules still apply; a shared workspace credential
is not individual-user identity. See
[adding a custom connector](https://claude.com/docs/connectors/custom/add-unlisted.md)
and [connector authentication](https://claude.com/docs/connectors/building/authentication.md).
Tool permissions can require approval; a marker must not bypass that approval.

**Gemini:** Google's consumer documentation lists a personal Google Account
(not work/school), age 18+, US location, English and enabled history among its
current requirements. Availability must be checked in the actual account.
The provider's own chat-history/retention settings are separate from what Brain saves.
OAuth is the browser sign-in and permission-exchange mechanism Google documents;
an OAuth client ID/secret is not the same thing as a Brain device token.
Compatibility with this service's current static-token-only authentication has
not been established. Do not disable authentication or put a token in a URL to
force a connection. Gemini's documented integration transport is Streamable HTTP,
not the legacy `/sse` transport.

Sources: [Gemini custom apps and write confirmations](https://support.google.com/gemini/answer/17209137?hl=en),
[OAuth integration](https://developers.google.com/connected-apps/mcp/oauth.md.txt),
and [transport requirements](https://developers.google.com/connected-apps/mcp/server-optimization.md.txt).

### Recommended next integration: explicit, reviewed cloud saves

A useful first cloud workflow would be **Save this exchange to Brain**, invoked
after the answer is complete, with the concise summary shown for approval.
Claude web is the simpler first compatibility target because it documents
static-header authentication. Gemini should target its documented OAuth flow
and retain its write confirmation.

This is **proposed work, not a shipped feature**. It needs a separate, honestly
labelled reviewed-save contract unless original exchange metadata can be
independently verified. The reviewed connector docs describe tools invoked
during a conversation; they do not establish the original-event/completed-answer
callback that this client's trusted capture uses. Model-invented IDs and dates
must not substitute for that missing evidence.

For the same automatic `#journal` behavior as the local clients, a trusted,
opt-in browser/share adapter would additionally need to recognize the original
user marker and identify the completed exchange reliably. Provider permissions
and approvals still apply. Merely adding instructions to a Gem or Claude project
does not install such an adapter.

Keep cloud save permissions narrow. Do not hand a browser connector the
privileged Brain operator token merely to obtain journaling. Do not copy a
desktop device credential or submit made-up local metadata to `/journal/mcp`.
Gemini CLI, Gemini API/SDK, Gemini Enterprise and Claude Code cloud sessions are
separate products; their capabilities must not be assumed to apply to ordinary
consumer browser chats or to the adapters shipped here.

## Private configuration

Use a separate Bitwarden Secrets Manager project named `brain`. The committed
`.env.template` contains placeholders, not credentials. Follow
[docs/bitwarden.md](docs/bitwarden.md) to render a private `.env`, and
[docs/private_runtime.md](docs/private_runtime.md) to configure the existing
household-specific features without publishing personal material.

The repository and image intentionally exclude credentials, household records,
legal templates, Logseq snapshots, OAuth files, journal queues and production
backups. Publishing source is not permission to publish those files.

Device registration does not replace topic consent. Exact local project
allowlists and exclusions, explicit opt-outs and the assistant's privacy rules
remain binding. Permitted tags cannot authorize inferred health conditions,
beliefs or other sensitive attributes. The server can validate authenticated
metadata and summary format; it cannot independently prove what happened in a
private client transcript.

## Deployment

The existing Brain hostname can serve both reading and ingestion. Keep HTTPS
and the existing Cloudflare Access policy, and restrict direct backend access.
Application credentials remain required behind the proxy. Do not expose the
private data directory or Bitwarden bootstrap.

Configure an existing private data directory, a reachable Logseq server and its
required encrypted-graph data before starting the example:

```sh
bash scripts/render_env.sh
export BRAIN_DATA_DIR=/absolute/path/to/private/brain-data
docker compose build
docker compose up -d brain
```

These are operator deployment commands, not steps performed merely by pushing
this repository. They do not set up Cloudflare or copy another machine's secrets.
The `/healthz` endpoint is process liveness, not a claim that queued journals
have been delivered.

For an existing deployment, preserve its real network routes and private volume.
Old host-mounted Python source can hide the upgraded image; consult the migration
notes in [docs/bitwarden.md](docs/bitwarden.md) before changing those mounts.
Do not overwrite a host-wide Compose file or delete an existing data volume.

## Development

Use Python 3.11 or later (the container uses Python 3.12):

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m pip install --no-deps ./client
.venv/bin/python -m unittest discover -s tests -v
cd client
../.venv/bin/python -m unittest discover -s tests -v
```

Tests use synthetic data and fake transports. Do not provide production secrets
or point a development writer at the real journal to run them.
