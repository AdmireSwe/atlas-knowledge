"""Resolve exact quotations to immutable source spans. Entailment is evaluated separately."""

import json
from typing import Never

from atlas_knowledge.application.answering import (
    Answer,
    Citation,
    Claim,
    Evidence,
    InvalidModelOutput,
)

MAX_CONTENT_BYTES = 64 * 1024
MAX_CLAIMS = 16
MAX_CITATIONS_PER_CLAIM = 8
MAX_CLAIM_CHARS = 2048
MAX_QUOTE_CHARS = 2048


def _object_schema(**properties: object) -> dict[str, object]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


# Keep the wire grammar within the subset shared by OpenAI structured outputs and Ollama.
# The same response also undergoes the semantic and resource checks in parse_answer.
_CITATION_SCHEMA = _object_schema(evidence_id={"type": "string"}, quote={"type": "string"})
_CLAIM_SCHEMA = _object_schema(
    text={"type": "string"}, citations={"type": "array", "items": _CITATION_SCHEMA}
)
OUTPUT_SCHEMA = _object_schema(
    status={"type": "string", "enum": ["answered", "insufficient_evidence"]},
    claims={"type": "array", "items": _CLAIM_SCHEMA},
)


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    fields: dict[str, object] = {}
    for key, value in pairs:
        if key in fields:
            raise InvalidModelOutput("The answer contains duplicate JSON keys.")
        fields[key] = value
    return fields


def _invalid_constant(_: str) -> Never:
    raise InvalidModelOutput("The answer contains a nonstandard JSON constant.")


def _fields(value: object, *keys: str) -> dict[str, object]:
    if not isinstance(value, dict) or value.keys() != set(keys):
        raise InvalidModelOutput("The answer contains missing or unexpected fields.")
    return value


def _text(value: object, maximum: int) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= maximum or not value.strip():
        raise InvalidModelOutput("Claim and citation strings must be nonempty and bounded.")
    if "\x00" in value:
        raise InvalidModelOutput("The answer contains invalid text.")
    try:
        value.encode("utf-8")
    except UnicodeError as error:
        raise InvalidModelOutput("The answer contains invalid Unicode.") from error
    return value


def _evidence_by_id(evidence: tuple[Evidence, ...]) -> dict[str, Evidence]:
    lookup = {}
    chunk_keys = set()
    for ordinal, item in enumerate(evidence, start=1):
        chunk = item.candidate
        if (
            item.evidence_id != f"E{ordinal}"
            or chunk.key in chunk_keys
            or not item.text.strip()
            or not chunk.text.startswith(item.text)
            or chunk.start < 0
            or chunk.end - chunk.start != len(chunk.text)
        ):
            raise InvalidModelOutput("Supplied evidence cannot resolve unambiguous source spans.")
        lookup[item.evidence_id] = item
        chunk_keys.add(chunk.key)
    return lookup


def _citation(raw: object, lookup: dict[str, Evidence]) -> Citation:
    fields = _fields(raw, "evidence_id", "quote")
    evidence_id = fields["evidence_id"]
    if not isinstance(evidence_id, str) or evidence_id not in lookup:
        raise InvalidModelOutput("A citation references an unknown evidence ID.")
    item = lookup[evidence_id]
    quote = _text(fields["quote"], MAX_QUOTE_CHARS)
    start = item.text.find(quote)
    if start < 0 or item.text.find(quote, start + 1) != -1:
        raise InvalidModelOutput("A citation must quote one exact, unambiguous evidence span.")
    absolute_start = item.candidate.start + start
    return Citation(evidence_id, item.candidate, quote, absolute_start, absolute_start + len(quote))


def parse_answer(content: str, evidence: tuple[Evidence, ...]) -> Answer:
    """Parse only the provider protocol and resolve locators using this request's evidence."""
    if not isinstance(content, str) or len(content) > MAX_CONTENT_BYTES:
        raise InvalidModelOutput("The answer exceeds the supported content limit.")
    try:
        if len(content.encode("utf-8")) > MAX_CONTENT_BYTES:
            raise InvalidModelOutput("The answer exceeds the supported content limit.")
        raw = json.loads(
            content, object_pairs_hook=_unique_fields, parse_constant=_invalid_constant
        )
    except (ValueError, RecursionError) as error:
        raise InvalidModelOutput("The answer is not valid UTF-8 JSON.") from error

    fields = _fields(raw, "status", "claims")
    status = fields["status"]
    raw_claims = fields["claims"]
    if not isinstance(raw_claims, list) or len(raw_claims) > MAX_CLAIMS:
        raise InvalidModelOutput("The answer requires a bounded claims array.")
    if status == "insufficient_evidence" and not raw_claims:
        return Answer("insufficient_evidence", ())
    if status != "answered" or not raw_claims:
        raise InvalidModelOutput("The answer status is inconsistent with its claims.")

    lookup = _evidence_by_id(evidence)
    claims = []
    claim_texts = set()
    for raw_claim in raw_claims:
        record = _fields(raw_claim, "text", "citations")
        text = _text(record["text"], MAX_CLAIM_CHARS)
        if text.strip() in claim_texts:
            raise InvalidModelOutput("The answer repeats a claim.")
        claim_texts.add(text.strip())
        references = record["citations"]
        if not isinstance(references, list) or not 1 <= len(references) <= MAX_CITATIONS_PER_CLAIM:
            raise InvalidModelOutput("Each claim requires a bounded, nonempty citations array.")
        citations = tuple(_citation(reference, lookup) for reference in references)
        if len({(c.evidence_id, c.start, c.end) for c in citations}) != len(citations):
            raise InvalidModelOutput("A claim repeats a citation.")
        claims.append(Claim(text, citations))
    return Answer("answered", tuple(claims))
