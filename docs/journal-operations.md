# Central journal operations

The service runs a single locked background writer beside the existing MCP
server. `JOURNAL_DB_PATH` must remain on persistent private storage. Before
initial startup, configure the real operator token and the explicit
`LOGSEQ_GRAPH_ID`. The queue is bound to that graph and its `LOGSEQ_DB_DIR`;
do not change either to reroute already accepted notes. The snapshot-sync helper
must use the same graph ID and destination directory.

## Authentication and endpoints

| Interface | Required credential | Scope |
|---|---|---|
| Existing `/sse`, `/mcp`, message routes | `MCP_AUTH_TOKEN` | Existing privileged knowledge tools |
| `/journal/mcp` | Enrolled device token | `journal_policy`, `journal_submit`, `journal_status` only |
| `/journal/v1/enroll` | Short-lived one-use invitation | Obtain one device credential |
| Other device `/journal/v1/` routes | Enrolled device token | Approved admission and own receipts |
| `/journal/v1/admin/` | `MCP_AUTH_TOKEN` | Enrollment, revocation, bounded status and safe recovery |
| `/healthz` | None | Process liveness only, no private state |

Use bearer headers, never tokens in URLs or tool arguments. Cloudflare Access
remains an additional network boundary, not a replacement for device scope.
Clients cannot invoke the existing broad Logseq tools with their device token.

The operator helper prompts privately, or reads an owner-only
`--operator-token-file` outside any Git checkout:

```sh
python3 scripts/journal_queue.py --server https://brain.example.com health
python3 scripts/journal_queue.py --server https://brain.example.com notes
python3 scripts/journal_queue.py --server https://brain.example.com devices
```

Replace the example hostname with the existing Brain hostname. `notes` returns
bounded status records, not summary contents. The underlying authenticated
`GET /journal/v1/admin/notes` accepts `limit` (1-200), `offset` and an optional
status filter. `/journal/v1/admin/health` distinguishes a failed/stopped writer
from a live web process. A healthy process alone does not prove delivery.

## Missing native journal or another known nonwrite

The writer never creates native journals or ordinary date-named pages. Create
the exact requested native date through Logseq's calendar and save/sync it.
Likewise, create the approved native tags through Logseq before expecting them
to be applied. Then explicitly retry the existing note ID:

```sh
python3 scripts/journal_queue.py --server https://brain.example.com retry --id NOTE_ID
```

This sends `POST /journal/v1/admin/notes/NOTE_ID/retry` with an empty JSON body.
It only requeues **blocked, pre-write** records that have no owned root and no
tag receipt, and still have an active submitting device. It never changes the
summary, original date or identifier. The previous reason and operator retry
are recorded durably. Device tokens cannot request recovery.

Ordinary temporary preflight failures receive bounded automatic retries. After
the budget is exhausted, repair the source problem and use the same explicit
known-nonwrite recovery; do not reset the database.

## Uncertain writes

`unknown` means a mutation may already have happened. It is deliberately not
eligible for retry. This read-only action may confirm delivery only where the
server already recorded its own root ID and successful tag acknowledgment:

```sh
python3 scripts/journal_queue.py --server https://brain.example.com reconcile --id NOTE_ID
```

It sends `POST /journal/v1/admin/notes/NOTE_ID/reconcile` with `{}` and never
appends or tags. Without sufficient evidence, status remains `unknown`. Preserve
the record and inspect Logseq manually; do not manufacture a new note ID or
change its journal date to force a second append. Finding a matching marker does
not grant ownership of another writer's block.

## Device removal and retained state

```sh
python3 scripts/journal_queue.py --server https://brain.example.com revoke --id DEVICE_ID
```

Revocation prevents future authenticated submissions and blocks queued delivery
when no active submitting device remains. It cannot recall an already-dispatched
Logseq operation. Exact cross-device duplicate submissions share one immutable
queue record; each submitting device receives only its permitted receipt.

Back up the database using SQLite's backup API or while the service is stopped.
The database contains private summaries even though it stores only credential
hashes. Retain existing evidence during upgrades; never delete the queue to make
a health indication appear successful. No automatic historical import, client
installation or production restart occurs when the source is pushed.
