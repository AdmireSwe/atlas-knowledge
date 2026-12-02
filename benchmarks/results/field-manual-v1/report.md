# Field Manual retrieval and answer benchmark

**2 December 2026.** On 11 answerable questions over 24 held-out documents, MiniLM retrieved every directly relevant document in its top three and scored 0.978 nDCG@3. Static vectors scored 0.675, as did their hybrid with PostgreSQL full-text search. TinyBERT reranking raised the hybrid score to 0.794. Only 6 of the 12 MiniLM answers had a citation that supported the claim. [Machine-readable report](summary.json) · [Cold-trial evidence](evidence.json.gz) · [Restored-trial evidence](reproduction.json.gz) · [Blind ballots and adjudication](blind-review.json)

## Which documents did each method retrieve?

Each variant received the same 12 questions. The table gives unweighted means over the 11 answerable questions. A grade of 2 counts as relevant for recall, precision and truncated reciprocal rank. nDCG also credits grade-1 context. The first three distinct source documents in each recorded list of up to eight chunks were scored. Only 15 document–question pairs had grade 2, so retrieving them all gives a mean Precision@3 of 15/33. [Frozen judgments](../../field-manual-v1/queries.json) · [Metric definitions](../../../docs/evaluation/methodology.md)

| Retrieval and chunking | Recall@3 | Precision@3 | MRR@3 | nDCG@3 |
| --- | ---: | ---: | ---: | ---: |
| Keyword, fixed 400 | 0.000 | 0.000 | 0.000 | 0.000 |
| Static vectors, fixed 400 | 0.727 | 0.333 | 0.636 | 0.675 |
| Hybrid with static vectors, fixed 400 | 0.727 | 0.333 | 0.636 | 0.675 |
| Hybrid with static vectors and TinyBERT, fixed 400 | 0.818 | 0.364 | 0.773 | 0.794 |
| MiniLM, fixed 400 | 1.000 | 0.455 | 0.955 | 0.978 |
| Hybrid with static vectors, word-aware 180 | 0.727 | 0.333 | 0.561 | 0.620 |

PostgreSQL’s `simple` configuration and `plainto_tsquery` required all query terms to match within a chunk. No chunk matched any complete question, including the dispatch-docket question containing the exact code QUAY-72. With no lexical candidates, reciprocal rank fusion preserved the static-vector ordering. Changing from fixed 400-character chunks with 40 characters of overlap to word-aware 180-character chunks with 20 characters of overlap lowered nDCG@3 while preserving mean recall.

A separate check on the two development questions marked *exact keyword* isolated the effect of query wording. Both complete questions returned no hits. Searching for the literal terms `AZ-14` and `Woad` ranked the relevant document first in each case. This diagnostic ran after the study and used only the development split. [Development query evidence](lexical-development.json)

For the definition of *selvedge* (h10), TinyBERT promoted the weaving glossary to first place from outside the static hybrid’s top three. For the travelling quilt (h11), MiniLM ranked the departure and arrival records first and second. TinyBERT’s top three contained neither. The resulting MiniLM answer mentioned only the departure seal. This case shows why retrieval and claim support alone cannot establish that an answer covers every requested fact. [Query-level outcomes and reviewed claims](evidence.json.gz)

## Which answers could be supported?

Each answered request produced one claim and one citation. In this study, citation correctness therefore has the same numerator and denominator as supporting-citation coverage. “Answered” counts an answer returned on an answerable question. Errors remain in that denominator. A dash means no claims were emitted.

| Method | Answered / 11 answerable | Correct abstention / 1 unanswerable | Supported claims | Supporting citations | HTTP errors / 12 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Keyword | 0/11 | 1/1 | — | — | 0/12 |
| Static vectors | 9/11 | 0/1 | 7/10 | 4/10 | 2/12 |
| Hybrid, static | 9/11 | 0/1 | 7/10 | 4/10 | 2/12 |
| Hybrid, static and TinyBERT | 11/11 | 0/1 | 11/12 | 8/12 | 0/12 |
| MiniLM | 11/11 | 0/1 | 10/12 | 6/12 | 0/12 |
| Hybrid, short chunks | 10/11 | 0/1 | 7/11 | 3/11 | 1/12 |

Across 72 attempts, 55 returned claims, 12 abstained and five failed the production answer validator with HTTP 502 (`invalid_model_output`), a 6.9% error rate. None timed out. The static semantic and static hybrid variants each failed on h01 (dispatch docket) and h03 (two meanings of “spine”). The short-chunk hybrid failed on h05 (reel alignment). Separate retrieval probes supplied rankings for those five attempts. All 55 citations resolved to the exact recorded passage and span. The reviewers judged 42/55 claims supported, 12/55 unsupported and 1/55 contradicted. Only 25/55 linked quotations supported their claim. All five vector-based variants returned an answer to the unanswerable fare question (h12). MiniLM’s answer referred to the current operator’s separate travel information. Its citation described a display of historic tickets.

