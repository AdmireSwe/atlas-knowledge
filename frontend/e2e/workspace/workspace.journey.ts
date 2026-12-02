import { expect, test, type Page } from "@playwright/test";
import { mkdir, readFile, rename, writeFile } from "node:fs/promises";
import { dirname, join } from "node:path";
import { randomUUID } from "node:crypto";

type State = {
  admin: string;
  analyst: string;
  limited: string;
  reader: string;
  writer: string;
  workspace: string;
  collection: string;
  archive: string;
  cold: string;
  restored: string;
};
let state: State;
test.beforeAll(async () => {
  state = JSON.parse(await readFile(process.env.ATLAS_BROWSER_STATE!, "utf8"));
});

async function navigate(page: Page, name: string) {
  const sidebar = page.getByRole("navigation", { name: "Primary navigation" });
  if (!(await sidebar.isVisible()))
    await page.getByRole("button", { name: "Open navigation" }).click();
  await sidebar.getByRole("link", { name, exact: true }).click();
}

async function signIn(
  page: Page,
  role: "admin" | "writer" | "reader" | "analyst",
  workspace: string,
) {
  await page.goto("/");
  await page
    .getByRole("button", { name: "Connect workspace", exact: true })
    .first()
    .click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("Access token").fill(state[role]);
  await dialog
    .getByRole("button", { name: "Connect", exact: true })
    .press("Enter");
  await expect(dialog).toHaveCount(0);
  const selector = page.getByLabel("Switch workspace");
  if ((await selector.inputValue()) !== workspace) {
    await selector.selectOption(workspace);
  }
}

async function screenshot(page: Page, name: string) {
  const dir = process.env.ATLAS_BROWSER_SCREENSHOTS;
  if (!dir) return;
  await mkdir(dir, { recursive: true });
  await page.screenshot({
    path: join(dir, name + ".png"),
    animations: "disabled",
  });
}

