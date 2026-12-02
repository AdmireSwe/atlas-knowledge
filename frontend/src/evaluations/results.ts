export type MetricAmount = number | null;
export type Fraction = {
  numerator: number;
  denominator: number;
  unknown: number;
  value: MetricAmount;
};
type Count = {
  known_sum: number | string | null;
  known: number;
  unknown: number;
  total: number | string | null;
};
type Timing = { n: number; p50: MetricAmount; p95: MetricAmount };
type Execution = {
  attempts: number;
  successes: number;
  errors: number;
  timeouts: number;
  currency: string | null;
  latency_ms: Record<string, Timing>;
  tokens: Record<string, Count>;
  total_cost: Count;
};
export type RetrievalMetric =
  | "ndcg_at_k"
  | "recall_at_k"
  | "precision_at_k"
  | "mrr_at_k";
type AnswerMetric =
  | "groundedness"
  | "citation_correctness"
  | "supporting_citation_coverage"
  | "answer_coverage"
  | "correct_abstention";
export type Metric = RetrievalMetric | AnswerMetric | "wall_p95";
type AnswerQuality = Record<AnswerMetric, Fraction>;
export type VariantResult = {
  retrieval: Record<RetrievalMetric, MetricAmount>;
  retrieval_queries_measured: number;
  answerable_queries: number;
  answer: AnswerQuality;
  execution: { query: Execution };
};
type Environment = {
  code_revision?: string;
  cpu?: string;
  python?: string;
  trial?: string;
};
type Models = Record<
  string,
  Record<string, { provider: string; model: string; revision: string }>
