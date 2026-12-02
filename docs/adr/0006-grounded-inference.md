# ADR 0006 · Bounded inference and citation resolution

**Status** Accepted for M3.

**Context.** Reranking, model connection setup and generation can outlive a publication or grant change. A provider can return plausible claims, invented locators, or an exact quotation that fails to support its claim.

**Decision.** Retrieve through the existing access policy. Keep the immutable candidates for the duration of a request and recheck all sources that could be disclosed by the original ranking, evidence or answer. Repeat checks at model boundaries and immediately before the generation transport sends its body. A denied grant fails the request. An in-flight content update leaves citations anchored to the publication that supplied their text.

Run the pinned local pair classifier in a bounded Linux worker. It receives the question and a finite prefix of authorized passage texts. For generation, send only a fixed system instruction and a JSON data message containing the question, assigned evidence IDs and admitted passage prefixes. Only operator-defined endpoints receive this data. Use schema-constrained completions, strict parsing and independent server-side range validation. Neither the prompt nor a source document provides tools.

**Consequences.** A verified citation establishes the source and location of its literal quotation. Support for the associated claim remains unassessed. The server can abstain immediately when there is no admissible evidence, and a generator can abstain when its evidence is insufficient or contradictory. A timeout, malformed output or unavailable model is a distinct error. The operator controls model weights behind an OpenAI-compatible deployment ID and the stability of an Ollama tag. Revocation affects further disclosure, including return of the result, and cannot retract data already sent.

The response carries the inputs needed to compare configurations in M4. Application stage durations use a monotonic clock and exclude HTTP serialization. Token counts are provider-reported when available. Model inference results, human support labels and benchmark aggregation have separate provenance. [Evaluation methodology](../evaluation/methodology.md)