test("publish and index a document; cite its exact historical Unicode span after another edit", async ({
  page,
}) => {
  await signIn(page, "writer", state.workspace);
  const session = await (
    await page.request.get("/api/v1/session", {
      headers: { Authorization: "Bearer " + state.writer },
    })
  ).json();
  expect(session.workspaces).toEqual([
    expect.objectContaining({
      id: state.workspace,
      can_write: true,
      can_admin: false,
    }),
  ]);
  await navigate(page, "Documents");
  await page.getByLabel("Collection", { exact: true }).selectOption("intake");
  await expect(page.getByText("No documents yet")).toBeVisible();
  const key = "notice-" + randomUUID() + ".txt";
  const quote = "The azurite ledger opens at noon.";
  // The preceding astral character makes a UTF-16 offset differ from the API code-point offset.
  const source = "🧭 Archival notice. " + quote;
  await page
    .getByRole("button", { name: "Upload document", exact: true })
    .click();
  const upload = page.getByRole("dialog", { name: "Upload document" });
  await upload.getByLabel("Choose file", { exact: true }).setInputFiles({
    name: key,
    mimeType: "text/plain",
    buffer: Buffer.from(source),
  });
  await upload.getByLabel("Semantic index").selectOption("fixture-embedding");
  const indexed = page.waitForResponse(
    (r) =>
      r.url().endsWith("/" + key + "/embeddings") &&
      r.request().method() === "POST",
  );
  await upload.getByRole("button", { name: "Publish document" }).click();
  expect((await indexed).ok()).toBe(true);
  await expect(upload.getByText("Published revision 1")).toBeVisible();
  await expect(upload.getByText(/Semantic index ready/)).toBeVisible();
  await upload.getByRole("button", { name: "Done" }).click();
  await expect(
    page.getByRole("button", { name: key, exact: true }),
  ).toBeVisible();
  await navigate(page, "Research");
  await page.getByLabel("Query", { exact: true }).fill("azurite ledger");
  await page.getByRole("button", { name: "Search collection" }).click();
  await expect(
    page.getByRole("heading", { name: /Retrieved passages/ }),
  ).toBeVisible();
  await expect(
    page
      .getByRole("button", { name: "Open " + key + ", revision 1, chunk 0" })
      .first(),
  ).toBeVisible();
  await page.getByRole("radio", { name: "Answer", exact: true }).check();
  await page.getByLabel("Generation model").selectOption("fixture-generator");
  await page.getByLabel("Reranking model").selectOption("fixture-reranker");
  const answering = page.waitForResponse(
    (r) => r.url().endsWith("/answers") && r.request().method() === "POST",
  );
  await page.getByRole("button", { name: "Generate answer" }).click();
  const answer = await (await answering).json();
  expect(answer.status).toBe("answered");
  expect(answer.configuration.generator.model).toBe("fixture-generator");
  expect(answer.configuration.reranker.model).toBe("fixture-reranker");
  const citation = answer.claims[0].citations[0];
  expect(citation.quote).toBe(quote);
  expect([...source].slice(citation.start, citation.end).join("")).toBe(quote);
  await expect(
    page.getByRole("heading", { name: /Reranked passages/ }),
  ).toBeVisible();
  await expect(
    page.getByRole("heading", { name: /Retrieved passages/ }),
  ).toBeVisible();
  const docPath =
    "/api/v1/workspaces/" +
    state.workspace +
    "/collections/intake/documents/" +
    key;
  const newer = await page.request.put(docPath + "?expected_revision=1", {
    headers: {
      Authorization: "Bearer " + state.admin,
      "Content-Type": "text/plain",
    },
    data: "The replacement ledger has a different schedule.",
  });
  expect(newer.ok()).toBe(true);
  expect((await newer.json()).revision).toBe(2);
  const old = page.waitForResponse(
    (r) => new URL(r.url()).pathname === docPath + "/revisions/1" && r.ok(),
  );
  await page
    .getByRole("button", {
      name:
        "Open citation " +
        citation.evidence_id +
        " from " +
        key +
        ", revision 1",
    })
    .click();
  expect((await (await old).json()).revision).toBe(1);
  const inspector = page.getByRole("dialog", { name: "Source inspector" });
  await expect(inspector.locator("mark")).toHaveText(quote);
  await inspector
    .getByRole("button", { name: "Revisions", exact: true })
    .click();
  await expect(
    inspector.getByRole("button", { name: "Revision 2", exact: true }),
  ).toBeVisible();
  await expect(
    inspector.getByRole("button", { name: "Revision 1", exact: true }),
  ).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(inspector).toHaveCount(0);
});

test("shows the real parser error and lets the user retry a failed document listing", async ({
  page,
}) => {
  await signIn(page, "admin", state.workspace);
  await navigate(page, "Documents");
  await page
    .getByLabel("Collection", { exact: true })
    .selectOption(state.collection);
  await page
    .getByRole("button", { name: "Upload document", exact: true })
    .click();
  const dialog = page.getByRole("dialog", { name: "Upload document" });
  const key = "damaged-" + randomUUID() + ".pdf";
  await dialog.getByLabel("Choose file", { exact: true }).setInputFiles({
    name: key,
    mimeType: "application/pdf",
    buffer: Buffer.from("This is an invalid public test PDF."),
  });
  const ingest = page.waitForResponse(
    (r) =>
      new URL(r.url()).pathname.endsWith("/" + key) &&
      r.request().method() === "PUT",
  );
  await dialog.getByRole("button", { name: "Publish document" }).click();
  expect((await ingest).status()).toBe(422);
  await expect(dialog.getByRole("alert")).toBeVisible();
  await dialog.getByRole("button", { name: "Close", exact: true }).click();
  await expect(
    page.getByRole("button", { name: key, exact: true }),
  ).toHaveCount(0);
  await navigate(page, "Research");
  const list = "**/collections/" + state.collection + "/documents?*";
  await page.route(list, (route) => route.abort());
  await navigate(page, "Documents");
  await expect(page.getByRole("alert")).toBeVisible();
  await page.unroute(list);
  await page.getByRole("button", { name: /retry/i }).click();
  await expect(
    page.getByRole("button", { name: "banner-rail.txt", exact: true }),
  ).toBeVisible();
});

