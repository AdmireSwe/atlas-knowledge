// @vitest-environment jsdom
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { PageProps } from "../workspace";
import { Research } from "./Research";

const props: PageProps = {
  token: "test-only",
  workspace: {
    id: "room",
    name: "Reading room",
    can_admin: false,
    collections: [{ id: "manuals", name: "Manuals" }],
  },
  collection: "manuals",
  onSource: () => undefined,
  settings: {
    revision: 1,
    defaults: {
      strategy: "lexical",
      limit: 6,
      chunk_strategy: "fixed",
      chunk_size: 400,
      chunk_overlap: 40,
      embedding_profile: null,
      generation_profile: null,
      reranker_profile: null,
    },
    profiles: {
      embeddings: ["vectors"],
      generators: ["writer"],
      rerankers: ["pairs"],
    },
  },
};
const span = {
  workspace_id: "room",
  collection_id: "manuals",
  source_key: "mosaic",
  document_id: "document",
  version_id: "version",
  representation_id: "representation",
  digest: "sha",
  profile_fingerprint: "profile",
  revision: 3,
  section_ordinal: 0,
  chunk_ordinal: 0,
  page: null,
  start: 5,
  end: 17,
};
const hit = {
  ...span,
  rank: 1,
  score: 0.6,
  lexical_rank: 1,
  semantic_rank: 2,
  metadata: {},
  text: "blue panels.",
};
const search = {
  configuration: {
    query: "panel",
    strategy: "hybrid",
    limit: 6,
    lexical_depth: 50,
    semantic_depth: 50,
    rrf_k: 60,
    scoring: {},
    embedding_profile: "vectors",
    embedding_space: null,
  },
  inputs: { lexical: [hit], semantic: [hit] },
  hits: [hit],
  embedding_tokens: 0,
};
const evidence = { ...span, evidence_id: "E1" };
const answer = {
  retrieval: search,
  configuration: {
    reranker_profile: null,
    max_output_tokens: 384,
    max_context_chars: 12000,
    max_passages: 5,
    temperature: 0,
    evidence_documents: 1,
    evidence_chars: 12,
    generator: { provider: "local", model: "writer", revision: "v1" },
    generation_profile: "writer",
  },
  latency_ms: { retrieval: 0.5, generation: 1.1, total: 1.6 },
  reranked: [],
  status: "answered",
  claims: [
    {
      text: "The panels are blue.",
      citations: [{ ...evidence, start: 5, end: 9, quote: "blue" }],
    },
  ],
  evidence: [evidence],
  usage: { input_tokens: 11, cached_input_tokens: 0, output_tokens: null },
};
const response = (data: unknown, status = 200) =>
  new Response(JSON.stringify(data), {
    status,
    headers: { "Content-Type": "application/json" },
  });
