// End-to-end tests of the desktop app (see e2e/harness.ts). They drive the real Tauri window
// through WebView2's DevTools port, so Playwright downloads no browser.
//   pnpm e2e                      # app: src-tauri/target/release/spinxstock.exe
//   $env:SPINX_E2E_APP = "...exe"; pnpm e2e
import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "e2e",
  testMatch: "**/*.e2e.ts",
  timeout: 600_000,
  expect: { timeout: 15_000 },
  // a click on an element that never appears fails here instead of waiting out the test timeout
  use: { actionTimeout: 30_000 },
  workers: 1,
  retries: 0,
  reporter: [["list"]],
  outputDir: "e2e-results",
});
