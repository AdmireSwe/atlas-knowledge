import { useEffect, useId, useState } from "react";
import { Icon, api, base, type PageProps } from "../workspace";
import {
  answerMetrics,
  benchmarkRows,
  comparisonIssue,
  costText,
  formatValue,
  metricDenominator,
  metricName,
  metricValue,
  privateTrial,
  publicTrial,
  retrievalMetrics,
  tokenText,
  variantName,
  type BenchmarkSummary,
  type Metric,
  type QueryResult,
  type RunListEntry,
  type RunRecord,
  type Trial,
} from "./results";
import "./evaluations.css";

type Load<T> = { key: string; value?: T; error?: string };
function useReport<T>(token: string, path: string, pageContext = "") {
  const [result, setResult] = useState<Load<T>>();
  const [attempt, setAttempt] = useState(0);
  const key = JSON.stringify([path, pageContext, attempt]);
  useEffect(() => {
    if (!path) return;
    const controller = new AbortController();
    setResult({ key });
    void api<T>(token, path, { signal: controller.signal }).then(
      (value) => {
        if (!controller.signal.aborted) setResult({ key, value });
      },
      (error) => {
        if (!controller.signal.aborted)
          setResult({
            key,
            error:
              error instanceof Error
                ? error.message
                : "The report could not be loaded.",
          });
      },
    );
    return () => controller.abort();
  }, [token, path, key]);
  return {
    value: result?.key === key ? result.value : undefined,
    error: result?.key === key ? result.error : undefined,
    retry: () => setAttempt((n) => n + 1),
  };
}

