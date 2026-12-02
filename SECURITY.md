# Security

The health endpoint exposes process liveness publicly. Every document read and write requires a bearer credential with an applicable grant in the operator-managed access file. To narrow a grant to individual documents, set its `sources` field to the permitted source keys. Store the access configuration in a regular file of up to 4 MiB. Replace the file atomically to rotate or revoke credentials. Limit access to the grant file and database credentials to trusted operators and the service account. Bind development services to loopback. Use TLS for any remote bearer-authenticated connection. [Access model and parser isolation](docs/adr/0004-ingestion-boundaries.md)

Search enforces the same grants as document access. Embedding builds send authorized chunk text to the configured model endpoint. Keep provider profiles operator-controlled, select endpoints approved for the corresponding documents and treat ranking evidence as document data. Revoking a grant applies to later searches and to fresh authorization checks inside long embedding operations.

Reranking and generation recheck the complete set of sources represented in a response. The generation transport checks current grants immediately before sending evidence to the operator-selected endpoint. A later revocation suppresses the response. A provider can retain text it has already received. Authorize endpoints accordingly. Model replies and documents are untrusted data. The generator receives no tool capabilities or credentials in its prompt. Limit access to answer responses, which contain private text and ranking evidence. [Inference decision](docs/adr/0006-grounded-inference.md)

## Production controls

Every production credential has a reader, writer or administrator role. Readers query their granted sources. Writers and administrators can also publish and index within their grants. Aggregate operational metrics require an administrator. A model-enabled grant specifies purpose and profile. Scope restrictions also apply to historical revisions, returned ranking inputs and persisted evaluations. Shared HTTP responses carry `Cache-Control: no-store`. External caches must enforce the same policy. Rotate tokens on the operator host and mount the parent configuration directory into the service so atomic policy replacements are visible. [Deployment and credential management](docs/operations.md)

The Linux parser worker preloads trusted code, applies CPU, address space, output and wall-time budgets, and installs a syscall filter before reading document bytes. The inference adapters supply bounded evidence as data and resolve citations against authorized passages. A model can still produce misleading answers or follow misleading text. TLS, operator custody of file-backed secrets, database backups and the outer reverse proxy remain part of the deployment boundary. [Security and operational decision](docs/adr/0008-self-hosted-operations.md)

`scripts/check-security.sh` scans the locked Python and web dependencies, including development packages. Pass production image references to scan their installed packages as well. A fixable high or critical advisory fails the gate. The scanner uses a digest-pinned binary and a current advisory database, so results can change for an unchanged image. The hosted operations workflow builds the release images before scanning. Release-candidate evidence includes a separate all-severity inventory of published package advisories. It identifies the source revision, image ID, installed version, advisory-database timestamp, vendor status and fixed version where available. Unpublished product findings, private deployment details and reproduction material belong in the private disclosure channel below.

## Reporting a vulnerability

Use **Report a vulnerability** on the repository’s Security tab when private reporting is available. If the tab has no reporting option, open an issue titled **Request for private security contact** with only a request for a private channel. Wait for a maintainer to establish that channel before sharing technical details.

In the private report, include the affected version or commit, component, observed impact, and the smallest safe description that lets maintainers investigate. Remove credentials, tokens, private documents, personal information and production logs. Maintainers coordinate verification, remediation and disclosure with the reporter.

[Repository Security tab](https://github.com/AdmireSwe/atlas-knowledge/security)
