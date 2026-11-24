import { defineConfig } from "@hey-api/openapi-ts";

// The client is generated from the backend's OpenAPI document, never written by
// hand. `just gen-client` refreshes openapi.json and runs this; CI fails if the
// result differs from what is committed.
export default defineConfig({
  input: "./openapi.json",
  output: { path: "./src/generated" },
  plugins: ["@hey-api/client-fetch", "@hey-api/typescript", "@hey-api/sdk"],
});
