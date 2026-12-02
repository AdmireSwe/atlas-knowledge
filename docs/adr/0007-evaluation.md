# ADR 0007 · Frozen evaluation evidence and access

**Status** Accepted for M4.

**Context.** Comparisons across embeddings, chunkers and rerankers require the same eligible document bytes, a frozen query pool and consistent model settings. Operators can lose source access during a run. Published scores may also change when a fresh installation assigns different document IDs to equally scoring candidates.

**Decision.** Execute evaluations through the ordinary versioned HTTP routes. Provision a separate collection per chunker in a dedicated workspace. Validate all source digests and recorded candidate, citation, model and representation identities. An exact-source grant limits what can reach inference, even if a document is added concurrently. Hold the selected published documents stable through measurement. Capture failures, retrieval-only follow-up probes, timings and missing usage explicitly.

Store measured evidence and subsequent assessments immutably. Derive a run’s read authorization from the entire evaluated source pool. A blind reviewer receives the claim, question, admitted passages and citations. Keep judgments, disagreements and their provenance separate from the observed pipeline response. Reports can then be recomputed without inference.

**Consequences.** A repeat on the same indexed snapshot retains the IDs that resolve score ties. A fresh publication can legitimately break those ties differently. The public reproduction job restores only its dedicated public snapshot and runs actual models again on a fresh machine. Latencies depend on runtime and hardware. Replaying a model call can also change the generated text. [Measurement conventions](../evaluation/methodology.md)
