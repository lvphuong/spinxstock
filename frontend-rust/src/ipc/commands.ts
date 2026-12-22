// Typed wrappers around the Tauri commands in src-tauri/src/commands/.
// The webview never talks to the Python sidecar directly: in the desktop app every call goes
// through the Rust core, which holds the token and allows only listed routes.
//
// `pnpm dev` in a plain browser (UI development only) uses `./web.ts` instead: requests go to
// the Vite dev server, which proxies `/v1` to a backend started by hand (see vite.config.ts).
import { Channel, invoke } from "@tauri-apps/api/core";
import { listen, type UnlistenFn } from "@tauri-apps/api/event";

import { IpcError, toErrorBody } from "./errors";
import type {
  RunRequest,
  RunStatus,
  SecretAccount,
  SecretStatus,
  SidecarStatus,
  StreamErrorMessage,
  StreamEventMessage,
  TeamStatus,
} from "./generated/contracts";
import * as web from "./web";

/** What the Rust relay pushes through a run's channel. */
export type UiStreamMessage = StreamEventMessage | StreamErrorMessage;

export type HttpMethod = "GET" | "POST" | "PUT" | "DELETE";
export type QueryValue = string | number | boolean | null | undefined;

export const SIDECAR_STATUS_EVENT = "sidecar://status";

/** True inside the desktop app; false in a plain browser during UI development. */
export const inTauri = typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;

async function call<T>(command: string, args?: Record<string, unknown>): Promise<T> {
  try {
    return await invoke<T>(command, args);
  } catch (error) {
    throw new IpcError(toErrorBody(error));
  }
}

export function getSidecarStatus(): Promise<SidecarStatus> {
  return inTauri ? call<SidecarStatus>("sidecar_status") : web.sidecarStatus();
}

export function restartSidecar(): Promise<SidecarStatus> {
  return inTauri ? call<SidecarStatus>("sidecar_restart") : web.sidecarStatus();
}

export function onSidecarStatus(handler: (status: SidecarStatus) => void): Promise<UnlistenFn> {
  if (!inTauri) return web.onSidecarStatus(handler);
  return listen<SidecarStatus>(SIDECAR_STATUS_EVENT, (event) => handler(event.payload));
}

/** Call an allowlisted sidecar route (see src-tauri/src/api_routes.rs). 204 → `null`. */
export function apiRequest<T>(
  method: HttpMethod,
  path: string,
  options: { query?: Record<string, QueryValue>; body?: unknown } = {},
): Promise<T> {
  const query = options.query
    ? Object.fromEntries(Object.entries(options.query).filter(([, v]) => v !== undefined))
    : undefined;
  if (!inTauri) return web.apiRequest<T>(method, path, query, options.body);
  return call<T>("api_request", { method, path, query: query ?? null, body: options.body ?? null });
}

function channel(onMessage: (message: UiStreamMessage) => void): Channel<UiStreamMessage> {
  const onEvent = new Channel<UiStreamMessage>();
  onEvent.onmessage = onMessage;
  return onEvent;
}

/**
 * Start a run. Messages may arrive before the returned promise resolves, so `onMessage` must not
 * depend on the task id being known yet (every event carries its own `task_id`).
 */
export function startRun(
  request: RunRequest,
  onMessage: (message: UiStreamMessage) => void,
): Promise<string> {
  if (!inTauri) return web.startRun(request, onMessage);
  return call<string>("start_run", { request, onEvent: channel(onMessage) });
}

/** Stream the events of a task created through {@link apiRequest} (ingest, index rebuild). */
export function followRun(
  taskId: string,
  onMessage: (message: UiStreamMessage) => void,
): Promise<void> {
  if (!inTauri) return web.followRun(taskId, onMessage);
  return call<void>("follow_run", { taskId, onEvent: channel(onMessage) });
}

export function cancelRun(taskId: string): Promise<RunStatus> {
  if (!inTauri) return web.apiRequest<RunStatus>("POST", `/v1/runs/${taskId}/cancel`);
  return call<RunStatus>("cancel_run", { taskId });
}

/** A PDF page rendered as PNG, for checking a citation against the original. */
export async function documentPage(documentId: string, page: number, dpi = 120): Promise<Blob> {
  if (!inTauri) return web.documentPage(documentId, page, dpi);
  const bytes = await call<ArrayBuffer>("document_page", { documentId, page, dpi });
  return new Blob([bytes], { type: "image/png" });
}

export function secretStatus(): Promise<SecretStatus[]> {
  return inTauri ? call<SecretStatus[]>("secret_status") : web.desktopOnly();
}

export function setSecret(account: SecretAccount, value: string): Promise<SecretStatus[]> {
  return inTauri ? call<SecretStatus[]>("set_secret", { account, value }) : web.desktopOnly();
}

export function deleteSecret(account: SecretAccount): Promise<SecretStatus[]> {
  return inTauri ? call<SecretStatus[]>("delete_secret", { account }) : web.desktopOnly();
}

/**
 * Sign in to a team server. The password passes through the Rust core to the sidecar; the device
 * token stays in the Rust core (Credential Manager) and only the session status comes back.
 */
export function teamLogin(serverUrl: string, username: string, password: string): Promise<TeamStatus> {
  return inTauri ? call<TeamStatus>("team_login", { serverUrl, username, password }) : web.desktopOnly();
}

/** Sign out: the token is revoked on the server when it answers, and removed here in any case. */
export function teamLogout(): Promise<TeamStatus> {
  return inTauri ? call<TeamStatus>("team_logout") : web.desktopOnly();
}

/** Native picker for PDF/Excel files; absolute paths, empty when cancelled. */
export function pickDocumentFiles(): Promise<string[]> {
  return inTauri ? call<string[]>("pick_document_files") : web.desktopOnly();
}

/** Native picker for one statement to import (DNSE .xlsx or spinxstock .csv); null when cancelled. */
export function pickStatementFile(): Promise<string | null> {
  return inTauri ? call<string | null>("pick_statement_file") : web.desktopOnly();
}

/**
 * Save a portfolio's ledger as CSV. The save dialog (Rust) chooses the path; `suggestedName` only
 * pre-fills it. Returns the path written, or null when the user cancelled.
 */
export function exportPortfolio(portfolioId: string, suggestedName: string): Promise<string | null> {
  return inTauri
    ? call<string | null>("export_portfolio", { portfolioId, suggestedName })
    : web.desktopOnly();
}
