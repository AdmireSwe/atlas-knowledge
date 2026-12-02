// @vitest-environment jsdom
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, beforeAll, beforeEach, expect, it, vi } from "vitest";
import { App } from "./App";
import { api as request, type Session, type Settings } from "./workspace";

const credential = "synthetic-session-test-credential";
const session: Session = {
  principal: "fixture operator",
  role: "admin",
  workspaces: ["a", "b"].map((id) => ({
    id,
    name: `Team ${id.toUpperCase()}`,
    can_admin: true,
    can_write: true,
    scope_revision: `scope-${id}-1`,
    collections: [{ id: "library", name: `Library ${id.toUpperCase()}` }],
  })),
};
function settings(limit: number, revision = 1): Settings {
  return {
    revision,
    defaults: {
      strategy: "lexical",
      limit,
      chunk_strategy: "fixed",
      chunk_size: 100,
      chunk_overlap: 10,
      embedding_profile: null,
      generation_profile: null,
      reranker_profile: null,
    },
    profiles: { embeddings: [], generators: [], rerankers: [] },
  };
}
const sourceKey = "private-manual-alpha";
const sectionText = "Protected archive page for the first scope";
const publication = {
  workspace_id: "a",
  collection_id: "library",
  source_key: sourceKey,
  document_id: "doc",
  version_id: "v1",
  revision: 1,
  media_type: "text/plain",
  digest: "a".repeat(64),
  profile: {
    parser_id: "text",
    parser_version: "1",
    chunker_id: "fixed",
    chunker_version: "1",
    configuration: {},
    fingerprint: "b".repeat(64),
  },
};
const documentRow = {
  ...publication,
  representation_id: "repr",
  is_current: true,
  section_count: 1,
  chunk_count: 1,
  profile_fingerprint: publication.profile.fingerprint,
};
const source = {
  ...publication,
  sections: [{ ordinal: 0, page: null, text: sectionText, metadata: {} }],
  chunks: [
    {
      section_ordinal: 0,
      start: 0,
      end: sectionText.length,
      text: sectionText,
    },
  ],
};
const json = (value: unknown, status = 200) =>
  new Response(JSON.stringify(value), {
    status,
    headers: { "Content-Type": "application/json" },
  });
function deferredResponse() {
  let resolve!: (value: Response) => void;
  const promise = new Promise<Response>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}
function settingsPath(path: string, workspace: string) {
  return (
    new URL(path, window.location.origin).pathname ===
    `/api/v1/workspaces/${workspace}/settings`
  );
}
type RequestOverride = (
  path: string,
  init: RequestInit,
) => Response | Promise<Response> | undefined;
function serve(override: RequestOverride = () => undefined) {
  const fetcher = vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path === "/api/v1/health") return json({ status: "ok" });
    if (path.startsWith("/api/v1/benchmarks/"))
      return json({ detail: "Public demonstration unavailable" }, 503);
    expect(new Headers(init.headers).get("authorization")).toBe(
      "Bearer " + credential,
    );
    const special = override(path, init);
    if (special !== undefined) return special;
    if (path === "/api/v1/session") return json(session);
    if (settingsPath(path, "a")) return json(settings(5));
    if (settingsPath(path, "b")) return json(settings(17));
    throw new Error("Unplanned test request to " + path);
  });
  vi.stubGlobal("fetch", fetcher);
  return fetcher;
}
async function connect() {
  fireEvent.click(
    screen.getAllByRole("button", { name: "Connect workspace" })[0],
  );
  const dialog = within(
    screen.getByRole("dialog", { name: "Connect workspace" }),
  );
  fireEvent.change(dialog.getByLabelText("Access token"), {
    target: { value: credential },
  });
  fireEvent.click(dialog.getByRole("button", { name: "Connect" }));
  await screen.findByRole("combobox", { name: "Switch workspace" });
}
function choose(workspace: string) {
  fireEvent.change(screen.getByRole("combobox", { name: "Switch workspace" }), {
    target: { value: workspace },
  });
}
function refreshSession() {
  fireEvent(document, new Event("visibilitychange"));
}
function value(label: string) {
  return (screen.getByLabelText(label) as HTMLInputElement).value;
}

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
beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  window.history.replaceState(null, "", "#settings");
  vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
  vi.spyOn(window, "scrollTo").mockImplementation(() => {});
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

