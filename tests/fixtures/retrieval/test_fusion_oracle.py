"""Check the public ranker against fixed, independently derived fractions."""

import json
import subprocess
import sys
from fractions import Fraction
from pathlib import Path
from uuid import UUID

import pytest

from atlas_knowledge.domain.fusion import rank_candidates
from atlas_knowledge.domain.retrieval import Candidate, SearchSettings


def test_rank_fusion_matches_hand_worked_cases() -> None:
    data = json.loads(Path(__file__).with_name("fusion.json").read_text(encoding="utf-8"))
    candidates = {
        label: Candidate(
            workspace_id="w",
            collection_id="c",
            source_key=label,
            document_id=UUID(int=ordinal),
            content_version_id=UUID(int=ordinal + 10),
            revision=1,
            representation_id=UUID(int=ordinal + 20),
            chunk_ordinal=0,
            section_ordinal=0,
            start=0,
            end=len(label),
            page=None,
            text=label,
            metadata={},
            digest="f" * 64,
            profile_fingerprint="e" * 64,
            score=1.0,
        )
        for label, ordinal in data["document_ordinals"].items()
    }
    lexical = [candidates[label] for label in data["lexical"]]
    semantic = [candidates[label] for label in data["semantic"]]
    for case in data["cases"]:
        settings = SearchSettings(
            "hybrid", case["limit"], case["lexical_depth"], case["semantic_depth"], case["k"]
        )
        actual = rank_candidates(settings, lexical, semantic)
        assert len(actual) == len(case["expected"])
        for hit, (key, fraction, lex, sem) in zip(actual, case["expected"], strict=True):
            assert hit.candidate.source_key == key
            assert hit.score == pytest.approx(float(Fraction(fraction)), rel=1e-14)
            assert (hit.lexical_rank, hit.semantic_rank) == (lex, sem)


def test_workshop_fixture_checksums_and_judgments() -> None:
    fixtures = Path(__file__).parent
    validator = fixtures.parents[2] / "scripts" / "check-evaluation.py"
    subprocess.run([sys.executable, validator, fixtures / "workshop-v1"], check=True)
