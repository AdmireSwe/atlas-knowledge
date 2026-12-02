r"""Exercise the actual generator and citation validator on an authored public passage.

To reproduce the Linux x86_64 smoke run, start in a scratch directory with ORAS 1.3+,
curl, unzip and sha256sum. Fetch the Qwen2.5 0.5B Instruct F16 weights (Apache-2.0) from
Docker Hub and the llama.cpp b6800 CPU server from the ggml-org GitHub release:

    weight=f1ad9d1174ce6ab47b584d522634c47e411b75bffdffd9a4e106e21e882392e5
    oras blob fetch --output model.gguf "registry-1.docker.io/ai/qwen2.5@sha256:$weight"
    echo "$weight  model.gguf" | sha256sum --check
    release=https://github.com/ggml-org/llama.cpp/releases/download/b6800
    curl --fail --location "$release/llama-b6800-bin-ubuntu-x64.zip" -o runtime.zip
    archive=1acbf4a98ef27642f09b121def84144dde77b773f1dd6bfd6f131a370c81f7cf
    echo "$archive  runtime.zip" | sha256sum --check
    unzip -q runtime.zip -d runtime
    runtime/build/bin/llama-server -m model.gguf --alias qwen2.5-0.5b-f16-f1ad9d1174ce \
      --host 127.0.0.1 --port 18853 --threads 3 --ctx-size 2048 --parallel 1 --no-webui

Save this operator configuration as profiles.json outside the checkout:

    {"profiles":{"local-smoke":{"kind":"openai-compatible","model":"qwen2.5-0.5b",
     "revision":"qwen2.5-0.5b-f16-f1ad9d1174ce","base_url":"http://127.0.0.1:18853/v1",
     "timeout_seconds":120.0}}}

In another terminal, from the repository root, run:

    export ATLAS_GENERATION_PROFILES_FILE=/absolute/path/to/profiles.json
    uv run --locked python examples/local_generation.py local-smoke

The model download is about 1 GB. Stop the foreground server with Ctrl+C after the run.
"""

import argparse
import hashlib
import json
from dataclasses import asdict
from uuid import UUID

from atlas_knowledge.application.answering import GenerationSettings
from atlas_knowledge.application.citations import parse_answer
from atlas_knowledge.application.grounding import PROMPT_REVISION, build_evidence, build_prompt
from atlas_knowledge.domain.retrieval import Candidate
from atlas_knowledge.infrastructure.generation import get_generator


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", help="Operator-configured generation profile alias.")
    profile = parser.parse_args().profile
    text = "The reading room closes at 18:30."
    # This authored fixture stands in for a retrieved passage. The configured model performs
    # the inference, and the normal citation parser resolves the returned quote to the fixture.
    passage = Candidate(
        workspace_id="public-demo",
        collection_id="procedures",
        source_key="opening-hours",
        document_id=UUID(int=1),
        content_version_id=UUID(int=2),
        revision=1,
        representation_id=UUID(int=3),
        chunk_ordinal=0,
        section_ordinal=0,
        start=0,
        end=len(text),
        page=1,
        text=text,
        metadata={},
        digest=hashlib.sha256(text.encode()).hexdigest(),
        profile_fingerprint=hashlib.sha256(b"authored-public-generation-smoke").hexdigest(),
        score=1.0,
    )
    evidence = build_evidence((passage,), 1, 200)
    system, user = build_prompt("At what time does the reading room close?", evidence)
    generator = get_generator(profile)
    reply = generator.generate(system, user, GenerationSettings(), before_send=lambda: None)
    answer = parse_answer(reply.content, evidence)
    print(
        json.dumps(
            {
                "model": asdict(generator.identity),
                "prompt_revision": PROMPT_REVISION,
                "source_text": text,
                "response": json.loads(reply.content),
                "resolved_citations": [
                    {
                        "evidence_id": citation.evidence_id,
                        "page": passage.page,
                        "start": citation.start,
                        "end": citation.end,
                        "quote": citation.quote,
                    }
                    for claim in answer.claims
                    for citation in claim.citations
                ],
                "usage": asdict(reply.usage),
            },
            indent=2,
        )
    )
    for claim in answer.claims:
        if "18:30" in claim.text and any(
            citation.evidence_id == "E1"
            and citation.candidate == passage
            and citation.quote == text[citation.start : citation.end]
            and "18:30" in citation.quote
            for citation in claim.citations
        ):
            return
    raise SystemExit("The model did not report the closing time with a matching E1 quotation.")


if __name__ == "__main__":
    main()
