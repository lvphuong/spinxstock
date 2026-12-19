// Top bar: shown only while signed in to a team server, so the standalone app looks as before.
import { useTeamStatus } from "../../ipc/api";
import { useNav } from "../../state/nav";
import { serverLabel, TEAM_STATE_LABEL, TEAM_STATE_TONE } from "./labels";

export function TeamBadge() {
  const status = useTeamStatus();
  const go = useNav((s) => s.go);
  const data = status.data;
  if (!data || data.state === "off") return null;
  const queued = data.outbox_pending + data.outbox_failed;
  const title = [
    `${serverLabel(data)}: ${TEAM_STATE_LABEL[data.state]}`,
    data.user && `tài khoản ${data.user.display_name ?? data.user.username}`,
    data.outbox_pending > 0 && `${data.outbox_pending} mục chờ tải lên`,
    data.outbox_failed > 0 && `${data.outbox_failed} mục bị từ chối`,
    data.last_error,
  ]
    .filter(Boolean)
    .join(" · ");
  return (
    <button type="button" className={`badge badge--${TEAM_STATE_TONE[data.state]} badge--button`} title={title} onClick={() => go("settings")}>
      <span className="badge__dot" aria-hidden="true" />
      Nhóm: {serverLabel(data)}
      {queued > 0 && <span className="badge__count">{queued}</span>}
    </button>
  );
}
