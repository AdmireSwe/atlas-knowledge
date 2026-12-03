# Workspace browser evidence

These Chromium captures show the built web application connected to FastAPI with the production credential policy and a migrated PostgreSQL/pgvector database. The Reading Room contains seven documents from the Apache-2.0 Field Manual development corpus. The Field Manual Study workspace contains the original cold and restored M4 observations and the independently reviewed versions. The browser test verifies source access before reading each saved run. [Public corpus](../../../benchmarks/field-manual-v1/README.md) · [Measured benchmark](../../../benchmarks/results/field-manual-v1/report.md)

| View | Evidence |
| --- | --- |
| [Overview, light theme](overview-light.png) | Signed-in workspace with the published Field Manual comparison |
| [Documents, dark theme](documents-dark.png) | Seven ingested sources with their published revisions and chunk counts |
| [Reader document library](reader-documents.png) | The same sources remain available for inspection under a reader credential with publishing disabled |
| [Research answer](research-answer.png) | An extractive test model answers from an indexed Field Manual passage |
| [Retrieval and reranking](research-ranking.png) | Passage order, scores and source references |
| [Source inspector](source-inspector.png) | The exact cited span highlighted in its saved source revision |
| [Evaluation comparison](evaluations.png) | Two independently executed, persisted M4 trials compared in the application |
| [Workspace settings](settings.png) | Permitted defaults and operator-provided aliases for the signed-in administrator |
| [Mobile document library](mobile-documents.png) | The same collection at 390 × 844 CSS pixels |

## Installed release candidate

[![A museum reader inspecting revision 2 of the guide through the installed production console](installed-release.png)](installed-release.png)

This 1440 × 960 Chromium capture comes from the 0.1.0 candidate at `c821e09`. The built Nginx image served the console and proxied a reader’s request for the museum guide. After verifying the revision text, the test revoked that reader and checked the browser state. The archived interoperability report records the PNG digest `edf3d46436f902916d53d4af9262180a14bec9ff26d26755d57215ff6bc3d22f`. [Hosted interoperability run](https://github.com/AdmireSwe/atlas-knowledge/actions/runs/46920243339/job/143599364107) · [Release guide](../../release.md)

## Reproduce the workspace captures

Install the locked frontend dependencies and Chromium in `frontend/` with `npm ci` and `npx playwright install --with-deps chromium`. From the repository root, run the following command on Linux with Python 3.12, uv, Node.js 24 and Docker Compose.

```bash
ATLAS_BROWSER_SCREENSHOTS="$(mktemp -d)" ./scripts/check-workspace-web.sh
```

Set `ATLAS_BROWSER_SCREENSHOTS` to an existing or new directory to retain captures there. With the variable omitted, the command runs the same journeys without writing PNGs. For interactive inspection, run `./scripts/check-workspace-web.sh --serve`. The console prints the loopback address and the location of a mode-0600 JSON file holding freshly generated local credentials for the demonstration roles. Stop the process with Ctrl-C to release the services and disposable database.

The eight journeys use the production document, indexing, search, answer, historical revision, evaluation, administration and telemetry APIs. They also change a provider grant while the browser is open and exercise rate limiting on an isolated API instance. Live browser research sends requests to a loopback embedding and extractive generation fixture. Word-overlap scoring supplies its test reranker. The UI identifies these profiles with the `fixture-` prefix. The evaluation views use the original M4 pretrained model measurements. The workflow retains only the screenshots as public artifacts. [Browser journeys](../../../frontend/e2e/workspace/workspace.journey.ts) · [CI workflow](../../../.github/workflows/workspace-web.yml)
