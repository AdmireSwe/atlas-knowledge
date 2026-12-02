import { useEffect, useRef, useState } from "react";
import { api, base, Icon } from "../workspace";
import type { PageProps, SourceRef } from "../workspace";
import { Modal, useDirectory } from "./Directory";
import { errorMessage, splitSpan, typeLabel } from "./model";
import type { SourceDocument } from "./model";

type InspectorProps = {
  source: SourceRef;
  ctx: PageProps;
  onClose: () => void;
};
const views = ["Source text", "Chunks", "Revisions", "Metadata"] as const;
type View = (typeof views)[number];

export function SourceInspector(props: InspectorProps) {
  return (
    <Inspector
      key={JSON.stringify([
        props.ctx.token,
        props.ctx.workspace.id,
        props.ctx.workspace.scope_revision,
        props.source,
      ])}
      {...props}
    />
  );
}

function Inspector({ source, ctx, onClose }: InspectorProps) {
  const [revision, setRevision] = useState(source.revision);
  const path =
    base(ctx.workspace.id) +
    "/collections/" +
    encodeURIComponent(source.collection_id) +
    "/documents/" +
    encodeURIComponent(source.source_key);
  const permitted = ctx.workspace.collections.some(
    (collection) => collection.id === source.collection_id,
  );
  return (
    <Modal title="Source inspector" onClose={onClose} className="doc-inspector">
      <div className="doc-inspector-title">
        <span className="doc-file-glyph">
          <Icon name="file" size={23} />
        </span>
        <div>
          <h3>{source.source_key}</h3>
          <p>
            {ctx.workspace.collections.find(
              (collection) => collection.id === source.collection_id,
            )?.name ?? source.collection_id}{" "}
            <span> / </span> Revision {revision}
          </p>
        </div>
      </div>
      {!permitted ? (
        <p className="doc-error" role="alert">
          This collection is outside the selected workspace.
        </p>
      ) : (
        <Viewer
          key={revision}
          path={path}
          ctx={ctx}
          source={source}
          revision={revision}
          onRevision={setRevision}
        />
      )}
    </Modal>
  );
}

function Viewer({
  ctx,
  path,
  source,
  revision,
  onRevision,
}: {
  ctx: PageProps;
  path: string;
  source: SourceRef;
  revision: number;
  onRevision: (revision: number) => void;
}) {
  const [view, setView] = useState<View>("Source text");
  const [doc, setDoc] = useState<SourceDocument | null>(null);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setError("");
    void api<SourceDocument>(ctx.token, path + "/revisions/" + revision, {
      signal: controller.signal,
    })
      .then((value) => {
        if (controller.signal.aborted) return;
        if (
          value.revision !== revision ||
          value.source_key !== source.source_key ||
          value.collection_id !== source.collection_id ||
          value.workspace_id !== ctx.workspace.id
        )
          throw new Error(
            "The returned publication does not match the requested source.",
          );
        if (
          !Array.isArray(value.sections) ||
          !Array.isArray(value.chunks) ||
          !value.profile
        ) {
          throw new Error(
            "The document service returned an incomplete revision.",
          );
        }
        setDoc(value);
      })
      .catch((reason) => {
        if (!controller.signal.aborted) setError(errorMessage(reason));
      });
    return () => controller.abort();
  }, [
    path,
    ctx.token,
    ctx.workspace.id,
    source.source_key,
    source.collection_id,
    revision,
    attempt,
  ]);

  return (
    <>
      <div className="doc-tabs" role="group" aria-label="Source views">
        {views.map((name) => (
          <button
            key={name}
            type="button"
            aria-pressed={view === name}
            onClick={() => setView(name)}
          >
            {name}
          </button>
        ))}
      </div>
      <div className="doc-inspector-body">
        {view === "Revisions" ? (
          <History
            token={ctx.token}
            path={path}
            revision={revision}
            onRevision={(next) => {
              onRevision(next);
              setView("Source text");
            }}
          />
        ) : error ? (
          <div className="doc-error-line" role="alert">
            <span>{error}</span>
            <button
              className="doc-secondary"
              onClick={() => setAttempt((n) => n + 1)}
            >
              Retry source
            </button>
          </div>
        ) : !doc ? (
          <p className="doc-field-note" role="status">
            Loading revision {revision}…
          </p>
        ) : view === "Metadata" ? (
          <Metadata doc={doc} />
        ) : view === "Chunks" ? (
          <Chunks doc={doc} />
        ) : (
          <SourceText
            doc={doc}
            target={revision === source.revision ? source : undefined}
          />
        )}
      </div>
    </>
  );
}

