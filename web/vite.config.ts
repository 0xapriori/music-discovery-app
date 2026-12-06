import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";

// `npm run dev` / `npm run preview` proxy /v1 to a local API (see docs/api-v1.md).
const API_TARGET = process.env.WAX_API_TARGET ?? "http://127.0.0.1:8766";
const proxy = { "/v1": { target: API_TARGET, changeOrigin: true } };

export default defineConfig({
  plugins: [react()],
  server: { proxy },
  preview: { proxy },
  build: { target: "es2020", sourcemap: false },
  test: { environment: "node", include: ["src/**/*.test.ts"] },
});
