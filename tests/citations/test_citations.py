"""Model citations can identify only an exact span of the evidence actually supplied."""

import json
from dataclasses import replace
from uuid import UUID

import pytest

from atlas_knowledge.application.answering import Answer, Evidence, InvalidModelOutput
from atlas_knowledge.application.citations import (
    MAX_CITATIONS_PER_CLAIM,
    MAX_CLAIM_CHARS,
    MAX_CLAIMS,
    MAX_CONTENT_BYTES,
    MAX_QUOTE_CHARS,
    OUTPUT_SCHEMA,
    parse_answer,
)
from atlas_knowledge.domain.retrieval import Candidate

PREFIX = "🔬 A\u030a is four units.\nβ is stable."
FULL = PREFIX + " Appendix withheld from generation."


def source(number: int = 1, text: str = FULL, prefix: str = PREFIX) -> Evidence:
    chunk = Candidate(
        workspace_id="collection-auditor",
        collection_id="reports",
        source_key="note",
        document_id=UUID(int=number),
        content_version_id=UUID(int=10 + number),
        revision=7,
        representation_id=UUID(int=20 + number),
        chunk_ordinal=number,
        section_ordinal=3,
        start=23,
        end=23 + len(text),
        page=9,
        text=text,
        metadata={"section": "Results"},
        digest="a" * 64,
        profile_fingerprint="b" * 64,
        score=0.1,
    )
    return Evidence(f"E{number}", chunk, prefix)


def claim(text: object = "A description.", references: object = None) -> dict[str, object]:
    return {
        "text": text,
        "citations": [{"evidence_id": "E1", "quote": "β is stable."}]
        if references is None
        else references,
    }


def content(*claims: object) -> str:
    return json.dumps({"status": "answered", "claims": claims})


def test_unicode_provenance_is_resolved_from_the_exact_publication() -> None:
    first = source()
    other = source(2, text="Different notes.", prefix="Different notes.")
    quote = "A\u030a is four units.\nβ"
    answer = parse_answer(
        content(
            claim(
                "Four units were recorded.",
                [
                    {"evidence_id": "E1", "quote": quote},
                    {"evidence_id": "E2", "quote": "Different"},
                ],
            )
        ),
        (first, other),
    )
    assert answer.status == "answered"
    citation, second = answer.claims[0].citations
    assert citation.candidate is first.candidate and second.candidate is other.candidate
    assert citation.candidate.page == 9
    assert citation.candidate.revision == 7
    assert citation.candidate.content_version_id == UUID(int=11)
    assert (citation.start, citation.end) == (25, 25 + len(quote))
    assert citation.quote == first.candidate.text[citation.start - 23 : citation.end - 23]
    assert (second.start, second.end) == (23, 32)


def test_absent_page_and_literal_whitespace_are_preserved() -> None:
    src = source()
    src = replace(src, candidate=replace(src.candidate, page=None))
    quote = " units.\n"
    answer = parse_answer(
        content(claim(references=[{"evidence_id": "E1", "quote": quote}])), (src,)
    )
    citation = answer.claims[0].citations[0]
    assert citation.quote == quote
    assert citation.candidate.page is None


def test_abstention_has_no_unverified_content() -> None:
    reply = '{"status":"insufficient_evidence","claims":[]}'
    assert parse_answer(reply, ()) == Answer("insufficient_evidence", ())
    assert parse_answer(reply, (source(),)) == Answer("insufficient_evidence", ())


