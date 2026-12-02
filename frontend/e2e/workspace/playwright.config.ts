import { defineConfig } from "@playwright/test";
import { readFileSync } from "node:fs";

const state = JSON.parse(
  readFileSync(process.env.ATLAS_BROWSER_STATE!, "utf8"),
);

export default defineConfig({
  testDir: ".",
  testMatch: "*.journey.ts",
  workers: 1,
  fullyParallel: false,
  forbidOnly: true,
  retries: 0,
  timeout: 60_000,
  reporter: [["list"], ["./required-reporter.ts"]],
  use: {
    baseURL: state.web,
    browserName: "chromium",
    launchOptions: {
      executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH,
    },
  },
});
