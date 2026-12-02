"""The installed command's argument grammar."""

import argparse
from pathlib import Path
from typing import Any, Never

from ._config import UsageError


class Parser(argparse.ArgumentParser):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs["allow_abbrev"] = False
        super().__init__(*args, **kwargs)

    def error(self, message: str) -> Never:
        # Argparse's original diagnostics can include a mistyped bearer token or private query.
        raise UsageError("Invalid command or arguments. Use --help for this command's syntax.")


def page(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--limit", type=int, default=50)
    parser.add_argument("--cursor", help="Opaque next_cursor from a previous page.")


def workspace(parser: argparse.ArgumentParser, *, collection: bool = False) -> None:
    parser.add_argument("--workspace", required=True)
    if collection:
        parser.add_argument("--collection", required=True)


def arguments() -> Parser:
    parser = Parser(prog="atlas", description="Operate an ATLAS Knowledge v1 service.")
    parser.add_argument(
        "--api-url", metavar="ORIGIN", help="HTTPS service origin or loopback HTTP."
    )
    parser.add_argument("--config", type=Path, help="Private JSON configuration path.")
    parser.add_argument(
        "--timeout", type=float, metavar="SECONDS", help="Per-request timeout (0 < n <= 120)."
    )
    parser.add_argument("--json", action="store_true", help="Print complete JSON responses.")
    credential = parser.add_mutually_exclusive_group()
    credential.add_argument("--token-file", type=Path, help="Read an owner-only bearer token file.")
    credential.add_argument(
        "--token-stdin", action="store_true", help="Read a bearer token from piped stdin."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    auth = commands.add_parser("auth", help="Configure authentication.")
    auth.add_subparsers(dest="action", required=True).add_parser(
        "configure", help="Save a private origin-bound credential."
    )
    commands.add_parser("session", help="Show the current principal, role and membership.")
    commands.add_parser("workspaces", help="List granted workspaces.")
    workspace(commands.add_parser("collections", help="List granted collections."))
    settings = commands.add_parser(
        "settings", help="Read effective defaults and permitted model aliases."
    )
    workspace(settings)
    settings.add_argument("--collection", help="Project settings onto one collection.")
    documents = commands.add_parser("documents", help="List visible documents.")
    workspace(documents, collection=True)
    page(documents)
    for name, description in (
        ("ingest", "Publish bytes with a revision precondition."),
        ("document", "Read a current or immutable historical document."),
        ("revisions", "List a document's published revisions."),
        ("index", "Build an embedding index for one revision."),
    ):
        command = commands.add_parser(name, help=description)
        workspace(command, collection=True)
        command.add_argument("--source", required=True, help="Logical source key.")
        if name == "ingest":
            command.add_argument("file", help="File to upload, or - for stdin.")
            command.add_argument(
                "--media-type", help="Override the type inferred from the file extension."
            )
            command.add_argument("--expected-revision", type=int, default=0)
            command.add_argument("--chunk-strategy", choices=("fixed", "word"), default="fixed")
            command.add_argument("--chunk-size", type=int, default=800)
            command.add_argument("--chunk-overlap", type=int, default=0)
        elif name == "document":
            command.add_argument("--revision", type=int, help="Read this immutable revision.")
        elif name == "revisions":
            page(command)
        else:
            command.add_argument("--expected-revision", type=int, required=True)
            command.add_argument("--embedding-profile", required=True)
    for name, description in (
        ("search", "Retrieve ranked evidence."),
        ("rerank", "Rescore a retrieval result."),
        ("ask", "Generate a grounded answer with immutable citations."),
    ):
        query = commands.add_parser(name, help=description)
        workspace(query)
        query.add_argument(
            "--collection",
            action="append",
            required=True,
            help="A granted collection. Repeat to combine collections.",
        )
        query.add_argument("query", help="Question or retrieval text, or - for UTF-8 stdin.")
        query.add_argument(
            "--strategy", choices=("lexical", "semantic", "hybrid"), default="lexical"
        )
        query.add_argument("--embedding-profile")
        query.add_argument("--limit", type=int, default=10)
        query.add_argument("--lexical-depth", type=int, default=50)
        query.add_argument("--semantic-depth", type=int, default=50)
        query.add_argument("--rrf-k", type=int, default=60)
        query.add_argument(
            "--filter",
            action="append",
            default=[],
            metavar="KEY=VALUE",
            help="Require an exact metadata value. Repeat for multiple keys.",
        )
        if name in {"rerank", "ask"}:
            query.add_argument("--reranker-profile", required=name == "rerank")
            query.add_argument("--rerank-depth", type=int, default=10)
        if name == "ask":
            query.add_argument("--generation-profile", required=True)
            query.add_argument("--max-passages", type=int, default=5)
            query.add_argument("--max-context-chars", type=int, default=12000)
            query.add_argument("--max-output-tokens", type=int, default=384)
            query.add_argument("--temperature", type=float, default=0.0)
    citation = commands.add_parser(
        "citation", help="Resolve a quote against its immutable publication."
    )
    citation.add_argument("file", help="Saved JSON answer or citation, or - for stdin.")
    citation.add_argument("--claim", type=int, default=1, help="1-based claim index in an answer.")
    citation.add_argument(
        "--citation", type=int, default=1, help="1-based citation index in a claim."
    )
    evaluations = commands.add_parser(
        "evaluations", help="Inspect runs or execute a trusted local evaluation."
    )
    actions = evaluations.add_subparsers(dest="action", required=True)
    listing = actions.add_parser("list", help="List visible persisted runs.")
    workspace(listing)
    page(listing)
    show = actions.add_parser("show", help="Read a persisted run with current permissions.")
    workspace(show)
    show.add_argument("run_id")
    run = actions.add_parser(
        "run", help="Run a labelled matrix in a dedicated local operator workspace."
    )
    workspace(run)
    run.add_argument("--dataset", type=Path, required=True)
    run.add_argument("--matrix", type=Path, required=True)
    run.add_argument("--split", choices=("development", "held_out"), required=True)
    source = run.add_mutually_exclusive_group()
    source.add_argument(
        "--checkout",
        type=Path,
        help="Version-matched operator checkout (default: current directory).",
    )
    source.add_argument("--source-archive", type=Path, help="Verified release source archive.")
    run.add_argument("--source-sha256", help="Expected release source archive SHA-256.")
    run.add_argument("--rate-card", type=Path)
    return parser