function SourceText({
  doc,
  target,
}: {
  doc: SourceDocument;
  target?: SourceRef;
}) {
  const targetChunk =
    target?.chunk_ordinal == null
      ? undefined
      : doc.chunks[target.chunk_ordinal];
  const targetSection = target?.section_ordinal ?? targetChunk?.section_ordinal;
  const [sectionId, setSectionId] = useState(
    targetSection ?? doc.sections[0]?.ordinal,
  );
  const section = doc.sections.find((s) => s.ordinal === sectionId);
  const start = target?.start ?? targetChunk?.start;
  const end = target?.end ?? targetChunk?.end;
  const hasSpan =
    target?.start != null ||
    target?.end != null ||
    target?.chunk_ordinal != null;
  const pairedOffsets = (target?.start == null) === (target?.end == null);
  const citedSection =
    targetSection !== undefined && sectionId === targetSection;
  const hasChunk =
    target?.chunk_ordinal == null ||
    (targetChunk &&
      targetChunk.section_ordinal === sectionId &&
      start !== undefined &&
      end !== undefined &&
      targetChunk.start <= start &&
      end <= targetChunk.end);
  const hasPage = target?.page == null || target.page === section?.page;
  const span =
    citedSection &&
    section &&
    start !== undefined &&
    end !== undefined &&
    hasChunk &&
    hasPage &&
    pairedOffsets
      ? splitSpan(section.text, start, end)
      : null;
  const mark = useRef<HTMLElement>(null);
  useEffect(() => {
    mark.current?.scrollIntoView?.({ block: "nearest" });
  }, [sectionId]);

  return (
    <>
      <div className="doc-section-head">
        <label>
          Section
          <select
            value={sectionId ?? ""}
            onChange={(event) => setSectionId(Number(event.target.value))}
          >
            {doc.sections.map((item) => (
              <option key={item.ordinal} value={item.ordinal}>
                {item.ordinal + 1} of {doc.sections.length}
                {item.page != null ? " · Page " + item.page : ""}
              </option>
            ))}
          </select>
        </label>
        {span && (
          <span className="doc-span-tag">
            Characters {start}–{end}
          </span>
        )}
      </div>
      {(citedSection || targetSection === undefined) && hasSpan && !span && (
        <p className="doc-error" role="alert">
          The cited span could not be resolved in this revision.
        </p>
      )}
      {!section && (
        <p className="doc-field-note">
          This section is unavailable in the selected revision.
        </p>
      )}
      {section && (
        <div
          className="doc-source-text"
          tabIndex={0}
          aria-label="Original section text"
        >
          {span ? (
            <>
              {span[0]}
              <mark ref={mark}>{span[1]}</mark>
              {span[2]}
            </>
          ) : (
            section.text
          )}
        </div>
      )}
    </>
  );
}

function Chunks({ doc }: { doc: SourceDocument }) {
  const [visible, setVisible] = useState(25);
  return (
    <div>
      <p className="doc-panel-label">
        {doc.chunks.length} indexed{" "}
        {doc.chunks.length === 1 ? "chunk" : "chunks"}
      </p>
      <ol className="doc-chunks">
        {doc.chunks.slice(0, visible).map((chunk, ordinal) => (
          <li key={ordinal}>
            <div>
              <strong>Chunk {ordinal}</strong>
              <small>
                Section {chunk.section_ordinal + 1} · Characters {chunk.start}–
                {chunk.end}
              </small>
            </div>
            <p>{chunk.text}</p>
          </li>
        ))}
      </ol>
      {visible < doc.chunks.length && (
        <button
          className="doc-secondary"
          onClick={() => setVisible((n) => n + 25)}
        >
          Show more chunks
        </button>
      )}
    </div>
  );
}

function History({
  token,
  path,
  revision,
  onRevision,
}: {
  token: string;
  path: string;
  revision: number;
  onRevision: (n: number) => void;
}) {
  const history = useDirectory(token, path + "/revisions", "revisions");
  return (
    <div className="doc-history">
      {history.error && (
        <div role="alert" className="doc-error-line">
          <span>{history.error}</span>
          <button
            className="doc-secondary"
            onClick={() => void history.load(history.cursor)}
          >
            Retry revisions
          </button>
        </div>
      )}
      {history.busy && !history.rows.length && (
        <p role="status">Loading revision history…</p>
      )}
      {!history.busy && !history.error && !history.rows.length && (
        <p>No recorded revisions.</p>
      )}
      <ul>
        {history.rows.map((row) => (
          <li key={row.revision}>
            <button
              aria-label={"Revision " + row.revision}
              type="button"
              aria-current={row.revision === revision ? "true" : undefined}
              onClick={() => onRevision(row.revision)}
            >
              <span className="doc-file-glyph">
                <Icon name="layers" size={17} />
              </span>
              <span>
                <strong>Revision {row.revision}</strong>
                <small>
                  {row.section_count} sections · {row.chunk_count} chunks
                </small>
              </span>
              {row.is_current && (
                <span className="doc-status">
                  <i aria-hidden="true" />
                  Current
                </span>
              )}
              <Icon name="chevron-right" size={16} />
            </button>
          </li>
        ))}
      </ul>
      {history.cursor && (
        <button
          className="doc-secondary"
          disabled={history.busy}
          onClick={() => void history.load(history.cursor)}
        >
          Load older revisions
        </button>
      )}
    </div>
  );
}

function Metadata({ doc }: { doc: SourceDocument }) {
  const fields = [
    ["Source key", doc.source_key],
    ["Format", typeLabel(doc.media_type)],
    ["Revision", String(doc.revision)],
    ["Document ID", doc.document_id],
    ["Version ID", doc.version_id],
    ["SHA-256", doc.digest],
    ["Parser", doc.profile.parser_id + " · " + doc.profile.parser_version],
    ["Chunker", doc.profile.chunker_id + " · " + doc.profile.chunker_version],
    ["Chunk configuration", JSON.stringify(doc.profile.configuration)],
    ["Profile fingerprint", doc.profile.fingerprint],
    ["Sections", String(doc.sections.length)],
    ["Chunks", String(doc.chunks.length)],
  ];
  return (
    <dl className="doc-meta">
      {fields.map(([name, value]) => (
        <div key={name}>
          <dt>{name}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  );
}
