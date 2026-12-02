import {
  useEffect,
  useRef,
  useState,
  type FormEvent,
  type ReactNode,
  type Ref,
} from "react";
import {
  api,
  ApiError,
  base,
  Icon,
  type PageProps,
  type Settings,
  type SourceRef,
} from "../workspace";
import "./research.css";

type Mode = "Search" | "Rerank" | "Answer";
type Strategy = "lexical" | "semantic" | "hybrid";
type Model = { provider: string; model: string; revision: string };
type Space = Model & { dimensions: number; fingerprint: string };
type Locator = {
  collection_id: string;
  source_key: string;
  revision: number;
  chunk_ordinal: number;
  document_id: string;
  version_id: string;
  representation_id: string;
  digest: string;
  profile_fingerprint: string;
};
type Span = Locator & {
  section_ordinal: number;
  page: number | null;
  start: number;
  end: number;
};
type Ranked = Locator & { rank: number; score: number };
type Hit = Ranked &
  Span & {
    text: string;
    metadata: Record<string, unknown>;
    lexical_rank: number | null;
    semantic_rank: number | null;
  };
type Reranked = Ranked &
  Span & { retrieval_rank: number; retrieval_score: number };
type Evidence = Span & { evidence_id: string };
type Citation = Evidence & { quote: string };
type SearchData = {
  configuration: {
    query: string;
    strategy: Strategy;
    embedding_profile: string | null;
    embedding_space: Space | null;
    limit: number;
    lexical_depth: number;
    semantic_depth: number;
    rrf_k: number;
    scoring: Record<string, Record<string, string>>;
    metadata: Record<string, string>;
  };
  hits: Hit[];
  inputs: { lexical: Ranked[]; semantic: Ranked[] };
  embedding_tokens: number | null;
};
type RerankData = {
  retrieval: SearchData;
  reranked: Reranked[];
  latency_ms: Record<string, number>;
  configuration: {
    reranker_profile: string | null;
    reranker: Model | null;
    rerank_depth: number;
    max_pair_tokens: number | null;
    reranked_count: number;
  };
};
type AnswerData = RerankData & {
  configuration: {
    generation_profile: string;
    generator: Model | null;
    max_passages: number;
    max_context_chars: number;
    max_output_tokens: number;
    temperature: number;
    evidence_documents: number;
    evidence_passages: number;
    evidence_chars: number;
    prompt_revision: string | null;
  };
  status: "answered" | "insufficient_evidence";
  claims: { text: string; citations: Citation[] }[];
  evidence: Evidence[];
  usage: {
    input_tokens: number | null;
    cached_input_tokens: number | null;
    output_tokens: number | null;
  };
};
type Result = {
  search: SearchData;
  ranking?: RerankData;
  answer?: AnswerData;
  elapsed: number;
};

type Filter = { id: number; key: string; value: string };

type Options = {
  filters: Filter[];
  mode: Mode;
  strategy: Strategy;
  query: string;
  embedding: string;
  reranker: string;
  generator: string;
  limit: string;
  lexicalDepth: string;
  semanticDepth: string;
  rrf: string;
  rerankDepth: string;
  passages: string;
  context: string;
  output: string;
  temperature: string;
};

function initialOptions(settings: Settings | null): Options {
  const defaults = settings?.defaults;
  return {
    filters: [],
    mode: "Search",
    strategy: defaults?.strategy ?? "lexical",
    query: "",
    embedding:
      defaults?.embedding_profile ?? settings?.profiles.embeddings[0] ?? "",
    reranker: defaults?.reranker_profile ?? "",
    generator:
      defaults?.generation_profile ?? settings?.profiles.generators[0] ?? "",
    limit: String(defaults?.limit ?? 10),
    lexicalDepth: "50",
    semanticDepth: "50",
    rrf: "60",
    rerankDepth: "10",
    passages: "5",
    context: "12000",
    output: "384",
    temperature: "0",
  };
}

const endpoint = {
  Search: "search",
  Rerank: "rerank",
  Answer: "answers",
} as const;
const action = {
  Search: "Search collection",
  Rerank: "Rerank passages",
  Answer: "Generate answer",
} as const;
const progress = {
  Search: "Searching passages…",
  Rerank: "Reranking passages…",
  Answer: "Generating answer…",
} as const;

