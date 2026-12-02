// @vitest-environment jsdom
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, beforeAll, expect, it, vi } from "vitest";
import { Documents, SourceInspector } from "./Documents";
import type { PageProps } from "../workspace";

const ctx: PageProps = {
  token: "component-fixture",
  workspace: {
    id: "ws",
    name: "Library",
    can_admin: false,
    can_write: true,
    collections: [
      { id: "a", name: "Archive" },
      { id: "b", name: "Briefs" },
    ],
  },
  collection: "a",
  settings: null,
  onSource: vi.fn(),
};
const path = "/api/v1/workspaces/ws/collections/a/documents";
const directory = { documents: [], next_cursor: null };
const publication = {
  workspace_id: "ws",
  collection_id: "a",
  source_key: "memo",
  revision: 1,
  document_id: "d",
  version_id: "v1",
  digest: "a".repeat(64),
  media_type: "text/plain",
  profile: {
    parser_id: "text",
    parser_version: "v1",
    chunker_id: "fixed",
    chunker_version: "1",
    configuration: { size: 800, overlap: 0 },
    fingerprint: "b".repeat(64),
  },
};
const doc = {
  ...publication,
  sections: [{ ordinal: 0, text: "📚 Open at noon.", page: 3, metadata: {} }],
  chunks: [{ section_ordinal: 0, start: 0, end: 15, text: "📚 Open at noon." }],
};
const row = {
  ...publication,
  representation_id: "r1",
  is_current: true,
  section_count: 1,
  chunk_count: 1,
  profile_fingerprint: "b".repeat(64),
};
const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });

beforeAll(() => {
  if (!HTMLDialogElement.prototype.showModal)
    HTMLDialogElement.prototype.showModal = function () {
      this.setAttribute("open", "");
    };
  if (!HTMLDialogElement.prototype.close)
    HTMLDialogElement.prototype.close = function () {
      this.removeAttribute("open");
    };
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

it("pages real cursors, filters source keys and opens the selected immutable revision", async () => {
  const fetcher = vi.fn(async (url: string) =>
    url.includes("cursor=")
      ? json({
          documents: [
            { ...row, document_id: "d2", source_key: "reader", revision: 3 },
          ],
          next_cursor: null,
        })
      : json({ documents: [row], next_cursor: "memo" }),
  );
  vi.stubGlobal("fetch", fetcher);
  render(<Documents {...ctx} />);
  await screen.findByRole("button", { name: "memo" });
  fireEvent.change(screen.getByRole("searchbox"), {
    target: { value: "reader" },
  });
  expect(screen.getByText("No matching documents")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Load more documents" }));
  fireEvent.click(await screen.findByRole("button", { name: "reader" }));
  expect(fetcher.mock.calls.at(-1)?.[0]).toBe(path + "?limit=50&cursor=memo");
  expect(ctx.onSource).toHaveBeenCalledWith({
    collection_id: "a",
    source_key: "reader",
    revision: 3,
  });
});

it("retains a publication after embedding failure and retries only its semantic index", async () => {
  let indexes = 0;
  const fetcher = vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method === "PUT") return json(publication);
    if (url.endsWith("/embeddings"))
      return ++indexes === 1
        ? json({ detail: "Provider unavailable" }, 503)
        : json({
            ...publication,
            reused: false,
            embedding_profile: "local-embed",
          });
    return json(directory);
  });
  vi.stubGlobal("fetch", fetcher);
  const settings = {
    revision: 1,
    defaults: {
      strategy: "lexical" as const,
      limit: 10,
      embedding_profile: "local-embed",
      reranker_profile: null,
      generation_profile: null,
      chunk_strategy: "word" as const,
      chunk_size: 100,
      chunk_overlap: 10,
    },
    profiles: { embeddings: ["local-embed"], generators: [], rerankers: [] },
  };
  render(<Documents {...ctx} settings={settings} />);
  await screen.findByText("No documents yet");
  fireEvent.click(screen.getByRole("button", { name: "Upload document" }));
  fireEvent.change(screen.getByLabelText("Choose file"), {
    target: { files: [new File(["note"], "memo.txt", { type: "text/plain" })] },
  });
  fireEvent.change(screen.getByLabelText("Source key", { exact: false }), {
    target: { value: "memo" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Publish document" }));
  expect((await screen.findByRole("alert")).textContent).toContain(
    "Semantic index failed",
  );
  expect(screen.getByText("Published revision 1")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Retry semantic index" }));
  await screen.findByText("Semantic index ready · local-embed");
  const writes = fetcher.mock.calls.filter(
    ([, init]) => init?.method === "PUT",
  );
  expect(writes).toHaveLength(1);
  expect(writes[0][0]).toBe(
    path + "/memo?expected_revision=0&strategy=word&size=100&overlap=10",
  );
  expect(new Headers(writes[0][1]?.headers).get("Content-Type")).toBe(
    "text/plain",
  );
  expect(indexes).toBe(2);
});

it("discards a late reply from the previous collection when scope changes", async () => {
  let finish!: (value: Response) => void;
  const fetcher = vi.fn((url: string) =>
    url.startsWith(path)
      ? new Promise<Response>((resolve) => {
          finish = resolve;
        })
      : Promise.resolve(json(directory)),
  );
  vi.stubGlobal("fetch", fetcher);
  const rendered = render(<Documents {...ctx} />);
  await waitFor(() => expect(fetcher).toHaveBeenCalled());
  rendered.rerender(<Documents {...ctx} collection="b" />);
  await screen.findByText("No documents yet");
  finish(json({ documents: [row], next_cursor: null }));
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(screen.queryByRole("button", { name: "memo" })).toBeNull();
});

it("loads the immutable citation revision and highlights its exact Unicode span", async () => {
  const fetcher = vi.fn(async (url: string) => {
    if (url.includes("?"))
      return json({
        revisions: [
          { ...row, revision: 2 },
          { ...row, is_current: false },
        ],
        next_cursor: null,
      });
    return json(
      url.endsWith("/2")
        ? {
            ...doc,
            revision: 2,
            sections: [
              { ordinal: 0, page: null, text: "Updated.", metadata: {} },
            ],
          }
        : doc,
    );
  });
  vi.stubGlobal("fetch", fetcher);
  const rendered = render(
    <SourceInspector
      ctx={ctx}
      source={{
        collection_id: "a",
        source_key: "memo",
        revision: 1,
        section_ordinal: 0,
        chunk_ordinal: 0,
        page: 3,
        start: 10,
        end: 14,
      }}
      onClose={vi.fn()}
    />,
  );
  await screen.findByText("noon", { selector: "mark" });
  expect(fetcher.mock.calls[0][0]).toBe(path + "/memo/revisions/1");
  fireEvent.click(screen.getByRole("button", { name: "Revisions" }));
  fireEvent.click(await screen.findByRole("button", { name: "Revision 2" }));
  await screen.findByText("Updated.");
  expect(rendered.container.querySelector("mark")).toBeNull();
});

it("exposes unresolved locators without highlighting a substitute", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => json(doc)),
  );
  const rendered = render(
    <SourceInspector
      ctx={ctx}
      source={{
        collection_id: "a",
        source_key: "memo",
        revision: 1,
        section_ordinal: 0,
        start: 10,
        end: 14,
        page: 1,
      }}
      onClose={vi.fn()}
    />,
  );
  expect((await screen.findByRole("alert")).textContent).toContain(
    "could not be resolved",
  );
  expect(rendered.container.querySelector("mark")).toBeNull();
});

it("reports a malformed directory and can retry against the API", async () => {
  const fetcher = vi
    .fn()
    .mockResolvedValueOnce(json({}))
    .mockResolvedValueOnce(json(directory));
  vi.stubGlobal("fetch", fetcher);
  render(<Documents {...ctx} />);
  expect((await screen.findByRole("alert")).textContent).toContain(
    "invalid response",
  );
  fireEvent.click(screen.getByRole("button", { name: "Retry list" }));
  await screen.findByText("No documents yet");
});

it("accepts a dropped file and keeps an edited source key when the file is replaced", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => json(directory)),
  );
  render(<Documents {...ctx} />);
  await screen.findByText("No documents yet");
  const heading = screen.getByRole("heading", { name: "Source files" });
  fireEvent.drop(heading, {
    dataTransfer: { files: [new File(["first"], "notes.md")] },
  });
  expect((screen.getByLabelText("Source key") as HTMLInputElement).value).toBe(
    "notes.md",
  );
  fireEvent.change(screen.getByLabelText("Source key"), {
    target: { value: "manual-key" },
  });
  fireEvent.change(screen.getByLabelText("Choose file"), {
    target: { files: [new File(["second"], "new.md")] },
  });
  expect((screen.getByLabelText("Source key") as HTMLInputElement).value).toBe(
    "manual-key",
  );
});