function Notice({
  message,
  retry,
  error = false,
}: {
  message: string;
  retry?: () => void;
  error?: boolean;
}) {
  return (
    <div className="ev-notice" role={error ? "alert" : "status"}>
      <Icon name={error ? "warning" : "info"} size={17} />
      <span>{message}</span>
      {retry && (
        <button type="button" className="ev-text-action" onClick={retry}>
          Retry
        </button>
      )}
    </div>
  );
}
function EvidenceTable({
  trial,
  comparison,
  metric,
  keys,
}: {
  trial: Trial;
  comparison?: Trial;
  metric: Metric;
  keys: string[];
}) {
  return (
    <div
      className="ev-scroll"
      tabIndex={0}
      role="region"
      aria-label="Score table"
    >
      <table>
        <caption className="sr-only">
          Measured {metricName(metric, trial.k)} by strategy
        </caption>
        <thead>
          <tr>
            <th scope="col">Strategy</th>
            <th scope="col">
              {comparison ? "Evaluation run" : metricName(metric, trial.k)}
            </th>
            <th scope="col">Denominator</th>
            {comparison && (
              <>
                <th scope="col">Comparison run</th>
                <th scope="col">Denominator</th>
              </>
            )}
          </tr>
        </thead>
        <tbody>
          {keys.map((key) => (
            <tr key={key}>
              <th scope="row">{variantName(key)}</th>
              {[trial, ...(comparison ? [comparison] : [])].map((run, i) => (
                <ValueCells key={i} trial={run} id={key} metric={metric} />
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
function ValueCells({
  trial,
  id,
  metric,
}: {
  trial: Trial;
  id: string;
  metric: Metric;
}) {
  return (
    <>
      <td className="ev-number">
        {formatValue(metricValue(trial.variants[id], metric), metric)}
      </td>
      <td>{metricDenominator(trial.variants[id], metric)}</td>
    </>
  );
}
export function MetricChart({
  trial,
  comparison,
  heading = "Strategy comparison",
}: {
  trial: Trial;
  comparison?: Trial;
  heading?: string;
}) {
  const [metric, setMetric] = useState<Metric>("ndcg_at_k");
  const [table, setTable] = useState(false);
  const title = useId();
  const runs = comparison ? [trial, comparison] : [trial];
  const keys = [
    ...new Set(runs.flatMap((r) => benchmarkRows(r).map((row) => row.id))),
  ];
  const max =
    metric === "wall_p95"
      ? Math.max(
          1,
          ...runs.flatMap((r) =>
            keys.map((k) => metricValue(r.variants[k], metric) ?? 0),
          ),
        )
      : 1;
  const note =
    metric === "wall_p95"
      ? "All attempts with recorded wall time, including failed requests."
      : retrievalMetrics.some((m) => m === metric)
        ? `Macro average over answerable queries, using the first ${trial.k} distinct source ${trial.k === 1 ? "document" : "documents"}.`
        : "Each reported fraction retains its measured denominator. Unassessed outcomes remain unavailable.";
  return (
    <section className="ev-panel" aria-labelledby={title}>
      <div className="ev-panel-head">
        <div>
          <h2 id={title}>{heading}</h2>
          <p>{note}</p>
        </div>
        <div className="ev-chart-tools">
          <label className="ev-selector">
            <span className="sr-only">Chart metric</span>
            <select
              value={metric}
              onChange={(e) => setMetric(e.target.value as Metric)}
            >
              <optgroup label="Retrieval">
                {retrievalMetrics.map((m) => (
                  <option key={m} value={m}>
                    {metricName(m, trial.k)}
                  </option>
                ))}
              </optgroup>
              <optgroup label="Answer quality">
                {answerMetrics.map((m) => (
                  <option key={m} value={m}>
                    {metricName(m, trial.k)}
                  </option>
                ))}
              </optgroup>
              <optgroup label="Performance">
                <option value="wall_p95">End-to-end p95</option>
              </optgroup>
            </select>
          </label>
          <div className="ev-toggle" role="group" aria-label="Display mode">
            <button
              type="button"
              aria-pressed={!table}
              onClick={() => setTable(false)}
            >
              Chart
            </button>
            <button
              type="button"
              aria-pressed={table}
              onClick={() => setTable(true)}
            >
              Table
            </button>
          </div>
        </div>
      </div>
      {!keys.length ? (
        <Notice message="This report contains no measured variants." />
      ) : table ? (
        <EvidenceTable
          trial={trial}
          comparison={comparison}
          metric={metric}
          keys={keys}
        />
      ) : (
        <div className="ev-plot">
          {comparison && (
            <div className="ev-legend">
              <span>
                <i />
                Evaluation run
              </span>
              <span>
                <i />
                Comparison run
              </span>
            </div>
          )}
          {keys.map((key) => (
            <div className="ev-plot-row" key={key}>
              <span className="ev-variant">{variantName(key)}</span>
              <div className="ev-series">
                {runs.map((r, i) => {
                  const value = metricValue(r.variants[key], metric);
                  return (
                    <div key={i} className={"ev-sample ev-series-" + i}>
                      <span className="ev-track" aria-hidden="true">
                        {value !== null && (
                          <i
                            style={{
                              width:
                                Math.max(
                                  0,
                                  Math.min(100, (value / max) * 100),
                                ) + "%",
                            }}
                          />
                        )}
                      </span>
                      <span
                        className="ev-number"
                        title={metricDenominator(r.variants[key], metric)}
                      >
                        <span className="sr-only">
                          {i ? "Comparison run" : "Evaluation run"}{" "}
                        </span>
                        {formatValue(value, metric)}
                      </span>
                    </div>
                  );
                })}
              </div>
            </div>
          ))}
          <div className="ev-plot-scale" aria-hidden="true">
            <span>0</span>
            <span>
              {metric === "wall_p95" ? formatValue(max, metric) : "1.0"}
            </span>
          </div>
        </div>
      )}
    </section>
  );
}
function t(ms: number | null | undefined): string {
  return ms == null
    ? "Unavailable"
    : `${Math.round(ms).toLocaleString("en-US")} ms`;
}
function Execution({ trial, label }: { trial: Trial; label: string }) {
  const title = useId();
  const [usage, setUsage] = useState(false);
  const columns = usage
    ? [
        "Input tokens",
        "Cached input",
        "Output tokens",
        "Embedding tokens",
        "Query cost",
      ]
    : [
        "Errors / attempts",
        "Timeouts",
        "Retrieval p50 / p95",
        "Generation p50 / p95",
        "End-to-end p50 / p95",
      ];
  const percentiles = (
    times: { n: number; p50: number | null; p95: number | null } | undefined,
  ) => (times?.n ? `${t(times.p50)} / ${t(times.p95)}` : "Unavailable");
  return (
    <section className="ev-panel" aria-labelledby={title}>
      <div className="ev-panel-head">
        <div>
          <h2 id={title}>{label}</h2>
          <p>
            {usage
              ? "Reported token counts and estimated charges from the run’s rate card."
              : "Recorded stage times in milliseconds. Retrieval includes reranking."}
          </p>
        </div>
        <div className="ev-toggle" role="group" aria-label="Measurement type">
          <button aria-pressed={!usage} onClick={() => setUsage(false)}>
            Latency
          </button>
          <button aria-pressed={usage} onClick={() => setUsage(true)}>
            Usage
          </button>
        </div>
      </div>
      <div className="ev-scroll" tabIndex={0} role="region" aria-label={label}>
        <table>
          <caption className="sr-only">{label} by strategy</caption>
          <thead>
            <tr>
              {["Strategy", ...columns].map((x) => (
                <th key={x} scope="col">
                  {x}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {benchmarkRows(trial).map(({ id, label, result }) => {
              const exec = result.execution.query;
              const values = usage
                ? [
                    tokenText(exec.tokens.input_tokens),
                    tokenText(exec.tokens.cached_input_tokens),
                    tokenText(exec.tokens.output_tokens),
                    tokenText(exec.tokens.embedding_tokens),
                    costText(exec),
                  ]
                : [
                    `${exec.errors} / ${exec.attempts}`,
                    exec.timeouts,
                    percentiles(exec.latency_ms.retrieval_including_reranking),
                    percentiles(exec.latency_ms.generation),
                    percentiles(exec.latency_ms.wall),
                  ];
              return (
                <tr key={id}>
                  <th scope="row">{label}</th>
                  {values.map((value, i) => (
                    <td key={columns[i]}>{value}</td>
                  ))}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <div className="ev-index">
        <strong>Indexing</strong>
        <span>
          {trial.indexing.attempts} attempts · {trial.indexing.reused} reused
        </span>
        <span>Estimated cost · {costText(trial.indexing)}</span>
      </div>
    </section>
  );
}
function Provenance({
  trial,
  heading = "Run provenance",
}: {
  trial: Trial;
  heading?: string;
}) {
  const fields: [string, string | number | undefined][] = [
    ["Dataset", trial.dataset],
    ["Dataset revision", trial.datasetRevision],
    ["Split", trial.split],
    ["Cutoff", trial.k],
    ["Measured attempts", trial.attempts],
    ["Run ID", trial.runId],
    ["Original execution", trial.originalRunId],
    ["Dataset digest", trial.datasetDigest],
    ["Matrix digest", trial.matrixDigest],
    ["Effective configuration", trial.configDigest],
    ["Code revision", trial.environment.code_revision],
    ["Runtime", trial.environment.cpu],
    ["Trial", trial.environment.trial],
  ];
  for (const [family, entries] of Object.entries(trial.models ?? {})) {
    for (const [alias, model] of Object.entries(entries)) {
      fields.push([
        `${family} · ${alias}`,
        `${model.model} · ${model.revision} · ${model.provider}`,
      ]);
    }
  }
  return (
    <details className="ev-panel ev-details">
      <summary>{heading}</summary>
      <dl>
        {fields
          .filter(([, v]) => v != null)
          .map(([k, v]) => (
            <div key={k}>
              <dt>{k}</dt>
              <dd>{v}</dd>
            </div>
          ))}
      </dl>
    </details>
  );
}
function QueryEvidence({ queries, k }: { queries: QueryResult[]; k: number }) {
  const variants = [...new Set(queries.map((q) => q.variant))];
  const [strategy, setStrategy] = useState(variants[0] ?? ""),
    [query, setQuery] = useState("");
  const filtered = queries.filter((q) => q.variant === strategy);
  const record = filtered.find((q) => q.query_id === query) ?? filtered[0];
  return (
    <details className="ev-panel ev-details">
      <summary>Query results</summary>
      {record ? (
        <div className="ev-query">
          <div className="ev-fields">
            <label>
              Strategy
              <select
                value={strategy}
                onChange={(e) => setStrategy(e.target.value)}
              >
                {variants.map((v) => (
                  <option key={v} value={v}>
                    {variantName(v)}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Question
              <select
                value={record.query_id}
                onChange={(e) => setQuery(e.target.value)}
              >
                {filtered.map((q) => (
                  <option key={q.query_id} value={q.query_id}>
                    {q.query_id} · {q.question}
                  </option>
                ))}
              </select>
            </label>
          </div>
          <h3>{record.question}</h3>
          <div className="ev-descriptors">
            <span>{record.answerable ? "Answerable" : "Unanswerable"}</span>
            <span>{record.answer_status.replaceAll("_", " ")}</span>
            {record.error_code && <span>{record.error_code}</span>}
            <span>
              nDCG@{k} ·{" "}
              {formatValue(record.retrieval?.ndcg_at_k ?? null, "ndcg_at_k")}
            </span>
          </div>
          <h4>Ranked sources</h4>
          {record.ranked_sources?.length ? (
            <ol>
              {record.ranked_sources.map((s, i) => (
                <li key={i}>{s}</li>
              ))}
            </ol>
          ) : (
            <p>
              {record.ranked_sources
                ? "No sources returned."
                : "No ranking was recorded."}
            </p>
          )}
          {record.retrieval_source === "probe" && (
            <p>
              The original request failed. The ranking comes from its diagnostic
              retrieval request.
            </p>
          )}
        </div>
      ) : (
        <Notice message="No query-level results were saved." />
      )}
    </details>
  );
}
function PublicResults() {
  const report = useReport<BenchmarkSummary>(
    "",
    "/api/v1/benchmarks/field-manual-v1/summary",
  );
  if (report.error)
    return <Notice message={report.error} error retry={report.retry} />;
  if (!report.value)
    return <Notice message="Loading the published benchmark…" />;
  const summary = report.value,
    trial = publicTrial(summary),
    review = summary.factual_support_review;
  const attempts = [
    ...new Set(
      Object.values(trial.variants).map((v) => v.execution.query.attempts),
    ),
  ];
  return (
    <>
      <div className="ev-study">
        <div>
          <h2>
            Field Manual <small>v{summary.dataset_revision}</small>
          </h2>
          <p>
            {trial.split.replaceAll("_", " ")} ·{" "}
            {attempts.length === 1 ? attempts[0] + " questions · " : ""}
            {Object.keys(trial.variants).length} strategies · {trial.attempts}{" "}
            attempts
          </p>
        </div>
        {/^https:\/\/github\.com\//.test(summary.benchmark_url) && (
          <a href={summary.benchmark_url} target="_blank" rel="noreferrer">
            Benchmark evidence <Icon name="external" size={14} />
          </a>
        )}
      </div>
      <MetricChart trial={trial} />
      <div className="ev-note">
        <Icon name="shield" size={16} />
        <p>
          Two independent AI reviewers agreed on{" "}
          {review.agreement.matched_claims} of {review.agreement.paired_claims}{" "}
          claim judgments before adjudication. {review.unresolved} unresolved.
        </p>
      </div>
      <Execution trial={trial} label="Execution measurements" />
      <Provenance trial={trial} />
    </>
  );
}

type RunPage = { runs: RunListEntry[]; next_cursor: string | null };
function runLabel(row: RunListEntry): string {
  const started = new Date(row.started_at);
  const date = Number.isNaN(started.valueOf())
    ? "Date unavailable"
    : started.toISOString().slice(0, 16).replace("T", " ") + " UTC";
  return `${row.dataset_id} · ${row.split.replaceAll("_", " ")} · ${date} · ${row.run_id.slice(0, 8)}`;
}
function WorkspaceResults({ token, workspace }: PageProps) {
  const root = base(workspace.id) + "/evaluations";
  const [cursor, setCursor] = useState(""),
    [previous, setPrevious] = useState<string[]>([]);
  const list = useReport<RunPage>(
    token,
    root +
      "?limit=50" +
      (cursor ? "&cursor=" + encodeURIComponent(cursor) : ""),
  );
  const [selected, setSelected] = useState<RunListEntry | null>(null),
    [other, setOther] = useState<RunListEntry | null>(null);
  const primary = selected ?? list.value?.runs[0] ?? null;
  const first = useReport<RunRecord>(
    token,
    primary ? root + "/" + encodeURIComponent(primary.run_id) : "",
    cursor,
  );
  const second = useReport<RunRecord>(
    token,
    other ? root + "/" + encodeURIComponent(other.run_id) : "",
    cursor,
  );
  const left = first.value ? privateTrial(first.value) : null,
    right = second.value ? privateTrial(second.value) : null;
  const issue = left && right ? comparisonIssue(left, right) : null;
  const options = [
    ...new Map(
      [
        ...(list.value?.runs ?? []),
        ...(primary && first.value?.run_id === primary.run_id ? [primary] : []),
        ...(other && second.value?.run_id === other.run_id ? [other] : []),
      ].map((row) => [row.run_id, row]),
    ).values(),
  ];
  function refreshRuns() {
    setSelected(null);
    setOther(null);
    setPrevious([]);
    setCursor("");
    first.retry();
    second.retry();
    list.retry();
  }
  if (list.error)
    return <Notice message={list.error} retry={refreshRuns} error />;
  if (!list.value) return <Notice message="Loading workspace runs…" />;
  if (!options.length && !cursor)
    return (
      <div className="ev-empty">
        <Icon name="flask" size={27} />
        <h2>No evaluation runs available</h2>
        <p>
          No saved runs are visible in {workspace.name}. The published Field
          Manual benchmark is available above.
        </p>
        <button className="ev-button" onClick={refreshRuns}>
          Refresh runs
        </button>
      </div>
    );
  return (
    <>
      <section className="ev-panel ev-run-select">
        <div className="ev-panel-head">
          <div>
            <h2>Workspace runs</h2>
            <p>
              Inspect a saved evaluation or compare two executions on the same
              questions.
            </p>
          </div>
          <button type="button" className="ev-button" onClick={refreshRuns}>
            <Icon name="refresh" size={14} />
            Refresh
          </button>
        </div>
        <div className="ev-fields">
          <label>
            Evaluation run
            <select
              aria-label="Evaluation run"
              value={primary?.run_id ?? ""}
              onChange={(e) => {
                const next =
                  options.find((r) => r.run_id === e.target.value) ?? null;
                setSelected(next);
                if (next?.run_id === other?.run_id) setOther(null);
              }}
            >
              {options.map((r) => (
                <option key={r.run_id} value={r.run_id}>
                  {runLabel(r)}
                </option>
              ))}
            </select>
          </label>
          <label>
            Comparison run
            <select
              aria-label="Comparison run"
              value={other?.run_id ?? ""}
              onChange={(e) =>
                setOther(
                  options.find((r) => r.run_id === e.target.value) ?? null,
                )
              }
            >
              <option value="">Choose a run to compare</option>
              {options
                .filter((r) => r.run_id !== primary?.run_id)
                .map((r) => (
                  <option key={r.run_id} value={r.run_id}>
                    {runLabel(r)}
                  </option>
                ))}
            </select>
          </label>
        </div>
        {(cursor || list.value.next_cursor) && (
          <div className="ev-pages">
            <span>Run list · page {previous.length + 1}</span>
            <button
              className="ev-button"
              disabled={!previous.length}
              onClick={() => {
                setCursor(previous[previous.length - 1] ?? "");
                setPrevious(previous.slice(0, -1));
              }}
            >
              Previous
            </button>
            <button
              className="ev-button"
              disabled={!list.value.next_cursor}
              onClick={() => {
                if (list.value?.next_cursor) {
                  setPrevious([...previous, cursor]);
                  setCursor(list.value.next_cursor);
                }
              }}
            >
              Next
            </button>
          </div>
        )}
      </section>
      {first.error ? (
        <Notice message={first.error} retry={first.retry} error />
      ) : !first.value ? (
        <Notice message="Loading evaluation report…" />
      ) : !left ? (
        <Notice message="This run contains raw observations. A scored report has not been saved." />
      ) : null}
      {other &&
        (second.error ? (
          <Notice message={second.error} retry={second.retry} error />
        ) : !second.value ? (
          <Notice message="Loading comparison report…" />
        ) : !right ? (
          <Notice message="The comparison run contains raw observations without a scored report." />
        ) : null)}
      {left && right && (
        <div className={"ev-note" + (issue ? " ev-warn" : "")} role="status">
          <Icon name={issue ? "info" : "check"} size={16} />
          <p>
            <strong>
              {issue ? "Runs are not comparable" : "Comparable runs"}
            </strong>{" "}
            ·{" "}
            {issue ??
              "Dataset, split, question set and retrieval cutoff match."}
            {!issue && left.configDigest !== right.configDigest
              ? " Effective configurations differ."
              : ""}
          </p>
        </div>
      )}
      {left && (
        <>
          <MetricChart
            trial={left}
            comparison={!issue && right ? right : undefined}
            heading={issue ? "Evaluation run strategies" : undefined}
          />
          <Execution trial={left} label="Evaluation run measurements" />
          <Provenance trial={left} />
          {left.queries && (
            <QueryEvidence key={left.runId} queries={left.queries} k={left.k} />
          )}
        </>
      )}
      {right && (
        <>
          {(!left || issue) && (
            <MetricChart trial={right} heading="Comparison run strategies" />
          )}
          <Execution trial={right} label="Comparison run measurements" />
          <Provenance trial={right} heading="Comparison provenance" />
        </>
      )}
    </>
  );
}

export function Evaluations(props: PageProps) {
  const canBrowse = Boolean(props.token && props.workspace.id);
  const [view, setView] = useState<"workspace" | "published">(
    canBrowse ? "workspace" : "published",
  );
  const active = canBrowse ? view : "published";
  return (
    <div className="evaluations">
      <header className="ev-heading">
        <h1>Evaluations</h1>
        <p>
          Compare retrieval quality, answer support and execution measurements.
        </p>
      </header>
      {canBrowse && (
        <div className="ev-switch" role="group" aria-label="Evaluation source">
          <button
            type="button"
            aria-pressed={active === "workspace"}
            onClick={() => setView("workspace")}
          >
            <Icon name="layers" size={15} />
            Workspace runs
          </button>
          <button
            type="button"
            aria-pressed={active === "published"}
            onClick={() => setView("published")}
          >
            <Icon name="book" size={15} />
            Published benchmark
          </button>
        </div>
      )}
      {active === "workspace" ? (
        <WorkspaceResults
          key={JSON.stringify([props.workspace.id, props.token])}
          {...props}
        />
      ) : (
        <PublicResults />
      )}
    </div>
  );
}
