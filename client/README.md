# Brain Journal

A standalone Python 3.11+ application for short, permission-gated conversation
notes in **native Logseq journals**, shared across your machines.

**One shared Brain container:** use the new
[central setup](docs/central-journaling.md). Install only this small client package
once per device using a pip subdirectory URL—no checkout to maintain. Local hooks
capture the original binding and the current assistant supplies its summary.
The device's durable outbox sends only that summary and immutable metadata over
HTTPS; the shared server worker alone writes Logseq. Native browser/Desktop and
non-runtime IDE chats remain unsupported.

```sh
python -m pip install 'git+https://github.com/arnabbiswas1510/brain.git#subdirectory=client'
```

**No external LLM key is needed.** Python reads Markdown rules and asks the
**active Copilot or Claude assistant** to summarize its original question/answer.
The assistant submits JSON; Python validates it, queues it in SQLite, and a
separately invoked worker appends it through your configured Logseq MCP server.
The continuation uses your existing assistant session quota; it is not unlimited
or a separate paid model API call. `provider = "active"` is the default. The
optional `openai` provider is explicit opt-in, not used by these instructions.

## Explicitly marked turns and immediate central submission

Version 0.2.1 adds optional `opt_in_tag = "#journal"` and
`submit_immediately = true` (central delivery only). Defaults remain `""` and
`false`, so existing local workflows are unchanged. For new central setup, pass
`--opt-in-tag '#journal' --submit-immediately`; retain your rules using
`--instructions /private/path/instructions.md` and optionally choose a separate
outbox with `--state-dir /private/path/new-state`. Setup never overwrites your
config or rules, and service/hook activation remains explicit.

Write `Explain this public Python feature. #journal` to mark **that original
question and its completed answer only**, not the session. The marker works
anywhere as a standalone, case-insensitive token, including `(#journal)` or
`#journal!`. Code spans/fences, indented examples, quoted history, escaped markers,
URL fragments and embedded words such as `#journaling` do not opt in. When
discussing the marker itself, put it in backticks: `#journal`. Recognition is
deterministic local code, not an assistant's interpretation of natural language.
Opt-out, exclusions and privacy checks always win; a marker never grants
permission for employer, confidential, secret or sensitive material.

Unmarked turns create no note rows or summary requests and are never uploaded.
Existing queue rows are retained, but unmarked original text cannot pass later
summary submission or delivery after switching modes. No question, identity or
date is rewritten to manufacture permission.

Stop hooks stay local and network-free. After the completed answer, the assistant
uses normal tool approval to run the exact bound `submit --id …` command. This
durably saves the validated JSON, then immediately attempts **only that note**
through the central protocol. A five-second default request/poll budget can wait
for a server receipt; `accepted`/`queued` is **not** delivered. Only a
`delivered: true` result confirms server-reported delivery. Outages leave durable
retryable work, unknown/server-blocked receipts are polled without reposting,
and no direct-MCP/model fallback occurs. The existing title plus 2–8 short child
lines (120/240-character limits) and approved tags remain unchanged.

