# Missing native journals: manual workflow

Brain Journal's direct-MCP mode appends only to an existing **native Logseq journal for the
original question's actual date**. Native means Logseq's own dated journal
identity, not an ordinary page whose title happens to look like a date. The
worker verifies that canonical identity before appending. It never creates a
journal, falls back to today, or uses a custom creation endpoint, even if the
server advertises one.

For central delivery, the server operator manages missing dates and reconciliation;
the client only polls receipts. See [central journaling](central-journaling.md).

## Create the missing dates, then release their notes

1. Run `brain-journal status`. The content-free `missing_journals` object maps
   each missing date to its number of blocked notes, for example
   `{"2026-12-14": 3}`. `export coverage` includes the same information. These
   are known nonwrites awaiting a native journal, not lost notes or completed
   work. A nonzero blocked count is normal until the dates exist; do not clear
   the queue to make it zero. An empty map does not prove that every possible
   historical date exists; only attempted missing-date deliveries appear.
2. Open the **same Logseq graph** used by the configured MCP server. Use
   Logseq's journal calendar/date navigation to select and create each actual
   date listed. Do not create an ordinary page titled `YYYY-MM-DD`, substitute
   today's journal, or invent different source timestamps.
3. Save the native journal and let the graph sync. Do this for each listed date.
   `brain-journal doctor --remote` can check the MCP handshake and one read-only
   tag probe, but it does **not** prove writes or verify every journal date.
4. On the machine holding the queue, release only missing-date nonwrites and
   deliver their already queued summaries:

   ```sh
   brain-journal retry-blocked --missing-journals &&
     brain-journal worker --once --limit 100 &&
     brain-journal status
   ```

   With a nondefault config, put `--config /absolute/path/config.toml` before
   each subcommand. If more than 100 notes are ready, run another bounded worker
   pass. If a date is still absent or not yet visible through sync, its notes
   become blocked again without an append. Fix that date and repeat this
   narrowly scoped release, not a historical re-import.

Delivered notes are never replayed by this workflow. Stable source IDs and
existing-marker checks remain in force. `unknown` means a write may already have
succeeded: it is **never** released by `--missing-journals`. Use
`brain-journal reconcile --id NOTE_ID` for read-only verification; unresolved
uncertainty needs investigation, not another append. Other blocked reasons,
including privacy/project restrictions, are not released by the bulk command.

## Stock services and data preservation

The supported deployment uses stock Logseq web and upstream
`ghcr.io/yshalsager/logseq-selfhost-sync:latest`. The custom native-date sync
build and adapter kit are retired to preserve third-party upgrade maintenance.
No custom endpoint is required to append to existing native journals.

Deployment inventories, graph counts and backup locations are deliberately not
part of this public package. Keep operator verification and backups private.
Do not delete volumes, reset the graph, or recreate the whole graph for missing
journal dates. The MCP adapter must use stock canonical-page/child-block
operations, without falling back to today's capture endpoint.

Native historical journal IDs and existing notes—including those made with
the retired endpoint—remain valid and are retained. There is no schema change,
notes rollback, or reason to rerun historical import. Existing private config,
queue state, and user-authored instruction copies are not overwritten.
`provider = "active"` remains the default; no external model API is enabled.

See [the accepted decision](../decisions/2026-12-17_stock-logseq-manual-journals.md)
for why, and [the retirement log](retired_code.md) for retired behavior.