function filterProblem(filters: Filter[]): string {
  const keys = new Set<string>();
  for (const [index, { key, value }] of filters.entries()) {
    const prefix = `Metadata filter ${index + 1}`;
    if (!key.trim()) return `${prefix} needs a key.`;
    if (keys.has(key)) return `${prefix} repeats an existing key.`;
    if (Array.from(key).length > 128 || Array.from(value).length > 2048)
      return `${prefix} exceeds the 128-character key or 2,048-character value limit.`;
    if (/[\u0000\uD800-\uDFFF]/u.test(key + "\n" + value))
      return `${prefix} contains an invalid text character.`;
    keys.add(key);
  }
  return "";
}

function requestFor(options: Options, collection: string, reranker: string) {
  const body: Record<string, unknown> = {
    query: options.query.trim(),
    collections: [collection],
    strategy: options.strategy,
    limit: Number(options.limit),
  };
  if (options.filters.length)
    body.metadata = Object.fromEntries(
      options.filters.map(({ key, value }) => [key, value]),
    );
  if (options.strategy !== "semantic")
    body.lexical_depth = Number(options.lexicalDepth);
  if (options.strategy !== "lexical") {
    body.semantic_depth = Number(options.semanticDepth);
    body.embedding_profile = options.embedding;
  }
  if (options.strategy === "hybrid") body.rrf_k = Number(options.rrf);
  if (options.mode !== "Search" && reranker) {
    body.reranker_profile = reranker;
    body.rerank_depth = Number(options.rerankDepth);
  }
  if (options.mode === "Answer") {
    Object.assign(body, {
      generation_profile: options.generator,
      max_passages: Number(options.passages),
      max_context_chars: Number(options.context),
      max_output_tokens: Number(options.output),
      temperature: Number(options.temperature),
    });
  }
  return body;
}

function sourceRef(row: Locator | Span): SourceRef {
  const ref = {
    collection_id: row.collection_id,
    source_key: row.source_key,
    revision: row.revision,
    chunk_ordinal: row.chunk_ordinal,
  };
  return "section_ordinal" in row
    ? {
        ...ref,
        section_ordinal: row.section_ordinal,
        start: row.start,
        end: row.end,
        ...(row.page === null ? {} : { page: row.page }),
      }
    : ref;
}

function ModelSelect({
  label,
  aliases,
  value,
  onChange,
  optional,
}: {
  label: string;
  aliases: string[];
  value: string;
  onChange: (v: string) => void;
  optional?: boolean;
}) {
  return (
    <label className="rs-field">
      <span>{label}</span>
      <select value={value} onChange={(e) => onChange(e.target.value)}>
        {(optional || !aliases.length) && (
          <option value="">{optional ? "None" : "No models configured"}</option>
        )}
        {aliases.map((alias) => (
          <option key={alias}>{alias}</option>
        ))}
      </select>
    </label>
  );
}

function MetadataFilters({
  filters,
  change,
}: {
  filters: Filter[];
  change: (rows: Filter[]) => void;
}) {
  const nextId = useRef(0);
  const addButton = useRef<HTMLButtonElement>(null);
  function edit(id: number, patch: Partial<Pick<Filter, "key" | "value">>) {
    change(filters.map((row) => (row.id === id ? { ...row, ...patch } : row)));
  }
  return (
    <fieldset className="rs-filters">
      <legend>Section metadata filters</legend>
      <p>
        Match every key and value exactly. An empty value matches an empty
        string.
      </p>
      {filters.map((row, i) => (
        <div className="rs-filter-row" key={row.id}>
          <label className="rs-field">
            <span>
              Key <span className="rs-sr">for metadata filter {i + 1}</span>
            </span>
            <textarea
              rows={1}
              autoFocus
              value={row.key}
              onChange={(event) => edit(row.id, { key: event.target.value })}
            />
          </label>
          <label className="rs-field">
            <span>
              Value <span className="rs-sr">for metadata filter {i + 1}</span>
            </span>
            <textarea
              rows={1}
              value={row.value}
              onChange={(event) => edit(row.id, { value: event.target.value })}
            />
          </label>
          <button
            type="button"
            className="rs-filter-action"
            aria-label={`Remove metadata filter ${i + 1}`}
            onClick={() => {
              change(filters.filter((item) => item.id !== row.id));
              addButton.current?.focus();
            }}
          >
            <Icon name="close" size={14} />
          </button>
        </div>
      ))}
      <div className="rs-filter-actions">
        <button
          ref={addButton}
          type="button"
          className="rs-filter-action"
          disabled={filters.length >= 32}
          onClick={() =>
            change([...filters, { id: nextId.current++, key: "", value: "" }])
          }
        >
          <Icon name="plus" size={13} />
          Add filter
        </button>
        {filters.length > 0 && (
          <button
            type="button"
            className="rs-filter-action"
            onClick={() => {
              change([]);
              addButton.current?.focus();
            }}
          >
            Clear filters
          </button>
        )}
      </div>
    </fieldset>
  );
}

