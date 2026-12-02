import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      "/api": process.env.ATLAS_API_ORIGIN ?? "http://127.0.0.1:8173",
    },
  },
  test: { include: ["src/**/*.test.{ts,tsx}"] },
});
