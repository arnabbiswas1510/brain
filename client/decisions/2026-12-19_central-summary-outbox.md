# Central summary-only outbox

Status: Accepted — with optional immediate-submit extension.

> 2026-12-20: [Explicit-tag/immediate submission](2026-12-20_explicit-tag-immediate-submit.md)
> adds an optional network step to the authorized bound submit CLI after its
> local durable save. The local-only submit behavior below remains the default;
> the Stop hook remains local-only in both modes.

## Context

Devices need to share one Brain server without maintaining its full codebase,
holding Logseq credentials, or sending raw chat transcripts to a remote model.
Existing Stop hooks already bind the current assistant to a trusted local turn.

## Decision

Keep direct MCP delivery as the default. Add optional central delivery, reusing
the same additive hooks and bound JSON-only submit command. Submit saves locally;
an explicitly activated retry worker sends a strict summary-only HTTPS envelope
and polls receipts. Only the central server worker writes Logseq.

Capture timezone and provenance at original enqueue. Historical rows retain
unknown metadata and are ineligible centrally rather than being re-dated.
Stable IDs exclude device identity. Freeze payload and destination before upload;
lost acknowledgments retry the identical envelope. Known unknown appends only
poll. Server acceptance is never reported as verified delivery.

Enrollment stores scoped device secrets in private files outside repositories.
Local exact project permissions and personal consent remain authoritative even
when server policy is broader. Runtime configuration is rechecked before upload.
Reviewed manual ingest and external-model mode cannot bypass central binding.
Setup generates launchd/systemd retry configuration but never starts services;
hook installation requires explicit `--apply`.

## Consequences

One small package remains necessary locally because the server cannot access
device-only events. Native browser/Desktop/non-runtime IDE chats remain
unsupported. The server cannot cryptographically attest assistant authorship;
trusted local capture plus scoped authentication is the boundary. Operators
must handle revoked credentials, conflicts and ambiguous appends explicitly.
No broad MCP authorization fallback exists.

Operational behavior and setup: [central journaling](../docs/central-journaling.md).