function NumberField({
  label,
  value,
  change,
  max,
  min = 1,
  step = 1,
}: {
  label: string;
  value: string;
  change: (v: string) => void;
  max: number;
  min?: number;
  step?: number | string;
}) {
  return (
    <label className="rs-field">
      <span>{label}</span>
      <input
        type="number"
        min={min}
        max={max}
        step={step}
        required
        value={value}
        onChange={(e) => change(e.target.value)}
      />
    </label>
  );
}

function Rows({ entries }: { entries: [string, ReactNode][] }) {
  return (
    <dl className="rs-rows">
      {entries.map(([key, value]) => (
        <div key={key}>
          <dt>{key}</dt>
          <dd>{value ?? "Unavailable"}</dd>
        </div>
      ))}
    </dl>
  );
}

function sourceLabel(row: Locator) {
  return `Open ${row.source_key}, revision ${row.revision}, chunk ${row.chunk_ordinal}`;
}
function rowKey(row: Locator) {
  return `${row.document_id}/${row.representation_id}/${row.chunk_ordinal}`;
}
function score(value: number) {
  return Number(value.toPrecision(6)).toString();
}
function duration(ms: number) {
  return `${new Intl.NumberFormat(undefined, { maximumFractionDigits: 2 }).format(ms)} ms`;
}

