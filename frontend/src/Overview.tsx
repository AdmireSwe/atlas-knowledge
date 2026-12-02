import { useEffect, useState } from "react";
import { AtlasArt } from "./AtlasArt";
import { api, base, Icon, type PageProps } from "./workspace";

const metrics = {
  ndcg_at_k: "nDCG",
  recall_at_k: "Recall",
  precision_at_k: "Precision",
  mrr_at_k: "MRR",
} as const;
type Metric = keyof typeof metrics;
type Ratio = { numerator: number; denominator: number; value: number | null };
type OverviewVariant = {
  answerable_queries: number;
  retrieval: Record<Metric, number | null>;
  answer: {
    attempts: number;
    errors: number;
    groundedness: Ratio;
    citation_correctness: Ratio;
    citation_location_validity: Ratio;
  };
};
type Release = {
  dataset: string;
  dataset_revision: number;
  cutoff: number;
  attempts: number;
  split: string;
  environment: { started_utc: string };
  variants: Record<string, OverviewVariant>;
};
const names: Record<string, string> = {
  "semantic-minilm": "MiniLM semantic",
  "reranked-static": "Hybrid + TinyBERT",
  "semantic-static": "Static semantic",
  "hybrid-static": "Static hybrid",
  "hybrid-short": "Hybrid · short chunks",
  lexical: "Keyword",
};
export function orderedVariants(variants: Release["variants"], metric: Metric) {
  return Object.entries(variants).sort(
    ([a, x], [b, y]) =>
      (y.retrieval[metric] ?? -1) - (x.retrieval[metric] ?? -1) ||
      a.localeCompare(b),
  );
}
const percent = (n: number, d: number) =>
  d ? Math.round((n / d) * 100) + "%" : "Unavailable";

function MetricCard({
  icon,
  value,
  label,
  note,
}: {
  icon: string;
  value: string;
  label: string;
  note: string;
}) {
  return (
    <article className="metric-card">
      <div className="metric-label">
        <Icon name={icon} size={16} />
        {label}
      </div>
      <strong>{value}</strong>
      <span>{note}</span>
    </article>
  );
}

