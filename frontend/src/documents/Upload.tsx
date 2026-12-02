import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { api, Icon } from "../workspace";
import type { PageProps } from "../workspace";
import { Modal } from "./Directory";
import {
  acceptedFiles,
  errorMessage,
  suggestedKey,
  typeLabel,
  uploadType,
  validSourceKey,
  validateFile,
} from "./model";
import type { DocumentRow, Publication } from "./model";

export interface UploadSelection {
  file?: File;
  existing?: DocumentRow;
}

export function Upload({
  ctx,
  path,
  selection,
  onClose,
  onPublished,
}: {
  ctx: PageProps;
  path: string;
  selection: UploadSelection;
  onClose: (notice?: string) => void;
  onPublished: () => void;
}) {
  const { existing } = selection;
  const [file, setFile] = useState<File | null>(selection.file ?? null);
  const [key, setKey] = useState(
    existing?.source_key ??
      (selection.file ? suggestedKey(selection.file.name) : ""),
  );
  const [profile, setProfile] = useState(
    ctx.settings?.defaults.embedding_profile ?? "",
  );
  const [publication, setPublication] = useState<Publication | null>(null);
  const [phase, setPhase] = useState<"publish" | "embeddings" | null>(null);
  const [indexReady, setIndexReady] = useState(false);
  const [error, setError] = useState(
    selection.file ? (validateFile(selection.file) ?? "") : "",
  );
  const [drag, setDrag] = useState(false);
  const request = useRef<AbortController | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const title = existing ? "Upload revision" : "Upload document";
  useEffect(() => () => request.current?.abort(), []);

  function pick(next: File | null) {
    setFile(next);
    setError(next ? (validateFile(next) ?? "") : "");
    if (
      next &&
      !existing &&
      (!key || (file && key === suggestedKey(file.name)))
    ) {
      setKey(suggestedKey(next.name));
    }
  }
  function close() {
    request.current?.abort();
    onClose(
      phase
        ? "Stopped waiting for the server. Refresh the document list to check its current state."
        : publication
          ? "Published revision " +
            publication.revision +
            " of " +
            publication.source_key +
            "."
          : undefined,
    );
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (phase || !file) return;
    const invalid =
      validateFile(file) ||
      (!validSourceKey(key) &&
        "Use 1–200 letters, digits, dots, tildes, underscores or hyphens. The first character cannot be a dot.");
    if (invalid) {
      setError(invalid);
      return;
    }
    const controller = new AbortController();
    request.current = controller;
    setError("");
    let saved = publication;
    try {
      const filePath = path + "/" + encodeURIComponent(key);
      if (!saved) {
        setPhase("publish");
        const query = new URLSearchParams({
          expected_revision: String(existing?.revision ?? 0),
        });
        const defaults = ctx.settings?.defaults;
        if (defaults) {
          query.set("strategy", defaults.chunk_strategy);
          query.set("size", String(defaults.chunk_size));
          query.set("overlap", String(defaults.chunk_overlap));
        }
        saved = await api<Publication>(ctx.token, filePath + "?" + query, {
          method: "PUT",
          headers: { "Content-Type": uploadType(file)! },
          body: file,
          signal: controller.signal,
        });
        if (controller.signal.aborted) return;
        if (
          !saved ||
          saved.workspace_id !== ctx.workspace.id ||
          saved.collection_id !== ctx.collection ||
          saved.source_key !== key ||
          !Number.isSafeInteger(saved.revision) ||
          saved.revision < 1
        ) {
          throw new Error(
            "The server did not confirm the requested publication. Refresh the document list before retrying.",
          );
        }
        setPublication(saved);
        onPublished();
      }
      if (profile) {
        setPhase("embeddings");
        const result = await api<
          Pick<
            Publication,
            "workspace_id" | "collection_id" | "source_key" | "revision"
          > & {
            embedding_profile: string;
          }
        >(ctx.token, filePath + "/embeddings", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            embedding_profile: profile,
            expected_revision: saved.revision,
          }),
          signal: controller.signal,
        });
        if (controller.signal.aborted) return;
        if (
          !result ||
          result.workspace_id !== ctx.workspace.id ||
          result.collection_id !== ctx.collection ||
          result.source_key !== key ||
          result.revision !== saved.revision ||
          result.embedding_profile !== profile
        ) {
          throw new Error(
            "The server did not confirm the requested semantic index.",
          );
        }
        setIndexReady(true);
      }
    } catch (reason) {
      if (!controller.signal.aborted) setError(errorMessage(reason));
    } finally {
      if (!controller.signal.aborted) setPhase(null);
    }
  }

  const complete = publication && (!profile || indexReady);
  return (
    <Modal title={title} onClose={close} className="doc-upload-modal">
      <form className="doc-upload-form" onSubmit={submit}>
        {!publication && (
          <fieldset disabled={phase !== null} className="doc-fieldset">
            {existing && (
              <p className="doc-field-note">
                Publishing a new revision of{" "}
                <strong>{existing.source_key}</strong> from revision{" "}
                {existing.revision}.
              </p>
            )}
            <div
              className={"doc-drop" + (drag ? " doc-dragging" : "")}
              onDragOver={(event) => {
                event.preventDefault();
                setDrag(true);
              }}
              onDragLeave={() => setDrag(false)}
              onDrop={(event) => {
                event.preventDefault();
                event.stopPropagation();
                setDrag(false);
                if (phase) return;
                if (event.dataTransfer.files.length !== 1) {
                  setError("Choose one file for each publication.");
                  return;
                }
                pick(event.dataTransfer.files[0]);
              }}
            >
              <div className="doc-drop-icon">
                <Icon name="upload" size={23} />
              </div>
              <strong>{file ? file.name : "Drop a file here"}</strong>
              <small>
                {file
                  ? typeLabel(uploadType(file) ?? file.type) +
                    " · " +
                    Math.ceil(file.size / 1024) +
                    " KiB"
                  : "PDF, DOCX, Markdown, HTML, TXT or JSON · Up to 8 MiB"}
              </small>
              <input
                ref={fileInput}
                className="doc-file-input"
                type="file"
                aria-label="Choose file"
                accept={acceptedFiles}
                onChange={(event) => {
                  pick(event.target.files?.[0] ?? null);
                  event.target.value = "";
                }}
              />
              <button
                type="button"
                className="doc-secondary"
                onClick={() => fileInput.current?.click()}
              >
                {file ? "Change file" : "Choose file"}
              </button>
            </div>
            <label className="doc-field">
              Source key
              <input
                aria-label="Source key"
                aria-describedby="doc-source-key-help"
                value={key}
                onChange={(event) => setKey(event.target.value)}
                maxLength={200}
                required
                readOnly={!!existing}
                autoComplete="off"
                spellCheck={false}
              />
              <small id="doc-source-key-help">
                The stable identifier used in searches and citations.
              </small>
            </label>
            {!!ctx.settings?.profiles.embeddings.length && (
              <label className="doc-field">
                Semantic index
                <select
                  value={profile}
                  onChange={(event) => setProfile(event.target.value)}
                >
                  <option value="">Skip embedding index</option>
                  {ctx.settings.profiles.embeddings.map((alias) => (
                    <option key={alias} value={alias}>
                      {alias}
                    </option>
                  ))}
                </select>
              </label>
            )}
          </fieldset>
        )}
        {publication && (
          <div className="doc-published" role="status">
            <strong>Published revision {publication.revision}</strong>
            <span>{publication.source_key}</span>
            {indexReady && <small>Semantic index ready · {profile}</small>}
          </div>
        )}
        {phase && (
          <div className="doc-progress" role="status">
            <span>
              {phase === "publish"
                ? "Uploading and indexing document…"
                : "Building semantic index…"}
            </span>
            <progress
              aria-label={
                phase === "publish" ? "Document ingestion" : "Semantic indexing"
              }
            />
          </div>
        )}
        {error && (
          <p className="doc-error" role="alert">
            {publication ? "Semantic index failed. " : ""}
            {error}
          </p>
        )}
        <footer className="doc-actions">
          <button type="button" className="doc-secondary" onClick={close}>
            {phase ? "Stop waiting" : complete ? "Done" : "Close"}
          </button>
          {!complete && (
            <button
              className="doc-primary"
              disabled={!!phase || !file || !key || !!validateFile(file)}
              type="submit"
            >
              <Icon name="upload" size={16} />
              {publication ? "Retry semantic index" : "Publish document"}
            </button>
          )}
        </footer>
      </form>
    </Modal>
  );
}
