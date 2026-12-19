# Stock Logseq compatibility requirements

Use stock third-party Logseq web and sync services with their normal supported
update and backup procedures. Native journal dates are created manually in
Logseq, not by the client or an installation-specific custom date endpoint.

The adapter must:

- Read the requested original date through its canonical native journal identity.
- Append encrypted blocks only to that existing journal.
- Distinguish a missing journal from authentication, network and other failures.
- Never substitute an ordinary date-titled page or today's journal.
- Never automatically repeat an uncertain append through a fallback endpoint.

This public client package deliberately contains no deployment inventories,
source hashes, graph counts, private backup paths or external adapter patches.
Keep installation-specific evidence and credentials in operator-controlled
storage outside the repository. Configure and verify the server separately;
installing this client does not deploy or repair an adapter.

See [manual journal creation](../../docs/manual-journals.md) for direct-MCP use,
or [central journaling](../../docs/central-journaling.md) for a summary-only client.