function record(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function tokenCount(value: unknown) {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0
    ? value
    : null;
}

function generationUsage(usage: unknown): [string, ReactNode][] {
  const counts = record(usage) ? usage : {};
  return [
    ["Generation input tokens", tokenCount(counts.input_tokens)],
    ["Cached input tokens", tokenCount(counts.cached_input_tokens)],
    ["Output tokens", tokenCount(counts.output_tokens)],
  ];
}

function failureMeasurements(
  trace: unknown,
  strategy: Strategy,
  elapsed: number,
): [string, ReactNode][] {
  if (
    !record(trace) ||
    (trace.stage !== "generation" && trace.stage !== "reranking")
  )
    return [];
  const rows: [string, ReactNode][] = [
    ["Failed stage", trace.stage],
    ["Browser round trip", duration(elapsed)],
  ];
  if (record(trace.latency_ms)) {
    for (const stage of ["retrieval", "reranking", "generation", "total"]) {
      const ms = trace.latency_ms[stage];
      if (typeof ms === "number" && Number.isFinite(ms) && ms >= 0)
        rows.push([`Server ${stage}`, duration(ms)]);
    }
  }
  rows.push([
    "Embedding tokens",
    strategy === "lexical" ? "Not used" : tokenCount(trace.embedding_tokens),
  ]);
  if (trace.stage === "generation") rows.push(...generationUsage(trace.usage));
  rows.push(["Estimated cost", "Unavailable"]);
  return rows;
}

function OpenSource({
  row,
  onSource,
  label,
  children,
}: {
  row: Locator | Span;
  onSource: PageProps["onSource"];
  label?: string;
  children?: ReactNode;
}) {
  return (
    <button
      type="button"
      className="rs-source"
      aria-label={label ?? sourceLabel(row)}
      onClick={() => onSource(sourceRef(row))}
    >
      {children ?? row.source_key}
      <Icon name="external" size={13} />
    </button>
  );
}

function Provenance({
  row,
  metadata,
}: {
  row: Span;
  metadata?: Record<string, unknown>;
}) {
  return (
    <details className="rs-disclosure">
      <summary>Source details</summary>
      <Rows
        entries={[
          ["Collection", row.collection_id],
          ["Document ID", row.document_id],
          ["Version ID", row.version_id],
          ["Representation ID", row.representation_id],
          ["Source SHA-256", row.digest],
          ["Index profile", row.profile_fingerprint],
          ...(metadata && Object.keys(metadata).length
            ? [["Metadata", JSON.stringify(metadata)] as [string, ReactNode]]
            : []),
        ]}
      />
    </details>
  );
}

function Passages({
  search,
  ranking,
  headingRef,
  onSource,
}: {
  search: SearchData;
  ranking?: RerankData;
  headingRef: Ref<HTMLHeadingElement>;
  onSource: PageProps["onSource"];
}) {
  const hitsById = new Map(search.hits.map((hit) => [rowKey(hit), hit]));
  const rows = ranking ? ranking.reranked : search.hits;
  return (
    <div className="rs-result-section">
      <h3 tabIndex={-1} ref={headingRef}>
        {ranking ? "Reranked passages" : "Retrieved passages"}
        <span className="rs-count">{rows.length}</span>
      </h3>
      {!rows.length ? (
        <p className="rs-empty-result">No matching passages</p>
      ) : (
        <ol className="rs-hit-list">
          {rows.map((row) => {
            const hit = hitsById.get(rowKey(row));
            return (
              <li key={rowKey(row)}>
                <span className="rs-rank" aria-label={`Rank ${row.rank}`}>
                  {String(row.rank).padStart(2, "0")}
                </span>
                <div className="rs-hit-body">
                  <div className="rs-hit-meta">
                    <OpenSource row={row} onSource={onSource} />
                    <span>
                      rev {row.revision} · chunk {row.chunk_ordinal}
                      {row.page !== null && ` · p. ${row.page}`}
                    </span>
                  </div>
                  {hit && <p className="rs-excerpt">{hit.text}</p>}
                  <div className="rs-stats-line">
                    <span>
                      {ranking ? "Rerank score" : "Score"}{" "}
                      <b>{score(row.score)}</b>
                    </span>
                    {"retrieval_rank" in row && (
                      <span>
                        Retrieval #{row.retrieval_rank} ·{" "}
                        {score(row.retrieval_score)}
                      </span>
                    )}
                    {hit?.lexical_rank != null && (
                      <span>Lexical #{hit.lexical_rank}</span>
                    )}
                    {hit?.semantic_rank != null && (
                      <span>Semantic #{hit.semantic_rank}</span>
                    )}
                    <span>
                      Section {row.section_ordinal} · chars {row.start}–
                      {row.end}
                    </span>
                  </div>
                  <Provenance row={row} metadata={hit?.metadata} />
                </div>
              </li>
            );
          })}
        </ol>
      )}
    </div>
  );
}

function Answer({
  data,
  onSource,
}: {
  data: AnswerData;
  onSource: PageProps["onSource"];
}) {
  return (
    <div className="rs-result-section rs-answer">
      <h3>Answer</h3>
      {data.status === "insufficient_evidence" ? (
        <p className="rs-empty-result">
          Insufficient evidence to answer this query.
        </p>
      ) : (
        data.claims.map((claim, index) => (
          <div className="rs-claim" key={index}>
            <p>{claim.text}</p>
            {claim.citations.map((citation, i) => (
              <blockquote key={i}>
                <OpenSource
                  row={citation}
                  onSource={onSource}
                  label={`Open citation ${citation.evidence_id} from ${citation.source_key}, revision ${citation.revision}`}
                >
                  <span>{citation.evidence_id}</span> {citation.source_key}
                </OpenSource>
                <p>{citation.quote}</p>
                <small>
                  Revision {citation.revision} · section{" "}
                  {citation.section_ordinal} · chunk {citation.chunk_ordinal}
                  {citation.page !== null && ` · page ${citation.page}`} · chars{" "}
                  {citation.start}–{citation.end}
                </small>
              </blockquote>
            ))}
          </div>
        ))
      )}
      {!!data.claims.length && (
        <p className="rs-note">
          Citations locate exact source text. Claim support is unassessed.
        </p>
      )}
      {!!data.evidence.length && (
        <details className="rs-disclosure">
          <summary>
            Passages supplied to the generator ({data.evidence.length})
          </summary>
          <ul className="rs-evidence">
            {data.evidence.map((entry) => (
              <li key={entry.evidence_id}>
                <OpenSource row={entry} onSource={onSource}>
                  {entry.evidence_id} · {entry.source_key}
                </OpenSource>{" "}
                <span>
                  rev {entry.revision} · chars {entry.start}–{entry.end}
                </span>
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}

function Candidates({
  search,
  onSource,
  summaryRef,
}: {
  search: SearchData;
  onSource: PageProps["onSource"];
  summaryRef: Ref<HTMLElement>;
}) {
  const methods =
    search.configuration.strategy === "hybrid"
      ? (["lexical", "semantic"] as const)
      : ([search.configuration.strategy] as const);
  return (
    <details className="rs-disclosure rs-inspector">
      <summary ref={summaryRef}>
        Candidate rankings before fusion or reranking
      </summary>
      {methods.map((method) => (
        <div key={method} className="rs-candidate-group">
          <h4>{method === "lexical" ? "Lexical" : "Semantic"} candidates</h4>
          {search.inputs[method].length ? (
            <ol>
              {search.inputs[method].map((row) => (
                <li key={rowKey(row)}>
                  <span>#{row.rank}</span>
                  <OpenSource row={row} onSource={onSource} />
                  <span>
                    chunk {row.chunk_ordinal} · score {score(row.score)}
                  </span>
                </li>
              ))}
            </ol>
          ) : (
            <p>No candidates</p>
          )}
        </div>
      ))}
    </details>
  );
}

function Details({ result }: { result: Result }) {
  const { search, ranking, answer } = result;
  const config = search.configuration;
  const model = (m: Model) => `${m.model} · ${m.provider} · ${m.revision}`;
  return (
    <details className="rs-disclosure rs-inspector">
      <summary>Execution details</summary>
      <h4>Measurements</h4>
      <Rows
        entries={[
          ["Browser round trip", duration(result.elapsed)],
          ...(!ranking
            ? ([["Server retrieval", null]] as [string, ReactNode][])
            : []),
          ...Object.entries(ranking?.latency_ms ?? {}).map(
            ([stage, ms]): [string, ReactNode] => [
              `Server ${stage}`,
              duration(ms),
            ],
          ),
          [
            "Embedding tokens",
            config.strategy === "lexical"
              ? "Not used"
              : search.embedding_tokens,
          ],
          ...(answer ? generationUsage(answer.usage) : []),
          ["Estimated cost", "Unavailable"],
        ]}
      />
      <h4>Effective configuration</h4>
      <Rows
        entries={[
          ["Retrieval strategy", config.strategy],
          ["Result limit", config.limit],
          [
            "Section metadata filters",
            Object.keys(config.metadata ?? {}).length
              ? JSON.stringify(config.metadata)
              : "None",
          ],
          ...(config.strategy !== "semantic"
            ? ([["Lexical depth", config.lexical_depth]] as [
                string,
                ReactNode,
              ][])
            : []),
          ...(config.strategy !== "lexical"
            ? ([["Semantic depth", config.semantic_depth]] as [
                string,
                ReactNode,
              ][])
            : []),
          ...(config.strategy === "hybrid"
            ? ([["RRF constant", config.rrf_k]] as [string, ReactNode][])
            : []),
          ...Object.entries(config.scoring).flatMap(([method, scoring]) =>
            Object.entries(scoring).map(
              ([field, value]): [string, ReactNode] => [
                `${method} ${field.replaceAll("_", " ")}`,
                value,
              ],
            ),
          ),
          ...(config.embedding_space
            ? ([
                ["Embedding profile", config.embedding_profile],
                ["Embedding model", model(config.embedding_space)],
                ["Embedding dimensions", config.embedding_space.dimensions],
                ["Embedding fingerprint", config.embedding_space.fingerprint],
              ] as [string, ReactNode][])
            : []),
          ...(ranking?.configuration.reranker
            ? ([
                ["Reranking profile", ranking.configuration.reranker_profile],
                ["Reranking model", model(ranking.configuration.reranker)],
                ["Rerank depth", ranking.configuration.rerank_depth],
                ["Pair token limit", ranking.configuration.max_pair_tokens],
              ] as [string, ReactNode][])
            : []),
          ...(answer
            ? ([
                ["Generation profile", answer.configuration.generation_profile],
                [
                  "Generation model",
                  answer.configuration.generator &&
                    model(answer.configuration.generator),
                ],
                ["Prompt revision", answer.configuration.prompt_revision],
                ["Passage limit", answer.configuration.max_passages],
                [
                  "Context character limit",
                  answer.configuration.max_context_chars,
                ],
                ["Output token limit", answer.configuration.max_output_tokens],
                ["Temperature", answer.configuration.temperature],
                ["Evidence documents", answer.configuration.evidence_documents],
                ["Evidence characters", answer.configuration.evidence_chars],
              ] as [string, ReactNode][])
            : []),
        ]}
      />
    </details>
  );
}

function Workbench({
  token,
  workspace,
  collection,
  settings,
  onSource,
}: PageProps) {
  const [options, setOptions] = useState(() => initialOptions(settings));
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<Result | null>(null);
  const [error, setError] = useState<{
    message: string;
    measurements: [string, ReactNode][];
  } | null>(null);
  const request = useRef<AbortController | null>(null);
  const originalHeading = useRef<HTMLHeadingElement>(null);
  const rerankedHeading = useRef<HTMLHeadingElement>(null);
  const candidateSummary = useRef<HTMLElement>(null);
  const invalidFilter = filterProblem(options.filters);
  useEffect(() => () => request.current?.abort(), []);
  const update = <K extends keyof Options>(key: K, value: Options[K]) =>
    setOptions((prev) => ({ ...prev, [key]: value }));
  const profiles = settings?.profiles;
  const reranker =
    options.reranker ||
    (options.mode === "Rerank" ? (profiles?.rerankers[0] ?? "") : "");
  const blocked = !collection
    ? "Select a collection to research."
    : options.strategy !== "lexical" && !options.embedding
      ? "No embedding model is configured for this workspace."
      : options.mode === "Rerank" && !reranker
        ? "No reranking model is configured for this workspace."
        : options.mode === "Answer" && !options.generator
          ? "No generation model is configured for this workspace."
          : "";
  const collectionName =
    workspace.collections.find((item) => item.id === collection)?.name ??
    collection;

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || blocked || invalidFilter || !options.query.trim()) return;
    const controller = new AbortController();
    request.current?.abort();
    request.current = controller;
    setBusy(true);
    setError(null);
    setResult(null);
    const init = {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(requestFor(options, collection, reranker)),
      signal: controller.signal,
    };
    const url = `${base(workspace.id)}/${endpoint[options.mode]}`;
    const started = performance.now();
    try {
      let outcome: Omit<Result, "elapsed">;
      if (options.mode === "Search") {
        outcome = { search: await api<SearchData>(token, url, init) };
      } else if (options.mode === "Rerank") {
        const ranking = await api<RerankData>(token, url, init);
        outcome = { search: ranking.retrieval, ranking };
      } else {
        const answer = await api<AnswerData>(token, url, init);
        outcome = { search: answer.retrieval, ranking: answer, answer };
      }
      if (!controller.signal.aborted)
        setResult({ ...outcome, elapsed: performance.now() - started });
    } catch (reason) {
      if (!controller.signal.aborted) {
        const detail =
          reason instanceof Error
            ? reason.message
            : "The query could not be completed.";
        setError({
          message:
            reason instanceof ApiError
              ? `HTTP ${reason.status}${reason.code ? ` · ${reason.code}` : ""}. ${detail}`
              : detail,
          measurements:
            reason instanceof ApiError
              ? failureMeasurements(
                  reason.trace,
                  options.strategy,
                  performance.now() - started,
                )
              : [],
        });
      }
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  return (
    <div className="rs-page">
      <header className="rs-page-heading">
        <h1>Research</h1>
        <p>Query your collection and trace answers to their sources.</p>
      </header>
      <form className="rs-form" onSubmit={submit}>
        <div className="rs-form-bar">
          <fieldset className="rs-mode" disabled={busy}>
            <legend className="rs-sr">Output</legend>
            {(["Search", "Rerank", "Answer"] as Mode[]).map((mode) => (
              <label key={mode}>
                <input
                  type="radio"
                  name="research-output"
                  value={mode}
                  checked={options.mode === mode}
                  onChange={() => update("mode", mode)}
                />
                <span>{mode}</span>
              </label>
            ))}
          </fieldset>
          {collection && (
            <span className="rs-scope">
              <Icon name="layers" size={14} />
              {collectionName}
            </span>
          )}
        </div>
        <div className="rs-composer">
          <label htmlFor="research-query">Query</label>
          <textarea
            id="research-query"
            placeholder={
              options.mode === "Answer"
                ? "Ask a question about this collection…"
                : "Enter a question or search terms…"
            }
            value={options.query}
            maxLength={4096}
            required
            rows={3}
            onChange={(e) => update("query", e.target.value)}
            disabled={busy}
          />
        </div>
        <fieldset className="rs-config" disabled={busy}>
          <legend className="rs-sr">Query configuration</legend>
          <div className="rs-models">
            <label className="rs-field">
              <span>Retrieval strategy</span>
              <select
                value={options.strategy}
                onChange={(e) => update("strategy", e.target.value as Strategy)}
              >
                <option value="lexical">Lexical</option>
                <option value="semantic">Semantic</option>
                <option value="hybrid">Hybrid</option>
              </select>
            </label>
            {options.strategy !== "lexical" && (
              <ModelSelect
                label="Embedding model"
                value={options.embedding}
                aliases={profiles?.embeddings ?? []}
                onChange={(value) => update("embedding", value)}
              />
            )}
            {options.mode !== "Search" && (
              <ModelSelect
                label="Reranking model"
                optional={options.mode === "Answer"}
                value={reranker}
                aliases={profiles?.rerankers ?? []}
                onChange={(value) => update("reranker", value)}
              />
            )}
            {options.mode === "Answer" && (
              <ModelSelect
                label="Generation model"
                value={options.generator}
                aliases={profiles?.generators ?? []}
                onChange={(value) => update("generator", value)}
              />
            )}
          </div>
          <details className="rs-options rs-disclosure">
            <summary>
              <Icon name="filter" size={14} />
              Query parameters
              {options.filters.length > 0 &&
                ` · ${options.filters.length} ${options.filters.length === 1 ? "filter" : "filters"}`}
            </summary>
            <div className="rs-advanced">
              <NumberField
                label="Result limit"
                value={options.limit}
                change={(v) => update("limit", v)}
                max={100}
              />
              {options.strategy !== "semantic" && (
                <NumberField
                  label="Lexical candidate depth"
                  value={options.lexicalDepth}
                  change={(v) => update("lexicalDepth", v)}
                  max={500}
                />
              )}
              {options.strategy !== "lexical" && (
                <NumberField
                  label="Semantic candidate depth"
                  value={options.semanticDepth}
                  change={(v) => update("semanticDepth", v)}
                  max={500}
                />
              )}
              {options.strategy === "hybrid" && (
                <NumberField
                  label="RRF constant"
                  value={options.rrf}
                  change={(v) => update("rrf", v)}
                  max={10000}
                />
              )}
              {options.mode !== "Search" && reranker && (
                <NumberField
                  label="Rerank depth"
                  value={options.rerankDepth}
                  change={(v) => update("rerankDepth", v)}
                  max={32}
                />
              )}
              {options.mode === "Answer" && (
                <>
                  <NumberField
                    label="Passage limit"
                    value={options.passages}
                    change={(v) => update("passages", v)}
                    max={16}
                  />
                  <NumberField
                    label="Context characters"
                    value={options.context}
                    change={(v) => update("context", v)}
                    max={32768}
                  />
                  <NumberField
                    label="Output token limit"
                    value={options.output}
                    change={(v) => update("output", v)}
                    max={2048}
                  />
                  <NumberField
                    label="Temperature"
                    value={options.temperature}
                    change={(v) => update("temperature", v)}
                    min={0}
                    max={2}
                    step="any"
                  />
                </>
              )}
            </div>
            <MetadataFilters
              filters={options.filters}
              change={(rows) => update("filters", rows)}
            />
          </details>
        </fieldset>
        <div className="rs-form-footer">
          <span className="rs-message" role="status">
            {busy ? progress[options.mode] : blocked || invalidFilter}
          </span>
          <button
            className="rs-submit"
            type="submit"
            disabled={
              busy || !!blocked || !!invalidFilter || !options.query.trim()
            }
          >
            <Icon
              name={options.mode === "Search" ? "search" : "play"}
              size={16}
            />
            {action[options.mode]}
          </button>
        </div>
      </form>
      {error && (
        <div className="rs-failure" role="alert">
          <Icon name="info" size={18} />
          <div>
            <strong>Query failed</strong>
            <p>{error.message}</p>
          </div>
        </div>
      )}
      {error && error.measurements.length > 0 && (
        <details className="rs-disclosure rs-inspector">
          <summary>Failed request measurements</summary>
          <Rows entries={error.measurements} />
        </details>
      )}
      <div className="rs-results" aria-busy={busy}>
        <div className="rs-results-bar">
          <h2>Results</h2>
          {result && (
            <span>
              <Icon name="time" size={13} />
              {duration(result.elapsed)} round trip
            </span>
          )}
        </div>
        {result ? (
          <>
            <div className="rs-run-query">
              <Icon name="search" size={16} />
              <span>{result.search.configuration.query}</span>
            </div>
            {result.ranking?.configuration.reranker_profile && (
              <nav aria-label="Ranking navigation" className="rs-rank-jumps">
                <button
                  type="button"
                  onClick={() => rerankedHeading.current?.focus()}
                >
                  Go to reranked passages
                </button>
                <button
                  type="button"
                  onClick={() => originalHeading.current?.focus()}
                >
                  Go to original retrieval
                </button>
                <button
                  type="button"
                  onClick={() => {
                    const panel = candidateSummary.current?.closest("details");
                    if (panel) panel.open = true;
                    candidateSummary.current?.focus();
                  }}
                >
                  Inspect raw candidate rankings
                </button>
              </nav>
            )}
            {result.answer && (
              <Answer data={result.answer} onSource={onSource} />
            )}
            {result.ranking?.configuration.reranker_profile && (
              <Passages
                search={result.search}
                ranking={result.ranking}
                onSource={onSource}
                headingRef={rerankedHeading}
              />
            )}
            <Passages
              search={result.search}
              onSource={onSource}
              headingRef={originalHeading}
            />
            <Candidates
              search={result.search}
              onSource={onSource}
              summaryRef={candidateSummary}
            />
            <Details result={result} />
            <p role="status" className="rs-sr">
              Query complete. {result.search.hits.length} retrieved passages.
            </p>
          </>
        ) : (
          <div className="rs-idle">
            <span className="rs-idle-icon">
              <Icon name="search" size={22} />
            </span>
            <strong>
              {busy
                ? progress[options.mode]
                : error
                  ? "No results from this request"
                  : "No query yet"}
            </strong>
            <p>
              {!busy && !error
                ? "Run a query to inspect ranked passages and source references."
                : busy
                  ? "Waiting for the workspace API."
                  : "Review the error above and try again."}
            </p>
          </div>
        )}
      </div>
    </div>
  );
}

export function Research(props: PageProps) {
  return (
    <Workbench
      key={JSON.stringify([
        props.token,
        props.workspace.id,
        props.collection,
        props.settings?.revision,
        props.settings?.profiles,
      ])}
      {...props}
    />
  );
}
