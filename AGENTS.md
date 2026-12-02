# Repository engineering instructions

These instructions apply throughout ATLAS Knowledge to maintainers and automated contributors.

## Before implementation

1. Read the [requirements](specs/requirements.md), [architecture](specs/architecture.md), [acceptance criteria](specs/acceptance-criteria.md) and [roadmap](specs/roadmap.md) for the assigned milestone. Use the [ADRs](docs/adr/) for decision rationale and the [evaluation methodology](docs/evaluation/methodology.md) for measurement conventions.
2. Identify the approved requirement and acceptance IDs, input contracts, affected paths and validation command for the work package. If the agreed specification cannot decide an observable behaviour, resolve it with the architect or maintainer and update the owning specification before implementing it.
3. Delegate disjoint packages to separate agents when supported. Give each agent its inputs, owned paths, dependencies and expected evidence. Without separate execution, leave independently executable packages and identify the actual reviewer. Only claim independent work performed by a distinct agent or person.

## Responsibilities

| Role | Decision or deliverable |
| --- | --- |
| Planner | Sequences dependencies and records what each owner can deliver and verify without conflicting edits. Maintains the roadmap. |
| Software architect | Owns boundaries and shared contracts, reviews architecture changes and records significant choices and trade-offs in ADRs. |
| Backend engineer | Implements typed application use cases, persistence, scoped APIs and migrations. Verifies retries, failures and concurrent writes. |
| Frontend engineer | Implements accessible workflows against the versioned API. Covers real request states, failures and browser integration. |
| AI and retrieval engineer | Owns parsing/chunking trade-offs, embedding compatibility, ranking, grounded generation and evaluation implementation. Records model and dataset provenance. |
| Test engineer | Independently exercises the observable contract, assigns regressions to their owner and records commands, environment and outcomes. |
| Security reviewer | Reviews identity and workspace boundaries, data flow to providers, document trust, credentials and dependency provenance. Independently exercises denied cases. |
| Performance engineer | Defines reproducible workloads and limits before measuring. Records machine, configuration, workload, latency, resource use and costs. |
| Documentation maintainer | Maintains contributor and operator instructions, verifies examples and links, and keeps status and changelog consistent with delivered behaviour. |

## Implementation and review

- Keep product requirements, design contracts, acceptance criteria and scheduling in their respective specifications. Link to the owning section from other documents. Record significant architecture changes and their impact in an ADR in the same review.
- Keep domain types independent of frameworks, use explicit types at boundaries, and return meaningful failures. Preserve stable caller contracts and independently deployable builds. Commit dependency locks with dependency changes.
- Use English for source, documentation and commit messages. Preserve the Apache 2.0 licence. Verify distribution rights for dependencies and fixtures; exclude proprietary third-party code, confidential datasets, credentials, secrets and private information.
- Keep default automated tests reproducible without paid credentials. Mark simulated adapters and fixture-derived outputs clearly. Describe only production paths actually exercised. Benchmark claims require traceable inputs, configuration and observed results.
- Never relax an acceptance criterion, delete or disable a failing test, or fabricate an outcome to pass a gate. Reproduce the failure, correct the defect and rerun the affected checks. Escalate genuine specification changes to the specification owner for separate review.
- Use a feature branch and prepare changes for pull-request review. Include acceptance IDs, commands, results, known limits and any practical alternative for a blocked check. Follow the [contribution guide](CONTRIBUTING.md) to reproduce the project checks.
- An independent reviewer checks out the proposed revision, exercises normal entry points and representative failure paths, and compares actual outcomes with the agreed gates. A file inventory, a successful import or the implementer's report alone cannot close a behavioural gate. Record failures and outstanding evidence explicitly.
