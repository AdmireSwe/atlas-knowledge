import { useCallback, useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import { api, ApiError, Icon } from "../workspace";
import { errorMessage } from "./model";
import type { DocumentRow } from "./model";

export function useDirectory(
  token: string,
  path: string,
  field: "documents" | "revisions",
) {
  const [rows, setRows] = useState<DocumentRow[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState("");
  const active = useRef<AbortController | null>(null);

  const load = useCallback(
    async (next: string | null = null) => {
      active.current?.abort();
      const controller = new AbortController();
      active.current = controller;
      setBusy(true);
      setError("");
      if (!next) {
        setRows([]);
        setCursor(null);
      }
      const query = new URLSearchParams({ limit: "50" });
      if (next) query.set("cursor", next);
      try {
        const page = await api<
          Record<typeof field, DocumentRow[]> & { next_cursor: string | null }
        >(token, path + "?" + query, { signal: controller.signal });
        if (!controller.signal.aborted) {
          if (
            !page ||
            !Array.isArray(page[field]) ||
            (page.next_cursor !== null &&
              typeof page.next_cursor !== "string") ||
            page[field].some(
              (row) =>
                !row ||
                typeof row.source_key !== "string" ||
                typeof row.media_type !== "string" ||
                !Number.isSafeInteger(row.revision) ||
                !Number.isSafeInteger(row.chunk_count) ||
                !Number.isSafeInteger(row.section_count),
            )
          ) {
            throw new Error(
              "The document directory returned an invalid response.",
            );
          }
          setRows((old) => (next ? [...old, ...page[field]] : page[field]));
          setCursor(page.next_cursor);
        }
      } catch (reason) {
        if (!controller.signal.aborted) {
          if (
            reason instanceof ApiError &&
            (reason.status === 401 || reason.status === 403)
          ) {
            setRows([]);
            setCursor(null);
          }
          setError(errorMessage(reason));
        }
      } finally {
        if (!controller.signal.aborted) setBusy(false);
      }
    },
    [token, path, field],
  );

  useEffect(() => {
    void load();
    return () => active.current?.abort();
  }, [load]);
  return { rows, cursor, busy, error, load };
}

export function Modal({
  title,
  onClose,
  children,
  className = "",
}: {
  title: string;
  onClose: () => void;
  children: ReactNode;
  className?: string;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const dialog = ref.current;
    dialog?.showModal();
    return () => dialog?.close();
  }, []);
  return (
    <dialog
      ref={ref}
      aria-label={title}
      className={"doc-modal " + className}
      onCancel={(event) => {
        event.preventDefault();
        onClose();
      }}
    >
      <header className="doc-modal-top">
        <h2>{title}</h2>
        <button
          type="button"
          className="doc-icon-button"
          onClick={onClose}
          aria-label={"Close " + title.toLowerCase()}
        >
          <Icon name="x" size={18} />
        </button>
      </header>
      {children}
    </dialog>
  );
}
