# Field Manual, revision 1

This English-language corpus describes fictional workshops, archive desks, and public exhibits. All documents, questions and judgments were authored for ATLAS Knowledge and are distributed under the repository’s [Apache-2.0 licence](../../LICENSE). A Codex AI agent wrote the material and first ballot. A second Codex AI agent independently reviewed relevance. The review involved no human or subject-matter expert.

| Split | Documents | Questions | Document families | Exhaustively judged pairs |
| --- | ---: | ---: | ---: | ---: |
| Development | 12 | 6 | 6 | 72 |
| Held out | 24 | 12 | 12 | 288 |

Each document contains 399–482 Unicode characters. Questions include exact codes, paraphrases, ambiguous terminology, conflicting current notices, technical terms, multi-document requests, and questions whose requested price is absent. Each split includes one unanswerable question. Source families stay within their assigned split.

The second reviewer received only the document text and titles, question records without grades, and the rubric. Initial grades matched on 355 of 360 pairs and on every grade-2 relevance decision. The two agents adjudicated the five differences before any held-out comparison. The review record retains the independent ballots and explains each decision. Both agents used the same project context and a synthetic corpus, which limits generalisation to independent human judgments on real archives. [Review record](review.json) · [Evaluation methodology](../../docs/evaluation/methodology.md)

## Data format and identity

The schema-2 manifest identifies the dataset and revision, licence, provenance, and SHA-256 digests of the exact UTF-8 bytes of the corpus, queries, and review record. The dataset digest is SHA-256 of the entire parsed manifest serialized as UTF-8 JSON with sorted keys, compact separators and literal Unicode. Any change to materials or judgments requires a new revision and updated digests. The original schema-1 reading-room fixture retains its dedicated validation command.

Each document record has a title, split, family, and source text. Each question lists every eligible document in its split exactly once, with relevance grades of 0, 1, or 2. Every grade-2 document has a verbatim excerpt. For questions explicitly asking for multiple facts or conflicting instructions, a source that supplies one requested part is directly relevant. See the [manifest](manifest.json), [corpus](corpus.json), and [queries and judgments](queries.json).