it("discards a delayed settings read from A after B has loaded, even if the transport resolves it", async () => {
  const delayed = deferredResponse();
  const api = serve((path) =>
    settingsPath(path, "a") ? delayed.promise : undefined,
  );
  render(<App />);
  await connect();
  await waitFor(() =>
    expect(api.mock.calls.some(([p]) => settingsPath(p, "a"))).toBe(true),
  );
  choose("b");
  await waitFor(() => expect(value("Result limit")).toBe("17"));
  await act(async () => delayed.resolve(json(settings(41, 9))));
  expect(value("Workspace name")).toBe("Team B");
  expect(value("Result limit")).toBe("17");
});

it("loads collection-scoped settings and removes old aliases while the new collection is pending", async () => {
  const twoCollections = structuredClone(session);
  twoCollections.workspaces[0].collections.push({ id: "annex", name: "Annex" });
  const library = settings(5);
  library.profiles.embeddings = ["library-model"];
  const annex = settings(11);
  annex.profiles.embeddings = ["annex-model", "retired-model"];
  const lateLibrary = deferredResponse();
  const loadingAnnex = deferredResponse();
  const requestedCollections: (string | null)[] = [];
  serve((path, init) => {
    if (path === "/api/v1/session") return json(twoCollections);
    if (!settingsPath(path, "a")) return;
    if (init.method === "PUT") {
      expect(
        new URL(path, window.location.origin).searchParams.get("collection_id"),
      ).toBe("annex");
      const saved = settings(13, 2);
      saved.profiles.embeddings = ["annex-model", "workspace-model"];
      return json(saved);
    }
    const collection = new URL(path, window.location.origin).searchParams.get(
      "collection_id",
    );
    requestedCollections.push(collection);
    if (collection === "library")
      return requestedCollections.length === 1
        ? json(library)
        : lateLibrary.promise;
    if (collection === "annex") return loadingAnnex.promise;
    throw new Error("Missing collection on settings read");
  });
  render(<App />);
  await connect();
  await screen.findByRole("option", { name: "library-model" });
  refreshSession();
  await waitFor(() =>
    expect(requestedCollections).toEqual(["library", "library"]),
  );
  fireEvent.change(screen.getByRole("combobox", { name: "Collection" }), {
    target: { value: "annex" },
  });
  await waitFor(() =>
    expect(requestedCollections).toEqual(["library", "library", "annex"]),
  );
  expect(screen.queryByRole("option", { name: "library-model" })).toBeNull();
  expect(screen.queryByLabelText("Result limit")).toBeNull();
  await act(async () => loadingAnnex.resolve(json(annex)));
  await screen.findByRole("option", { name: "annex-model" });
  await act(async () =>
    lateLibrary.resolve(json({ ...library, revision: 12 })),
  );
  expect(screen.queryByRole("option", { name: "library-model" })).toBeNull();
  expect(value("Result limit")).toBe("11");
  fireEvent.change(screen.getByLabelText("Result limit"), {
    target: { value: "13" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Save configuration" }));
  await screen.findByText("Configuration saved.");
  expect(value("Result limit")).toBe("13");
  expect(screen.getByRole("option", { name: "annex-model" })).toBeTruthy();
  expect(screen.queryByRole("option", { name: "workspace-model" })).toBeNull();
  expect(screen.queryByRole("option", { name: "retired-model" })).toBeNull();
});

it("retains the unsaved draft and makes no settings request on reselecting the active workspace or collection", async () => {
  const api = serve();
  render(<App />);
  await connect();
  await screen.findByLabelText("Result limit");
  fireEvent.change(screen.getByLabelText("Result limit"), {
    target: { value: "19" },
  });
  choose("a");
  fireEvent.change(screen.getByRole("combobox", { name: "Collection" }), {
    target: { value: "library" },
  });
  expect(value("Result limit")).toBe("19");
  expect(api.mock.calls.filter(([p]) => settingsPath(p, "a"))).toHaveLength(1);
});

it.each([false, true])(
  "discards an old write acknowledgement after switching away, including a return to the same ID (%s)",
  async (returnToA) => {
    const delayed = deferredResponse();
    let writes = 0;
    serve((path, init) => {
      if (settingsPath(path, "a") && init.method === "PUT") {
        ++writes;
        expect(JSON.parse(init.body as string).defaults.limit).toBe(23);
        return delayed.promise;
      }
    });
    render(<App />);
    await connect();
    await screen.findByLabelText("Result limit");
    fireEvent.change(screen.getByLabelText("Result limit"), {
      target: { value: "23" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save configuration" }));
    await waitFor(() => expect(writes).toBe(1));
    choose("b");
    await waitFor(() => expect(value("Result limit")).toBe("17"));
    if (returnToA) {
      choose("a");
      await waitFor(() => expect(value("Result limit")).toBe("5"));
    }
    await act(async () => delayed.resolve(json(settings(23, 9))));
    expect(value("Result limit")).toBe(returnToA ? "5" : "17");
    expect(screen.queryByText("Configuration saved.")).toBeNull();
  },
);

it("preserves unsaved directory and configuration values after an unchanged visible-tab refresh", async () => {
  const reply = deferredResponse();
  let reads = 0;
  const api = serve((path) =>
    settingsPath(path, "a") && ++reads === 2 ? reply.promise : undefined,
  );
  render(<App />);
  await connect();
  await screen.findByLabelText("Result limit");
  for (const [label, draft] of [
    ["Workspace name", "Workspace draft"],
    ["Collection name", "Collection draft"],
    ["Result limit", "19"],
  ]) {
    fireEvent.change(screen.getByLabelText(label), {
      target: { value: draft },
    });
  }
  refreshSession();
  await waitFor(() =>
    expect(api.mock.calls.filter(([p]) => settingsPath(p, "a"))).toHaveLength(
      2,
    ),
  );
  expect(api.mock.calls.filter(([p]) => p.endsWith("/session"))).toHaveLength(
    2,
  );
  await act(async () => reply.resolve(json(settings(5))));
  expect(value("Workspace name")).toBe("Workspace draft");
  expect(value("Collection name")).toBe("Collection draft");
  expect(value("Result limit")).toBe("19");
  expect(api.mock.calls.some(([, init]) => init?.method === "PUT")).toBe(false);
});

it.each(["source grant", "principal"])(
  "closes the source inspector and clears private documents after the %s changes",
  async (change) => {
    window.history.replaceState(null, "", "#documents");
    let revoked = false;
    const revised = structuredClone(session);
    if (change === "source grant")
      revised.workspaces[0].scope_revision = "scope-a-2";
    else revised.principal = "replacement operator";
    const api = serve((path) => {
      if (path.endsWith("/session")) return json(revoked ? revised : session);
      if (
        path.startsWith("/api/v1/workspaces/a/collections/library/documents?")
      )
        return json({
          documents: revoked ? [] : [documentRow],
          next_cursor: null,
        });
      if (path.endsWith("/" + sourceKey + "/revisions/1"))
        return revoked ? json({ detail: "Unavailable" }, 404) : json(source);
    });
    render(<App />);
    await connect();
    await screen.findByRole("button", { name: sourceKey });
    fireEvent.change(screen.getByRole("searchbox"), {
      target: { value: sourceKey },
    });
    fireEvent.click(screen.getByRole("button", { name: sourceKey }));
    const inspector = await screen.findByRole("dialog", {
      name: "Source inspector",
    });
    expect(await within(inspector).findByText(sectionText)).toBeTruthy();
    revoked = true;
    refreshSession();
    await waitFor(() =>
      expect(
        screen.queryByRole("dialog", { name: "Source inspector" }),
      ).toBeNull(),
    );
    await waitFor(() =>
      expect(
        api.mock.calls.filter(([p]) => p.includes("/documents?")),
      ).toHaveLength(2),
    );
    expect(screen.queryByText(sectionText)).toBeNull();
    expect(screen.queryByRole("button", { name: sourceKey })).toBeNull();
    expect((screen.getByRole("searchbox") as HTMLInputElement).value).toBe("");
    expect(
      (
        screen.getByRole("combobox", {
          name: "Switch workspace",
        }) as HTMLSelectElement
      ).value,
    ).toBe("a");
  },
);

it("keeps the credential out of persistent storage and loses private workspace state on sign-out", async () => {
  serve();
  const app = render(<App />);
  await connect();
  await screen.findByLabelText("Result limit");
  const checkStorage = () => {
    for (const storage of [localStorage, sessionStorage]) {
      const stored = JSON.stringify(Object.entries(storage));
      expect(stored).not.toContain(credential);
      expect(stored).not.toContain(session.principal);
    }
    expect(window.location.href).not.toContain(credential);
  };
  checkStorage();
  fireEvent.click(screen.getByRole("button", { name: "Sign out" }));
  await waitFor(() =>
    expect(
      screen.queryByRole("combobox", { name: "Switch workspace" }),
    ).toBeNull(),
  );
  expect(screen.queryByDisplayValue("Team A")).toBeNull();
  checkStorage();
  app.unmount();
  render(<App />);
  expect(
    screen.queryByRole("combobox", { name: "Switch workspace" }),
  ).toBeNull();
  expect(
    screen.getAllByRole("button", { name: "Connect workspace" }).length,
  ).toBeGreaterThan(0);
});

it("ignores an older session rejection after switching to a freshly authorized workspace", async () => {
  const prior = deferredResponse();
  let sessions = 0;
  const api = serve((path) => {
    if (path === "/api/v1/session" && ++sessions === 2) return prior.promise;
  });
  render(<App />);
  await connect();
  await screen.findByLabelText("Result limit");
  refreshSession();
  await waitFor(() => expect(sessions).toBe(2));
  choose("b");
  await waitFor(() => expect(value("Result limit")).toBe("17"));
  refreshSession();
  await waitFor(() =>
    expect(api.mock.calls.filter(([p]) => settingsPath(p, "b"))).toHaveLength(
      2,
    ),
  );
  expect(sessions).toBe(3);
  await act(async () =>
    prior.resolve(json({ detail: "Expired previous session response" }, 401)),
  );
  expect(
    (
      screen.getByRole("combobox", {
        name: "Switch workspace",
      }) as HTMLSelectElement
    ).value,
  ).toBe("b");
  expect(value("Result limit")).toBe("17");
});

it.each([401, 403])(
  "handles a current workspace HTTP %i by clearing private fields",
  async (status) => {
    serve((path, init) => {
      if (settingsPath(path, "a") && init.method === "PUT")
        return json({ detail: "Denied" }, status);
    });
    render(<App />);
    await connect();
    await screen.findByLabelText("Result limit");
    fireEvent.change(screen.getByLabelText("Result limit"), {
      target: { value: "7" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save configuration" }));
    await waitFor(() =>
      expect(screen.queryByLabelText("Workspace name")).toBeNull(),
    );
    expect(
      screen.queryByRole("combobox", { name: "Switch workspace" }),
    ).toBeNull();
    expect(screen.queryByText(session.principal)).toBeNull();
    if (status === 401) {
      expect(screen.queryByRole("button", { name: "Sign out" })).toBeNull();
      expect(screen.getByRole("alert").textContent).toMatch(
        /expired or was revoked/i,
      );
    } else {
      fireEvent.click(screen.getByRole("button", { name: "Recheck session" }));
      await screen.findByLabelText("Workspace name");
      await waitFor(() => expect(value("Result limit")).toBe("5"));
    }
  },
);

it("hides private configuration after a failed session refresh and rechecks the credential before restoring it", async () => {
  let confirms = 0;
  const second = deferredResponse();
  const access = serve((path) => {
    if (path === "/api/v1/session" && ++confirms === 2) return second.promise;
  });
  render(<App />);
  await connect();
  await screen.findByLabelText("Result limit");
  refreshSession();
  await act(async () =>
    second.resolve(json({ detail: "Service unavailable" }, 503)),
  );
  expect(screen.queryByDisplayValue("Team A")).toBeNull();
  expect(screen.queryByText(session.principal)).toBeNull();
  expect(screen.getByRole("alert").textContent).toMatch(/unable to verify/i);
  expect(access.mock.calls.filter(([p]) => settingsPath(p, "a"))).toHaveLength(
    1,
  );
  fireEvent.click(screen.getByRole("button", { name: "Recheck session" }));
  await waitFor(() => expect(value("Result limit")).toBe("5"));
  expect(confirms).toBe(3);
  expect(screen.queryByRole("button", { name: "Recheck session" })).toBeNull();
});

it("removes a withdrawn model from an unsaved draft while retaining unrelated edits at the same revision", async () => {
  const first = settings(5);
  first.profiles.embeddings = ["initial-model"];
  let published = first;
  serve((path) => (settingsPath(path, "a") ? json(published) : undefined));
  render(<App />);
  await connect();
  await screen.findByRole("option", { name: "initial-model" });
  fireEvent.change(screen.getByLabelText("Embedding model"), {
    target: { value: "initial-model" },
  });
  fireEvent.change(screen.getByLabelText("Retrieval strategy"), {
    target: { value: "hybrid" },
  });
  fireEvent.change(screen.getByLabelText("Result limit"), {
    target: { value: "23" },
  });
  published = settings(5);
  refreshSession();
  await waitFor(() => expect(value("Retrieval strategy")).toBe("lexical"));
  expect(value("Embedding model")).toBe("");
  expect(screen.queryByText(/initial-model/)).toBeNull();
  expect(value("Result limit")).toBe("23");
});

it("retains traces only for typed inference failures on authenticated inference routes", async () => {
  const trace = { stage: "generation", latency_ms: { generation: 30 } };
  const cases = [
    {
      path: "answers",
      status: 504,
      code: "inference_timeout",
      expected: trace,
    },
    {
      path: "rerank",
      status: 503,
      code: "provider_unavailable",
      expected: trace,
    },
    {
      path: "answers",
      status: 502,
      code: "invalid_model_output",
      expected: trace,
    },
    {
      path: "answers",
      status: 401,
      code: "inference_timeout",
      expected: undefined,
    },
    {
      path: "answers",
      status: 403,
      code: "access_changed",
      expected: undefined,
    },
    {
      path: "answers",
      status: 503,
      code: "storage_unavailable",
      expected: undefined,
    },
    {
      path: "search",
      status: 504,
      code: "inference_timeout",
      expected: undefined,
    },
  ];
  const mock = vi.fn();
  vi.stubGlobal("fetch", mock);
  for (const { path, status, code, expected } of cases) {
    mock.mockResolvedValueOnce(json({ code, trace }, status));
    await expect(
      request(credential, "/api/v1/workspaces/a/" + path, { method: "POST" }),
    ).rejects.toMatchObject({ status, code, trace: expected });
  }
});

it.each([
  { global: true, header: "60" },
  { global: false, header: "Mon, 01 Jan 2001 00:01:00 GMT" },
])(
  "honors Retry-After $header for the whole service or the bounded inference stage",
  async ({ global, header }) => {
    const start = Date.UTC(global ? 2000 : 2001, 0, 1);
    const time = vi.spyOn(Date, "now").mockReturnValue(start);
    const mock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            code: global ? "request_limit" : "inference_capacity",
          }),
          {
            status: 429,
            headers: { "Retry-After": header },
          },
        ),
      )
      .mockImplementation(() => Promise.resolve(json({})));
    vi.stubGlobal("fetch", mock);
    const endpoint = "/api/v1/workspaces/a/answers";
    await expect(
      request(credential, endpoint, { method: "POST" }),
    ).rejects.toThrow("60 seconds");
    time.mockReturnValue(start + 35000);
    await expect(
      request(credential, endpoint, { method: "POST" }),
    ).rejects.toThrow("25 seconds");
    expect(mock).toHaveBeenCalledTimes(1);
    if (global)
      await expect(request(credential, "/api/v1/session")).rejects.toThrow(
        "25 seconds",
      );
    else
      await expect(request(credential, "/api/v1/session")).resolves.toEqual({});
    time.mockReturnValue(start + 60000);
    await expect(
      request(credential, endpoint, { method: "POST" }),
    ).resolves.toEqual({});
    expect(mock).toHaveBeenCalledTimes(global ? 2 : 3);
  },
);
