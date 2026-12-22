// Launches the real desktop app (Tauri + WebView2 + Python sidecar) for end-to-end tests and
// connects Playwright to its WebView2 over the Chrome DevTools Protocol.
//
// Isolation: a throw-away data folder (SPINX_DATA_DIR) and WebView2 profile, the Windows
// Credential Manager switched off (SPINX_CREDENTIAL_STORE=off), no inherited SPINX_*/ANTHROPIC_*
// variables, the local-model provider pointed at an in-process stub (no billed call), and the
// native file picker replaced by a fixed path list (SPINX_TEST_PICK_FILES) and the save dialog by
// a fixed path (SPINX_TEST_SAVE_FILE).
import { type ChildProcess, execFile, spawn } from "node:child_process";
import { createHash } from "node:crypto";
import {
  cpSync,
  createWriteStream,
  existsSync,
  mkdtempSync,
  readdirSync,
  readFileSync,
  rmSync,
} from "node:fs";
import net from "node:net";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { type Browser, chromium, type Page } from "@playwright/test";

import { startStubLlm, STUB_MODEL, type StubLlm } from "./stub-llm";

const HERE = path.dirname(fileURLToPath(import.meta.url));
export const FRONTEND = path.resolve(HERE, "..");
export const REPO = path.resolve(FRONTEND, "..");
export const SAMPLES = path.join(REPO, "samples");
export const HPG_2025 = path.join(
  SAMPLES,
  "bctc",
  "HPG",
  "2025FY",
  "HPG_Baocaotaichinh_2025_Kiemtoan_Hopnhat.pdf",
);

/** The app under test: SPINX_E2E_APP, else the release build in src-tauri/target. */
export function appExecutable(): string {
  return (
    process.env.SPINX_E2E_APP ??
    path.join(FRONTEND, "src-tauri", "target", "release", "spinxstock.exe")
  );
}

export interface AppSession {
  page: Page;
  stub: StubLlm;
  dataDir: string;
  /** Pid of the sidecar process tree's root, as reported by the Rust supervisor. */
  sidecarPid: () => Promise<number | null>;
  consoleErrors: string[];
  /** Closes the app; `appLog` is the app's own log (Rust + sidecar), read before cleanup. */
  close: () => Promise<{ exitCode: number | null; sidecarPid: number | null; appLog: string }>;
}

export async function freePort(): Promise<number> {
  const server = net.createServer();
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const { port } = server.address() as net.AddressInfo;
  await new Promise<void>((resolve) => server.close(() => resolve()));
  return port;
}

export async function waitFor<T>(what: string, timeoutMs: number, probe: () => Promise<T | null>): Promise<T> {
  const deadline = Date.now() + timeoutMs;
  for (;;) {
    const value = await probe().catch(() => null);
    if (value !== null) return value;
    if (Date.now() > deadline) throw new Error(`Hết thời gian chờ: ${what}`);
    await new Promise((resolve) => setTimeout(resolve, 250));
  }
}

/** Copy the samples' OCR page cache for `pdf` so ingesting it needs no OCR. */
function seedOcrCache(dataDir: string, pdf: string): void {
  const digest = createHash("sha256").update(readFileSync(pdf)).digest("hex");
  const source = path.join(SAMPLES, ".ocr-cache", digest);
  if (existsSync(source)) {
    cpSync(source, path.join(dataDir, "documents", ".ocr-cache", digest), { recursive: true });
  }
}

export function isAlive(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
}

function cleanEnv(): NodeJS.ProcessEnv {
  const env: NodeJS.ProcessEnv = {};
  for (const [key, value] of Object.entries(process.env)) {
    if (!/^(SPINX_|ANTHROPIC_|WEBVIEW2_)/i.test(key)) env[key] = value;
  }
  return env;
}

/** The sidecar from source (backend-python/.venv), for a release build made without the
 * PyInstaller sidecar (`pnpm tauri build --no-bundle`). */
export function sourceBackendCmd(): string[] {
  const python = path.join(REPO, "backend-python", ".venv", "Scripts", "python.exe");
  if (!existsSync(python)) throw new Error(`Không thấy ${python}: chạy uv sync trong backend-python`);
  return [python, "-m", "spinx_backend"];
}

