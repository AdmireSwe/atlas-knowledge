# ATLAS command line

Install the version 0.1.0 wheel in a Python 3.12 environment. The wheel supplies the `atlas` command and the public Python SDK. You can run `python -m atlas_knowledge.cli` in the same environment. Ordinary commands need the service origin and a bearer issued by its operator. The server checks its current roles and source and model grants on each request. [Deployment and credential issuance](operations.md)

## Connect

For a single request using a private, operator-issued token file:

```sh
atlas --api-url http://127.0.0.1:8090 --token-file ./analyst.token session
```

To remember this origin and credential for subsequent commands:

```sh
atlas --api-url http://127.0.0.1:8090 --token-file ./analyst.token auth configure
atlas session
atlas workspaces
atlas collections --workspace example
atlas settings --workspace example --collection manuals
```

`auth configure` saves local settings, even when the network is unavailable. Use `session` to verify access. Private credential files must be regular files owned by your account, with mode 0600 or stricter. The CLI writes configuration atomically with mode 0600 on POSIX. On other platforms, use a piped token or an environment credential. To use a secret manager, pipe its token directly into `atlas --token-stdin auth configure`. Standard input must be a pipe or redirected file. Credentials never belong in command arguments. To stop saving a credential, remove the private configuration file. Rotate or revoke it with the operator workflow when needed.

| Setting | Global flag | Environment | Saved value or default |
| --- | --- | --- | --- |
| Service origin | `--api-url` | `ATLAS_API_URL` | Saved origin, then `http://127.0.0.1:8090` |
| Credential | `--token-file PATH` or `--token-stdin` | `ATLAS_TOKEN_FILE` or `ATLAS_TOKEN` | Saved bearer for the selected origin |
| Per-request timeout | `--timeout SECONDS` | `ATLAS_TIMEOUT` | Saved timeout, then 60 seconds |
| Configuration path | `--config PATH` | `ATLAS_CONFIG` | `$XDG_CONFIG_HOME/atlas/config.json` or `~/.config/atlas/config.json` |

Global flags go before the command. Each setting uses the first supplied value from flag, environment and saved configuration in that order. Choose one credential source within a precedence level. Changing the saved origin requires a separately supplied credential. The timeout must be finite, greater than zero and at most 120 seconds. Set `--api-url` to the origin, without an API path, password, query or fragment. Use HTTPS for remote services. Loopback HTTP supports local development.

## Publish and inspect a revision

The following example uses an existing workspace and collection plus a writer grant for the logical source key. The granted names come from `session`. The two lines of fictional map notes can be freely reused.

```sh
printf '%s\n' 'The reading room uses the north entrance.' > field-note.txt
atlas ingest field-note.txt --workspace example --collection manuals --source field-note
atlas documents --workspace example --collection manuals
atlas document --workspace example --collection manuals --source field-note --revision 1
atlas revisions --workspace example --collection manuals --source field-note
printf '%s\n' 'The reading room uses the east entrance.' > field-note.txt
atlas ingest field-note.txt --workspace example --collection manuals --source field-note \
  --expected-revision 1
```

Publication uses expected revision zero by default. Supply the currently observed revision for an update. A 409 means the version or index state must be reconciled. A write that times out may already have committed. Inspect the document or index state before retrying. The client sends each request once.

The ingest command recognizes TXT, Markdown, HTML, JSON, PDF and DOCX extensions. Use `--media-type` to override the inferred media type. For example, `atlas ingest - --media-type text/plain --workspace example --collection manuals --source field-note` reads document bytes from a pipe. Choose a token file or saved credential when stdin carries a document or citation. Both server and CLI cap uploads at 8 MiB. `--chunk-strategy fixed|word`, `--chunk-size` and `--chunk-overlap` control the persisted representation.

## Search, rerank and resolve citations

Lexical search works without a model provider. For semantic, hybrid, reranking and generation commands, use aliases returned by `settings` for the selected collection. The following names are examples of operator-configured aliases.

