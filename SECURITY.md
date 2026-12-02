# Security

The health endpoint exposes process liveness publicly. Every document read and write requires a bearer credential with an applicable grant in the operator-managed access file. To narrow a grant to individual documents, set its `sources` field to the permitted source keys. Replace the file atomically to rotate or revoke credentials. Limit access to the grant file and database credentials to trusted operators and the service account. Bind development services to loopback. Use TLS for any remote bearer-authenticated connection. [Access model and parser isolation](docs/adr/0004-ingestion-boundaries.md)

Search enforces the same grants as document access. Embedding builds send authorized chunk text to the configured model endpoint. Keep provider profiles operator-controlled, select endpoints approved for the corresponding documents and treat ranking evidence as document data. Revoking a grant applies to later searches and to fresh authorization checks inside long embedding operations.

## Reporting a vulnerability

Use **Report a vulnerability** on the repository’s Security tab when private reporting is available. If the tab has no reporting option, open an issue titled **Request for private security contact** with only a request for a private channel. Wait for a maintainer to establish that channel before sharing technical details.

In the private report, include the affected version or commit, component, observed impact, and the smallest safe description that lets maintainers investigate. Remove credentials, tokens, private documents, personal information and production logs. Maintainers coordinate verification, remediation and disclosure with the reporter.

[Repository Security tab](https://github.com/AdmireSwe/atlas-knowledge/security)
