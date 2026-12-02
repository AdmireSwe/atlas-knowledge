"""The installed ATLAS command line, backed by the public Python SDK."""

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from atlas_knowledge.sdk import (
    AnswerRequest,
    AtlasClient,
    AtlasError,
    AtlasTimeoutError,
    AuthenticationError,
    AuthorizationError,
    Citation,
    ConflictError,
    EvaluationError,
    InvalidInputError,
    NotFoundError,
    ProtocolError,
    ProviderError,
    RateLimitError,
    RerankRequest,
    SearchRequest,
    TransportError,
)

from ._arguments import arguments
from ._config import UsageError, configuration, save
from ._output import human

_MEDIA = {
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".html": "text/html",
    ".htm": "text/html",
    ".json": "application/json",
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}
_FAILURES = (
    (
        AuthenticationError,
        3,
        "authentication",
        "The service requires a current valid bearer credential.",
    ),
    (AuthorizationError, 4, "authorization", "The credential does not grant this operation."),
    (NotFoundError, 5, "not_found", "The requested resource was not found."),
    (ConflictError, 6, "conflict", "Check the current revision or index state before retrying."),
    (RateLimitError, 7, "rate_limit", "The service is at capacity. Retry later."),
    (
        AtlasTimeoutError,
        8,
        "timeout",
        "The request timed out. Check state before retrying a write.",
    ),
    (
        InvalidInputError,
        2,
        "invalid_input",
        "Check the inputs and service origin against the command help.",
    ),
    (ProviderError, 9, "provider", "The service or model provider could not complete the request."),
    (ProtocolError, 9, "protocol", "The service returned an unexpected response."),
    (
        TransportError,
        9,
        "transport",
        "The connection failed. Check the service origin and TLS configuration.",
    ),
    (
        EvaluationError,
        9,
        "evaluation",
        "The operator evaluation failed. Check its local deployment and inputs.",
    ),
)


def _input(path: str, limit: int) -> bytes:
    try:
        if path == "-":
            data = sys.stdin.buffer.read(limit + 1)
        else:
            with Path(path).open("rb") as stream:
                data = stream.read(limit + 1)
    except OSError:
        raise UsageError("Could not read the input file.") from None
    if len(data) > limit:
        raise UsageError("The input exceeds the command's byte limit.")
    return data


def _citation(args: argparse.Namespace) -> Citation:
    if args.claim < 1 or args.citation < 1:
        raise UsageError("Claim and citation numbers start at one.")
    try:
        value = json.loads(_input(args.file, 32 * 1024 * 1024))
        if not isinstance(value, dict):
            raise ValueError
        if "claims" in value:
            value = value["claims"][args.claim - 1]["citations"][args.citation - 1]
        elif args.claim != 1 or args.citation != 1:
            raise ValueError
        return Citation.model_validate(value)
    except (ValueError, KeyError, TypeError, IndexError, RecursionError):
        raise UsageError(
            "Select an existing claim and citation from saved ATLAS answer JSON."
        ) from None


def _query(args: argparse.Namespace, client: AtlasClient) -> BaseModel:
    metadata: dict[str, str] = {}
    for pair in args.filter:
        key, sep, value = pair.partition("=")
        if not sep or not key or key in metadata:
            raise UsageError("Specify each metadata filter once as KEY=VALUE.")
        metadata[key] = value
    text = args.query
    if text == "-":
        try:
            text = _input("-", 4096 * 4 + 2).decode("utf-8").removesuffix("\n").removesuffix("\r")
        except UnicodeError:
            raise UsageError("The query must use UTF-8 text.") from None
    values: dict[str, object] = {
        "query": text,
        "collections": args.collection,
        "strategy": args.strategy,
        "embedding_profile": args.embedding_profile,
        "limit": args.limit,
        "metadata": metadata,
        "lexical_depth": args.lexical_depth,
        "semantic_depth": args.semantic_depth,
        "rrf_k": args.rrf_k,
    }
    if args.command == "search":
        return client.search(args.workspace, SearchRequest.model_validate(values))
    values.update(reranker_profile=args.reranker_profile, rerank_depth=args.rerank_depth)
    if args.command == "rerank":
        return client.rerank(args.workspace, RerankRequest.model_validate(values))
    values.update(
        generation_profile=args.generation_profile,
        max_output_tokens=args.max_output_tokens,
        temperature=args.temperature,
        max_context_chars=args.max_context_chars,
        max_passages=args.max_passages,
    )
    return client.answer(args.workspace, AnswerRequest.model_validate(values))


