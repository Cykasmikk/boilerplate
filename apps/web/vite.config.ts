/// <reference types="vitest/config" />
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig, loadEnv } from "vite";

export default defineConfig(({ mode }) => {
  // API_PORT comes from the repository .env so `just dev` needs no extra config.
  const env = loadEnv(mode, "../..", "");
  const api = `http://127.0.0.1:${env.API_PORT ?? "8000"}`;
  return {
    plugins: [react(), tailwindcss()],
    server: {
      // Same origin in development too: /api is proxied, so cookies are first party.
      proxy: { "/api": { target: api, changeOrigin: false } },
    },
    build: { sourcemap: true },
    test: {
      environment: "jsdom",
      setupFiles: ["./src/test-setup.ts"],
      include: ["src/**/*.test.{ts,tsx}"],
    },
  };
});
