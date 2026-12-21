// Settings card for the optional team server (ADR 0011). Signing in is never required: without it
// the app works on this machine only, as before.
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

import { ErrorAlert, Loading, Notice } from "../../components/common";
import { api, invalidateDocumentData, keys, useTeamStatus } from "../../ipc/api";
import { inTauri, teamLogin, teamLogout } from "../../ipc/commands";
import type { TeamPreferences, TeamStatus } from "../../ipc/generated/contracts";
import { serverLabel, TEAM_ROLE_LABEL, TEAM_STATE_LABEL } from "./labels";

const INTRO =
  "Tuỳ chọn: dùng chung tài liệu BCTC, số liệu đã bóc tách, chỉ mục tìm kiếm, dữ liệu giá và báo cáo phân tích với nhóm. Không đăng nhập thì ứng dụng vẫn chạy bình thường trên máy này.";

function useApplyStatus() {
  const client = useQueryClient();
  return (status: TeamStatus) => {
    client.setQueryData(keys.teamStatus, status);
    // a new session may bring documents in for the tickers opened next
    client.removeQueries({ queryKey: ["team-sync"] });
    // without a DNSE key, prices can come from the server: whether they can depends on the session
    void client.invalidateQueries({ queryKey: keys.marketStatus });
    // shared reports and share states belong to the session (or to another server)
    client.removeQueries({ queryKey: keys.allTeamReports });
    client.removeQueries({ queryKey: ["report-share"] });
  };
}

function LoginForm({ status }: { status: TeamStatus }) {
  const apply = useApplyStatus();
  const [serverUrl, setServerUrl] = useState(status.server_url ?? "");
  const [username, setUsername] = useState(status.user?.username ?? "");
  const [password, setPassword] = useState("");
  const login = useMutation({
    mutationFn: () => teamLogin(serverUrl.trim(), username.trim(), password),
    onSuccess: (next) => {
      setPassword("");
      apply(next);
    },
  });
  const ready = serverUrl.trim() !== "" && username.trim() !== "" && password !== "";
  function submit(e: FormEvent) {
    e.preventDefault();
    if (ready && !login.isPending) login.mutate();
  }
  return (
    <form className="team-login" onSubmit={submit}>
      <label className="field">
        <span>Địa chỉ máy chủ</span>
        <input
          className="input"
          type="url"
          value={serverUrl}
          onChange={(e) => setServerUrl(e.target.value)}
          placeholder="https://spinx.ten-mien.vn"
          autoComplete="url"
          spellCheck={false}
        />
      </label>
      <label className="field">
        <span>Tài khoản</span>
        <input className="input" value={username} onChange={(e) => setUsername(e.target.value)} autoComplete="username" spellCheck={false} />
      </label>
      <label className="field">
        <span>Mật khẩu</span>
        <input
          className="input"
          type="password"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          autoComplete="current-password"
        />
      </label>
      <div className="team-login__actions">
        <button type="submit" className="button button--primary" disabled={!ready || login.isPending}>
          {login.isPending ? "Đang đăng nhập…" : "Đăng nhập"}
        </button>
      </div>
      <p className="hint team-login__hint">
        Chỉ nhận địa chỉ <code>https://</code>. Mật khẩu không được lưu; máy giữ một mã thiết bị trong Windows Credential
        Manager cho đến khi đăng xuất.
      </p>
      <ErrorAlert error={login.error} title="Không đăng nhập được" />
    </form>
  );
}

