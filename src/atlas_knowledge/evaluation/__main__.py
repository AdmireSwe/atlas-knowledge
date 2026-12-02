"""Run a matrix or attach independent assessments to an authorized evaluation record."""

import argparse
import json
import os
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from .contracts import Matrix
from .dataset import load_corpus
from .persistence import load_run, save_run
from .report import build_report, markdown_report, review_packet
from .runner import run_matrix
from .runtime import LocalAPI, environment
from .support import RUBRIC, RUBRIC_VERSION, adjudicate


def read_object(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object.")
    return value


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", required=True, type=Path)
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--rate-card", type=Path)
    sub = parser.add_subparsers(dest="action", required=True)
    run = sub.add_parser("run", help="Execute the production pipelines and persist the evidence.")
    run.add_argument("--matrix", type=Path, required=True)
    run.add_argument("--split", choices=("development", "held_out"), required=True)
    run.add_argument("--api", default="http://127.0.0.1:8173")
    run.add_argument("--checkout", type=Path, default=Path.cwd())
    tasks = sub.add_parser("tasks", help="Create a private variant-blind review packet.")
    tasks.add_argument("run_id", type=UUID)
    tasks.add_argument("output", type=Path)
    view = sub.add_parser("report", help="Read a persisted report with current source grants.")
    view.add_argument("run_id", type=UUID)
    view.add_argument("--format", choices=("markdown", "json"), default="markdown")
    review = sub.add_parser("review", help="Save a new immutable result using independent labels.")
    review.add_argument("run_id", type=UUID)
    review.add_argument("--ballot", type=Path, action="append", required=True)
    review.add_argument("--adjudication", type=Path)
    args = parser.parse_args()
    corpus = load_corpus(args.dataset)
    dsn, token = os.environ["ATLAS_DATABASE_URL"], os.environ["ATLAS_EVAL_TOKEN"]
    card = read_object(args.rate_card) if args.rate_card else None
    if args.action == "run":
        matrix = Matrix.model_validate(read_object(args.matrix))
        raw = run_matrix(
            corpus,
            matrix,
            args.split,
            workspace_id=args.workspace,
            dsn=dsn,
            token=token,
            client=LocalAPI(args.api),
            environment=environment(args.checkout),
        )
        labels = {}
    else:
        raw = load_run(dsn, args.workspace, args.run_id, token)
        if args.action == "report":
            if raw["dataset_digest"] != corpus.digest:
                raise ValueError("Select the dataset that belongs to this run.")
            print(
                markdown_report(raw["report"])
                if args.format == "markdown"
                else json.dumps(raw["report"], indent=2, ensure_ascii=False)
            )
            return
        matrix = Matrix.model_validate(raw["matrix"])
        packet = review_packet(raw, corpus)
        if args.action == "tasks":
            fd = os.open(args.output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as file:
                json.dump(
                    {"rubric": RUBRIC, "rubric_version": RUBRIC_VERSION, "tasks": packet},
                    file,
                    ensure_ascii=False,
                )
            return
        ballots = [read_object(path) for path in args.ballot]
        decision = read_object(args.adjudication) if args.adjudication else None
        verdict = adjudicate(packet, ballots, decision)
        raw["reviewed_run_id"] = str(args.run_id)
        raw["run_id"] = str(uuid4())
        raw["review"] = {"ballots": ballots, "adjudication": decision, "outcome": verdict}
        labels = verdict["labels"]
        card = card or raw.get("rate_card")
    raw["rate_card"] = card
    raw["report"] = build_report(raw, corpus, labels, card)
    run_id = save_run(dsn, args.workspace, corpus, matrix, raw["split"], token, raw)
    print(run_id)


if __name__ == "__main__":
    main()
