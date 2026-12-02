export interface DocumentRow {
  source_key: string;
  document_id: string;
  version_id: string;
  representation_id: string;
  revision: number;
  digest: string;
  media_type: string;
  section_count: number;
  chunk_count: number;
  profile_fingerprint: string;
  is_current: boolean;
}

export interface Section {
  ordinal: number;
  text: string;
  page: number | null;
  metadata: Record<string, unknown>;
}

export interface Chunk {
  section_ordinal: number;
  start: number;
  end: number;
  text: string;
}

export interface Publication {
  workspace_id: string;
  collection_id: string;
  source_key: string;
  revision: number;
  document_id: string;
  version_id: string;
  digest: string;
  media_type: string;
  profile: {
    parser_id: string;
    parser_version: string;
    chunker_id: string;
    chunker_version: string;
    configuration: Record<string, unknown>;
    fingerprint: string;
  };
}

export interface SourceDocument extends Publication {
  sections: Section[];
  chunks: Chunk[];
}

export const fileTypes: Record<string, string> = {
  txt: "text/plain",
  md: "text/markdown",
  markdown: "text/markdown",
  html: "text/html",
  htm: "text/html",
  json: "application/json",
  pdf: "application/pdf",
  docx: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
};

const formats: Record<string, string> = {
  "text/plain": "TXT",
  "text/markdown": "MD",
  "text/html": "HTML",
  "application/json": "JSON",
  "application/pdf": "PDF",
  "application/vnd.openxmlformats-officedocument.wordprocessingml.document":
    "DOCX",
};

export const typeLabel = (media: string) =>
  Object.hasOwn(formats, media) ? formats[media] : media;
export const acceptedFiles = Object.keys(fileTypes)
  .map((ext) => "." + ext)
  .join(",");
export const validSourceKey = (key: string) =>
  /^[\w~-][\w.~-]{0,199}$/u.test(key);

export function suggestedKey(name: string) {
  return (
    name
      .normalize("NFKC")
      .replace(/[^a-zA-Z0-9._~-]+/g, "-")
      .replace(/^[.-]+/, "")
      .slice(0, 200) || "document"
  );
}

export function uploadType(
  file: Pick<File, "name" | "type">,
): string | undefined {
  const match = /\.([a-z0-9]+)$/i.exec(file.name);
  const ext = match?.[1].toLowerCase();
  if (ext && Object.hasOwn(fileTypes, ext)) return fileTypes[ext];
  return Object.hasOwn(formats, file.type) ? file.type : undefined;
}

export function validateFile(
  file: Pick<File, "name" | "size" | "type">,
): string | null {
  if (file.size === 0) return "The selected file is empty.";
  if (file.size > 8 * 1024 * 1024)
    return "The file exceeds the 8 MiB upload limit.";
  if (!uploadType(file))
    return "Choose a PDF, DOCX, Markdown, HTML, TXT or JSON document.";
  return null;
}

export function errorMessage(error: unknown) {
  return error instanceof Error
    ? error.message
    : "The request could not be completed.";
}

/** Python indexes text by Unicode code point. Convert the two boundaries without copying the section. */
export function splitSpan(
  text: string,
  start: number,
  end: number,
): [string, string, string] | null {
  if (
    !Number.isSafeInteger(start) ||
    !Number.isSafeInteger(end) ||
    start < 0 ||
    end <= start
  )
    return null;
  let unit = 0;
  let index = 0;
  let first = 0;
  for (const point of text) {
    if (index === start) first = unit;
    unit += point.length;
    index++;
    if (index === end)
      return [text.slice(0, first), text.slice(first, unit), text.slice(unit)];
  }
  return null;
}
