import type { ErrorBody } from "./generated/contracts";

/** Every failed `invoke` is normalised to this: the Rust core serialises errors as `ErrorBody`. */
export class IpcError extends Error {
  readonly body: ErrorBody;

  constructor(body: ErrorBody) {
    super(body.message);
    this.name = "IpcError";
    this.body = body;
  }
}

export function isErrorBody(value: unknown): value is ErrorBody {
  if (typeof value !== "object" || value === null) return false;
  const o = value as Record<string, unknown>;
  return (
    typeof o.code === "string" && typeof o.message === "string" && typeof o.retryable === "boolean"
  );
}

/** Anything thrown by `invoke` (an `ErrorBody`, a Tauri string error, an `Error`) → `ErrorBody`. */
export function toErrorBody(error: unknown): ErrorBody {
  if (error instanceof IpcError) return error.body;
  if (isErrorBody(error)) return error;
  let detail: string;
  if (error instanceof Error) detail = error.message;
  else if (typeof error === "string") detail = error;
  else detail = JSON.stringify(error) ?? String(error);
  return {
    code: "INTERNAL",
    message: "Lỗi không mong đợi khi gọi lõi ứng dụng.",
    detail,
    retryable: false,
  };
}