export async function launchApp(options: {
  pickFiles: string[];
  /** Where the CSV export writes instead of asking (SPINX_TEST_SAVE_FILE). */
  saveFile?: string;
  /** Sidecar command line; default SPINX_E2E_BACKEND_CMD, else the app's own sidecar. */
  backendCmd?: string[];
}): Promise<AppSession> {
  const exe = appExecutable();
  if (!existsSync(exe)) {
    throw new Error(`Không thấy ${exe}: chạy scripts/build-release.ps1 hoặc đặt SPINX_E2E_APP`);
  }
  const root = mkdtempSync(path.join(tmpdir(), "spinx-e2e-"));
  const dataDir = path.join(root, "data");
  for (const pdf of options.pickFiles) seedOcrCache(dataDir, pdf);

  const stub = await startStubLlm();
  const cdpPort = await freePort();
  const env: NodeJS.ProcessEnv = {
    ...cleanEnv(),
    SPINX_DATA_DIR: dataDir,
    SPINX_CREDENTIAL_STORE: "off",
    SPINX_TEST_PICK_FILES: JSON.stringify(options.pickFiles),
    ...(options.saveFile ? { SPINX_TEST_SAVE_FILE: options.saveFile } : {}),
    SPINX_LLM__PROVIDER: "local",
    SPINX_LLM__LOCAL_BASE_URL: stub.url,
    SPINX_LLM__LOCAL_MODEL: STUB_MODEL,
    SPINX_EMBEDDINGS__LOCAL_BASE_URL: stub.url, // no embedding model: keyword search only
    WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS: `--remote-debugging-port=${cdpPort}`,
    WEBVIEW2_USER_DATA_FOLDER: path.join(root, "webview"),
  };
  if (process.env.SPINX_E2E_BACKEND_CMD) env.SPINX_BACKEND_CMD = process.env.SPINX_E2E_BACKEND_CMD;
  else if (options.backendCmd) env.SPINX_BACKEND_CMD = JSON.stringify(options.backendCmd);

  const log = createWriteStream(path.join(root, "app-stderr.log"));
  const proc: ChildProcess = spawn(exe, [], { env, stdio: ["ignore", "ignore", "pipe"] });
  proc.stderr?.pipe(log);
  const exited = new Promise<number | null>((resolve) => proc.once("exit", (code) => resolve(code)));

  const browser: Browser = await waitFor("cổng CDP của WebView2", 60_000, async () => {
    const response = await fetch(`http://127.0.0.1:${cdpPort}/json/version`);
    return response.ok ? chromium.connectOverCDP(`http://127.0.0.1:${cdpPort}`) : null;
  });
  const page = await waitFor("cửa sổ chính", 30_000, async () => {
    const pages = browser.contexts().flatMap((c) => c.pages());
    return pages.find((p) => !p.url().startsWith("devtools:")) ?? null;
  });
  const consoleErrors: string[] = [];
  page.on("console", (msg) => {
    if (msg.type() === "error") consoleErrors.push(msg.text());
  });
  page.on("pageerror", (err) => consoleErrors.push(String(err)));

  const sidecarPid = async (): Promise<number | null> =>
    page.evaluate(async () => {
      const internals = (window as unknown as {
        __TAURI_INTERNALS__: { invoke: (cmd: string) => Promise<{ pid?: number | null }> };
      }).__TAURI_INTERNALS__;
      return (await internals.invoke("sidecar_status")).pid ?? null;
    });

  // Idempotent: the last test closes the app and checks the result; afterAll closes it again
  // (a no-op then) so a failed step never leaves the app running.
  let closing: ReturnType<typeof shutdown> | undefined;
  const close = () => (closing ??= shutdown());

  async function shutdown() {
    const pid = await sidecarPid().catch(() => null);
    await browser.close().catch(() => undefined); // disconnects; the app keeps running
    // WM_CLOSE (no /F): the app's normal exit path, which shuts the sidecar down
    if (proc.pid !== undefined) execFile("taskkill", ["/PID", String(proc.pid)], () => undefined);
    const exitCode = await Promise.race([
      exited,
      new Promise<null>((resolve) => setTimeout(() => resolve(null), 30_000)),
    ]);
    if (proc.exitCode === null) proc.kill();
    await stub.close();
    log.end();
    const logDir = path.join(dataDir, "logs");
    const appLog = existsSync(logDir)
      ? readdirSync(logDir)
          .filter((name) => name.startsWith("app."))
          .map((name) => readFileSync(path.join(logDir, name), "utf8"))
          .join("")
      : "";
    if (!process.env.SPINX_E2E_KEEP) {
      // WebView2 helper processes may hold the profile for a moment after the app exits
      rmSync(root, { recursive: true, force: true, maxRetries: 10, retryDelay: 500 });
    }
    return { exitCode, sidecarPid: pid, appLog };
  }

  return { page, stub, dataDir, sidecarPid, consoleErrors, close };
}