>;
export type BenchmarkSummary = {
  dataset: string;
  dataset_revision: number;
  dataset_digest: string;
  matrix_digest: string;
  effective_configuration_digest: string;
  split: string;
  cutoff: number;
  attempts: number;
  variants: Record<string, VariantResult>;
  environment: Environment;
  models?: Models;
  indexing: Execution & { reused: number };
  factual_support_review: {
    rubric: string;
    agreement: { matched_claims: number; paired_claims: number };
    unresolved: number;
  };
  benchmark_url: string;
};
export type RunListEntry = {
  run_id: string;
  dataset_id: string;
  split: string;
  started_at: string;
  status: string;
  reviewed_run_id: string | null;
};
export type QueryResult = {
  query_id: string;
  variant: string;
  question: string;
  answerable: boolean;
  ranked_sources: string[] | null;
  retrieval: Record<RetrievalMetric, MetricAmount> | null;
  answer_status: string;
  error_code: string | null;
  retrieval_source: string | null;
};
export type RunRecord = RunListEntry & {
  workspace_id: string;
  dataset_revision: number;
  dataset_digest: string;
  config_digest: string;
  matrix_digest: string;
  environment: Environment;
  models?: Models;
  report?: {
    dataset_digest: string;
    matrix_digest: string;
    config_digest: string;
    k: number;
    split: string;
    variants: Record<string, VariantResult>;
    queries: QueryResult[];
    indexing: Execution & { reused: number };
  };
};
export type Trial = {
  label: string;
  dataset: string;
  datasetRevision: number;
  datasetDigest: string;
  matrixDigest: string;
  configDigest: string;
  split: string;
  k: number;
  attempts: number;
  variants: Record<string, VariantResult>;
  environment: Environment;
  models?: Models;
  indexing: Execution & { reused: number };
  queries: QueryResult[] | null;
  runId?: string;
  originalRunId?: string;
};
const publicVariants: Record<string, string> = {
  lexical: "Keyword",
  "semantic-static": "Static vectors",
  "hybrid-static": "Hybrid · static",
  "reranked-static": "Hybrid + TinyBERT",
  "semantic-minilm": "MiniLM",
  "hybrid-short": "Hybrid · short chunks",
};
export function variantName(key: string): string {
  return publicVariants[key] ?? key;
}
export function benchmarkRows(summary: Pick<BenchmarkSummary, "variants">) {
  return Object.entries(summary.variants)
    .map(([id, result]) => ({ id, label: variantName(id), result }))
    .sort(
      (a, b) =>
        (b.result.retrieval.ndcg_at_k ?? -1) -
          (a.result.retrieval.ndcg_at_k ?? -1) ||
        a.label.localeCompare(b.label),
    );
}
export function publicTrial(summary: BenchmarkSummary): Trial {
  return {
    label: "Field Manual",
    dataset: summary.dataset,
    datasetRevision: summary.dataset_revision,
    datasetDigest: summary.dataset_digest,
    matrixDigest: summary.matrix_digest,
    configDigest: summary.effective_configuration_digest,
    split: summary.split,
    k: summary.cutoff,
    attempts: summary.attempts,
    variants: summary.variants,
    environment: summary.environment,
    models: summary.models,
    indexing: summary.indexing,
    queries: null,
  };
}
export function privateTrial(record: RunRecord): Trial | null {
  const report = record.report;
  if (!report) return null;
  return {
    label: record.dataset_id,
    dataset: record.dataset_id,
    datasetRevision: record.dataset_revision,
    datasetDigest: report.dataset_digest,
    matrixDigest: report.matrix_digest,
    configDigest: report.config_digest,
    split: report.split,
    k: report.k,
    attempts: report.queries.length,
    variants: report.variants,
    environment: record.environment,
    models: record.models,
    indexing: report.indexing,
    queries: report.queries,
    runId: record.run_id,
    originalRunId: record.reviewed_run_id ?? record.run_id,
  };
}
export function comparisonIssue(first: Trial, second: Trial): string | null {
  if (first.originalRunId && first.originalRunId === second.originalRunId)
    return "These records describe the same execution.";
  if (first.datasetDigest !== second.datasetDigest)
    return "The runs use different frozen datasets or judgments.";
  if (first.split !== second.split)
    return "The runs use different evaluation splits.";
  if (first.k !== second.k) return "The retrieval cutoffs differ.";
  const questions = (trial: Trial) =>
    [...new Set(trial.queries?.map((q) => q.query_id))].sort();
  const a = questions(first),
    b = questions(second);
  if (!a.length || a.length !== b.length || a.some((q, i) => q !== b[i]))
    return "The evaluated question sets differ or are unavailable.";
  return null;
}
export const retrievalMetrics: RetrievalMetric[] = [
  "ndcg_at_k",
  "recall_at_k",
  "precision_at_k",
  "mrr_at_k",
];
export const answerMetrics: AnswerMetric[] = [
  "groundedness",
  "citation_correctness",
  "supporting_citation_coverage",
  "answer_coverage",
  "correct_abstention",
];
export function metricName(metric: Metric, k: number): string {
  const names: Record<Metric, string> = {
    ndcg_at_k: `nDCG@${k}`,
    recall_at_k: `Recall@${k}`,
    precision_at_k: `Precision@${k}`,
    mrr_at_k: `MRR@${k}`,
    groundedness: "Grounded claims",
    citation_correctness: "Citation correctness",
    supporting_citation_coverage: "Supporting citation coverage",
    answer_coverage: "Answer coverage",
    correct_abstention: "Correct abstention",
    wall_p95: "End-to-end p95",
  };
  return names[metric];
}
export function metricValue(
  row: VariantResult | undefined,
  metric: Metric,
): MetricAmount {
  if (!row) return null;
  if (metric === "wall_p95")
    return row.execution.query.latency_ms.wall?.p95 ?? null;
  if (metric in row.retrieval)
    return row.retrieval[metric as RetrievalMetric] ?? null;
  return row.answer[metric as AnswerMetric]?.value ?? null;
}
export function metricDenominator(
  row: VariantResult | undefined,
  metric: Metric,
): string {
  if (!row) return "No matching variant";
  if (metric === "wall_p95")
    return `${row.execution.query.latency_ms.wall?.n ?? 0} timed attempts`;
  if (metric in row.retrieval)
    return `${row.retrieval_queries_measured} / ${row.answerable_queries} answerable queries measured`;
  const fraction = row.answer[metric as AnswerMetric];
  if (!fraction) return "No assessment";
  return `${fraction.numerator} / ${fraction.denominator}${fraction.unknown ? ` · ${fraction.unknown} unknown` : ""}`;
}
export function formatValue(value: MetricAmount, metric: Metric): string {
  if (value == null || !Number.isFinite(value)) return "Unavailable";
  return metric === "wall_p95"
    ? `${Math.round(value).toLocaleString("en-US")} ms`
    : value.toFixed(3);
}
export function costText(exec: Execution): string {
  if (exec.total_cost.total != null)
    return `${exec.total_cost.total}${exec.currency ? " " + exec.currency : ""}`;
  if (!exec.total_cost.unknown && !exec.total_cost.known)
    return "No applicable calls";
  return "Unknown";
}
export function tokenText(count: Count | undefined): string {
  if (count?.total != null) return Number(count.total).toLocaleString("en-US");
  if (count?.known_sum != null)
    return `${Number(count.known_sum).toLocaleString("en-US")} known / ${count.unknown} unknown`;
  if (count && !count.known && !count.unknown) return "No applicable calls";
  return "Unknown";
}