const fill = () =>
  fireEvent.change(screen.getByLabelText("Query"), {
    target: { value: "panel" },
  });
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("Research", () => {
  it("submits lexical queries with the saved limit and reports an empty result", async () => {
    const fetch = vi
      .fn()
      .mockResolvedValue(
        response({
          ...search,
          hits: [],
          inputs: { lexical: [], semantic: [] },
        }),
      );
    vi.stubGlobal("fetch", fetch);
    render(<Research {...props} />);
    fill();
    fireEvent.click(screen.getByRole("button", { name: "Search collection" }));
    await screen.findByText("No matching passages");
    expect(fetch.mock.calls[0][0]).toBe("/api/v1/workspaces/room/search");
    expect(JSON.parse(fetch.mock.calls[0][1].body)).toEqual({
      query: "panel",
      collections: ["manuals"],
      strategy: "lexical",
      limit: 6,
      lexical_depth: 50,
    });
  });

  it("reports effective reranked and original scores and preserves the immutable target", async () => {
    const fetch = vi.fn().mockResolvedValue(
      response({
        retrieval: search,
        configuration: {
          reranker_profile: "pairs",
          reranker: { model: "pairs", provider: "local", revision: "v1" },
        },
        latency_ms: { retrieval: 0.1, reranking: 0.2 },
        reranked: [
          {
            ...hit,
            rank: 1,
            score: 1.2,
            retrieval_rank: 2,
            retrieval_score: 0.6,
          },
        ],
      }),
    );
    vi.stubGlobal("fetch", fetch);
    const onSource = vi.fn();
    render(<Research {...props} onSource={onSource} />);
    fireEvent.click(screen.getByRole("radio", { name: "Rerank" }));
    fill();
    fireEvent.click(screen.getByRole("button", { name: "Rerank passages" }));
    await screen.findByRole("heading", { name: /Reranked passages/ });
    expect(screen.getByText("Retrieval #2 · 0.6")).toBeTruthy();
    expect(screen.getByText("1.2")).toBeTruthy();
    fireEvent.click(
      screen.getByRole("button", { name: "Go to original retrieval" }),
    );
    expect(document.activeElement?.textContent).toContain("Retrieved passages");
    fireEvent.click(
      screen.getByRole("button", { name: "Go to reranked passages" }),
    );
    expect(document.activeElement?.textContent).toContain("Reranked passages");
    fireEvent.click(
      screen.getByRole("button", { name: "Inspect raw candidate rankings" }),
    );
    expect(document.activeElement?.closest("details")?.open).toBe(true);
    expect(
      screen.getByRole("heading", { name: "Lexical candidates" }),
    ).toBeTruthy();
    expect(
      screen.getByRole("heading", { name: "Semantic candidates" }),
    ).toBeTruthy();
    fireEvent.click(
      screen.getAllByRole("button", {
        name: "Open mosaic, revision 3, chunk 0",
      })[0],
    );
    expect(onSource).toHaveBeenCalledWith({
      collection_id: "manuals",
      source_key: "mosaic",
      revision: 3,
      section_ordinal: 0,
      chunk_ordinal: 0,
      start: 5,
      end: 17,
    });
    expect(fetch.mock.calls[0][0]).toBe("/api/v1/workspaces/room/rerank");
    expect(JSON.parse(fetch.mock.calls[0][1].body).reranker_profile).toBe(
      "pairs",
    );
  });

  it("submits a hybrid answer and opens the citation quote span independently of the chunk", async () => {
    const fetch = vi.fn().mockResolvedValue(response(answer));
    vi.stubGlobal("fetch", fetch);
    const onSource = vi.fn();
    render(<Research {...props} onSource={onSource} />);
    fireEvent.click(screen.getByRole("radio", { name: "Answer" }));
    fireEvent.change(screen.getByLabelText("Retrieval strategy"), {
      target: { value: "hybrid" },
    });
    fill();
    fireEvent.click(screen.getByRole("button", { name: "Generate answer" }));
    await screen.findByText("The panels are blue.");
    const req = JSON.parse(fetch.mock.calls[0][1].body);
    expect(fetch.mock.calls[0][0]).toBe("/api/v1/workspaces/room/answers");
    expect(req).toMatchObject({
      strategy: "hybrid",
      embedding_profile: "vectors",
      generation_profile: "writer",
      temperature: 0,
      rrf_k: 60,
    });
    expect(req).not.toHaveProperty("reranker_profile");
    fireEvent.click(
      screen.getByRole("button", {
        name: "Open citation E1 from mosaic, revision 3",
      }),
    );
    expect(onSource).toHaveBeenCalledWith({
      collection_id: "manuals",
      source_key: "mosaic",
      revision: 3,
      chunk_ordinal: 0,
      section_ordinal: 0,
      start: 5,
      end: 9,
    });
    expect(
      screen.getByText("Cached input tokens").nextElementSibling?.textContent,
    ).toBe("0");
    expect(
      screen.getByText("Output tokens").nextElementSibling?.textContent,
    ).toBe("Unavailable");
  });

  it.each([
    ["Search", "Search collection", "search"],
    ["Rerank", "Rerank passages", "rerank"],
    ["Answer", "Generate answer", "answers"],
  ])(
    "sends exact filters in %s requests and can clear them",
    async (mode, action, path) => {
      const fetch = vi
        .fn()
        .mockImplementation(() =>
          Promise.resolve(response(mode === "Search" ? search : answer)),
        );
      vi.stubGlobal("fetch", fetch);
      render(<Research {...props} />);
      fill();
      fireEvent.click(screen.getByRole("radio", { name: mode }));
      fireEvent.click(screen.getByText("Query parameters"));
      fireEvent.click(screen.getByRole("button", { name: "Add filter" }));
      const run = screen.getByRole("button", { name: action });
      expect((run as HTMLButtonElement).disabled).toBe(true);
      fireEvent.change(screen.getByLabelText("Key for metadata filter 1"), {
        target: { value: "Shelf" },
      });
      fireEvent.change(screen.getByLabelText("Value for metadata filter 1"), {
        target: { value: " A3 " },
      });
      fireEvent.click(screen.getByRole("button", { name: "Add filter" }));
      fireEvent.change(screen.getByLabelText("Key for metadata filter 2"), {
        target: { value: "Shelf" },
      });
      expect(
        screen.getByText("Metadata filter 2 repeats an existing key."),
      ).toBeTruthy();
      fireEvent.change(screen.getByLabelText("Key for metadata filter 2"), {
        target: { value: "__proto__" },
      });
      fireEvent.click(run);
      await waitFor(() => expect(fetch).toHaveBeenCalledOnce());
      expect(fetch.mock.calls[0][0]).toBe(`/api/v1/workspaces/room/${path}`);
      expect(JSON.parse(fetch.mock.calls[0][1].body).metadata).toEqual(
        Object.fromEntries([
          ["Shelf", " A3 "],
          ["__proto__", ""],
        ]),
      );
      await screen.findByText(/Query complete/, { selector: "p" });
      fireEvent.click(screen.getByRole("button", { name: "Clear filters" }));
      fireEvent.click(run);
      await waitFor(() => expect(fetch).toHaveBeenCalledTimes(2));
      expect(JSON.parse(fetch.mock.calls[1][1].body)).not.toHaveProperty(
        "metadata",
      );
    },
  );

  it("bounds Unicode filter lengths and removes a single invalid filter", () => {
    render(<Research {...props} />);
    fill();
    fireEvent.click(screen.getByText("Query parameters"));
    fireEvent.click(screen.getByRole("button", { name: "Add filter" }));
    const key = screen.getByLabelText("Key for metadata filter 1");
    const value = screen.getByLabelText("Value for metadata filter 1");
    const run = screen.getByRole("button", {
      name: "Search collection",
    }) as HTMLButtonElement;
    fireEvent.change(key, { target: { value: "🌍".repeat(128) } });
    fireEvent.change(value, { target: { value: "🌍".repeat(2048) } });
    expect(run.disabled).toBe(false);
    fireEvent.change(key, { target: { value: "🌍".repeat(129) } });
    expect(run.disabled).toBe(true);
    fireEvent.change(key, { target: { value: "note" } });
    fireEvent.change(value, { target: { value: "x\u0000y" } });
    expect(run.disabled).toBe(true);
    fireEvent.click(
      screen.getByRole("button", { name: "Remove metadata filter 1" }),
    );
    expect(run.disabled).toBe(false);
  });

  it("surfaces provider errors and permits retry", async () => {
    const fetch = vi
      .fn()
      .mockResolvedValueOnce(
        response({ detail: "The embedding index is incomplete." }, 409),
      )
      .mockResolvedValueOnce(response(search));
    vi.stubGlobal("fetch", fetch);
    render(<Research {...props} />);
    fill();
    const run = screen.getByRole("button", { name: "Search collection" });
    fireEvent.click(run);
    expect((await screen.findByRole("alert")).textContent).toContain(
      "The embedding index is incomplete.",
    );
    fireEvent.click(run);
    await screen.findByRole("heading", { name: /Retrieved passages/ });
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("shows measured failed generation usage and excludes unrelated trace fields", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        response(
          {
            detail: "The model returned an invalid response.",
            code: "invalid_model_output",
            trace: {
              stage: "generation",
              latency_ms: {
                retrieval: 2,
                generation: 4.5,
                total: 7,
                diagnostic: 999,
                reranking: -1,
              },
              embedding_tokens: 3,
              usage: {
                input_tokens: 121,
                cached_input_tokens: 0,
                output_tokens: null,
              },
              estimated_cost: "private rate",
              raw: "private model output",
            },
          },
          502,
        ),
      ),
    );
    render(<Research {...props} />);
    fill();
    fireEvent.click(screen.getByRole("radio", { name: "Answer" }));
    fireEvent.change(screen.getByLabelText("Retrieval strategy"), {
      target: { value: "hybrid" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Generate answer" }));
    fireEvent.click(await screen.findByText("Failed request measurements"));

    const value = (label: string) =>
      screen.getByText(label).nextElementSibling?.textContent;
    expect(value("Failed stage")).toBe("generation");
    expect(value("Server generation")).toBe("4.5 ms");
    expect(value("Embedding tokens")).toBe("3");
    expect(value("Generation input tokens")).toBe("121");
    expect(value("Cached input tokens")).toBe("0");
    expect(value("Output tokens")).toBe("Unavailable");
    expect(value("Estimated cost")).toBe("Unavailable");
    expect(screen.queryByText("Server diagnostic")).toBeNull();
    expect(screen.queryByText("Server reranking")).toBeNull();
    expect(screen.queryByText(/private model output|private rate/)).toBeNull();
  });

  it("does not present a trace for denied requests", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        response(
          {
            detail: "Source access changed during the request.",
            code: "access_changed",
            trace: { stage: "generation", usage: { input_tokens: 42 } },
          },
          403,
        ),
      ),
    );
    render(<Research {...props} />);
    fill();
    fireEvent.click(screen.getByRole("radio", { name: "Answer" }));
    fireEvent.click(screen.getByRole("button", { name: "Generate answer" }));
    expect((await screen.findByRole("alert")).textContent).toContain("403");
    expect(screen.queryByText("Failed request measurements")).toBeNull();
    expect(screen.queryByText("Generation input tokens")).toBeNull();
  });

  it("aborts an in-flight response when the collection changes", async () => {
    let fulfill!: (response: Response) => void;
    const fetch = vi.fn().mockImplementation(
      () =>
        new Promise<Response>((resolve) => {
          fulfill = resolve;
        }),
    );
    vi.stubGlobal("fetch", fetch);
    const { rerender } = render(<Research {...props} />);
    fill();
    fireEvent.click(screen.getByRole("button", { name: "Search collection" }));
    await waitFor(() => expect(fetch).toHaveBeenCalledOnce());
    expect(screen.getByText("Waiting for the workspace API.")).toBeTruthy();
    rerender(<Research {...props} collection="second" />);
    expect(fetch.mock.calls[0][1].signal.aborted).toBe(true);
    await act(async () => fulfill(response(search)));
    expect(screen.queryByText("blue panels.")).toBeNull();
    expect((screen.getByLabelText("Query") as HTMLTextAreaElement).value).toBe(
      "",
    );
  });
});
