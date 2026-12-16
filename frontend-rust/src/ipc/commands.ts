// Typed wrappers around the Tauri commands in src-tauri/src/commands/.
// The webview never talks to the Python sidecar directly.
import { Channel, invoke } from "@tauri-apps/api/core";
import { listen, type UnlistenFn } from "@tauri-apps/api/event";

import { IpcError, toErrorBody } from "./errors";
import type {
  RunRequest,
  RunStatus,
  SidecarStatus,
  StreamErrorMessage,
  StreamEventMessage,
} from "./generated/contracts";

/** What the Rust relay pushes through a run's channel. */
export type UiStreamMessage = StreamEventMessage | StreamErrorMessage;

export const SIDECAR_STATUS_EVENT = "sidecar://status";

async function call<T>(command: string, args?: Record<string, unknown>): Promise<T> {
  try {
    return await invoke<T>(command, args);
  } catch (error) {
    throw new IpcError(toErrorBody(error));
  }
}

export function getSidecarStatus(): Promise<SidecarStatus> {
  return call<SidecarStatus>("sidecar_status");
}

export function restartSidecar(): Promise<SidecarStatus> {
  return call<SidecarStatus>("sidecar_restart");
}

export function onSidecarStatus(handler: (status: SidecarStatus) => void): Promise<UnlistenFn> {
  return listen<SidecarStatus>(SIDECAR_STATUS_EVENT, (event) => handler(event.payload));
}

/**
 * Start a run. Messages may arrive before the returned promise resolves, so `onMessage` must not
 * depend on the task id being known yet (every event carries its own `task_id`).
 */
export function startRun(
  request: RunRequest,
  onMessage: (message: UiStreamMessage) => void,
): Promise<string> {
  const onEvent = new Channel<UiStreamMessage>();
  onEvent.onmessage = onMessage;
  return call<string>("start_run", { request, onEvent });
}

export function cancelRun(taskId: string): Promise<RunStatus> {
  return call<RunStatus>("cancel_run", { taskId });
}