The 55 claim-and-citation occurrences produced 42 unique blinded dossiers. Two Codex AI reviewers independently assessed all 42 using `atlas-support-v1`. Each repeated occurrence contributed its dossier’s label to the totals. The reviewers agreed on 41/42 claim labels and 41/42 citation labels. A third AI reviewer adjudicated the one disagreement. All three reviewers used the GPT-6 model family. Their interpretations may share biases. Exact serving revisions were unavailable, and no human verified the labels. [Standalone rubric, ballots, rationales and adjudication](blind-review.json)

## How long did it take?

Times are p50 / p95 milliseconds for the primary trial. Each row covers 12 end-to-end attempts. Retrieval includes reranking when used. Generation timing includes attempts that reached the model and failed output validation. With no lexical hits, the keyword variant abstained before running generation.

| Method | Retrieval incl. reranking (ms) | Generation (ms) | End to end (ms) |
| --- | ---: | ---: | ---: |
| Keyword | 11 / 13 | — | 13 / 16 |
| Static vectors | 18 / 18 | 2,764 / 4,324 | 2,785 / 4,343 |
| Hybrid, static | 23 / 24 | 2,523 / 3,493 | 2,550 / 3,519 |
| Hybrid, static and TinyBERT | 238 / 239 | 2,537 / 3,424 | 2,781 / 3,666 |
| MiniLM | 21 / 26 | 2,135 / 3,051 | 2,161 / 3,076 |
| Hybrid, short chunks | 24 / 25 | 2,088 / 2,464 | 2,115 / 2,491 |

The 60 generation calls reported 28,771 input tokens and 3,931 output tokens. Cached-input and embedding token counts were unavailable in this primary capture. The dated rate card has no matching tariff for these local CPU models, so both indexing and per-query monetary costs are unknown. The initial 48 document ingestions and 72 embedding builds used 8.38 seconds of measured request time in total. The restored trial reused all 120 index operations and used 4.22 seconds for them. Model downloads and database startup fall outside those timings. [Pricing source](../../rate-cards/openai-2025-04-14.json) · [Repeat observations](reproduction.json.gz)

## What can be reproduced?

The corpus and matrix were frozen before execution. Field Manual is original, Apache-2.0 fictional English material with disjoint development and held-out source families. The two AI relevance reviewers initially agreed on 355/360 document–query grades, including every grade-2 decision. The held-out pool supplied 288 exhaustive grades. The full synthetic dataset contains 36 short documents and 18 questions. Its held-out subset includes just one unanswerable case, which limits conclusions about abstention and other archives. [Corpus provenance](../../field-manual-v1/README.md) · [Frozen matrix](../../field-manual-v1/matrix.json) · [Study protocol](../../field-manual-v1/protocol.json)

The study ran the production API on Linux with four logical AMD EPYC CPUs, Python 3.12.16, PostgreSQL 17.10 and pgvector 0.8.2. Embeddings used spaCy `en_core_web_md` static vectors (300 dimensions) and the pinned quantized `all-MiniLM-L6-v2` encoder (384). The cross-encoder was `ms-marco-TinyBERT-L-2-v2`. Every variant used the same Qwen2.5 0.5B Instruct F16 generation profile, llama.cpp b6800, prompt `atlas-grounded-v3`, temperature zero and a 200-token output ceiling. Each trial made a single sequential pass in fixed order with zero warm-up queries and no cache flush. The answer results apply to this small CPU-served generator and decoding budget. Latency reflects this host and execution order. Twelve attempts per method cannot establish production tail latency. [Measured code revision](https://github.com/AdmireSwe/atlas-knowledge/commit/9d9f35b35b3f9a64037002a2302f69386281f459)

A second hosted runner restored the same public index and executed all 72 cells independently. Ordered rankings, scores, outcome codes, generated claims and citations matched for all 72. The review CLI at revision c57ab16 attached the independent assessments, persisted two new immutable records and read them back. Each archive retains its original run ID in `reviewed_run_id` and the timings measured at 9d9f35b. A later run also exercised embedding-usage accounting against the frozen index. To rerun or audit from the saved evidence, follow the evaluation guide. [Reproduction commands](../../../docs/evaluation/running.md) · [Primary and repeat workflow](https://github.com/AdmireSwe/atlas-knowledge/actions/runs/46876245128) · [Review code revision](https://github.com/AdmireSwe/atlas-knowledge/commit/c57ab16f66734fdb52db0df1317531bd91e9c5f1) · [Accounting verification workflow](https://github.com/AdmireSwe/atlas-knowledge/actions/runs/46877357760)
