# Activate automatic collection on each computer

For **one shared Brain server with summary-only client uploads**, follow
[central journaling](central-journaling.md) instead of the direct-MCP setup below.
The central setup installs only the small packaged client; it reuses the same
supported hooks and requires explicit `--apply`. It generates a local retry
service and prints its explicit activation command, but never starts one.
Central `submit` saves locally first; with `submit_immediately = true` its
normally approved bound CLI execution then sends only that note. Stop hooks
remain network-free. Optional `opt_in_tag = "#journal"` limits collection to
marked original questions and their completed answers, skipping unmarked turns
without note rows. Central `worker --watch` only retries the outbox/polls receipts
(it does not scan historical chats).
An accepted remote note is queued, not delivered. Native browser/Desktop and
non-runtime IDE clients remain unsupported.

The same Python application and Markdown rules work with supported Copilot CLI
and Claude Code runtimes on macOS and Linux. The active chat assistant supplies
the summary; no extra LLM API key is needed. IDE integrations must actually expose
those runtimes' hooks and supported local transcripts. Native Windows chat is
not automatically covered by installing the app in WSL.

## What triggers a note

1. A supported chat session starts and loads the Markdown rules.
2. When the assistant finishes an eligible answer, its Stop hook queues that
   question/answer and asks the same assistant for a short, tagged summary.
3. The assistant submits validated JSON with its normal tool permissions.
4. The delivery worker runs every minute and appends ready summaries through
   the Logseq MCP endpoint.

Only explicitly approved project paths are eligible. Privacy exclusions and
`[no-journal]` prompts take precedence. The worker never calls another LLM in
active mode. A denied submission stays pending, not delivered. An absent native
journal date stays blocked until you create and sync it in Logseq.

This is forward collection, not an automatic re-import of old conversations.
Keep the machine awake and the user session running for its local worker to run.
Other computers need their own installation; the shared MCP endpoint is a
destination, not a cross-machine conversation listener.

## 1. Install into a stable directory

Copy and extract the Brain Journal source ZIP on the new computer. Use Python
3.11 or newer, and run from the extracted `brain-journal` directory:

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
brain-journal init
```

Do not move or delete this virtual environment after registering hooks. Install
using an approved package source; do not bypass corporate network restrictions.
For an existing setup, upgrade the package but do not rerun `init` over your
private config. `init` refuses to overwrite it.

## 2. Review private configuration and rules

Edit `~/.config/brain-journal/config.toml`. Use that computer's actual paths:

```toml
provider = "active"
timezone = "America/New_York"
allowed_projects = ["/absolute/path/to/approved-personal-project"]
excluded_projects = []
mcp_server = "brain"
```

These are fields to edit in the generated file, not a replacement for the rest
of its settings. The allowlist is exact per repository; it does not approve all
work projects or every directory under your home. Configure work-project capture
only when organizational policy permits the destination and content.

The generated `instructions.md` alongside the config contains the editable
summarization and shared-journal rules. Approved tags are in the config. Copy
those rules/tag descriptions to another machine if desired, but update paths.
Do not copy secrets, raw transcripts, the queue database, or machine-specific
hook commands into a public repository.

## 3. Configure access to the same Logseq MCP

The default source is `~/.copilot/mcp-config.json` (or under `COPILOT_HOME` when
set). Merge this server entry into the existing file; do not overwrite its other
servers:

```json
{
  "mcpServers": {
    "brain": {
      "type": "http",
      "url": "https://example.com/mcp"
    }
  }
}
```

Use the server's approved authentication on that computer if required. For
Claude-only installations, this can instead be a private standalone MCP config;
set `mcp_config` in Brain Journal to its absolute path. The transport is verified
HTTPS. If the machine's Python trust differs from system curl, explicitly select
`http_transport = "curl"`; never disable certificate checking.

```sh
brain-journal doctor --remote
brain-journal setup-tags
```

The first command is read-only; the second creates only missing approved native
tags. A successful read probe does not prove every historical journal exists.

## 4. Install chat hooks

```sh
brain-journal install-hooks
brain-journal install-hooks --apply
```

This adds this app's hooks while preserving unrelated settings. Select
`--source copilot` or `--source claude` if only one client is used. Repeat hook
installation on each computer: commands reference its own interpreter and config.
Restart the CLI/chat sessions in every IDE after installing. Merely leaving an
old chat window open does not prove it has loaded the new hooks.

Normal tool approvals still apply. A hook does not bypass your permissions or
managed client policy. Unsupported IDE clients cannot be made compatible by
sharing the endpoint alone.

## 5A. Automatic delivery on macOS

From the same activated environment:

```sh
brain-journal service-config --file ~/Library/LaunchAgents/org.brain.journal.plist
launchctl bootstrap "gui/$(id -u)" ~/Library/LaunchAgents/org.brain.journal.plist
launchctl print "gui/$(id -u)/org.brain.journal"
```

The job runs at login and every 60 seconds. It normally reports `not running`
between executions; check `runs` and `last exit code` instead of expecting a
permanent process. `last exit code = 0` means that run completed, not necessarily
that a note was waiting. Counts/errors are in the private state directory under
`~/.local/state/brain-journal/`.

If the service file already exists, inspect it rather than overwriting it.
To stop automatic delivery:

```sh
launchctl bootout "gui/$(id -u)" ~/Library/LaunchAgents/org.brain.journal.plist
```

Stopping delivery does not remove hooks or discard queued summaries.

## 5B. Automatic delivery on Linux or WSL with systemd

Create `~/.config/systemd/user/brain-journal.service`, replacing the interpreter
path with the actual stable path on that computer:

```ini
[Unit]
Description=Deliver queued Brain Journal summaries

[Service]
Type=oneshot
ExecStart=/home/user/apps/brain-journal/.venv/bin/python -m brain_journal worker --once --limit 20
```

Create `~/.config/systemd/user/brain-journal.timer`:

```ini
[Unit]
Description=Run Brain Journal delivery each minute

[Timer]
OnStartupSec=15s
OnUnitActiveSec=60s
Unit=brain-journal.service

[Install]
WantedBy=timers.target
```

Then run:

```sh
systemctl --user daemon-reload
systemctl --user enable --now brain-journal.timer
systemctl --user status brain-journal.timer
journalctl --user -u brain-journal.service -n 20
```

This uses the default private config. If yours differs, add
`--config /absolute/path/config.toml` before `worker` in `ExecStart`.
It runs while the user service manager is active. In WSL, Python, the chat CLI,
hooks, and transcripts must be in the same distribution, and that distribution
must be running with systemd enabled. This does not capture native Windows IDE
chat or ordinary Claude web/Desktop conversations.

Without systemd, `brain-journal worker --watch` is a foreground delivery process;
closing the terminal stops it unless your normal supervisor manages it.

## 6. Confirm one real conversation

Start a fresh supported chat in an approved project and ask a harmless question.
After its answer, allow the summary submission when prompted. Wait about a
minute, then:

```sh
brain-journal status --pending
```

Look for a new delivered count and the note in the journal for that question's
date. `pending` means the assistant has not submitted a valid summary; a worker
cannot summarize it on its own. `summarized` means ready for delivery. Missing
dates appear in `missing_journals`; follow [the manual date workflow](manual-journals.md).
`unknown` must be reconciled rather than blindly retried.

Do not run a broad historical import to diagnose a missing new note. First check
the client's hooks, exact project allowlist, submission permission, and delivery
service. Cross-machine duplicate prevention is best effort; avoid sharing the
same transcript/queue between independently running workers.
