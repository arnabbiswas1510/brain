# Brain: knowledge access and centralized journaling

Brain serves existing knowledge tools and receives permitted AI-conversation
summaries in **one application and one container**. It does not observe arbitrary
machines or run another language model. Each supported client machine installs a
small connector once; the assistant already answering the question writes the
summary using the captured original conversation identity.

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

An operator can create a short-lived invitation without printing credentials:

```sh
python3 scripts/enroll_device.py \
  --server https://brain.example.com \
  --label laptop \
  --project personal-tools \
  --tag tech \
  --out /private/path/device-invitation
```

Replace the example hostname with the existing Brain hostname. The command
privately prompts for the operator token, or reads `--operator-token-file`.
Use the generated owner-only file with the client's enrollment command within
15 minutes. Project aliases are not filesystem paths: the client maps an alias
to an explicitly allowed local directory. Access to a project is not blanket
permission for every topic discussed there.

Where Cloudflare Access requires machine authentication, supply its authorized
`CF_ACCESS_CLIENT_ID` and `CF_ACCESS_CLIENT_SECRET` through the local environment.
Redirects to browser login are refused rather than followed with credentials.
Do not put credentials in shell arguments, URLs, screenshots or source files.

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
