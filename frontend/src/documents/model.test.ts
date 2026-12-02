import { describe, expect, it } from "vitest";
import {
  splitSpan,
  suggestedKey,
  uploadType,
  validSourceKey,
  validateFile,
} from "./model";

describe("ingestion input", () => {
  it("uses the source-key contract and supported parser media types", () => {
    expect(suggestedKey("Team notes ③.pdf")).toBe("Team-notes-3.pdf");
    expect(validSourceKey(suggestedKey("../report.md"))).toBe(true);
    for (const invalid of [
      "../report",
      ".hidden",
      "",
      "two words",
      "a".repeat(201),
    ])
      expect(validSourceKey(invalid)).toBe(false);
    expect(
      uploadType({ name: "notes.MD", type: "application/octet-stream" }),
    ).toBe("text/markdown");
    expect(uploadType({ name: "source", type: "application/json" })).toBe(
      "application/json",
    );
    expect(
      uploadType({ name: "weird.constructor", type: "constructor" }),
    ).toBeUndefined();
    expect(
      validateFile({ name: "notes.md", size: 8 * 1024 * 1024, type: "" }),
    ).toBeNull();
    expect(
      validateFile({ name: "notes.md", size: 8 * 1024 * 1024 + 1, type: "" }),
    ).toMatch(/8 MiB/);
    expect(validateFile({ name: "notes.md", size: 0, type: "" })).toMatch(
      /empty/,
    );
  });
});

describe("immutable citation ranges", () => {
  it("slices by Unicode code point and preserves original whitespace/combining marks", () => {
    expect(splitSpan("🐦 X e\u0301📎\n", 2, 7)).toEqual([
      "🐦 ",
      "X e\u0301📎",
      "\n",
    ]);
    expect(splitSpan("📚", 0, 1)).toEqual(["", "📚", ""]);
    for (const [start, end] of [
      [1, 1],
      [1, 0],
      [0, 2],
      [-1, 1],
      [0, 0.5],
      [NaN, 1],
    ]) {
      expect(splitSpan("🧭", start, end)).toBeNull();
    }
  });
});