```sh
atlas search 'reading room' --workspace example --collection manuals
atlas index --workspace example --collection manuals --source field-note \
  --expected-revision 2 --embedding-profile embed
atlas search 'room entrance' --workspace example --collection manuals \
  --strategy hybrid --embedding-profile embed
atlas rerank 'room entrance' --workspace example --collection manuals --reranker-profile tinybert
atlas --json ask 'Which entrance does the reading room use?' --workspace example \
  --collection manuals --strategy hybrid --embedding-profile embed \
  --generation-profile answer > answer.json
atlas citation answer.json --claim 1 --citation 1
```

Index every eligible active document in the selected embedding space before semantic or hybrid search. For sensitive query text, pass `-` as the question to search, rerank or ask and redirect a UTF-8 file to stdin. This keeps the question out of shell history and process arguments. Repeat `--collection` to include additional granted collections. Repeat `--filter KEY=VALUE` for exact metadata filters. Search tuning includes `--limit`, `--lexical-depth`, `--semantic-depth` and `--rrf-k`. Use `atlas ask --help` for answer and context bounds. An HTTP success with `insufficient_evidence` is a valid result with no claim to resolve. Citation selection uses one-based claim and citation numbers. The command accepts either the full saved JSON answer or one citation object. The SDK reads the immutable revision and verifies its identifiers and span against the quote using the caller's current grants.

## Evaluate

```sh
atlas evaluations list --workspace example --limit 10
atlas --json evaluations show RUN_UUID --workspace example
```

For document, revision and evaluation lists, pass the returned `next_cursor` to `--cursor` to fetch the next page. A stored evaluation is visible only while its full judged source pool is granted.

A trusted operator with a dedicated `eval-` workspace, database connection and matching local API policy can execute a labelled matrix. Set `ATLAS_DATABASE_URL`, `ATLAS_ACCESS_FILE` and the matching model-profile file bindings privately in the operator process. Supply the dataset, matrix and a version-matched checkout (the default is the current directory), or the release source archive plus its independently verified SHA-256. The CLI delegates execution and persistence to the existing evaluation runner. The timeout setting applies per HTTP request. A full labelled run can take longer. [Operator evaluation prerequisites, inputs and review workflow](evaluation/running.md)

```sh
atlas --api-url http://127.0.0.1:8173 --json evaluations run \
  --workspace eval-field-study --dataset benchmarks/field-manual-v1 \
  --matrix benchmarks/field-manual-v1/matrix.json --split development --checkout .
```

With a source archive, replace `--checkout .` with `--source-archive PATH --source-sha256 DIGEST`. The original operator entry points `python -m atlas_knowledge.evaluation` (including tasks and review) and `python -m atlas_knowledge.credentials` remain available.

`atlas evaluations run` spaces requests to accommodate the default production gateway. If the deployment uses a custom `ATLAS_REQUESTS_PER_MINUTE`, set the same value in the trusted operator environment. The saved run records its effective spacing. [Operator timing and limits](sdk.md)

## Automate

Successful commands write to stdout. `--json` writes one JSON object or array and preserves the SDK's full public response, including provenance, original rankings, citations and missing measurements. Errors go to stderr. Under `--json` they contain safe `error` and `message` fields. The CLI does not echo rejected arguments, server error bodies or credentials. Shell redirection can persist authorized private data. Use a protected directory or a private umask for those files.

| Exit | Meaning |
| --- | --- |
| 0 | Success, including an empty result or insufficient evidence |
| 1 | Unexpected local failure |
| 2 | Invalid input, configuration, file, origin or request |
| 3 | Missing, expired or rejected credential at the service |
| 4 | Operation, source or provider forbidden |
| 5 | Resource not found |
| 6 | Revision conflict or incomplete index |
| 7 | Rate or capacity limit |
| 8 | Request or provider timeout |
| 9 | Provider, transport, protocol, evaluation or other service error |
| 130 | Interrupted by the caller |
