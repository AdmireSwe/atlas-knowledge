import { afterEach, expect, it, vi } from "vitest";
import { checkApiHealth } from "./health";

const signal = new AbortController().signal;
afterEach(() => vi.unstubAllGlobals());

it("requests a fresh health response from the same origin", async () => {
  const fetch = vi.fn().mockResolvedValue(Response.json({ status: "ok" }));
  vi.stubGlobal("fetch", fetch);
  expect(await checkApiHealth(signal)).toBe(true);
  expect(fetch).toHaveBeenCalledWith("/api/v1/health", {
    cache: "no-store",
    headers: { Accept: "application/json" },
    signal,
  });
});

it.each([
  ["unexpected status", Response.json({ status: "down" })],
  ["wrong shape", Response.json(["ok"])],
  ["null", Response.json(null)],
  ["invalid JSON", new Response("<html></html>")],
  ["unsuccessful HTTP status", Response.json({ status: "ok" }, { status: 503 })],
])("reports an unavailable API for %s", async (_reason, response) => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(response));
  expect(await checkApiHealth(signal)).toBe(false);
});

it("reports an unavailable API when the request fails", async () => {
  vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("fetch failed")));
  expect(await checkApiHealth(signal)).toBe(false);
});
