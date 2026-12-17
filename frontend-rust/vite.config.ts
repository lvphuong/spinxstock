import { defineConfig, type ProxyOptions } from "vite";
import react from "@vitejs/plugin-react";
import process from "node:process";

const host = process.env.TAURI_DEV_HOST;

// Browser dev mode (`pnpm dev` without Tauri): the UI calls /v1/* on the Vite server, which
// forwards to a backend started by hand and adds its bearer token, so the token never reaches
// the page. Only active when both variables are set; the desktop app never uses this.
const backendUrl: string | undefined = process.env.SPINX_BACKEND_URL;
const backendToken: string | undefined = process.env.SPINX_BACKEND_TOKEN;
const proxy: Record<string, ProxyOptions> | undefined =
  backendUrl && backendToken
    ? {
        "/v1": {
          target: backendUrl,
          changeOrigin: true,
          headers: { Authorization: `Bearer ${backendToken}`, "X-Spinx-Protocol": "1" },
        },
      }
    : undefined;

// https://vite.dev/config/
export default defineConfig(() => ({
  plugins: [react()],

  // Vite options tailored for Tauri development and only applied in `tauri dev` or `tauri build`
  //
  // 1. prevent Vite from obscuring rust errors
  clearScreen: false,
  // the desktop app loads its bundle from disk, so one ~530 kB chunk costs nothing worth splitting
  build: { chunkSizeWarningLimit: 1024 },
  // 2. tauri expects a fixed port, fail if that port is not available
  server: {
    port: 1420,
    strictPort: true,
    host: host || false,
    hmr: host
      ? {
          protocol: "ws",
          host,
          port: 1421,
        }
      : undefined,
    proxy,
    watch: {
      // 3. tell Vite to ignore watching `src-tauri`
      ignored: ["**/src-tauri/**"],
    },
  },
}));