export function Overview({
  ctx,
  go,
}: {
  ctx: PageProps;
  go: (page: "evaluations" | "documents") => void;
}) {
  const [data, setData] = useState<Release | null>(null),
    [error, setError] = useState(""),
    [attempt, setAttempt] = useState(0);
  const [metric, setMetric] = useState<Metric>("ndcg_at_k");
  useEffect(() => {
    const controller = new AbortController();
    setError("");
    api<Release>("", "/api/v1/benchmarks/field-manual-v1/summary", {
      signal: controller.signal,
    })
      .then((d) => {
        if (!controller.signal.aborted) setData(d);
      })
      .catch((e) => {
        if (!controller.signal.aborted)
          setError(String(e.message || "Benchmark unavailable."));
      });
    return () => controller.abort();
  }, [attempt]);
  const variants = data ? Object.values(data.variants) : [];
  const queries = variants[0]?.answer.attempts,
    answerable = variants[0]?.answerable_queries;
  const ranking = data ? orderedVariants(data.variants, metric) : [];
  const grounded = variants.reduce(
    (a, v) => a + v.answer.groundedness.numerator,
    0,
  );
  const cited = variants.reduce(
    (a, v) => a + v.answer.citation_correctness.numerator,
    0,
  );
  const valid = variants.reduce(
    (a, v) => a + v.answer.citation_location_validity.numerator,
    0,
  );
  const claims = variants.reduce(
    (a, v) => a + v.answer.groundedness.denominator,
    0,
  );
  const citations = variants.reduce(
    (a, v) => a + v.answer.citation_correctness.denominator,
    0,
  );
  const errCount = variants.reduce((a, v) => a + v.answer.errors, 0);
  return (
    <div className="overview">
      <div className="page-intro">
        <div>
          <h1>Workspace overview</h1>
          <p>
            {ctx.token
              ? ctx.workspace.name +
                " · Knowledge operations and benchmark results."
              : "A view into retrieval performance and evidence quality."}
          </p>
        </div>
        <div className="intro-meta">
          <span className="published-dot" />
          {ctx.token ? "Authenticated workspace" : "Public benchmark"}
        </div>
      </div>
      {ctx.token && ctx.collection && (
        <LibraryStrip ctx={ctx} open={() => go("documents")} />
      )}
      <section className="cover" aria-label="Featured benchmark">
        <div className="cover-grid" />
        <AtlasArt />
        <div className="cover-content">
          <div className="eyebrow">
            <span className="cover-rule" /> Featured benchmark
          </div>
          <h2>
            Field Manual<span className="cover-version">v1</span>
          </h2>
          <p>Retrieval and grounded generation on a frozen document corpus.</p>
          <button className="cover-button" onClick={() => go("evaluations")}>
            Explore benchmark <Icon name="arrow-right" size={15} />
          </button>
        </div>
      </section>
      {error ? (
        <div className="notice" role="alert">
          {error}{" "}
          <button className="soft-btn" onClick={() => setAttempt((a) => a + 1)}>
            Retry benchmark
          </button>
        </div>
      ) : !data ? (
        <p aria-live="polite" className="load-note">
          Loading benchmark measurements…
        </p>
      ) : (
        <>
          <div className="metric-grid">
            <MetricCard
              icon="layers"
              value={String(variants.length)}
              label="Retrieval strategies"
              note="Compared on identical inputs"
            />
            <MetricCard
              icon="book"
              value={String(queries)}
              label="Held-out questions"
              note={answerable + " answerable questions"}
            />
            <MetricCard
              icon="activity"
              value={String(data.attempts)}
              label="Evaluated attempts"
              note={errCount + " generation failures retained"}
            />
            <MetricCard
              icon="shield"
              value={percent(grounded, claims)}
              label="Claim support"
              note={grounded + " of " + claims + " claims supported"}
            />
          </div>
          <div className="overview-panels">
            <section className="data-panel leaderboard">
              <div className="panel-heading">
                <div>
                  <div className="eyebrow section-kicker">Retrieval</div>
                  <h2>Strategy comparison</h2>
                </div>
                <label className="select-shell">
                  <span className="sr-only">Ranking metric</span>
                  <select
                    value={metric}
                    onChange={(e) => setMetric(e.target.value as Metric)}
                  >
                    {Object.entries(metrics).map(([k, v]) => (
                      <option key={k} value={k}>
                        {v}@{data.cutoff}
                      </option>
                    ))}
                  </select>
                  <Icon name="chevron-down" size={13} />
                </label>
              </div>
              <div
                className="rank-chart"
                aria-label={metrics[metric] + " comparison"}
              >
                {ranking.map(([id, item], i) => {
                  const s = item.retrieval[metric];
                  return (
                    <div
                      key={id}
                      className={"rank-row " + (i === 0 ? "leader" : "")}
                    >
                      <span className="strategy-name">{names[id] || id}</span>
                      <div className="bar-track">
                        <i style={{ width: (s ?? 0) * 100 + "%" }} />
                      </div>
                      <b>{s == null ? "—" : s.toFixed(3)}</b>
                    </div>
                  );
                })}
              </div>
              <div className="panel-footer">
                <span>Macro average · {answerable} answerable queries</span>
                <button onClick={() => go("evaluations")}>
                  View results <Icon name="arrow-right" size={13} />
                </button>
              </div>
            </section>
            <section className="data-panel support-panel">
              <div className="panel-heading">
                <div>
                  <div className="eyebrow section-kicker">
                    Grounded generation
                  </div>
                  <h2>Citation quality</h2>
                </div>
                <Icon name="link" size={18} />
              </div>
              <div className="support-fraction">
                {cited}
                <span> / {citations}</span>
              </div>
              <p>citations supported their linked claim</p>
              <div
                className="seg-bar"
                aria-hidden="true"
                style={
                  {
                    "--supported": percent(cited, citations),
                  } as React.CSSProperties
                }
              />
              <div className="quality-row">
                <span>
                  <i className="legend-dot warm" />
                  Supporting citations
                </span>
                <b>{percent(cited, citations)}</b>
              </div>
              <div className="quality-row">
                <span>
                  <i className="legend-dot slate" />
                  Valid source locations
                </span>
                <b>{percent(valid, citations)}</b>
              </div>
              <div className="quality-foot">
                <Icon name="book" size={15} /> Blind AI review · Field Manual v1
              </div>
            </section>
          </div>
        </>
      )}
    </div>
  );
}

function LibraryStrip({ ctx, open }: { ctx: PageProps; open: () => void }) {
  const [library, setLibrary] = useState<string>("Loading collection…");
  useEffect(() => {
    const controller = new AbortController();
    api<{ documents: { source_key: string }[]; next_cursor: string | null }>(
      ctx.token,
      base(ctx.workspace.id) +
        "/collections/" +
        encodeURIComponent(ctx.collection) +
        "/documents?limit=1",
      { signal: controller.signal },
    )
      .then((d) => {
        if (!controller.signal.aborted)
          setLibrary(
            d.documents.length
              ? "Open the indexed document library"
              : "No indexed documents yet",
          );
      })
      .catch(() => {
        if (!controller.signal.aborted)
          setLibrary("Document library unavailable");
      });
    return () => controller.abort();
  }, [ctx.token, ctx.workspace.id, ctx.collection]);
  return (
    <button className="library-strip" onClick={open}>
      <Icon name="folder" />
      <b>
        {ctx.workspace.collections.find((c) => c.id === ctx.collection)?.name}
      </b>
      <span>{library}</span>
      <Icon name="arrow-right" size={16} />
    </button>
  );
}