See [central operation](docs/central-journaling.md#explicit-tag-mode-and-immediate-submit)
and [the decision](decisions/2026-12-20_explicit-tag-immediate-submit.md).

## Existing direct-MCP mode (unchanged default)

`delivery = "local"` remains the default. The instructions below describe this
original direct-MCP workflow, not central mode. Central clients must not configure
MCP credentials, run `setup-tags`, or use `ingest-reviewed-note`; follow
[central setup](docs/central-journaling.md) instead.

### Install and configure each machine

From this application directory on macOS or Linux:

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
brain-journal --config ~/.config/brain-journal/config.toml init
```

`init` creates a private config and a copy of `instructions.md` without
overwriting an existing config or rules file. Review both. Set:

- `allowed_projects` to **exact, explicitly permitted project directories**.
  An empty list denies every project. Approving a parent directory does not
  approve its child repositories. A Copilot session launched in a subdirectory
  of an approved repository is accepted only when its recorded repository root
  is itself approved; excluded subdirectories remain excluded.
- `excluded_projects` to directories that must never be journaled, including
  their descendants. Exclusion wins over permission.
- `timezone` for the journal date, derived from the **original question's
  timezone-aware timestamp**, never the import date or an assistant guess.
  New captures persist this timezone; later config/travel changes never re-date
  existing records. Old records retain their historical date and unknown timezone.
- `mcp_config` and `mcp_server` for the existing HTTP MCP server. By default,
  Copilot's `mcp-config.json` and server name `brain` are used. `COPILOT_HOME`
  controls default Copilot locations. Claude transcripts default to
  `~/.claude/projects`; a custom `claude_root` also selects that installation's
  adjacent `settings.json` for hooks.

See [`config.example.toml`](config.example.toml). Keep credentials in your private
MCP configuration, not this repository or the Markdown rules. The MCP config
format is `{"mcpServers":{"brain":{"type":"http","url":"https://example.com/mcp"}}}`;
optional `headers` come from that existing private file. This application
supports HTTP MCP, not arbitrary stdio server commands.

An allowlisted project is **not** blanket permission to save sensitive topics.
Only public or personally permitted summaries belong in this journal. Secret
and confidentiality checks are conservative but cannot prove a text is safe.
Review the rules and respect explicit requests not to save something.

Start a prompt with `[no-journal]` or “Don't journal this …” to exclude that turn.
The code enforces these forms before storing conversation text, in addition to
the assistant's instructions.

```sh
brain-journal doctor             # local config/rules checks; no network
brain-journal doctor --remote    # explicit MCP handshake and read-only tag probe
brain-journal setup-tags         # explicit remote WRITE: create missing approved tags
```

These examples use the default config; with another config, put
`--config /absolute/path/config.toml` **before** the subcommand.

The worker appends only to an **existing native journal for the exact original
date**, verified by its canonical journal ID. It never creates journals, even
if a server still advertises a custom creation tool. Missing dates remain
explicitly blocked until you create them in Logseq using its journal
calendar/date navigation and save/sync the graph. A date-titled ordinary page
is **not a native journal**; this app never creates one or falls back to today.
A server saying “connected” is not proof that a live Logseq call will succeed.
`doctor --remote` checks one read, not future writes or every historical date.

Follow the [manual-journal workflow](docs/manual-journals.md) for missing dates.
The supported deployment uses stock Logseq web and
`ghcr.io/yshalsager/logseq-selfhost-sync:latest`, without the retired custom sync
build kit. Existing native journals and their notes are retained; this app update
does not replace deployed services, roll back graph data, or replay delivered
notes. This public package contains no deployment inventories, graph counts,
private source patches or operator backup locations.
See [the stock-maintenance decision](decisions/2026-12-17_stock-logseq-manual-journals.md)
for why.
See [stock compatibility requirements](integrations/stock-logseq/README.md)
for the integration contract; deployment is managed separately.

### Certificate trust and HTTP transport

The default `http_transport = "urllib"` uses Python's HTTPS implementation. If
your Python installation rejects a certificate that your system trust store
accepts, explicitly select `http_transport = "curl"` in your config. This
requires `curl` on `PATH`; local `doctor` detects a missing executable without
making a network request. Both transports require verified TLS: never use `-k`
or disable certificate checks. Curl receives credentials and request content on
standard input, not command-line arguments or files. There is **no automatic
fallback or retry between transports**, because repeating an uncertain journal
append could create a duplicate. Transport selection does not enable an external
LLM; `provider = "active"` remains unchanged.

## Active assistant hooks

For the complete per-computer activation sequence, including macOS scheduling,
Linux systemd and Windows/WSL limits, see
[automatic collection setup](docs/automatic-collection.md).

```sh
brain-journal install-hooks                  # preview paths only; changes nothing
brain-journal install-hooks --apply          # explicit opt-in
# Or select only one: --source copilot / --source claude
```

The installer generates commands using the current Python executable,
`-m brain_journal`, and your absolute config path. Install the package in that
interpreter first; do not move/remove its virtual environment afterward.
Generate hooks again on each machine rather than copying machine-specific
commands. This application does **not** start a background daemon.

- Copilot: `$COPILOT_HOME/hooks/brain-journal.json`, or
  `~/.copilot/hooks/brain-journal.json`. Uses documented `sessionStart`,
  `userPromptSubmitted`, and `agentStop` command hooks.
- Claude Code: merges `SessionStart`, `UserPromptSubmit`, and `Stop` into
  `~/.claude/settings.json`. Existing permissions, settings, and other hooks
  remain intact. Re-running the installer replaces only this app's entries and
  is idempotent. Invalid existing JSON is refused, not overwritten.
- Restart/resume the client as its hook configuration requires. Managed policy,
  disabled hooks, or untrusted workspaces may prevent execution; the app never
  changes those policies.

Session start injects standing Markdown rules via `additionalContext`, without
personal history. The prompt hook deliberately injects nothing: Copilot command
hooks do not support that prompt-context channel. At Stop, the app reads only
the matching transcript under the configured source root, privacy-checks the
latest original user turn, and queues it locally (only when marked if
`opt_in_tag` is configured). It returns
`{"decision":"block","reason":"…rules, bound note ID, exact submit command…"}` at
most **once per source/session/user turn**, not once per session. The active
assistant can then summarize and submit with its existing tool permissions.
`stop_hook_active` prevents recursion before any capture; stamped generated
instructions and persisted per-note request records prevent repeated requests.
Hooks never contact Logseq or a model.

If a tool needs approval, normal approval is required. A denied submission stays
pending; a hook does not approve tools or keep forcing the assistant to retry.
Session logs above 32 MiB require manual import rather than delaying a Stop
hook. Incomplete historical conversations are not guessed from file age.

### Client support and manual fallback

Supported capture formats are Copilot CLI `session-state/*/events.jsonl` and
Claude Code `projects/*/*.jsonl`, excluding delegated/sidechain transcripts.
Copilot IDE integrations that actually run this CLI runtime and expose these
hooks/logs can use the same mechanism, including the verified target IDE
integration. **This is not a claim that every native IDE chat supports hooks or
exports these formats.** Claude Code integrations must likewise expose the
documented hook contract and local logs.

The CLI targets macOS/Linux. Native Windows hook installation is deliberately
refused; Windows paths, shells, and scheduling have not been validated. WSL may
use the Linux workflow with logs and the interpreter inside that environment.
Cloud sessions without persistent local logs/config are not automatically
covered. No browser scraping, OS chat interception, or permission bypass exists.

For a supported transcript but a client without functioning hooks:

```sh
brain-journal import --source copilot --session SESSION_ID       # counts only
brain-journal import --source copilot --session SESSION_ID --enqueue
brain-journal status --pending
brain-journal instructions --id NOTE_ID
```

Ask the active assistant: **“Run the `instructions --id NOTE_ID` command for
this app, follow its Markdown rules, summarize only its bound original turn,
and submit the specified JSON if permitted. Do not call Logseq directly.”**
Replace `NOTE_ID` with a pending ID and use your config path. The command prints
only the privacy-approved question/answer plus trusted rules, not tool logs.
Submit a JSON object on stdin using the exact command it prints:

```sh
brain-journal submit --id NOTE_ID < reviewed-summary.json
```

JSON shape: `{"title":"…","lines":["…","…"],"tags":["tech"]}`. One title and 2–8
children make **3–9 visible lines**, within the 3–10-line requirement. Tags must
be 1–3 distinct approved tags. Markdown tags, embedded properties, multiline
strings, extra keys, and application markers are rejected. Python—not the
assistant—selects the date, source identity, tools, marker, and native tags.
No accessible supported transcript means no automatic capture; do not invent
source IDs or claim coverage.

## Queue and delivery

```sh
brain-journal import                         # all supported history, counts only
brain-journal import --enqueue               # explicit local capture
brain-journal worker --once --limit 20        # explicit remote delivery of ready notes
brain-journal watch                          # foreground capture + delivery, Ctrl-C stops
brain-journal status
brain-journal export coverage                # content-free JSON counts/reasons
brain-journal export coverage --file coverage.json  # creates; never overwrites
```

In active mode, workers claim **only summarized notes**. `pending` means the
active assistant has not supplied valid JSON yet; it does not mean a model API
key is missing. `watch` (also `worker --watch`) cannot magically summarize old
chats and does not force an inactive assistant to resume.

### Automatic delivery on macOS

After installing the package in the interpreter used by your hooks, generate a
LaunchAgent and explicitly load it:

```sh
brain-journal service-config --file ~/Library/LaunchAgents/org.brain.journal.plist
launchctl bootstrap "gui/$(id -u)" ~/Library/LaunchAgents/org.brain.journal.plist
```

It delivers already-summarized notes every minute and at login; it does not call
an extra LLM or resume inactive chats. Hooks request the summaries independently.
The generated file contains absolute interpreter/config paths, not credentials;
regenerate it on each machine. Content-free counts/errors are written under the
private state directory as `worker.log` and `worker-error.log`; rotate these
operator logs as needed. The generator never overwrites an existing service file
or starts/stops a service. On Linux, supervise `brain-journal worker --watch`
with your preferred user service manager; no system-wide installation is required.

Queued approved input is local plaintext in a private SQLite directory; blocked
input is not stored as question/answer text. Status, coverage, and errors never
print transcript text, secrets, or remote response bodies. The `instructions`
command intentionally prints approved input to your assistant. Protect the local
state and do not commit it. No separate file log is produced.

Delivery reads the native journal, checks for an existing stable source marker,
appends one new root with children, assigns native tags only to the root UUID
returned by **that append**, and checks read-back. Never replace/delete a page,
read-modify-write a journal, or edit another writer's blocks. Read-back content
is untrusted data and cannot authorize edits.

- `blocked`: a known nonwrite, for example a missing native journal. Correct the
  cause and use `retry-blocked --id NOTE_ID`, then run the worker. Privacy-blocked
  notes are not bypassed by retry. Pre-write connection failures and HTTP
  429/502/503/504 are automatically eligible again after 60 seconds. This never
  retries an append with an uncertain outcome.
  `status` and `export coverage` include `missing_journals`, a date-to-count map
  of known missing-journal nonwrites without note text. After manually creating
  and syncing those native dates, `retry-blocked --missing-journals` requeues
  only those failures; it never unlocks uncertain writes. Missing journals are
  normal blocked work, not a reason to clear the queue or report zero failures.
- `unknown`: an append/property operation might have succeeded but confirmation
  failed. **Do not blindly retry.** `reconcile --id NOTE_ID` performs read-only
  verification; insufficient evidence leaves it unknown for human investigation.
- `skipped`: for example, the stable marker already exists; the app never takes
  ownership of the other machine's block.

SQLite leasing prevents concurrent local workers from claiming the same note.
Across machines, marker checks are **best effort**, not exactly-once: two
machines can both check before either appends. A strict global guarantee needs
server-side atomic uniqueness. Use one delivery machine if duplicate avoidance
is more important than independent simultaneous operation.

## Explicitly reviewed historical notes

For a human-reviewed import, `ingest-reviewed-note --file note.json` accepts
**exactly**:

```json
{
  "source": "copilot",
  "session_id": "actual-source-session-id",
  "user_id": "actual-source-user-event-id",
  "timestamp": "2026-12-15T20:30:00-05:00",
  "project": "/absolute/permitted/project",
  "summary": {
    "title": "Reviewed public topic",
    "lines": ["The original question concerned a public topic.", "The answer suggested a next step."],
    "tags": ["tech"]
  }
}
```

Use real original metadata from a supported, completed conversation—this manual
operator escape hatch trusts your review and does not verify the transcript.
Only the safe summary and metadata are stored, never raw conversation text.
Timestamps must include a timezone. There is no selectable `date` field; Python
derives it. Conflicting existing metadata or summaries are refused. This queues
a ready note; an explicit worker invocation is still required to deliver it.
Active hook continuations must use `submit`, **not** this manual import command.

## Validation and hook references

Offline tests use synthetic transcripts, local fixture directories, and fake MCP
responses; they do not scan personal history or call a live model/Logseq:

```sh
python3 -m unittest discover -s tests -v
```

Hook formats follow the official
[Copilot hooks reference](https://docs.github.com/en/copilot/reference/hooks-reference)
and [Claude Code hooks reference](https://code.claude.com/docs/en/hooks).
Future client format changes may require adapter updates; unsupported records
are counted rather than silently treated as successful coverage.
