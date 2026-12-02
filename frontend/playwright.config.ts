import { defineConfig } from "@playwright/test";

const apiOrigin = "http://127.0.0.1:18173";
const webOrigin = "http://127.0.0.1:18174";

export default defineConfig({
  testDir: "./e2e",
  forbidOnly: Boolean(process.env.CI),
  use: {
    baseURL: webOrigin,
    browserName: "chromium",
    launchOptions: { executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH },
  },
  webServer: [
    {
      command: "uv run --locked --project .. uvicorn atlas_knowledge.api:app --host 127.0.0.1 --port 18173",
      url: apiOrigin + "/api/v1/health",
    },
    {
      command: "npm run dev -- --host 127.0.0.1 --port 18174 --strictPort",
      url: webOrigin,
      env: { ATLAS_API_ORIGIN: apiOrigin },
    },
  ],
});
