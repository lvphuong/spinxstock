// Wording for the team server session (ADR 0011).
import type { TeamRole, TeamState, TeamStatus } from "../../ipc/generated/contracts";

export const TEAM_STATE_LABEL: Record<TeamState, string> = {
  off: "Chưa đăng nhập",
  online: "Đã kết nối",
  offline: "Mất kết nối, đang dùng dữ liệu trên máy",
  expired: "Phiên đăng nhập hết hạn hoặc đã bị thu hồi",
  incompatible: "Máy chủ không tương thích với phiên bản ứng dụng này",
};

/** The sidecar badge classes the team badge reuses for its dot colour. */
export const TEAM_STATE_TONE: Record<TeamState, "ready" | "degraded" | "failed" | "stopped"> = {
  off: "stopped",
  online: "ready",
  offline: "degraded",
  expired: "failed",
  incompatible: "failed",
};

export const TEAM_ROLE_LABEL: Record<TeamRole, string> = {
  admin: "quản trị",
  member: "thành viên",
  reader: "chỉ đọc",
};

/** Short server name for the badge: its configured name, else the host of its address. */
export function serverLabel(status: TeamStatus): string {
  if (status.server_name) return status.server_name;
  if (!status.server_url) return "máy chủ nhóm";
  try {
    return new URL(status.server_url).host;
  } catch {
    return status.server_url;
  }
}
