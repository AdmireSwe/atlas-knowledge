import { useState } from "react";
import { base, Icon } from "../workspace";
import type { PageProps } from "../workspace";
import { useDirectory } from "./Directory";
import { Upload } from "./Upload";
import type { UploadSelection } from "./Upload";
import { typeLabel } from "./model";
import "./documents.css";

export { SourceInspector } from "./Inspector";

export function Documents(ctx: PageProps) {
  if (!ctx.collection)
    return (
      <div className="docs-page">
        <h1>Documents</h1>
        <p>Select a collection to view its documents.</p>
      </div>
    );
  return (
    <Library
      key={JSON.stringify([
        ctx.token,
        ctx.workspace.id,
        ctx.collection,
        ctx.workspace.can_write,
        ctx.workspace.scope_revision,
      ])}
      ctx={ctx}
    />
  );
}

function Library({ ctx }: { ctx: PageProps }) {
  const path =
    base(ctx.workspace.id) +
    "/collections/" +
    encodeURIComponent(ctx.collection) +
    "/documents";
  const directory = useDirectory(ctx.token, path, "documents");
  const canWrite = ctx.workspace.can_write;
  const [filter, setFilter] = useState("");
  const [format, setFormat] = useState("");
  const [upload, setUpload] = useState<UploadSelection | null>(null);
  const [notice, setNotice] = useState("");
  const [drag, setDrag] = useState(false);
  const collection =
    ctx.workspace.collections.find((item) => item.id === ctx.collection)
      ?.name ?? ctx.collection;
  const filtered = directory.rows.filter(
    (item) =>
      (!format || typeLabel(item.media_type) === format) &&
      item.source_key.toLowerCase().includes(filter.trim().toLowerCase()),
  );
  const hasFilters = !!filter.trim() || !!format;
  const count = directory.rows.length;
  const formats = ["DOCX", "HTML", "JSON", "MD", "PDF", "TXT"];

  function startUpload(selection: UploadSelection) {
    setNotice("");
    setUpload(selection);
  }

  return (
    <div className="docs-page">
      <div className="doc-heading">
        <div>
          <h1>Documents</h1>
          <p>Source files and revision history for {collection}.</p>
        </div>
        {canWrite ? (
          <button className="doc-primary" onClick={() => startUpload({})}>
            <Icon name="upload" size={17} />
            Upload document
          </button>
        ) : (
          <span className="doc-read-only">
            <Icon name="lock" size={15} />
            Read-only access
          </span>
        )}
      </div>
      {notice && (
        <p className="doc-notice" role="status">
          {notice}
        </p>
      )}
      <div
        className={"doc-library" + (drag ? " doc-dragging" : "")}
        onDragOver={(event) => {
          if (event.dataTransfer.types.includes("Files")) {
            event.preventDefault();
            if (canWrite) setDrag(true);
          }
        }}
        onDragLeave={(event) => {
          if (!event.currentTarget.contains(event.relatedTarget as Node | null))
            setDrag(false);
        }}
        onDrop={(event) => {
          event.preventDefault();
          setDrag(false);
          if (!canWrite) return;
          if (event.dataTransfer.files.length === 1)
            startUpload({ file: event.dataTransfer.files[0] });
          else if (event.dataTransfer.files.length)
            setNotice("Drop one file at a time to publish a document.");
        }}
      >
        <div className="doc-library-head">
          <h2>
            <Icon name="folder" size={19} />
            Source files
          </h2>
          <button
            type="button"
            className="doc-text-button"
            disabled={directory.busy}
            onClick={() => void directory.load()}
          >
            Refresh
          </button>
        </div>
        <div className="doc-filters">
          <label className="doc-search">
            <Icon name="search" size={17} />
            <input
              aria-label="Filter documents"
              placeholder="Filter by source key…"
              type="search"
              value={filter}
              onChange={(event) => setFilter(event.target.value)}
            />
          </label>
          <select
            aria-label="Filter by file type"
            value={format}
            onChange={(event) => setFormat(event.target.value)}
          >
            <option value="">All file types</option>
            {formats.map((item) => (
              <option key={item}>{item}</option>
            ))}
          </select>
        </div>
        {directory.error && (
          <div className="doc-error-line" role="alert">
            <span>{directory.error}</span>
            <button
              className="doc-secondary"
              onClick={() => void directory.load(directory.cursor)}
            >
              Retry list
            </button>
          </div>
        )}
        {count > 0 && filtered.length > 0 && (
          <div
            className="doc-table-scroll"
            role="region"
            aria-label="Document directory"
            tabIndex={0}
          >
            <table
              className={canWrite ? "doc-table" : "doc-table doc-read-table"}
            >
              <thead>
                <tr>
                  <th scope="col">Document</th>
                  <th scope="col">Revision</th>
                  <th scope="col">Chunks</th>
                  <th scope="col">Status</th>
                  {canWrite && (
                    <th scope="col">
                      <span className="doc-sr">Actions</span>
                    </th>
                  )}
                </tr>
              </thead>
              <tbody>
                {filtered.map((row) => (
                  <tr key={row.document_id}>
                    <td>
                      <button
                        className="doc-source-button"
                        aria-label={row.source_key}
                        onClick={() =>
                          ctx.onSource({
                            collection_id: ctx.collection,
                            source_key: row.source_key,
                            revision: row.revision,
                          })
                        }
                      >
                        <span className="doc-file-glyph" aria-hidden="true">
                          <Icon name="file" size={19} />
                        </span>
                        <span className="doc-file-copy">
                          <strong>{row.source_key}</strong>
                          <small>
                            {typeLabel(row.media_type)}
                            <span className="doc-mobile-counts">
                              {" "}
                              · r{row.revision} · {row.chunk_count}{" "}
                              {row.chunk_count === 1 ? "chunk" : "chunks"}
                            </span>
                          </small>
                        </span>
                      </button>
                    </td>
                    <td>
                      <span className="doc-revision">r{row.revision}</span>
                    </td>
                    <td className="doc-numeric">
                      {row.chunk_count.toLocaleString()}
                    </td>
                    <td>
                      <span className="doc-status">
                        <i aria-hidden="true" />
                        Published
                      </span>
                    </td>
                    {canWrite && (
                      <td>
                        <button
                          type="button"
                          className="doc-icon-button"
                          title="Upload revision"
                          aria-label={"Upload revision of " + row.source_key}
                          onClick={() => startUpload({ existing: row })}
                        >
                          <Icon name="upload" size={16} />
                        </button>
                      </td>
                    )}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {directory.busy && !count && (
          <div className="doc-state" role="status">
            <Icon name="layers" size={25} />
            <strong>Loading documents…</strong>
          </div>
        )}
        {!directory.busy && !directory.error && !filtered.length && (
          <div className="doc-state">
            <div className="doc-state-icon">
              <Icon name={hasFilters ? "search" : "folder"} size={25} />
            </div>
            <strong>
              {hasFilters ? "No matching documents" : "No documents yet"}
            </strong>
            <p>
              {hasFilters
                ? directory.cursor
                  ? "Load more documents to extend this filter."
                  : "Try another source key or file type."
                : canWrite
                  ? "Upload a source file or drop it here to index the first document."
                  : "This collection has no published documents."}
            </p>
            {hasFilters && (
              <button
                className="doc-secondary"
                onClick={() => {
                  setFilter("");
                  setFormat("");
                }}
              >
                Clear filters
              </button>
            )}
          </div>
        )}
        <div className="doc-library-foot">
          <span>
            {hasFilters ? filtered.length + " of " : ""}
            {count} {directory.cursor ? "loaded " : ""}
            {count === 1 ? "document" : "documents"}
          </span>
          {directory.cursor && (
            <button
              type="button"
              className="doc-text-button"
              disabled={directory.busy}
              onClick={() => void directory.load(directory.cursor)}
            >
              {directory.busy ? "Loading…" : "Load more documents"}
            </button>
          )}
        </div>
      </div>
      {canWrite && upload && (
        <Upload
          ctx={ctx}
          path={path}
          selection={upload}
          onPublished={() => {
            void directory.load();
          }}
          onClose={(message) => {
            setNotice(message ?? "");
            setUpload(null);
          }}
        />
      )}
    </div>
  );
}
