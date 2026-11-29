import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig(({ mode }) => ({
  plugins: [react()],
  server: {
    proxy: {
      // CITEWISE_API_PROXY lets an isolated local test API run beside the regular one.
      "/api": (globalThis as { process?: { env: Record<string, string | undefined> } }).process?.env.CITEWISE_API_PROXY || (mode === "demo" ? "http://127.0.0.1:8004" : "http://127.0.0.1:8000"),
    },
  },
}));
