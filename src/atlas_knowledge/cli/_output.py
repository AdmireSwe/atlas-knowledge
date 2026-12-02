"""Render authorized responses, escaping terminal control characters in untrusted text."""

import json
import unicodedata
from typing import Any


def _safe(value: object) -> str:
    return "".join(
        ascii(char)[1:-1] if unicodedata.category(char).startswith("C") else char
        for char in str(value)
    )


def human(command: str, data: dict[str, Any] | list[dict[str, Any]], action: str | None) -> str:
    if isinstance(data, list):
        return (
            "\n".join(f"{_safe(row['id'])}  {_safe(row['name'])}" for row in data) or "No entries."
        )
    if command == "auth":
        return "Credential saved. Run atlas session to check access."
    if command == "session":
        return "\n".join(
            [f"Principal  {_safe(data['principal'])}", f"Role       {_safe(data['role'])}"]
            + [f"Workspace  {_safe(w['id'])}  {_safe(w['name'])}" for w in data["workspaces"]]
        )
    if command in {"documents", "revisions"} or (command == "evaluations" and action == "list"):
        entries = data.get("runs", data.get(command, []))
        lines = []
        for row in entries:
            if command == "evaluations":
                lines.append(
                    f"{_safe(row['run_id'])}  {_safe(row['split'])}  {_safe(row['status'])}"
                )
            else:
                lines.append(
                    f"{_safe(row['source_key'])}  revision {_safe(row['revision'])}"
                    f"  {_safe(row['media_type'])}"
                )
        if data.get("next_cursor"):
            lines.append("Next cursor  " + _safe(data["next_cursor"]))
        return "\n".join(lines) or "No entries."
    if command in {"ingest", "document", "index"}:
        lines = [
            f"{_safe(data['workspace_id'])}/{_safe(data['collection_id'])}/"
            f"{_safe(data['source_key'])}  revision {_safe(data['revision'])}"
        ]
        if command == "document":
            lines.extend(_safe(item["text"]) for item in data["sections"])
        elif command == "ingest":
            lines.append("SHA-256  " + _safe(data["digest"]))
        else:
            lines.append(f"Chunks  {_safe(data['chunk_count'])}  Reused  {_safe(data['reused'])}")
        return "\n".join(lines)
    if command in {"search", "rerank"}:
        rows = data["hits"] if command == "search" else data["reranked"]
        return (
            "\n".join(
                f"{_safe(row['rank'])}. {_safe(row['source_key'])}  "
                f"revision {_safe(row['revision'])}"
                f"  chunk {_safe(row['chunk_ordinal'])}  score {_safe(row['score'])}"
                + ("\n   " + _safe(row["text"]) if "text" in row else "")
                for row in rows
            )
            or "No matching evidence."
        )
    if command == "ask":
        lines = [_safe(data["status"])]
        for index, claim in enumerate(data["claims"], start=1):
            lines.append(f"{index}. {_safe(claim['text'])}")
            for n, cite in enumerate(claim["citations"], start=1):
                lines.append(
                    f"   [{index}.{n}] {_safe(cite['source_key'])}  "
                    f"revision {_safe(cite['revision'])}  {_safe(cite['quote'])}"
                )
        return "\n".join(lines)
    if command == "citation":
        cite = data["citation"]
        return (
            f"{_safe(cite['source_key'])}  revision {_safe(cite['revision'])}"
            f"  offsets {_safe(cite['start'])}–{_safe(cite['end'])}\n{_safe(data['quote'])}"
        )
    if command == "evaluations":
        report = data["report"]
        lines = [
            f"Run  {_safe(data['run_id'])}",
            f"Dataset  {_safe(data['dataset_id'])}  Split  {_safe(data['split'])}",
            f"Status  {_safe(data['status'])}  Query observations  {len(data['observations'])}",
        ]
        for name, result in report.get("variants", {}).items():
            metrics = result.get("retrieval", {})
            lines.append(
                f"{_safe(name)}  Recall@{_safe(report.get('k'))} "
                f"{_safe(metrics.get('recall_at_k'))}  "
                f"nDCG@{_safe(report.get('k'))} {_safe(metrics.get('ndcg_at_k'))}"
            )
        return "\n".join(lines)
    # Settings include dynamic operator aliases and bounded numeric defaults.
    return json.dumps(data, ensure_ascii=True, indent=2, allow_nan=False)
