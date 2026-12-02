import { readFileSync } from "node:fs";
import { gunzipSync } from "node:zlib";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { MetricChart } from "./Evaluations";
import {
  benchmarkRows,
  comparisonIssue,
  costText,
  formatValue,
  metricDenominator,
  metricValue,
  privateTrial,
  publicTrial,
  tokenText,
  type BenchmarkSummary,
  type RunRecord,
  type Trial,
} from "./results";

const files = new URL(
  "../../../benchmarks/results/field-manual-v1/",
  import.meta.url,
);
const summary: BenchmarkSummary = JSON.parse(
  readFileSync(new URL("summary.json", files), "utf8"),
);
const record: RunRecord = JSON.parse(
  gunzipSync(readFileSync(new URL("evidence.json.gz", files))).toString(),
);
const repeat: RunRecord = JSON.parse(
  gunzipSync(readFileSync(new URL("reproduction.json.gz", files))).toString(),
);
const benchmark = publicTrial(summary);

describe("published values from reviewed evidence", () => {
  it("uses the six recorded cohorts and their saved per-query nDCG values", () => {
    expect(benchmark.attempts).toBe(72);
    expect(benchmarkRows(benchmark).map((r) => r.id)).toHaveLength(6);
    for (const { id, result } of benchmarkRows(benchmark)) {
      const answerable = record.report!.queries.filter(
        (q) => q.variant === id && q.answerable,
      );
      const measured = answerable.map((q) => q.retrieval?.ndcg_at_k);
      expect(measured).toHaveLength(11);
      expect(metricValue(result, "ndcg_at_k")).toBeCloseTo(
        measured.reduce<number>((s, n) => s + (n ?? 0), 0) / 11,
        10,
      );
      expect(metricDenominator(result, "ndcg_at_k")).toBe(
        "11 / 11 answerable queries measured",
      );
    }
    const html = renderToStaticMarkup(
      createElement(MetricChart, { trial: benchmark }),
    );
    for (const score of ["0.000", "0.675", "0.794", "0.978", "0.620"])
      expect(html).toContain(score);
    expect(html).toContain("Chart metric");
    expect(html).toContain("Table");
  });
  it("preserves actual support denominators, measured zero and unavailable costs or tokens", () => {
    const vector = benchmark.variants["semantic-minilm"],
      lexical = benchmark.variants.lexical;
    expect(metricValue(vector, "citation_correctness")).toBe(6 / 12);
    expect(metricDenominator(vector, "citation_correctness")).toBe("6 / 12");
    expect(metricValue(lexical, "citation_correctness")).toBeNull();
    expect(metricDenominator(lexical, "citation_correctness")).toBe("0 / 0");
    expect(
      formatValue(metricValue(lexical, "recall_at_k"), "recall_at_k"),
    ).toBe("0.000");
    expect(
      formatValue(metricValue(lexical, "groundedness"), "groundedness"),
    ).toBe("Unavailable");
    expect(formatValue(metricValue(vector, "wall_p95"), "wall_p95")).toBe(
      "3,076 ms",
    );
    expect(costText(vector.execution.query)).toBe("Unknown");
    expect(costText(lexical.execution.query)).toBe("No applicable calls");
    expect(tokenText(vector.execution.query.tokens.output_tokens)).toBe("762");
    expect(tokenText(vector.execution.query.tokens.embedding_tokens)).toBe(
      "Unknown",
    );
    expect(
      tokenText({ known: 2, unknown: 1, total: null, known_sum: 75 }),
    ).toBe("75 known / 1 unknown");
    expect(tokenText({ known: 1, unknown: 0, total: 0, known_sum: 0 })).toBe(
      "0",
    );
  });
});
describe("run comparison eligibility", () => {
  const a = privateTrial(record)!,
    b = privateTrial(repeat)!;
  it("aligns the real frozen primary and independent repeat", () => {
    expect(a.runId).not.toBe(b.runId);
    expect(a.originalRunId).not.toBe(b.originalRunId);
    expect(comparisonIssue(a, b)).toBeNull();
    expect(
      comparisonIssue(a, { ...b, configDigest: "changed-model-settings" }),
    ).toBeNull();
    expect(privateTrial({ ...record, report: undefined })).toBeNull();
    const html = renderToStaticMarkup(
      createElement(MetricChart, { trial: a, comparison: b }),
    );
    expect(html).toContain("Comparison run");
  });
  it.each([
    [{ originalRunId: a.originalRunId }, "same execution"],
    [{ datasetDigest: "changed" }, "datasets"],
    [{ split: "development" }, "splits"],
    [{ k: 4 }, "cutoffs"],
    [
      {
        queries: b.queries!.filter(
          (q) => q.query_id !== b.queries![0].query_id,
        ),
      },
      "question sets",
    ],
  ] satisfies [Partial<Trial>, string][])(
    "withholds incompatible comparisons",
    (change, message) => {
      expect(comparisonIssue(a, { ...b, ...change })).toContain(message);
    },
  );
});
