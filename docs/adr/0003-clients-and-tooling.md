# ADR 0003 · HTTP clients and repeatable development gates

**Status** Accepted for M0.

**Context.** The product must work independently and offer integration interfaces for future callers. Contributors need a development loop that can run without cloud credentials.

**Decision.** Use React, TypeScript and Vite for the browser client. The web client and future Python SDK and CLI consume the same versioned HTTP API. Use uv with a committed lockfile for the Python package and npm with a committed lockfile for the frontend. Pytest exercises server behavior, Ruff checks Python lint and format, and mypy checks types. Vitest covers client behavior and Playwright exercises the browser flow. GitHub Actions executes repository-defined quality gates. M0 exposes service liveness. The backend acquires a database or model dependency when a use case needs one.

**Consequences.** Clients can integrate with an independently deployed backend. The browser build and backend package have separate dependency graphs and test runners. A meaningful integration test must exercise the browser against a running API. Provider-specific model packages and credentials can stay outside the default developer installation.

**Alternatives considered.** Server-rendered-only pages simplify initial packaging but do little to exercise the API that external clients need. Starting with a production orchestration platform would add operational requirements before deployment and recovery contracts are defined in M6.
