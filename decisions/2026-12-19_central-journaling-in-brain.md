# Centralize journal delivery in the existing Brain service

Date: 2026-12-19
Status: Accepted for implementation; production activation is separate.

## Context

Maintaining a full journal-writing checkout on every AI client machine duplicates
configuration, privileged Logseq credentials and retry state. Brain already
provides knowledge access and the encrypted Logseq adapter. A second container
is not necessary to receive permitted summaries.

Remote access alone cannot observe a client's completed conversations. The
completion hook and original conversation binding must stay with the client.
The current assistant can summarize without another language-model service.

## Decision

Keep one Brain container, with separate privileged knowledge access and
device-scoped journal ingestion. Register devices once with revocable
credentials. Retain local capture, consent enforcement and a durable upload
outbox; centralize summary validation, deduplication, status and Logseq delivery.
No raw transcript is uploaded.

Admission binds the source, session, original user-event identifier, timestamp,
timezone and journal date. Those fields cannot be supplied or changed by a
free-form assistant summary. Exact retries reuse the same identifier; changed
metadata is a conflict, not a new note.

The queue survives process restarts. The writer appends only its own new block
and applies native tags only to the returned root. Existing native journals are
required. Missing journals block delivery; an uncertain append stays uncertain
instead of being retried blindly. This is not a distributed exactly-once claim.

Operator recovery can explicitly requeue a blocked record only while its durable
state proves no append occurred. That action preserves the original envelope and
is audited. Unknown writes are excluded; read-only reconciliation can confirm
only already-owned, acknowledged evidence. A graph must be configured before
creating the queue, so an unconfigured startup cannot bind it to an empty target.

Use the existing project-scoped Bitwarden deployment pattern with a separate
`brain` project. Public source and container images exclude credentials and
private household material. Private runtime configuration preserves existing
features without making their data part of the repository.

## Consequences

New machines install only the client package and supported hooks. Arbitrary
browser/IDE clients still need an explicit supported integration. A centralized
queue improves operational visibility but cannot manufacture consent or prove
the authenticity of private transcript contents.

Publishing this implementation does not enroll devices, install their hooks,
create native journals, grant deployment approval or restart production.
Bitwarden access, private runtime configuration and the existing hostname's
network route must be provisioned during a separate deployment.

Current operation is described in [README.md](../README.md),
[docs/bitwarden.md](../docs/bitwarden.md) and the client documentation.
