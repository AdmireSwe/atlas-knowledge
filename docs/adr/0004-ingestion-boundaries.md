# ADR 0004 · M1 credentials and document processing

**Status** Accepted for M1.

**Context.** Ingestion introduces the first data-bearing route. A self-hosted operator needs to grant limited access before an identity provider or administration UI exists. Parsers handle client-supplied binary and structured data with input-dependent CPU and memory use.

**Decision.** Operators provision high-entropy bearer tokens out of band and keep digests and scoped grants in a server-side file. The API reads this file when authorizing each document request. Use the same policy for writes, active reads and historical reads. Keep the public liveness check independent of credentials and storage. The API bounds streaming uploads and concurrent ingestions. Execute document parsing in a short-lived Linux process with CPU, memory and elapsed-time limits. The worker receives document input and parser settings, with no inherited application credentials. Its output undergoes validation before publication.

The PDF adapter uses pypdf (BSD-3-Clause), the Markdown adapter uses markdown-it-py (MIT), and the DOCX adapter uses defusedxml (PSF licence) to read internal OOXML parts. Psycopg and its binary driver (LGPL-3.0-only) provide transactional PostgreSQL access. The development XML type stubs use Apache-2.0. The Python lockfile records their PyPI sources and distribution hashes. [Dependency lock](../../uv.lock)

**Consequences.** Operators can remove access by replacing the grant file. External traffic requires TLS at the deployment boundary. A collection grant permits reading and writing its documents unless the operator restricts it to named sources. Enterprise identity federation and administrative workflows remain future work. Subprocess startup adds per-ingestion latency and limits the supported parser runtime to Linux. An in-process timeout alone cannot reliably stop a resource-intensive native or Python parser. The worker runs with the service OS identity. The deployment can supply further isolation.
