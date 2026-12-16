import { useEffect } from "react";

import type { SidecarState } from "../../ipc/generated/contracts";
import { useSidecarStore } from "./sidecarStore";

const STATE_LABEL: Record<SidecarState, string> = {
  starting: "Đang khởi động",
  ready: "Sẵn sàng",
  degraded: "Không ổn định",
  restarting: "Đang khởi động lại",
  failed: "Lỗi",
  stopped: "Đã dừng",
};

export function SidecarBadge() {
  const { status, commandError, restarting, connect, restart } = useSidecarStore();

  useEffect(() => connect(), [connect]);

  const state = status?.state ?? "starting";
  const details = status
    ? [
        status.mode === "attached" ? "chế độ attach (dev)" : "tiến trình con",
        status.version && `phiên bản ${status.version}`,
        status.pid != null && `pid ${status.pid}`,
        status.port != null && `cổng ${status.port}`,
        status.restarts > 0 && `đã tự khởi động lại ${status.restarts} lần`,
      ]
        .filter(Boolean)
        .join(" · ")
    : "đang kết nối lõi ứng dụng…";
  const busy = restarting || state === "starting" || state === "restarting";
  const problem = commandError?.message ?? status?.last_error ?? null;

  return (
    <div className="sidecar">
      <span className={`badge badge--${state}`} title={details}>
        <span className="badge__dot" aria-hidden="true" />
        Backend: {STATE_LABEL[state]}
      </span>
      <button
        type="button"
        className="button button--small"
        onClick={() => void restart()}
        disabled={busy}
        title="Dừng và khởi động lại backend Python"
      >
        Khởi động lại
      </button>
      {problem && state !== "ready" && (
        <span className="sidecar__error" title={problem}>
          {problem}
        </span>
      )}
    </div>
  );
}
