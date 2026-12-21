# One shared Brain server, small local clients

`delivery = "central"` is optional; the default `local` direct-MCP behavior stays
available. In central mode each computer needs only the installed client package,
its private configuration and its local SQLite outbox. It does **not** need a
checkout of the server code, Logseq tooling, MCP credentials or an external model
key. The server owns Logseq access. One shared Brain MCP container serves devices.

Supported sources are **Copilot CLI and Claude Code**, including integrations
actually exposing those runtimes' Stop hooks and supported local transcript
formats. Native browser chats, Claude Desktop, non-runtime native IDE chats and
native Windows clients are unsupported. WSL is a Linux environment, not a way to
capture Windows/browser chats. Sharing a server cannot grant access to unavailable
conversation events.

## One-time setup per device

For the copyable, end-to-end **tag-only and immediate** setup, start with
the repository [new-machine guide](../../README.md#new-machine-setup-tag-only-and-immediate).

Use Python 3.11+ on macOS/Linux. Put the virtual environment in a stable location;
the generated hooks and retry service reference its interpreter.

```sh
python3 -m venv ~/.local/share/brain-journal/venv
~/.local/share/brain-journal/venv/bin/python -m pip install \
  'git+https://github.com/arnabbiswas1510/brain.git#subdirectory=client'
```

For reproducible installs, add `@REVIEWED-REF` before `#subdirectory=client`.
Pip installs only this package; no persistent full repository clone is required.
Use your normal approved Git authentication, never embed a credential in the URL.
Future upgrades are ordinary pip installs of a reviewed release, not manual
server-source synchronization on each computer.

Ask the server operator to issue a **one-use enrollment token**, scoped to your
approved source(s), opaque project alias(es) and tags. Aliases such as `personal`
are operator-selected, nonsecret labels; do not use a repository path, customer
name or other sensitive identifier. The same alias may map to different exact
local paths on different devices.

For macOS:

```sh
~/.local/share/brain-journal/venv/bin/brain-journal central-setup \
  --server https://example.com \
  --project "/home/user/permitted-project=personal" \
  --timezone America/New_York --tag tech \
  --opt-in-tag '#journal' --submit-immediately \
  --source all --apply \
  --service-file ~/.config/brain-journal/outbox.plist
```

For Linux, use the same command with
`--service-kind systemd --service-file ~/.config/brain-journal/outbox.service`.

Enrollment asks for the token without echoing it when stdin is a terminal. For
automation, use `--enrollment-token-file /private/path/enrollment-token` (a file
owned by your user, mode **0600**, outside any repository), or pass it on stdin.
**There is deliberately no token-value command-line argument.** The returned
device token is never printed. Securely remove the consumed enrollment-token file
after success using your usual credential-handling procedure.
The operator's `scripts/enroll_device.py` enrollment output is compatible: this
option reads the exclusive mode-0600 **plaintext token file**, including a normal
trailing newline. It does not expect JSON and never echoes the token.

The command:

1. Requires an HTTPS origin or `/journal/v1` base without userinfo, query or
   fragment. HTTP is permitted only for literal loopback development hosts with
   explicit `--allow-loopback-http`. TLS verification is always enabled; all
   redirects are refused. Central transport uses Python HTTPS, not the optional
   direct-MCP curl setting. Fix the Python trust store rather than disabling TLS.
2. Enrolls with `POST /journal/v1/enroll` and validates the returned policy.
   Configured tags are your explicit `--tag` choices, or the existing known tags
   intersected with server policy. Extra server permissions never widen the
   local project allowlist or grant consent to personal topics.
3. Writes `~/.config/brain-journal/config.toml` and `device-token` privately
   (0600). `--device-token-file` selects another private location outside a
   repository and outside the approved project roots. Config holds only its
   path, not its contents. Existing files are never overwritten.
4. Uses the existing additive hook installer **only with `--apply`**; otherwise
   it previews hooks. It preserves unrelated Copilot/Claude hooks and permissions.
   You may later run `install-hooks --apply` repeatedly without duplicating hooks.
5. Generates the chosen retry-service file and prints **activation_command**.
   Inspect it and explicitly run that command to install/load the user service.
   The setup command never starts a process. Without activation, automatic retry
   is unavailable; notes wait for `worker --once` or an enabled immediate submit.

For a nondefault config, place `--config /private/path/config.toml` **before**
`central-setup` and every subsequent command. Existing direct-MCP installs should
use a new config file rather than overwrite their working configuration.
The default outbox path is `~/.local/state/brain-journal/queue.sqlite3`; set
`state_dir` to a separate private directory if you need an independent queue.
Setup accepts `--state-dir /private/path/new-state` for this purpose and
`--instructions /private/path/existing-rules.md` to retain an existing Markdown
rules file. It validates that file without replacing or editing it.
If enrollment succeeds remotely but local validation/storage fails, ask the
operator to revoke the unused device and issue a new one-use token; do not print
or recover credentials from HTTP logs.

### Retry service activation

The generated macOS plist runs `worker --once --limit 20` at login/every 60
seconds. Its activation command installs the file under `~/Library/LaunchAgents`
and uses `launchctl bootstrap`. Check with:

```sh
launchctl print "gui/$(id -u)/org.brain.journal"
```

The Linux user service runs `worker --watch --limit 20` (60-second default sleep),
restarts after failure, and sets `UMask=0077`. Its activation command installs the
unit under `~/.config/systemd/user`, reloads systemd and uses `enable --now`.
Check with `systemctl --user status outbox.service`. User services run while the
user service manager is active; this does not promise delivery while a laptop
is asleep/offline/logged out. No system-wide install or linger change is made.

Both services reference only the interpreter/config path, never a credential
value. Do not copy service files between devices. They are generated locally.
When upgrading an older installation, explicitly disable/remove its previous
retry service before activating the new one, to avoid duplicate schedules.
For later generation without enrollment:

```sh
brain-journal service-config --kind launchd --file ~/.config/brain-journal/outbox.plist
# Linux: --kind systemd --file ~/.config/brain-journal/outbox.service
```

### Certificate trust in background and GUI sessions

If the interactive shell needs a custom `SSL_CERT_FILE`, do not assume launchd,
systemd or a GUI-started assistant inherits it. Keep an already approved CA bundle
in stable local storage outside Git and set `central_ca_file` in the client TOML,
or pass `--ca-file /private/path/trusted-ca.pem` during enrollment. This config
applies to both immediate submissions and the retry worker; no hook/service
environment workaround is needed.

Hostname and certificate verification remain enabled. Missing or invalid bundles
fail as `central_ca_bundle_unavailable`, never as an insecure successful
connection. Do not download an arbitrary certificate merely to silence an error.
Maintain/renew the local bundle when the organization's approved roots change.
With no explicit bundle, Python's normal system/environment trust is unchanged.
See [the trust decision](../decisions/2026-12-20_explicit-client-ca-bundle.md).

### Cloudflare Access, if required by your deployment

Provide a pair of private 0600 files with `--cf-id-file` and `--cf-secret-file`
during setup (or `central_cf_id_file` / `central_cf_secret_file` in the config).
Alternatively load `CF_ACCESS_CLIENT_ID` and `CF_ACCESS_CLIENT_SECRET` into the
worker's environment through your private credential mechanism. Files are more
reliable for launchd/systemd, which do not inherit an interactive shell.
Both headers are sent only to the configured origin. Neither belongs in service
arguments, config examples, instructions, URLs or logs.

## Capture, consent and immutable binding

The Stop hook performs **no network/model requests**. It reads the supported
local transcript, excludes tool output/internal reasoning/generated instructions,
checks exact project permission and privacy, and saves original source, session
ID, user-event ID, aware timestamp, configured IANA timezone and derived date.
The active assistant receives the same existing **exact bound `submit --id …`**
command and submits only `{title, lines, tags}` on stdin using normal permissions.
It never supplies/rebinds metadata. A denied tool stays denied; Stop requests a
summary at most once per original turn and does not force retries.

By default, `submit` durably validates/saves locally and returns `summarized`
without network access. With `submit_immediately = true`, that same authorized
bound command then sends **only its note** immediately; see below.
The user's next prompt, assistant continuation time,
worker time, timezone change and travel cannot move the note to another date.
Identity remains a stable hash of `source/session_id/user_id` **without device**.
Conflicting duplicate timestamps/projects/dates are refused, not silently replaced.

Exact allowlisting, excluded directories, opt-out, secret and confidential-content
checks apply locally before capture and again before upload. The CLI reloads
configuration immediately before uploading so a running retry service cannot
continue using revoked local project consent. Server source/project/tag policy is
checked as an additional restriction, not a replacement for local permission.
Only the configured opaque `project_ref` leaves the device: no local source path,
raw question, answer, transcript, tool logs or reasoning fields are uploaded.
Summaries themselves require assistant judgement; textual checks are conservative,
not proof of anonymity or safety. Metadata IDs/timestamps also reach the server.

The local outbox retains the privacy-approved original question/answer needed to
verify the binding; protect it as private data, do not commit/sync it into a
repository. Source logs remain controlled by the source runtime.

### Explicit-tag mode and immediate submit

For a new configuration, add these flags to the setup command:

```sh
--opt-in-tag '#journal' --submit-immediately \
--instructions /private/path/existing-rules.md \
--state-dir /private/path/new-central-state
```

For an existing central config, an operator can explicitly set:

```toml
opt_in_tag = "#journal"
submit_immediately = true
immediate_wait_seconds = 5.0
```

These are additive: `opt_in_tag` defaults to `""` (existing capture policy),
`submit_immediately` to `false`, and `immediate_wait_seconds` to `5`. The tag must
be a string containing one `#` plus an ASCII letter and up to 31 letters, digits,
underscores or hyphens. The switch must be a boolean. The wait must be a finite
number from **0 through 10**, not a boolean/string. Immediate submission with
`delivery = "local"` is rejected, never routed to direct MCP.

`#journal` is recognized **anywhere in the original user question** as a
standalone token, ignoring case. Examples: `Explain this. #journal`,
`Please #JOURNAL this public answer`, `(#journal)` and `#journal!`. The local
recognizer ignores fenced/inline/indented code, Markdown blockquotes including
lazy continuation lines, quoted strings, escaped markers, links' destinations,
URL fragments, and embedded tokens such as `#journaling`. Separate a new
paragraph from a blockquote with a blank line. This is a deliberately conservative
Markdown recognizer, not a complete Markdown renderer or natural-language intent
classifier. **When merely discussing the marker, put it in backticks.**
Saying “save this” without the marker does not opt in.

Recognition never examines assistant text, tools, reasoning or generated
instructions for permission. Only the marked original question and its final
completed assistant answer are bound; earlier exchanges and summary-continuation
output are excluded. Incomplete historical turns wait for completion. Unmarked
imports, watcher scans and Stop events create **no pending or blocked note rows**,
request no summary and upload nothing. Aggregate scan counts may still be kept.
Existing queues are not erased. Every submission and delivery checks the current
marker against the stored original question, so switching modes cannot release
old unmarked summaries. Adding a marker to a summary or trying to re-import an
edited original question cannot confer permission.

The marker is necessary, not sufficient. Exact project allowlisting, exclusions,
explicit `[no-journal]` or `/no-journal` opt-out, secret/confidential checks and
the existing Markdown privacy instructions continue to apply. In explicit-tag
mode an opt-out also wins if it follows the marker. Employer or sensitive
information is not authorized by this tag; the assistant must decline unsafe
summaries even where local pattern checks cannot detect them. The title and
2–8 child lines still mean **3–9 visible lines**, with 120/240-character limits
and 1–3 approved tags. Existing custom rules are preserved; the hook adds a small
operational reminder without rewriting the user's file.

The Stop hook performs only local capture and instruction generation. Network
access happens in the assistant's normally approved **exact bound `submit` CLI
execution**, not inside the hook. The summary is committed to SQLite first.
Immediate delivery claims that ID through the same SQLite lease as the retry
worker; it never picks an older queued note. Already-delivered identical
submissions do not reset or repost anything.

The immediate request/poll loop uses a **five-second default total budget**,
giving each HTTP operation at most the remaining time. `--immediate-wait-seconds`
sets the same config field during setup. `0` means one delivery attempt without
receipt polling; that attempt has at most a five-second request budget (or the
smaller configured `timeout`). Network scheduling and local filesystem work can
add overhead; the client never promises the server will finish within this time.
Once the budget is exhausted, the durable retry worker can continue later.

Results name both local `status` and `remote_status`, plus `delivered` and a
content-free `reason`. A server `queued` receipt produces `status: "accepted"`
and `delivered: false`; an outage produces durable `queued` work, not a success
claim. Only a server `delivered` receipt produces `delivered: true`.
`unknown` and `blocked` are explicit. Known queued, unknown and server-blocked
receipts are polled only; a lost acknowledgment can retry only the identical
frozen envelope. Current config and original consent are checked again immediately
before upload and before each receipt operation. Config revocation never grants
a fallback route to Logseq/MCP or a model.

See [the decision](../decisions/2026-12-20_explicit-tag-immediate-submit.md) for why.

### Honest migration and provenance limits

Old queue rows receive nullable timezone/provenance columns. They retain their
original saved timestamp/date; the migration **does not invent an IANA timezone**
from an offset or today's config. Such historical rows cannot be uploaded
centrally and are reported as `central_original_provenance_or_timezone_missing`
when delivery is attempted. Re-import cannot backfill guessed metadata. Continue
using the original direct workflow for legacy records or leave them local.

`ingest-reviewed-note` is intentionally **rejected in central mode**. This
operator escape hatch for the direct workflow must not manufacture central
provenance. Only locally captured, bound supported turns are accepted.

The server cannot cryptographically prove that an assistant authored a submitted
summary, or that a device owner has not altered local records. The trusted local
hook/OS account supplies provenance; the remote protocol enforces schema,
device scope, stable identity and immutable duplicate conflict detection.

## Durable outbox and receipts

```sh
brain-journal worker --once --limit 20
brain-journal status --pending
brain-journal doctor             # local validation; no network
brain-journal doctor --remote    # explicit policy read only, never Logseq
```

The worker never calls an external model or broad MCP/Logseq tools in central
mode. `provider = "openai"`, `setup-tags` and direct `reconcile` are refused.
`worker --watch` only processes the outbox; historical capture requires explicit
`import --enqueue` or `watch`. Inactive assistants cannot be resumed by a worker.

| Local/report state | Meaning and next action |
|---|---|
| `pending` | No valid assistant summary; network retries cannot create one. |
| `summarized`, result `queued` | Durable local summary not yet acknowledged; retry service tries later. |
| `summarized`, reason `central_accepted_remote_queued`, receipt `queued` | Server accepted responsibility but has **not** confirmed Logseq delivery; worker polls. |
| `delivered` | Server receipt says delivered. Accepted HTTP 202 alone never qualifies. |
| `blocked` / `skipped` | Local or server policy/known nonwrite state; no blind upload retry. Server-blocked receipts continue to be polled so operator repair can become visible. Local privacy/auth failures and skipped notes stop. |
| `unknown` | Server append outcome uncertain; poll only. Never create a new ID/date or try direct MCP. |

`status.remote_receipts` separately counts server receipt states, and worker
results explicitly use `accepted` rather than `delivered` for remote queues.
Untrusted server reason text is not echoed into logs; use authorized server
diagnostics for detail. An auth failure (401/403) blocks the client, never falls
back to MCP credentials. A 409 blocks an immutable-envelope conflict.

Before the first POST the complete permitted envelope and destination device/
server binding are durably frozen locally. If the network drops after the server
accepted a note but before its acknowledgment arrived, retry uses **exactly the
same envelope and note ID**. Once a queued/unknown/server-blocked receipt is known, the device
only polls that receipt; it never re-appends. Changing alias/device/destination
cannot silently reroute an already submitted note. Each request has a bounded
timeout of at most 25 seconds, and each note is processed once per worker pass.

`retry-blocked` cannot unlock central notes; resolve policy/provenance/conflict
issues with the operator rather than fabricate a new note. Missing original
native Logseq dates and ambiguous appends must be repaired/reconciled by the
server operator; the device cannot create journals or fall back to today's date.

## Required server contract

- Base `/journal/v1`; HTTPS with verified certificate.
- `POST /enroll`, bearer one-use token, `{}` → device ID, token, policy.
- `GET /policy`, bearer device token → `{version:1, projects:[alias], sources:
  ["copilot","claude"], tags:{name:description}}`.
- `POST /notes`, device bearer token, strict envelope containing only
  `schema_version:1,note_id,source,session_id,user_id,timestamp,timezone,journal_date,
  project_ref,policy_version:1,summary:{title,lines,tags}` (≤16 KiB).
  HTTP 202 → `{note_id,status,duplicate}`.
- `GET /notes/{note_id}` → `{note_id,status,reason?}`, only for that device's own
  receipt. States: `queued`, `delivered`, `blocked`, `unknown`, `skipped`.
- Durable atomic idempotency for exact duplicate envelopes; immutable conflicts
  return 409. Never mark delivered until verified Logseq delivery. Revoked tokens
  return 401/403. Global stable-ID conflicts across devices must never cause
  rebinding or duplicate append.

The server alone holds Logseq credentials, validates original-date consistency,
enforces enrollment scopes and controls native-journal writes. Server enrollment
administration and server-worker deployment are separate from this package.
