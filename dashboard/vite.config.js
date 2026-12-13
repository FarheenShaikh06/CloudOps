import { defineConfig } from "vite";
export default defineConfig({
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
