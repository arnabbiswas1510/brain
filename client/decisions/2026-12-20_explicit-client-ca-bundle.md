# Explicit certificate trust for background and GUI clients

Date: 2026-12-20
Status: Accepted

An interactive client can inherit a valid `SSL_CERT_FILE` while its launchd,
systemd or GUI-launched counterpart does not. A successful shell connection
therefore does not establish background retry readiness.

Add optional `central_ca_file` and the matching `central-setup --ca-file` flag.
When configured, the central HTTPS client uses that bundle through
`ssl.create_default_context`, retaining hostname verification and required
certificate verification. An unreadable or invalid bundle fails explicitly;
there is no insecure fallback. The existing system/environment trust behavior
remains unchanged when the setting is omitted.

Use an already approved trust bundle in stable local storage. Never publish a
machine-specific or organizational bundle as part of the client package.
Certificate renewal remains an operator responsibility. No server API change
or additional credentials are required.

See [central-journaling.md](../docs/central-journaling.md) for setup.