test("compares genuine saved runs and revokes source visibility on workspace switch", async ({
  page,
}) => {
  await signIn(page, "admin", state.archive);
  await navigate(page, "Evaluations");
  await page
    .getByRole("combobox", { name: "Evaluation run", exact: true })
    .selectOption(state.cold);
  await page
    .getByRole("combobox", { name: "Comparison run", exact: true })
    .selectOption(state.restored);
  await expect(
    page.getByText("Comparable runs", { exact: true }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Table", exact: true }).click();
  await expect(page.getByRole("table").first()).toBeVisible();
  await expect(page.getByText(/0\.978/).first()).toBeVisible();
  await page.getByText("Run provenance", { exact: true }).click();
  await expect(page.getByText(/9d9f35b/).first()).toBeVisible();
  await page.getByLabel("Switch workspace").selectOption(state.workspace);
  await expect(
    page.getByRole("combobox", { name: "Evaluation run", exact: true }),
  ).toHaveCount(0);
  await expect(page.getByText(/0\.978/)).toHaveCount(0);
});

test("the restricted reader cannot administer settings or fetch a run covering other sources", async ({
  page,
}) => {
  await signIn(page, "reader", state.workspace);
  const auth = { Authorization: "Bearer " + state.reader };
  const session = await (
    await page.request.get("/api/v1/session", { headers: auth })
  ).json();
  expect(
    session.workspaces.find((w: { id: string }) => w.id === state.workspace),
  ).toMatchObject({
    can_write: false,
    can_admin: false,
  });
  await navigate(page, "Documents");
  await page
    .getByLabel("Collection", { exact: true })
    .selectOption(state.collection);
  // Presence of an indexed document proves the library loaded before checking controls.
  const source = page.getByRole("button", {
    name: "banner-rail.txt",
    exact: true,
  });
  await expect(source).toBeVisible();
  await expect(
    page.getByText("Read-only access", { exact: true }),
  ).toBeVisible();
  expect(
    await page
      .getByRole("button", { name: "Upload document", exact: true })
      .and(page.locator(":enabled"))
      .count(),
  ).toBe(0);
  expect(
    await page
      .getByRole("button", { name: /^Upload revision/ })
      .and(page.locator(":enabled"))
      .count(),
  ).toBe(0);
  const documents =
    "/api/v1/workspaces/" +
    state.workspace +
    "/collections/" +
    state.collection +
    "/documents/";
  const deniedPath = documents + "denied-" + randomUUID() + ".txt";
  const deniedUpload = await page.request.put(deniedPath, {
    headers: { ...auth, "Content-Type": "text/plain" },
    data: "Public sample rejected by reader policy.",
  });
  expect(deniedUpload.status()).toBe(403);
  expect((await page.request.get(deniedPath, { headers: auth })).status()).toBe(
    404,
  );
  const deniedBuild = await page.request.post(
    documents + "banner-rail.txt/embeddings",
    {
      headers: auth,
      data: { embedding_profile: "fixture-embedding", expected_revision: 1 },
    },
  );
  expect(deniedBuild.status()).toBe(403);
  await screenshot(page, "reader-documents");
  await source.press("Enter");
  await expect(
    page
      .getByRole("dialog", { name: "Source inspector" })
      .getByText(/AZ-14 pennant/),
  ).toBeVisible();
  await page.keyboard.press("Escape");

  await navigate(page, "Settings");
  const save = page.getByRole("button", { name: "Save configuration" });
  await expect(save).toBeDisabled();
  const path = "/api/v1/workspaces/" + state.workspace + "/settings";
  const allowed = await (
    await page.request.get(path, { headers: auth })
  ).json();
  const denied = await page.request.put(path, {
    headers: auth,
    data: {
      expected_revision: allowed.revision,
      defaults: { ...allowed.defaults, limit: 8 },
    },
  });
  expect(denied.status()).toBe(403);
  const unchanged = await (
    await page.request.get(path, { headers: auth })
  ).json();
  expect(unchanged).toEqual(allowed);
  await page.getByLabel("Switch workspace").selectOption(state.archive);
  await navigate(page, "Evaluations");
  const run = "/api/v1/workspaces/" + state.archive + "/evaluations/";
  const hidden = await page.request.get(run + state.cold, { headers: auth });
  const absent = await page.request.get(run + randomUUID(), { headers: auth });
  expect(hidden.status()).toBe(404);
  expect(await hidden.text()).toBe(await absent.text());
  await expect(
    page.getByRole("combobox", { name: "Evaluation run", exact: true }),
  ).toHaveCount(0);
  await expect(page.getByText(/9d9f35b/)).toHaveCount(0);
});

test("administrator saves permitted defaults and a collection label, then restores them", async ({
  page,
}) => {
  await signIn(page, "admin", state.workspace);
  await navigate(page, "Settings");
  const limit = page.getByLabel("Result limit", { exact: true });
  await expect(limit).toHaveValue("10");
  const save = page.getByRole("button", { name: "Save configuration" });
  await limit.fill("101");
  expect(
    await limit.evaluate(
      (field: HTMLInputElement) => field.validity.rangeOverflow,
    ),
  ).toBe(true);
  await limit.fill("7");
  const changed = page.waitForResponse(
    (r) =>
      new URL(r.url()).pathname.endsWith("/settings") &&
      r.request().method() === "PUT",
  );
  await save.press("Enter");
  expect((await (await changed).json()).defaults.limit).toBe(7);
  await limit.fill("10");
  await save.click();
  const label = page.getByLabel("Collection name", { exact: true });
  const old = await label.inputValue();
  const temporary = old + " · review";
  await label.fill(temporary);
  await page.getByRole("button", { name: "Save collection name" }).click();
  await expect(
    page.getByRole("combobox", { name: "Collection", exact: true }),
  ).toContainText(temporary);
  await label.fill(old);
  await page.getByRole("button", { name: "Save collection name" }).click();
  await expect(
    page.getByRole("combobox", { name: "Collection", exact: true }),
  ).not.toContainText(temporary);
});

test("desktop and mobile support keyboard navigation, theme changes and source inspection", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1440, height: 960 });
  await signIn(page, "admin", state.workspace);
  await page
    .getByRole("combobox", { name: "Collection", exact: true })
    .selectOption(state.collection);
  await expect(page.getByText("Connected", { exact: true })).toBeVisible();
  await page.evaluate(() => document.fonts.ready);
  await screenshot(page, "overview-light");
  await navigate(page, "Documents");
  await expect(
    page.getByRole("button", { name: "banner-rail.txt", exact: true }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Switch to dark theme" }).click();
  await screenshot(page, "documents-dark");
  await page.getByRole("button", { name: "Switch to light theme" }).click();
  await page
    .getByRole("button", { name: "banner-rail.txt", exact: true })
    .press("Enter");
  const dialog = page.getByRole("dialog", { name: "Source inspector" });
  await expect(dialog.getByText(/AZ-14 pennant/)).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);
  await navigate(page, "Research");
  await page.getByRole("radio", { name: "Answer", exact: true }).check();
  await page
    .getByLabel("Query", { exact: true })
    .fill("How many empty hooks does the AZ-14 pennant require?");
  await page.getByRole("button", { name: "Generate answer" }).click();
  await expect(
    page.getByRole("button", { name: /^Open citation/ }).first(),
  ).toBeVisible();
  await screenshot(page, "research-answer");
  const citation = page.getByRole("button", { name: /^Open citation/ }).first();
  await citation.click();
  await expect(dialog.locator("mark")).toHaveText(/AZ-14 pennant/);
  await screenshot(page, "source-inspector");
  await page.keyboard.press("Escape");
  const reranked = page.getByRole("heading", { name: /Reranked passages/ });
  await reranked.evaluate((element) =>
    element.scrollIntoView({ block: "start" }),
  );
  await screenshot(page, "research-ranking");
  await navigate(page, "Settings");
  await expect(
    page.getByRole("button", { name: "Save configuration" }),
  ).toBeVisible();
  await screenshot(page, "settings");
  await page.getByLabel("Switch workspace").selectOption(state.archive);
  await navigate(page, "Evaluations");
  await page
    .getByRole("combobox", { name: "Evaluation run", exact: true })
    .selectOption(state.cold);
  await page
    .getByRole("combobox", { name: "Comparison run", exact: true })
    .selectOption(state.restored);
  await expect(
    page.getByText("Comparable runs", { exact: true }),
  ).toBeVisible();
  await screenshot(page, "evaluations");
  await page.getByLabel("Switch workspace").selectOption(state.workspace);
  await navigate(page, "Documents");
  await expect(
    page.getByRole("button", { name: "banner-rail.txt", exact: true }),
  ).toBeVisible();
  await page.setViewportSize({ width: 390, height: 844 });
  const nav = page.getByRole("button", { name: "Open navigation" });
  await expect(nav).toBeVisible();
  await nav.press("Enter");
  await expect(nav).toHaveAttribute("aria-expanded", "true");
  await page.keyboard.press("Escape");
  await expect(nav).toHaveAttribute("aria-expanded", "false");
  await expect(nav).toBeFocused();
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth),
  ).toBeLessThanOrEqual(390);
  await screenshot(page, "mobile-documents");
});

