# Retired Logseq integration paths

## 2026-12-17: Custom native-journal creation

Removed `_ensure_native_journal`, `logseq_ensure_journal` and the latter's MCP
registration from `domains/logseq.py` and `server.py`. The special
`PUT /journals/YYYY-MM-DD` transport-failover exception is also removed.
`tests/test_native_journals.py` is replaced by stock-compatible coverage in
`tests/test_stock_journals.py`; no tests for the retired endpoint remain active.
These paths were active during historical journal imports. Existing journals and
their notes are not removed.

The feature required a custom build of the third-party Logseq sync image, which
prevented unattended upstream updates. The operator chose stock images and manual
native-journal creation instead. Journal appends now use stock GET-page and
POST-children endpoints; missing dates are explicit nonwrites.

Restore source from the dated deployment backup or the original patch-133
integration diff. Reintroduce date creation only when supported by stock upstream
or after an explicit decision to maintain and test a custom image. Never bypass
Logseq transactions by editing SQLite or substitute an ordinary date-named page.

## 2026-12-19: Embedded private configuration relocated

Literal credential defaults for `AUTH_TOKEN` / `MCP_AUTH_TOKEN` and
`SIYUAN_TOKEN` are removed from public source. Credentials are now deployment
inputs resolved from the separate Bitwarden project, not committed defaults.
The import deliberately excludes the original secrets from Git history.

Household-specific templates, profiles and other private material are relocated
to untracked runtime files rather than retired as features. Their setup and
restoration procedure is documented in `docs/private_runtime.md`. The unchanged
original deployment remains the private migration source; no public restore
commit should ever contain those credentials or private records.

This separation is required to publish reusable service code safely. Restoring
hard-coded production secrets is not an acceptable configuration mechanism.
See `decisions/2026-12-19_central-journaling-in-brain.md` for the decision.
