# Evaluation protocol

M0 supplies a development fixture and a data-integrity check. M4 owns the evaluation runner and measured comparisons. The [roadmap](../../specs/roadmap.md) defines delivery dependencies.

## Fixture and judgments

Run `python scripts/check-evaluation.py` from the repository root. An optional directory argument selects a different fixture using the same schema. Validation requires only the Python standard library.

The [reading room fixture](../../benchmarks/reading-room-v1/manifest.json) contains original, fictional procedures under Apache-2.0. Schema version 1 uses three UTF-8 JSON objects. The manifest records a dataset ID, positive integer revision, split, licence, provenance and SHA-256 digests of the exact corpus and query file bytes. Document IDs map to titles and source text. Query IDs map to questions and exhaustive document-level judgments. A grade of 2 directly answers the question, 1 provides topical context, and 0 is irrelevant. Each query also maps its grade-2 document IDs to verbatim supporting excerpts. An unanswerable query has no grade-2 documents and uses an empty evidence map. Duplicate IDs, unknown or missing document labels, invalid grades, altered bytes and excerpts absent from the source fail validation.

The fixture exercises tooling. Its three answerable questions cannot support quality or performance claims. For release comparisons, freeze a larger, licensed dataset with query/document IDs, document versions, page references where available, and separate development and held-out splits. Group source families and paraphrases into the same split. Have two reviewers label the test queries against a documented relevance pool, adjudicate disagreements and record the judgment version and pool coverage. Keep the synthetic fixture available for CI. Restrict any private evaluation inputs and result traces to their authorised workspace.

## Retrieval comparisons

Run keyword-only, semantic-only, hybrid with reciprocal rank fusion, and hybrid followed by cross-encoder reranking on identical eligible documents and queries. Compare embedding models and chunking configurations separately, rebuilding the index for each representation. Tune on the development split. Freeze strategy parameters, cutoffs, corpus, test queries and judgments before testing.

Map each returned chunk to its source document version. Keep the first occurrence of each document in ranked order, then score the first K distinct documents. Resolve score ties by stable document and chunk IDs. Define K before the run. For each query, use grade 2 as binary relevance and all three grades for nDCG.

| Metric | Per-query computation |
| --- | --- |
| Recall@K | Number of relevant documents in the top K divided by all relevant eligible documents. |
| Precision@K | Number of relevant documents in the top K divided by K. Missing ranks contribute zero. |
| Mean reciprocal rank (MRR) | Average across queries of the reciprocal of the first relevant rank, with zero for a miss. Use the complete eligible ranking for MRR. Label a truncated run MRR@K. |
| nDCG@K | Sum `(2^grade − 1) / log2(rank + 1)` through K, using one-based ranks, divided by the gain of the ideal ordering at K. |

Report query-level values and unweighted macro means over the same answerable queries for every variant. Tabulate unanswerable cases separately and evaluate abstention on them. For pooled judgments, publish the unjudged rate and policy alongside scores. Run workspace and ACL isolation cases as pass/fail checks. A leaked result fails the run even when its relevance score is high.

## Answers and execution measurements

Use the same generator, prompt revision and decoding settings when comparing retrievers. Preserve the answer, retrieved IDs and cited document versions and pages for each case. With a recorded rubric, blind reviewers to the variant, split answers into factual claims and label support from the supplied context. Groundedness is the fraction of factual claims fully supported. Citation correctness is the fraction of claim–citation pairs whose referenced document, version and page (if available) support the linked claim. Also report the fraction of factual claims with a supporting citation, answer coverage on answerable queries and correct abstentions on unanswerable queries. Record undefined denominators as unavailable with their counts. Adjudicate disagreements and preserve the labels.

Time retrieval (including reranking) and generation individually with a monotonic clock, plus end-to-end wall time. Report sample counts, p50 and p95, timeouts and errors. Fix concurrency, repetitions and warm-up policy and distinguish cold and warm runs. Record embedding, input, cached and generated token counts as available from the provider. Identify estimated counts with the tokenizer revision. Calculate estimated cost from the recorded counts and a dated rate card with currency and units. Missing usage or price is unknown. Report indexing cost separately from per-query cost.

A server or transport failure can obscure a completed generation call. Count possible dispatches with unobserved usage as unknown in the token and cost totals. Retain the known subtotal and its sample count. Exclude generation from the denominator only when the execution evidence establishes that it was skipped. A retrieval probe after a failed answer has its own timings and usage.

For each run, archive the manifest digests, commit, dependency locks, model IDs/revisions, index profile, ANN and full-text settings, candidate depths, fusion constant, reranker depth, prompts and seeds where supported. Record hardware, provider/runtime versions, execution order, cache state and the exact command. Keep per-query rankings, labels, errors and timings alongside aggregates so others can recompute them. Report comparisons only from recorded runs and identify provider nondeterminism when exact replay is unavailable.