test("model discovery follows each source grant and clears private results after a live policy change", async ({
  page,
}) => {
  await signIn(page, "analyst", state.workspace);
  const auth = { Authorization: "Bearer " + state.analyst };
  const path = "/api/v1/workspaces/" + state.workspace;
  const collection = page.getByLabel("Collection", { exact: true });
  await collection.selectOption(state.collection);
  await navigate(page, "Research");

  async function settings(id: string) {
    const response = await page.request.get(path + "/settings", {
      headers: auth,
      params: { collection_id: id },
    });
    expect(response.status()).toBe(200);
    expect(response.headers()["cache-control"]).toBe("no-store");
    return response.json();
  }

  const field = await settings(state.collection);
  expect(field.profiles).toEqual({
    embeddings: ["fixture-embedding"],
    rerankers: ["fixture-reranker"],
    generators: [],
  });
  expect(field.defaults.generation_profile).toBeNull();
  const intake = await settings("intake");
  expect(intake.profiles).toEqual({
    embeddings: [],
    rerankers: [],
    generators: ["fixture-generator"],
  });
  expect(intake.defaults.strategy).toBe("lexical");
  expect(intake.defaults.embedding_profile).toBeNull();
  await collection.selectOption("intake");
  await expect(page.getByLabel("Retrieval strategy")).toHaveValue("lexical");
  await page.getByRole("radio", { name: "Answer", exact: true }).check();
  await expect(page.getByLabel("Generation model")).toHaveValue(
    "fixture-generator",
  );
  await collection.selectOption(state.collection);
  await expect(page.getByLabel("Retrieval strategy")).toHaveValue("hybrid");
  await page.getByRole("radio", { name: "Answer", exact: true }).check();
  await expect(page.getByLabel("Generation model")).toBeVisible();
  await expect(
    page
      .getByLabel("Generation model")
      .locator('option[value="fixture-generator"]'),
  ).toHaveCount(0);
  await expect(
    page.getByRole("button", { name: "Generate answer" }),
  ).toBeDisabled();

  const query = {
    collections: [state.collection],
    query: "AZ-14",
    strategy: "lexical",
  };
  const denied = await page.request.post(path + "/answers", {
    headers: auth,
    data: { ...query, generation_profile: "fixture-generator" },
  });
  expect(denied.status()).toBe(403);
  expect(denied.headers()["cache-control"]).toBe("no-store");

  // A data-only grant allows reading this second source, but never sending it to the model.
  const readable = await page.request.get(
    path + "/collections/" + state.collection + "/documents/banner-box.txt",
    { headers: auth },
  );
  expect(readable.status()).toBe(200);
  await page.getByRole("radio", { name: "Search", exact: true }).check();
  await page.getByLabel("Retrieval strategy").selectOption("semantic");
  await page.getByLabel("Query", { exact: true }).fill(query.query);
  const response = page.waitForResponse(
    (r) =>
      new URL(r.url()).pathname === path + "/search" &&
      r.request().method() === "POST",
  );
  await page.getByRole("button", { name: "Search collection" }).click();
  const retrieved = await response;
  expect(retrieved.status()).toBe(200);
  const result = await retrieved.json();
  const keys = (rows: { source_key: string }[]) => [
    ...new Set(rows.map((r) => r.source_key)),
  ];
  expect(keys(result.hits)).toEqual(["banner-rail.txt"]);
  expect(keys(result.inputs.semantic)).toEqual(["banner-rail.txt"]);
  const source = page
    .getByRole("button", { name: /^Open banner-rail.txt, revision/ })
    .first();
  await expect(source).toBeVisible();

  const session = await (
    await page.request.get("/api/v1/session", { headers: auth })
  ).json();
  const policyFile = join(
    dirname(process.env.ATLAS_BROWSER_STATE!),
    "access.json",
  );
  const original = await readFile(policyFile, "utf8");
  const policy: {
    credentials: {
      principal: string;
      grants: { collection_id: string; providers?: { embedding?: string[] } }[];
    }[];
  } = JSON.parse(original);
  const analyst = policy.credentials.find(
    (c) => c.principal === "reading-room-analyst",
  )!;
  const grant = analyst.grants.find(
    (g) =>
      g.collection_id === state.collection &&
      g.providers?.embedding?.includes("fixture-embedding"),
  )!;
  grant.providers!.embedding = [];
  async function publishPolicy(content: string) {
    const temporary = policyFile + "." + randomUUID();
    await writeFile(temporary, content, { mode: 0o600, flag: "wx" });
    await rename(temporary, policyFile);
  }
  try {
    await publishPolicy(JSON.stringify(policy));
    const refresh = page.waitForResponse(
      (r) => new URL(r.url()).pathname === "/api/v1/session" && r.ok(),
    );
    await page.evaluate(() =>
      document.dispatchEvent(new Event("visibilitychange")),
    );
    const refreshed = await (await refresh).json();
    expect(refreshed.workspaces[0].scope_revision).not.toBe(
      session.workspaces[0].scope_revision,
    );
    await expect(source).toHaveCount(0);
    await expect(page.getByLabel("Retrieval strategy")).toHaveValue("lexical");
    expect((await settings(state.collection)).profiles.embeddings).toEqual([]);
    const revoked = await page.request.post(path + "/search", {
      headers: auth,
      data: {
        ...query,
        strategy: "semantic",
        embedding_profile: "fixture-embedding",
      },
    });
    expect(revoked.status()).toBe(403);
  } finally {
    await publishPolicy(original);
  }
});