it("keeps historical reading available after write permission is removed", async () => {
  const fetcher = vi.fn(async (_url: string, _init?: RequestInit) =>
    json({ documents: [row], next_cursor: null }),
  );
  vi.stubGlobal("fetch", fetcher);
  const mounted = render(<Documents {...ctx} />);
  await screen.findByRole("button", { name: "memo" });
  fireEvent.click(
    screen.getByRole("button", { name: "Upload revision of memo" }),
  );
  expect(
    await screen.findByRole("dialog", { name: "Upload revision" }),
  ).toBeTruthy();
  mounted.rerender(
    <Documents {...ctx} workspace={{ ...ctx.workspace, can_write: false }} />,
  );
  await screen.findByText("Read-only access");
  const source = await screen.findByRole("button", { name: "memo" });
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(screen.queryByRole("button", { name: /Upload/ })).toBeNull();
  fireEvent.drop(screen.getByRole("heading", { name: "Source files" }), {
    dataTransfer: { files: [new File(["example"], "read.md")] },
  });
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(screen.queryByText("Semantic index")).toBeNull();
  fireEvent.click(source);
  expect(ctx.onSource).toHaveBeenCalledWith({
    collection_id: "a",
    source_key: "memo",
    revision: 1,
  });
  expect(
    fetcher.mock.calls.every(
      ([, init]) => !init?.method || init.method === "GET",
    ),
  ).toBe(true);
});

it("reports a changed publication without overwriting the competing revision", async () => {
  const fetcher = vi.fn(async (_url: string, init?: RequestInit) =>
    init?.method === "PUT"
      ? json({ message: "The active revision differs." }, 409)
      : json({ documents: [{ ...row, revision: 7 }], next_cursor: null }),
  );
  vi.stubGlobal("fetch", fetcher);
  render(<Documents {...ctx} />);
  fireEvent.click(
    await screen.findByRole("button", { name: "Upload revision of memo" }),
  );
  fireEvent.change(screen.getByLabelText("Choose file"), {
    target: { files: [new File(["new content"], "renamed.txt")] },
  });
  const key = screen.getByLabelText("Source key") as HTMLInputElement;
  expect(key.value).toBe("memo");
  expect(key.readOnly).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "Publish document" }));
  expect((await screen.findByRole("alert")).textContent).toContain(
    "active revision differs",
  );
  const writes = fetcher.mock.calls.filter(
    ([, init]) => init?.method === "PUT",
  );
  expect(writes.map(([url]) => url)).toEqual([
    path + "/memo?expected_revision=7",
  ]);
  expect(screen.queryByText(/Published revision/)).toBeNull();
});