@pytest.mark.parametrize(
    "invalid",
    [
        "null",
        "[]",
        "true",
        "",
        "{}",
        "prefix {}",
        '{"status":"answered","claims":[]}',
        '{"status":"uncertain","claims":[]}',
        '{"status":"insufficient_evidence","claims":null}',
        '{"status":"insufficient_evidence","claims":[{}]}',
        '{"status":"insufficient_evidence","claims":[],"answer":"free text"}',
        '{"status":"answered","claims":[],"claims":[]}',
        '{"status":"answered","claims":[{"text":"x","text":"y","citations":[]}]}',
        '{"status":"answered","claims":[{"text":"x","citations":[{"evidence_id":"E1","quote":"a","quote":"b"}]}]}',
        '{"status":"answered","claims":NaN}',
        '{"status":"insufficient_evidence","claims":[]} trailing',
        content({"text": "Uncited."}),
        content(claim(references=[])),
        content(claim(" \t ")),
        content(claim(False)),
        content(claim(references=[{"quote": "β"}])),
        content(claim(references=[{"evidence_id": "E1", "quote": "β", "page": 99}])),
        content(claim(references=[{"evidence_id": "E1", "quote": "β", "start": 0}])),
        content(claim(references=[{"evidence_id": "E1", "quote": "β", "version_id": "forged"}])),
        content(claim(references=[{"evidence_id": "E999", "quote": "β"}])),
        content(claim(references=[{"evidence_id": 1, "quote": "β"}])),
        content(claim(references=[{"evidence_id": "E01", "quote": "β"}])),
        content(claim(references=[{"evidence_id": "E1", "quote": ""}])),
        content(claim(references=[{"evidence_id": "E1", "quote": " "}])),
        content(claim(references=[{"evidence_id": "E1", "quote": "Å is four units."}])),
        content(claim(references=[{"evidence_id": "E1", "quote": "Appendix withheld"}])),
        content(claim(references=[{"evidence_id": "E1", "quote": "stable. Appendix"}])),
        content(claim(references=[{"evidence_id": "E1", "quote": "fabricated passage"}])),
        content(claim(references=[{"evidence_id": "E1", "quote": "β"}] * 2)),
        content(claim("A description."), claim("A description. ")),
        content(claim("\ud800")),
        content(claim("abc\x00def")),
    ],
)
def test_bad_structure_and_unsupported_references_fail(invalid: str) -> None:
    with pytest.raises(InvalidModelOutput):
        parse_answer(invalid, (source(),))


def test_context_with_only_prefix_cannot_quote_beyond_it() -> None:
    # Each source contains the same exact phrase; E2 resolves only to the second source.
    first, second = source(), source(2, text=FULL, prefix="🔬")
    response = content(claim(references=[{"evidence_id": "E2", "quote": "β is stable."}]))
    with pytest.raises(InvalidModelOutput):
        parse_answer(response, (first, second))


def test_overlapping_occurrences_are_ambiguous() -> None:
    passage = "aaaa"
    with pytest.raises(InvalidModelOutput):
        parse_answer(
            content(claim(references=[{"evidence_id": "E1", "quote": "aaa"}])),
            (source(text=passage, prefix=passage),),
        )


def test_evidence_map_must_reflect_server_offsets_and_prefixes() -> None:
    src = source()
    invalid = (
        (replace(src, evidence_id="E2"),),
        (src, replace(src, evidence_id="E2")),
        (src, replace(source(2), evidence_id="E1")),
        (replace(src, text=FULL[2:]),),
        (replace(src, candidate=replace(src.candidate, start=-1)),),
        (replace(src, candidate=replace(src.candidate, end=999)),),
    )
    for evidence in invalid:
        with pytest.raises(InvalidModelOutput):
            parse_answer(content(claim()), evidence)


def test_resource_limits_apply_to_utf8_and_decoded_values() -> None:
    oversized = (
        " " * (1 + MAX_CONTENT_BYTES),
        "文" * (MAX_CONTENT_BYTES // 3 + 1),
        "[" * 10000 + "]" * 10000,
        content(*(claim(str(i)) for i in range(MAX_CLAIMS + 1))),
        content(claim("a" * (MAX_CLAIM_CHARS + 1))),
        content(claim(references=[{"evidence_id": "E1", "quote": "a" * (MAX_QUOTE_CHARS + 1)}])),
        content(claim(references=[{}] * (1 + MAX_CITATIONS_PER_CLAIM))),
    )
    for raw in oversized:
        with pytest.raises(InvalidModelOutput):
            parse_answer(raw, (source(),))


def test_same_citation_may_support_distinct_claims() -> None:
    raw = content(claim("The note mentions beta."), claim("Beta is described as stable."))
    answer = parse_answer(raw, (source(),))
    assert len(answer.claims) == 2
    assert answer.claims[0].citations == answer.claims[1].citations


def test_wire_schema_allows_only_required_fields_in_every_object() -> None:
    def inspect(node: object) -> None:
        assert isinstance(node, dict)
        if node["type"] == "object":
            properties = node["properties"]
            assert node["additionalProperties"] is False
            assert set(node["required"]) == set(properties)
            for value in properties.values():
                inspect(value)
        elif node["type"] == "array":
            inspect(node["items"])
        else:
            assert node["type"] == "string"

    inspect(OUTPUT_SCHEMA)