test("operational metrics stay administrator-only and bounded admission returns a correlated retry", async ({
  page,
}) => {
  const metrics = "/api/v1/admin/metrics";
  expect((await page.request.get(metrics)).status()).toBe(401);
  const reader = { Authorization: "Bearer " + state.reader };
  expect((await page.request.get(metrics, { headers: reader })).status()).toBe(
    403,
  );
  const accepted = await page.request.get(metrics, {
    headers: { Authorization: "Bearer " + state.admin },
  });
  expect(accepted.status()).toBe(200);
  const snapshot = await accepted.json();
  expect(snapshot.completed_requests["200"]).toBeGreaterThan(0);
  expect(snapshot.stage_attempts).toEqual(
    expect.arrayContaining([
      expect.objectContaining({ count: expect.any(Number) }),
    ]),
  );
  expect(accepted.headers()["cache-control"]).toBe("no-store");
  const url = state.limited + "/api/v1/session";
  const first = await page.request.get(url, { headers: reader });
  expect(first.status()).toBe(200);
  const second = await page.request.get(url, { headers: reader });
  expect(second.status()).toBe(429);
  expect(second.headers()["retry-after"]).toBe("60");
  expect(second.headers()["x-atlas-pre-inference-rejection"]).toBe("1");
  expect(second.headers()["cache-control"]).toBe("no-store");
  expect((await second.json()).code).toBe("request_limit");
  for (const header of ["x-correlation-id", "x-execution-id"]) {
    expect(second.headers()[header]).toMatch(/^[a-f0-9-]{36}$/);
    expect(second.headers()[header]).not.toBe(first.headers()[header]);
  }
  expect(
    (await page.request.get(state.limited + "/api/v1/health")).status(),
  ).toBe(200);
});
