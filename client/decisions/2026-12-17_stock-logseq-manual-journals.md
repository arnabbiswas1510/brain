# Stock Logseq with manually created native journals

Date: 2026-12-17
Status: Accepted

## Context

Automatic native-date creation through a custom sync image and MCP integration
requires maintaining a third-party fork and protecting that image from normal
unattended upstream updates. This public record describes the technical decision,
not installation-specific deployment evidence.

Prefer stock third-party Logseq images and manual creation of missing native
journal dates over that maintenance obligation.

## Decision

Brain Journal 0.1.2 only appends to an existing native journal whose canonical
ID matches the original question's date. It does not use a custom creation
endpoint even when one is advertised. Missing dates remain known, nonwritten
blocked notes until the operator creates the real native dates through Logseq's
journal calendar/date navigation, saves/syncs, and explicitly retries them.
Ordinary date-titled pages and a fallback to today's journal are not substitutes.

`status` and `export coverage` report missing dates and their blocked-note counts
without note content. `retry-blocked --missing-journals` remains a narrowly scoped
release operation: it does not create pages, replay delivered notes, or release
unknown writes. Read-only reconciliation, append-only ownership checks, native
tags, stable note IDs, project revocation checks, batch delivery, and flexible
date-heading acknowledgements remain unchanged. The active assistant remains
the default; no external model API is enabled.

Remove the custom sync/adapter build kit and replace its deployment instructions
with a retirement notice. Use stock Logseq web and the upstream sync image
`ghcr.io/yshalsager/logseq-selfhost-sync:latest`.

## Data and deployment boundary

There is **no database schema migration and no notes rollback**. All existing
native journal IDs, note content, and queue identities are retained, including
the journals created by the retired endpoint. Removing source integration files
does not delete graph data.

Deployment changes must be performed separately with operator-controlled
backups and verification. The adapter must resolve dated reads to the live
canonical page and append using stock canonical-page GET and child-block POST,
without falling back to today's capture endpoint. Installation inventories,
backup paths, source hashes and private graph measurements are not published.
No whole-graph recreation, volume deletion, historical re-import, or reset of
delivered state is required by this client decision.

## Consequences and verification

Missing dates require occasional manual work; they are normal blocked items,
not silently successful or zero-count work. Offline tests verify that advertising
the retired tool cannot authorize a write, existing canonical journals still
support append/tag/read-back, ordinary pages are refused, reconciliation stays
read-only, and bulk retry excludes unknown and unrelated failures.

See [the operator guide](../docs/manual-journals.md) for current behavior and
[the retirement log](../docs/retired_code.md) for removed behavior.
This supersedes [native-journal creation](2026-12-16_native-journal-creation.md).
