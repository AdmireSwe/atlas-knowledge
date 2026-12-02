# Retrieval acceptance data

The original Apache-2.0 workshop development corpus contains one passage per document, two queries, exhaustive document labels and evidence excerpts. Run `python scripts/check-evaluation.py tests/fixtures/retrieval/workshop-v1` to verify its manifest and labels. The paraphrase shares no tokens with the relevant passage. The collection is small enough to inspect every candidate.

The fusion oracle fixes each input rank in advance. With k = 2, brake and gear both score 1/3 + 1/4 = 7/12. Map and quilt occur in a single list at rank 3, giving each 1/5. Ascending document IDs break both ties. The second case shortens the stage depths and changes k to 1. Gear receives 1/2 + 1/3 = 5/6, and brake's sole eligible rank contributes 1/2.

The HTTP contract tests use hand-authored vectors so revisions, dimension mismatches and access filters are deterministic. The separate local-model smoke command queries genuine pretrained vectors. Neither fixture estimates retrieval quality on an external workload.

## Running the local model

On Linux with uv, Docker and Compose, download the official model wheel and run the [smoke example](../../../examples/local_retrieval.py) from a checkout. The command creates an isolated database and API on ephemeral loopback ports, ingests all three passages, indexes their embeddings and prints the actual hit IDs, scores and model identity from each search. It removes its database volume when finished.

```sh
wheel=en_core_web_md-3.8.0-py3-none-any.whl
curl --fail --location --output "/tmp/$wheel" \
  "https://github.com/explosion/spacy-models/releases/download/en_core_web_md-3.8.0/$wheel"
uv run --locked --extra local-embeddings python examples/local_retrieval.py "/tmp/$wheel"
```

The example verifies SHA-256 `5e6329fe3fecedb1d1a02c3ea2172ee0fede6cea6e4aefb6a02d832dba78a310`. The wheel identifies Explosion as the publisher and MIT as the model licence. Its source notices identify Explosion Vectors as CC0. The adapter uses the pretrained static vectors and tokenizer. The model wheel and training sources are distributed separately. [Model release](https://github.com/explosion/spacy-models/releases/tag/en_core_web_md-3.8.0)
