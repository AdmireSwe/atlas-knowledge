# Contributing to ATLAS Knowledge

Start with the repository instructions and the acceptance IDs for your milestone. Propose a specification change before implementing new behaviour. Record a significant architectural decision in an ADR and link it from the architecture specification. [Engineering instructions](AGENTS.md) · [Acceptance criteria](specs/acceptance-criteria.md)

## Local checks

Use Python 3.12, uv 0.13.9, Node 24, npm and Docker with Compose 2.23.1 or later. Run the commands from the repository root in a POSIX development environment with Bash. The lockfiles record the Python and JavaScript dependency resolutions. Node dependencies can select platform-specific binaries during installation.

```sh
./scripts/check-python.sh
./scripts/check-database.sh
cd frontend
npm ci
npm run typecheck
npm test
npm run build
npx playwright install --with-deps chromium
npm run test:e2e
```

The Python check installs the locked development dependencies, runs Ruff, mypy, the dataset validator and pytest, then builds an sdist and a wheel. It installs the wheel and hash-checked runtime dependencies in a fresh virtual environment and starts the installed server and requests its liveness endpoint. The database check migrates a disposable Compose project, runs the required indexing, retrieval and authenticated HTTP integration suites, recreates the database container and compares a stored publication before and after the restart. To run a single storage or integration test directly, set `ATLAS_TEST_DATABASE_URL` to an isolated, migrated test database. The test suites write data to that database. The hosted database job also runs the pinned pretrained-model example documented in the README. Its HTTP requests exercise real inference. The ordinary suite uses explicit fixture vectors for reproducible ranking and failure cases. The hosted Python job also downloads the checksum-pinned cross-encoder and tests the actual rank change. Generation adapter contract tests run against local HTTP fixtures, and the database job checks cited answers against real historical publications. The browser check starts its own API and web processes. On a machine with a compatible Chromium installation, set `PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH` to its absolute path for the browser check.

The Python check also verifies both archived Field Manual runs and their published summary. The public benchmark workflow executes the six configurations on two fresh runners and compares their rankings, scores, answers and citations. [Running and auditing evaluations](docs/evaluation/running.md)

Run `./scripts/check-workspace-web.sh` after `npm ci` in `frontend/` to exercise the built application against a disposable migrated PostgreSQL instance. The dedicated browser job covers authentication, upload and failure states, models, historical citations, evaluation comparison and administration. [Fixture and reproduction details](docs/screenshots/workspace/README.md)

## Pull requests

Work on a feature branch. Include the relevant acceptance IDs, commands and observed outcomes, and identify any gate that still needs a capable runner. Include a regression test for a behaviour change. For dependency changes, update the declaration and regenerate the corresponding lockfile with uv or npm, then repeat the locked install and checks. Keep code, documentation and commit messages in English.

Authors must have the right to contribute their changes under the repository’s Apache 2.0 licence. Record the licence and provenance of new dependencies and datasets where they are introduced. Report sensitive issues using the private disclosure procedure. [Licence](LICENSE) · [Security policy](SECURITY.md)
