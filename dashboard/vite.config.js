import { defineConfig } from "vite";
import { copyFile, mkdir } from "node:fs/promises";
import { fileURLToPath } from "node:url";
const localPath = (value) => fileURLToPath(new URL(value, import.meta.url));
export default defineConfig({
  plugins: [
    {
      name: "local-api-documentation",
      apply: "build",
      async closeBundle() {
        await mkdir(localPath("./dist/docs-assets"), { recursive: true });
        for (const file of [
          "swagger-ui-bundle.js",
          "swagger-ui.css",
          "LICENSE",
        ]) {
          await copyFile(
            localPath("./node_modules/swagger-ui-dist/" + file),
            localPath("./dist/docs-assets/" + file),
          );
        }
      },
    },
  ],
  server: {
    port: 5173,
    strictPort: true,
    proxy: {
      "/api": { target: "http://127.0.0.1:18083" },
      "/health": { target: "http://127.0.0.1:18083" },
      "/docs": { target: "http://127.0.0.1:18083" },
      "/openapi.json": { target: "http://127.0.0.1:18083" },
    },
  },
  build: { target: "es2022", sourcemap: false },
});
