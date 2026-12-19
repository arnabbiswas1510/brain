# Native dated journal creation through the sync engine

Date: 2026-12-16
Status: Superseded by [stock Logseq and manual journals](2026-12-17_stock-logseq-manual-journals.md)

> 2026-12-17: This integration is retired in favor of stock third-party images and manual creation of
> missing native dates in Logseq. The proposed/deployment-pending statements
> below describe the original record, not current deployment status. Existing
> journal identities and notes are retained; there is no data rollback.
> The build kit has been removed. Its README now points to the
> [manual workflow](../docs/manual-journals.md); retired behavior is recorded
> in [the retirement log](../docs/retired_code.md).

## Context

Appending to existing native journals is distinct from creating
missing historical dates. Ordinary date-titled pages do not have the native
journal identity. The encrypted-graph page API rejects readable caller-supplied
titles, while encrypting a date before page creation prevents date recognition.
The existing capture API selects the sync server's current date, not an explicit
historical date or necessarily the user's local day.

Direct SQLite mutation would bypass Logseq's transaction log, checksum,
validation, and client synchronization. Editing a compiled running bundle would
also be unreproducible and unsafe to upgrade.

## Decision

Add an authenticated ensure-only date endpoint to pinned Logseq source. It
accepts a real ISO date in years 1000-9999, returns an existing canonical journal
without mutation, or creates an empty journal through the native authored
outliner transaction path. Its date metadata is generated internally; it accepts
no note content or graph key and does not weaken encrypted-content checks.

Expose this as `logseq_ensure_journal` in the MCP adapter. Resolve `today` in the
configured user timezone before requesting the endpoint. Verify UUID, numeric
journal day, and creation acknowledgement, and update only adapter lookup caches.
Journal appends then retain their normal encrypted, append-only block path.

The application discovers this optional capability. Missing dates stay blocked
when it is absent. Read-only reconciliation never creates dates. Unknown note
writes remain non-retryable; only idempotent date creation may fail over between
transport endpoints. The adapter no longer automatically resends ambiguous
ordinary writes to a fallback URL.

## Validation and deployment boundary

Required offline regression coverage includes routing, native identity,
idempotence, persistence, concurrency, encrypted-content preservation and
date-format tests. A custom integration also requires compilation and runtime
validation in an approved build environment.

The integration Dockerfile requires those tests to pass before producing an
image. Deploy sync first, then its MCP consumer, only from an approved build
environment and with backups and rollback available. No direct database repair
or production deployment is authorized by merely applying this source package.

See `integrations/native-journals/README.md` for the retirement notice and current
manual workflow. The public package does not contain deployment evidence or a
private adapter source patch.
