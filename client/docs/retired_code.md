# Retired implementation details

## 2026-12-16: English-only journal acknowledgement formatter

`_human_date` in `brain_journal/writer.py` was active in the initial release and
used to require an English journal heading in append acknowledgements. It was
replaced by validation of the canonical journal UUID and exact newly appended
root title/UUID, so a configured Logseq date-heading format cannot turn a
successful append into an unknown result.

The earlier formatter is not shipped in this public package.
Restore this restriction only if the MCP contract explicitly guarantees that
fixed English heading format. Native journal identity validation remains active;
no journal content, date rule, or uncertainty safeguard was retired.

## 2026-12-17: Custom native-journal creation and fork build kit

Retired identifiers and paths:

- `Writer._read(..., ensure=True)` and its native-date creation/re-read branch in
  `brain_journal/writer.py`, including `native_journal_creation_not_acknowledged`.
  `_read` itself remains as an existing-native-journal verification operation.
- `OPTIONAL_WRITE_TOOLS` and permission to call `logseq_ensure_journal` in
  `brain_journal/mcp.py`; `native_journal_creation_available` in
  `brain_journal/cli.py`. Tool advertisement no longer permits date creation.
- The creation-success tests and `JournalMCP` / `EnsureJournalTests` in
  `tests/test_ensure_journal.py`, replaced by existing-journal-only regression
  tests in `tests/test_manual_journals.py`.
- `integrations/native-journals/logseq-native-journals.diff`: the custom
  `PUT /api/v1/graphs/:graph-id/journals/:date` route, `ensureJournal`,
  `:semantic/journals-ensure`, `journal-title`, `ensure-journal-page!`,
  `parse-journal-date`, `canonical-journal?`, `valid-journal-creation?`,
  `<empty-request-body?`, `<handle-journals`, and their endpoint regression tests.
- `integrations/native-journals/mcp-native-journals.diff`: the adapter's
  `_ensure_native_journal`, exported/registered `logseq_ensure_journal`,
  append-through-ensure path, and associated adapter tests. Removing this
  archived patch does not change any deployed adapter or authorize retries of
  uncertain writes.
- `integrations/native-journals/Dockerfile`, `mise.toml`,
  `LOGSEQ-LICENSE.md`, and `SELFHOST-LICENSE`: custom image build inputs and
  licenses for the removed vendored integration. The directory's README is
  replaced by a retirement notice, not an actionable fork-build recipe.

The implementation created exact-date empty journals through Logseq's
native transaction path, then used the normal encrypted append path for notes.

It is retired to keep third-party Logseq services on stock images and retain
normal upstream updates rather than maintain a fork. See
[the stock-Logseq decision](../decisions/2026-12-17_stock-logseq-manual-journals.md).
Existing journal IDs, notes, graph data, and queue identities are preserved:
this is an integration-code removal, not a database or notes rollback.
`retry-blocked --missing-journals` remains available after the user creates
the missing native dates in Logseq; unknown writes remain non-retryable.

Private deployment archives and source-history identifiers are not distributed
in this public package. Any restore must be reviewed against the current API.
Do not restore the fork merely to clear a queue: automatic creation would need
a supported upstream native-date API, or an explicitly approved renewed
maintenance commitment with compatible builds and safety tests.

## 2026-12-19: Installation-specific adapter patch excluded from public package

`integrations/stock-logseq/mcp-stock-compatibility.diff` is removed from the
public distribution because it was external adapter source evidence, not client
runtime code. Its README now documents only the generic compatibility contract.
This packaging removal does not modify a running adapter or any graph data.
Any installation-specific restore must use that operator's private backups.
Do not republish such material without a separate review and authorization.
