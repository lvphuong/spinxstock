// A team server on localhost for the two-machine end-to-end test (team.e2e.ts): e2e/team_server.py
// run with the server's own environment, against the test PostgreSQL container
// (SPINX_SERVER_TEST_DATABASE_URL, see server/README.md). Accounts and passwords go over stdin.
import { type ChildProcess, spawn } from "node:child_process";
import { existsSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { freePort, REPO } from "./harness";

const HERE = path.dirname(fileURLToPath(import.meta.url));
export const TEST_DATABASE_ENV = "SPINX_SERVER_TEST_DATABASE_URL";

export interface TeamAccount {
  username: string;
  display_name: string;
  role: "admin" | "member" | "reader";
  password: string;
}

export interface TeamServer {
  url: string;
  /** A device token for `account`, for checks made from the test itself. */
  token: (account: TeamAccount) => Promise<string>;
  /** GET on the server's API with a token. */
  get: <T>(token: string, apiPath: string) => Promise<T>;
  close: () => Promise<void>;
}

const HEADERS = {
  "X-Spinx-Team-Protocol": "1",
  "X-Spinx-Client-Version": "0.3.0",
};

export async function startTeamServer(accounts: TeamAccount[]): Promise<TeamServer> {
  const adminUrl = process.env[TEST_DATABASE_ENV];
  if (!adminUrl) throw new Error(`${TEST_DATABASE_ENV} chưa đặt`);
  const python = path.join(REPO, "server", ".venv", "Scripts", "python.exe");
  if (!existsSync(python)) throw new Error(`Không thấy ${python}: chạy uv sync trong server/`);
  const port = await freePort();
  const blobDir = mkdtempSync(path.join(tmpdir(), "spinx-e2e-blobs-"));
  const proc: ChildProcess = spawn(python, [path.join(HERE, "team_server.py")], {
    env: { ...process.env, PYTHONUTF8: "1", PYTHONIOENCODING: "utf-8" },
    stdio: ["pipe", "pipe", "pipe"],
  });
  const exited = new Promise<number | null>((resolve) => proc.once("exit", (code) => resolve(code)));
  let stderr = "";
  proc.stderr?.on("data", (chunk: Buffer) => (stderr += chunk.toString("utf8")));
  const ready = new Promise<void>((resolve, reject) => {
    let out = "";
    proc.stdout?.on("data", (chunk: Buffer) => {
      out += chunk.toString("utf8");
      if (out.includes("READY")) resolve();
    });
    void exited.then((code) => reject(new Error(`Máy chủ nhóm dừng (mã ${code}):\n${stderr}`)));
    setTimeout(() => reject(new Error(`Máy chủ nhóm không sẵn sàng sau 60 s:\n${stderr}`)), 60_000);
  });
  proc.stdin?.write(
    `${JSON.stringify({ admin_url: adminUrl, port, blob_dir: blobDir, users: accounts })}\n`,
  );
  await ready;
  const url = `http://127.0.0.1:${port}`;

  async function token(account: TeamAccount): Promise<string> {
    const response = await fetch(`${url}/api/v1/auth/login`, {
      method: "POST",
      headers: { ...HEADERS, "Content-Type": "application/json" },
      body: JSON.stringify({
        username: account.username,
        password: account.password,
        device_name: "e2e-kiem-tra",
      }),
    });
    if (!response.ok) throw new Error(`Đăng nhập kiểm tra thất bại: ${response.status}`);
    return ((await response.json()) as { token: string }).token;
  }

  async function get<T>(bearer: string, apiPath: string): Promise<T> {
    const response = await fetch(`${url}/api/v1${apiPath}`, {
      headers: { ...HEADERS, Authorization: `Bearer ${bearer}` },
    });
    if (!response.ok) throw new Error(`GET ${apiPath}: ${response.status}`);
    return (await response.json()) as T;
  }

  async function close(): Promise<void> {
    proc.stdin?.end(); // the server stops and drops its database
    const code = await Promise.race([
      exited,
      new Promise<"timeout">((resolve) => setTimeout(() => resolve("timeout"), 30_000)),
    ]);
    if (code === "timeout") proc.kill();
    rmSync(blobDir, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 });
  }

  return { url, token, get, close };
}
