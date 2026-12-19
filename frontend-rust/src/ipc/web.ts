// Browser transport for UI development only (`pnpm dev` opened in a normal browser).
//
// The Vite dev server proxies `/v1/*` to a backend started by hand and adds its token, so the
// token never reaches this code (see vite.config.ts). Desktop-only features (API keys, native
// file picker, team server sign-in) are unavailable here. Inside the desktop app this module is never called.
import { IpcError, isErrorBody } from "./errors";
import type {
  ErrorBody,
  Health,
  RunCreated,
  RunRequest,
  SidecarStatus,
  TaskEvent,
} from "./generated/contracts";
import type { HttpMethod, QueryValue, UiStreamMessage } from "./commands";

const TERMINAL = new Set(["run.completed", "run.failed", "run.cancelled"]);

function errorFrom(status: number, body: unknown): IpcError {
  if (isErrorBody(body)) return new IpcError(body);
  return new IpcError({
    code: status === 0 ? "BACKEND_UNAVAILABLE" : "INTERNAL",
    message: status === 0 ? "Không kết nối được backend (dev proxy)" : `Backend trả về HTTP ${status}`,
    detail: typeof body === "string" ? body.slice(0, 300) : null,
    retryable: status === 0 || status >= 500,
  });
}

function url(path: string, query?: Record<string, QueryValue>): string {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query ?? {})) {
    if (value !== null && value !== undefined) params.set(key, String(value));
  }
  const qs = params.toString();
  return qs ? `${path}?${qs}` : path;
}

export async function apiRequest<T>(
  method: HttpMethod,
  path: string,
  query?: Record<string, QueryValue>,
  body?: unknown,
): Promise<T> {
  let response: Response;
  try {
    response = await fetch(url(path, query), {
      method,
      headers: body === undefined ? {} : { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch (error) {
    throw errorFrom(0, String(error));
  }
  if (response.status === 204) return null as T;
  const text = await response.text();
  let parsed: unknown = text;
  try {
    parsed = text ? JSON.parse(text) : null;
  } catch {
    // keep the text for the error message
  }
  if (!response.ok) throw errorFrom(response.status, parsed);
  return parsed as T;
}

export async function documentPage(documentId: string, page: number, dpi: number): Promise<Blob> {
  const response = await fetch(url(`/v1/documents/${documentId}/pages/${page}`, { dpi }));
  if (!response.ok) throw errorFrom(response.status, await response.text());
  return response.blob();
}

/** Read the SSE stream of a task and hand each event over as the Rust relay would. */
async function relay(taskId: string, onMessage: (message: UiStreamMessage) => void): Promise<void> {
  const fail = (error: ErrorBody) => onMessage({ kind: "stream_error", error });
  let response: Response;
  try {
    response = await fetch(`/v1/runs/${taskId}/events`, { headers: { Accept: "text/event-stream" } });
  } catch (error) {
    fail(errorFrom(0, String(error)).body);
    return;
  }
  if (!response.ok || !response.body) {
    fail(errorFrom(response.status, await response.text()).body);
    return;
  }
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  let finished = false;
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += value;
    let boundary: number;
    while ((boundary = buffer.indexOf("\n\n")) >= 0) {
      const block = buffer.slice(0, boundary);
      buffer = buffer.slice(boundary + 2);
      const data = block
        .split("\n")
        .filter((line) => line.startsWith("data:"))
        .map((line) => line.slice(5).trimStart())
        .join("\n");
      if (!data) continue;
      const event = JSON.parse(data) as TaskEvent;
      onMessage({ kind: "event", event });
      if (TERMINAL.has(event.payload.type)) finished = true;
    }
  }
  if (!finished) {
    fail({
      code: "STREAM_INTERRUPTED",
      message: "Luồng sự kiện bị ngắt (dev proxy)",
      detail: null,
      retryable: true,
    });
  }
}

export async function startRun(
  request: RunRequest,
  onMessage: (message: UiStreamMessage) => void,
): Promise<string> {
  const created = await apiRequest<RunCreated>("POST", "/v1/runs", undefined, request);
  void relay(created.task_id, onMessage);
  return created.task_id;
}

export async function followRun(
  taskId: string,
  onMessage: (message: UiStreamMessage) => void,
): Promise<void> {
  void relay(taskId, onMessage);
}

export async function sidecarStatus(): Promise<SidecarStatus> {
  try {
    const health = await apiRequest<Health>("GET", "/v1/health");
    return {
      state: "ready",
      mode: "attached",
      pid: null,
      port: null,
      version: health.version,
      restarts: 0,
      last_error: null,
    };
  } catch (error) {
    return {
      state: "failed",
      mode: "attached",
      pid: null,
      port: null,
      version: null,
      restarts: 0,
      last_error: error instanceof IpcError ? error.body.message : String(error),
    };
  }
}

export async function onSidecarStatus(handler: (status: SidecarStatus) => void): Promise<() => void> {
  const timer = window.setInterval(() => {
    void sidecarStatus().then(handler);
  }, 5000);
  return () => window.clearInterval(timer);
}

export function desktopOnly(): Promise<never> {
  return Promise.reject(
    new IpcError({
      code: "NOT_IMPLEMENTED",
      message: "Chỉ có trong ứng dụng desktop (đang chạy giao diện trong trình duyệt để phát triển).",
      detail: null,
      retryable: false,
    }),
  );
}