def _execute(args: argparse.Namespace, client: AtlasClient) -> BaseModel | list[BaseModel]:
    if args.command == "session":
        return client.session()
    if args.command == "workspaces":
        return list(client.workspaces())
    if args.command == "collections":
        return list(client.collections(args.workspace))
    if args.command == "settings":
        return client.settings(args.workspace, collection=args.collection)
    if args.command == "documents":
        return client.documents(
            args.workspace, args.collection, limit=args.limit, cursor=args.cursor
        )
    if args.command == "ingest":
        mime = args.media_type or _MEDIA.get(Path(args.file).suffix.lower())
        if not mime:
            raise UsageError("Supply --media-type for stdin or an unrecognized file extension.")
        return client.ingest(
            args.workspace,
            args.collection,
            args.source,
            _input(args.file, 8 * 1024 * 1024),
            media_type=mime,
            expected_revision=args.expected_revision,
            strategy=args.chunk_strategy,
            size=args.chunk_size,
            overlap=args.chunk_overlap,
        )
    if args.command == "document":
        return client.document(args.workspace, args.collection, args.source, revision=args.revision)
    if args.command == "revisions":
        return client.revisions(
            args.workspace, args.collection, args.source, limit=args.limit, cursor=args.cursor
        )
    if args.command == "index":
        return client.build_index(
            args.workspace,
            args.collection,
            args.source,
            embedding_profile=args.embedding_profile,
            expected_revision=args.expected_revision,
        )
    if args.command in {"search", "rerank", "ask"}:
        return _query(args, client)
    if args.command == "citation":
        return client.resolve_citation(_citation(args))
    if args.action == "list":
        return client.evaluations(args.workspace, limit=args.limit, cursor=args.cursor)
    if args.action == "show":
        return client.evaluation(args.workspace, args.run_id)
    if (args.source_archive is None) != (args.source_sha256 is None):
        raise UsageError("Supply both --source-archive and --source-sha256 for archive provenance.")
    dsn = os.environ.get("ATLAS_DATABASE_URL")
    if not dsn:
        raise UsageError("A trusted operator evaluation requires ATLAS_DATABASE_URL.")
    return client.run_evaluation(
        args.workspace,
        dataset=args.dataset,
        matrix=args.matrix,
        split=args.split,
        dsn=dsn,
        checkout=None if args.source_archive else (args.checkout or Path.cwd()),
        source_archive=args.source_archive,
        source_sha256=args.source_sha256,
        rate_card=args.rate_card,
    )


def _error(code: str, message: str, number: int, machine: bool) -> int:
    text = json.dumps({"error": code, "message": message}) if machine else f"atlas: {message}"
    print(text, file=sys.stderr)
    return number


def main(argv: list[str] | None = None) -> int:
    raw = sys.argv[1:] if argv is None else argv
    machine = "--json" in raw
    try:
        args = arguments().parse_args(raw)
        if args.token_stdin and (
            getattr(args, "file", None) == "-" or getattr(args, "query", None) == "-"
        ):
            raise UsageError("Use a token file when the command input also uses stdin.")
        config = configuration(args)
        client = AtlasClient(config.api_url, config.token, timeout=config.timeout)
        data: dict[str, Any] | list[dict[str, Any]]
        if args.command == "auth":
            save(config)
            data = {"configured": True}
        else:
            result = _execute(args, client)
            data = (
                [item.model_dump(mode="json") for item in result]
                if isinstance(result, list)
                else result.model_dump(mode="json")
            )
        print(
            json.dumps(data, ensure_ascii=True, allow_nan=False)
            if args.json
            else human(args.command, data, getattr(args, "action", None))
        )
        return 0
    except UsageError as error:
        return _error("invalid_input", str(error), 2, machine)
    except ValidationError:
        return _error(
            "invalid_input", "One or more values do not meet the API input constraints.", 2, machine
        )
    except AtlasError as error:
        for cls, number, code, message in _FAILURES:
            if isinstance(error, cls):
                return _error(code, message, number, machine)
        return _error("service", "The service could not complete the request.", 9, machine)
    except BrokenPipeError:
        return 0
    except KeyboardInterrupt:
        return 130
    except Exception:
        # Unchecked exceptions can contain credentials or private content.
        return _error("internal", "An unexpected error occurred.", 1, machine)