function Session({ status }: { status: TeamStatus }) {
  const client = useQueryClient();
  const apply = useApplyStatus();
  const [queuedNote, setQueuedNote] = useState<string | null>(null);
  const preferences = useMutation({
    mutationFn: (changes: TeamPreferences) => api.teamPreferences(changes),
    onSuccess: apply,
  });
  const refresh = () => void client.invalidateQueries({ queryKey: keys.teamStatus });
  const backfill = useMutation({
    mutationFn: api.teamBackfill,
    onSuccess: ({ queued }) => {
      setQueuedNote(queued > 0 ? `Đã xếp ${queued} tài liệu vào hàng đợi tải lên.` : "Không có tài liệu nào cần tải lên thêm.");
      refresh();
    },
  });
  const retry = useMutation({ mutationFn: api.teamRetry, onSuccess: refresh });
  const logout = useMutation({
    mutationFn: teamLogout,
    onSuccess: (next) => {
      apply(next);
      invalidateDocumentData(client);
    },
  });
  const user = status.user;
  const reader = user?.role === "reader";
  return (
    <>
      <dl className="facts-grid">
        <dt>Máy chủ</dt>
        <dd>
          {serverLabel(status)}
          {status.server_url && status.server_name && <span className="muted"> · {status.server_url}</span>}
        </dd>
        <dt>Tài khoản</dt>
        <dd>
          {user ? (
            <>
              {user.display_name ?? user.username} <span className="muted">({TEAM_ROLE_LABEL[user.role]})</span>
            </>
          ) : (
            <span className="muted">chưa xác minh</span>
          )}
        </dd>
        <dt>Trạng thái</dt>
        <dd className={status.state === "online" ? undefined : "warn-text"}>{TEAM_STATE_LABEL[status.state]}</dd>
        <dt>Hàng đợi tải lên</dt>
        <dd>
          {status.outbox_pending} đang chờ
          {status.outbox_failed > 0 && <span className="warn-text"> · {status.outbox_failed} bị máy chủ từ chối</span>}
        </dd>
      </dl>
      {status.last_error && status.state !== "online" && <Notice tone="warn">{status.last_error}</Notice>}
      <label className="check">
        <input
          type="checkbox"
          checked={status.upload_documents}
          disabled={preferences.isPending}
          onChange={(e) => preferences.mutate({ upload_documents: e.target.checked })}
        />
        Tự chia sẻ lên nhóm tài liệu nạp trên máy này (file gốc, số liệu, chỉ mục, trang OCR)
      </label>
      <label className="check">
        <input
          type="checkbox"
          checked={status.upload_market && status.market_shared !== false}
          disabled={preferences.isPending || status.market_shared === false}
          onChange={(e) => preferences.mutate({ upload_market: e.target.checked })}
        />
        Tự chia sẻ lên nhóm giá, khối ngoại và hồ sơ doanh nghiệp lấy bằng key DNSE của máy này
      </label>
      {status.market_shared === false && <p className="hint">Máy chủ đã tắt chia sẻ dữ liệu thị trường.</p>}
      <label className="check">
        <input
          type="checkbox"
          checked={status.auto_share_reports && !reader}
          disabled={preferences.isPending || reader}
          onChange={(e) => preferences.mutate({ auto_share_reports: e.target.checked })}
        />
        Tự chia sẻ lên nhóm mọi báo cáo phân tích mới, kèm câu hỏi và các tài liệu được trích dẫn
      </label>
      {reader && <p className="hint">Tài khoản chỉ đọc: máy chủ không nhận dữ liệu tải lên từ tài khoản này.</p>}
      <div className="toolbar">
        <div className="toolbar__right">
          <button
            type="button"
            className="button"
            disabled={backfill.isPending || !status.upload_documents || reader}
            onClick={() => backfill.mutate()}
            title="Xếp các tài liệu đã nạp trên máy này vào hàng đợi tải lên"
          >
            Chia sẻ tài liệu đã có
          </button>
          {status.outbox_failed > 0 && (
            <button type="button" className="button" disabled={retry.isPending} onClick={() => retry.mutate()}>
              Thử lại mục bị từ chối
            </button>
          )}
        </div>
        <button type="button" className="button button--ghost" disabled={logout.isPending} onClick={() => logout.mutate()}>
          {logout.isPending ? "Đang đăng xuất…" : "Đăng xuất"}
        </button>
      </div>
      {queuedNote && <p className="hint">{queuedNote}</p>}
      <p className="hint">Đăng xuất không xoá tài liệu và số liệu đã chép về máy.</p>
      <ErrorAlert error={preferences.error ?? backfill.error ?? retry.error ?? logout.error} />
    </>
  );
}

export function TeamCard() {
  const status = useTeamStatus();
  return (
    <section className="card settings-card">
      <h2>Máy chủ nhóm</h2>
      <p className="hint">{INTRO}</p>
      {status.isPending ? (
        <Loading label="Đang chờ backend…" />
      ) : status.error ? (
        <ErrorAlert error={status.error} title="Không đọc được trạng thái máy chủ nhóm" />
      ) : status.data.state === "off" ? (
        inTauri ? (
          <LoginForm status={status.data} />
        ) : (
          <Notice>Chỉ đăng nhập được trong ứng dụng desktop (đang chạy giao diện trong trình duyệt).</Notice>
        )
      ) : (
        <>
          <Session status={status.data} />
          {status.data.state === "expired" && inTauri && (
            <>
              <Notice tone="warn">Đăng nhập lại để tiếp tục dùng chung dữ liệu với nhóm.</Notice>
              <LoginForm status={status.data} />
            </>
          )}
        </>
      )}
    </section>
  );
}
