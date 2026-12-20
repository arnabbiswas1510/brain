# Explicit original-user opt-in and immediate bound submission

Date: 2026-12-20
Status: Accepted — additive client behavior; default local workflow unchanged.

## Context

Project approval alone is too broad for an operator who wants to save only an
explicitly marked question and its completed answer. Waiting for the next
scheduled outbox pass also makes a successfully generated summary feel absent.
Neither problem justifies letting an LLM infer permission, changing original
metadata, doing network I/O inside a Stop hook, or bypassing normal tool approval.

## Decision

- Add `opt_in_tag` (string, default empty), `submit_immediately` (boolean, default
  false) and `immediate_wait_seconds` (finite numeric 0..10, default 5).
- Recognize the configured standalone tag locally and case-insensitively anywhere
  in original user prose. Ignore code, quotes, escapes, URL fragments and embedded
  identifiers. No marker in assistant/tool/reasoning/instruction text grants consent.
- Skip unmarked captures without creating note rows. Preserve existing rows and
  recheck their original text at summary submission and every delivery boundary.
  Exclusions, opt-out and privacy restrictions always prevail.
- Preserve original question and metadata; capture only the final completed
  answer for the marked turn. Legacy timezone/provenance is not invented.
- Keep `submit_summary`'s local string-returning API. Its CLI wrapper durably saves
  JSON first, then optionally delivers that exact identity using the central
  protocol, frozen envelope and shared SQLite lease. Immediate local-MCP mode is
  invalid. No server HTTP schema change or additional credential scope is needed.
- Poll known queued/unknown/server-blocked receipts without reposting. Retry a
  lost acknowledgment only with the identical immutable envelope. Only a delivered
  server receipt warrants `delivered: true`; acceptance and outages remain explicit.
- Budget immediate requests and optional polling to five seconds by default.
  Zero disables polling but still allows one bounded delivery attempt. Background
  retry remains available and cannot double-claim an actively leased note.
- Add explicit setup flags and optional instructions/state-directory selection.
  Preserve custom Markdown files and normal tool approval. No automatic hook,
  service, credential or deployment changes occur when installing the package.

## Consequences

Users must place the marker in backticks when merely discussing it. Conservative
Markdown recognition can skip ambiguous prose; it cannot prove a topic is safe.
The existing privacy instructions still govern assistant judgment. Default
behavior and concise summary schema (one title, 2–8 children, 120/240 characters,
approved tags) remain unchanged. No feature is retired.

The local OS account and capture mechanism remain the provenance trust boundary;
the server does not cryptographically authenticate original user text.
Operational behavior and cutover flags are documented in
[`docs/central-journaling.md`](../docs/central-journaling.md).
