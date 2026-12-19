// Settings: API keys (Windows Credential Manager, through Rust) and settings.toml sections.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState, type ReactNode } from "react";

import { ErrorAlert, Loading, Notice } from "../../components/common";
import { api, keys, useBackendReady, useSettings } from "../../ipc/api";
import { deleteSecret, inTauri, secretStatus, setSecret } from "../../ipc/commands";
import type { EditableSettings, SecretAccount, SecretStatus, SettingsView as SettingsData } from "../../ipc/generated/contracts";
import { useSidecarStore } from "../system/sidecarStore";
import { TeamCard } from "../team/TeamCard";

const SECRET_INFO: Record<SecretAccount, { label: string; hint: ReactNode }> = {
  anthropic_api_key: {
    label: "Anthropic API key (Claude)",
    hint: (
      <>
        Để trống thì backend dùng đăng nhập <code>ant auth login</code> hoặc biến <code>ANTHROPIC_API_KEY</code> nếu có.
        Phí API tính vào tổ chức Claude Console của key.
      </>
    ),
  },
  dnse_api_key: { label: "DNSE API key", hint: "Giá cuối ngày, hồ sơ doanh nghiệp, khối ngoại (Open API DNSE của bạn)." },
  dnse_api_secret: { label: "DNSE API secret", hint: "Đi kèm DNSE API key." },
  embedding_api_key: { label: "Voyage API key (embedding)", hint: "Chỉ cần khi chọn embedding qua API." },
};

function SecretRow({ status, onChanged }: { status: SecretStatus; onChanged: (s: SecretStatus[]) => void }) {
  const [value, setValue] = useState("");
  const info = SECRET_INFO[status.account];
  const save = useMutation({
    mutationFn: () => setSecret(status.account, value),
    onSuccess: (s) => {
      setValue("");
      onChanged(s);
    },
  });
  const remove = useMutation({ mutationFn: () => deleteSecret(status.account), onSuccess: onChanged });
  return (
    <div className="secret">
      <div className="secret__head">
        <strong>{info.label}</strong>
        <span className={`secret__state${status.stored || status.from_env ? " secret__state--ok" : ""}`}>
          {status.stored ? "✓ Đã lưu" : status.from_env ? "✓ Từ biến môi trường" : "Chưa có"}
        </span>
      </div>
      <p className="hint">{info.hint}</p>
      <form
        className="inline-form"
        onSubmit={(e) => {
          e.preventDefault();
          if (value.trim()) save.mutate();
        }}
      >
        <input
          type="password"
          className="input field--grow"
          value={value}
          onChange={(e) => setValue(e.target.value)}
          placeholder={status.stored ? "Nhập để thay key đã lưu" : "Dán key vào đây"}
          autoComplete="off"
          spellCheck={false}
        />
        <button type="submit" className="button button--primary" disabled={!value.trim() || save.isPending}>
          Lưu
        </button>
        {status.stored && (
          <button type="button" className="button button--ghost" onClick={() => remove.mutate()} disabled={remove.isPending}>
            Xoá
          </button>
        )}
      </form>
      <ErrorAlert error={save.error ?? remove.error} />
    </div>
  );
}

function SecretsCard() {
  const client = useQueryClient();
  const restart = useSidecarStore((s) => s.restart);
  const restarting = useSidecarStore((s) => s.restarting);
  const [dirty, setDirty] = useState(false);
  const secrets = useQuery({ queryKey: keys.secrets, queryFn: secretStatus, enabled: inTauri });

  if (!inTauri) {
    return (
      <section className="card settings-card">
        <h2>API key</h2>
        <Notice>Chỉ quản lý được trong ứng dụng desktop (đang chạy giao diện trong trình duyệt).</Notice>
      </section>
    );
  }
  return (
    <section className="card settings-card">
      <h2>API key</h2>
      <p className="hint">
        Key được lưu trong Windows Credential Manager, không ghi ra file và không hiển thị lại. Backend nhận key khi khởi
        động.
      </p>
      {secrets.isPending ? (
        <Loading />
      ) : secrets.error ? (
        <ErrorAlert error={secrets.error} />
      ) : (
        secrets.data.map((s) => (
          <SecretRow
            key={s.account}
            status={s}
            onChanged={(next) => {
              client.setQueryData(keys.secrets, next);
              setDirty(true);
            }}
          />
        ))
      )}
      {dirty && (
        <Notice tone="warn">
          Key đã thay đổi. Khởi động lại backend để áp dụng (tác vụ đang chạy sẽ bị dừng).{" "}
          <button
            type="button"
            className="button button--small button--primary"
            disabled={restarting}
            onClick={() => void restart().then(() => setDirty(false))}
          >
            {restarting ? "Đang khởi động lại…" : "Khởi động lại backend"}
          </button>
        </Notice>
      )}
    </section>
  );
}

type Path = `${keyof EditableSettings}.${string}`;

function Field({
  label,
  hint,
  path,
  overrides,
  children,
}: {
  label: string;
  hint?: ReactNode;
  path: Path;
  overrides: string[];
  children: ReactNode;
}) {
  const locked = overrides.includes(path) || overrides.includes(path.split(".")[0]);
  return (
    <label className="field setting">
      <span>
        {label}
        {locked && <em className="locked"> · đang bị biến môi trường SPINX_* ghi đè</em>}
      </span>
      <fieldset disabled={locked} className="setting__control">
        {children}
      </fieldset>
      {hint && <small className="hint">{hint}</small>}
    </label>
  );
}

function SettingsForm({ data }: { data: SettingsData }) {
  const client = useQueryClient();
  const [form, setForm] = useState<EditableSettings>(data.settings);
  const [saved, setSaved] = useState(false);
  useEffect(() => setForm(data.settings), [data.settings]);
  const save = useMutation({
    mutationFn: () => api.saveSettings(form),
    onSuccess: (view) => {
      client.setQueryData(keys.settings, view);
      void client.invalidateQueries({ queryKey: keys.allDocuments });
      setSaved(true);
    },
  });
  const o = data.env_overrides;
  const set = <S extends keyof EditableSettings>(section: S, patch: Partial<EditableSettings[S]>) => {
    setSaved(false);
    setForm((f) => ({ ...f, [section]: { ...f[section], ...patch } }));
  };
  const num = (v: string) => (v === "" ? 0 : Number(v));
  const changed = JSON.stringify(form) !== JSON.stringify(data.settings);
  const currentEmbedding =
    form.embeddings.provider === "local"
      ? `local:ollama/${form.embeddings.local_model}`
      : `api:voyage/${form.embeddings.api_model}@${form.embeddings.api_dim}`;
  const staleVectors = data.vector_models.filter((m) => m !== currentEmbedding);

  return (
    <>
      <section className="card settings-card">
        <h2>Model AI cho agent phân tích</h2>
        <div className="settings-grid">
          <Field label="Nhà cung cấp" path="llm.provider" overrides={o}>
            <select value={form.llm.provider} onChange={(e) => set("llm", { provider: e.target.value as "anthropic" | "local" })}>
              <option value="anthropic">Claude (Anthropic API)</option>
              <option value="local">Model cục bộ (Ollama)</option>
            </select>
          </Field>
          {form.llm.provider === "anthropic" ? (
            <>
              <Field label="Model Claude" path="llm.model" overrides={o} hint={`Mặc định: ${data.defaults.llm.model}`}>
                <input value={form.llm.model} onChange={(e) => set("llm", { model: e.target.value.trim() })} />
              </Field>
              <Field label="Effort" path="llm.effort" overrides={o} hint="Cao hơn: phân tích kỹ hơn, tốn token hơn.">
                <select value={form.llm.effort} onChange={(e) => set("llm", { effort: e.target.value as EditableSettings["llm"]["effort"] })}>
                  {(["low", "medium", "high", "xhigh", "max"] as const).map((v) => (
                    <option key={v} value={v}>
                      {v}
                    </option>
                  ))}
                </select>
              </Field>
              <Field
                label="Fallback khi bị từ chối"
                path="llm.fallbacks"
                overrides={o}
                hint="Khi Claude từ chối vì chính sách an toàn, máy chủ Anthropic chạy lại trên model dự phòng."
              >
                <label className="check">
                  <input type="checkbox" checked={form.llm.fallbacks} onChange={(e) => set("llm", { fallbacks: e.target.checked })} />
                  Bật
                </label>
              </Field>
            </>
          ) : (
            <>
              <Field label="Địa chỉ Ollama" path="llm.local_base_url" overrides={o}>
                <input value={form.llm.local_base_url} onChange={(e) => set("llm", { local_base_url: e.target.value.trim() })} />
              </Field>
              <Field label="Model cục bộ" path="llm.local_model" overrides={o} hint="Cần hỗ trợ tool calling (VD: qwen3:14b).">
                <input value={form.llm.local_model} onChange={(e) => set("llm", { local_model: e.target.value.trim() })} />
              </Field>
              <Field label="Cửa sổ ngữ cảnh (num_ctx)" path="llm.local_num_ctx" overrides={o}>
                <input type="number" min={4096} step={1024} value={form.llm.local_num_ctx} onChange={(e) => set("llm", { local_num_ctx: num(e.target.value) })} />
              </Field>
            </>
          )}
          <Field label="Số token trả lời tối đa" path="llm.max_tokens" overrides={o}>
            <input type="number" min={1024} step={1024} value={form.llm.max_tokens} onChange={(e) => set("llm", { max_tokens: num(e.target.value) })} />
          </Field>
          <Field label="Số lượt gọi model tối đa" path="llm.max_agent_turns" overrides={o}>
            <input type="number" min={2} max={100} value={form.llm.max_agent_turns} onChange={(e) => set("llm", { max_agent_turns: num(e.target.value) })} />
          </Field>
        </div>
      </section>

      <section className="card settings-card">
        <h2>Embedding (tìm kiếm theo ngữ nghĩa)</h2>
        <div className="settings-grid">
          <Field label="Nguồn embedding" path="embeddings.provider" overrides={o}>
            <select value={form.embeddings.provider} onChange={(e) => set("embeddings", { provider: e.target.value as "local" | "api" })}>
              <option value="local">Cục bộ (Ollama)</option>
              <option value="api">API (Voyage)</option>
            </select>
          </Field>
          {form.embeddings.provider === "local" ? (
            <>
              <Field label="Địa chỉ Ollama" path="embeddings.local_base_url" overrides={o}>
                <input value={form.embeddings.local_base_url} onChange={(e) => set("embeddings", { local_base_url: e.target.value.trim() })} />
              </Field>
              <Field label="Model" path="embeddings.local_model" overrides={o}>
                <input value={form.embeddings.local_model} onChange={(e) => set("embeddings", { local_model: e.target.value.trim() })} />
              </Field>
            </>
          ) : (
            <>
              <Field label="Model Voyage" path="embeddings.api_model" overrides={o}>
                <input value={form.embeddings.api_model} onChange={(e) => set("embeddings", { api_model: e.target.value.trim() })} />
              </Field>
              <Field label="Số chiều" path="embeddings.api_dim" overrides={o}>
                <select value={form.embeddings.api_dim} onChange={(e) => set("embeddings", { api_dim: num(e.target.value) })}>
                  {[256, 512, 1024, 2048].map((d) => (
                    <option key={d} value={d}>
                      {d}
                    </option>
                  ))}
                </select>
              </Field>
            </>
          )}
        </div>
        {staleVectors.length > 0 && (
          <Notice tone="warn">
            Có vector của model khác ({staleVectors.join(", ")}). Tài liệu đó chỉ tìm được theo từ khoá cho tới khi bấm “Tạo
            lại chỉ mục” ở mục Tài liệu.
          </Notice>
        )}
      </section>

      <section className="card settings-card">
        <h2>Chỉ mục toàn văn và dữ liệu thị trường</h2>
        <div className="settings-grid">
          <Field label="Đọc toàn văn khi nạp" path="rag.index_full_text" overrides={o} hint="Gồm cả thuyết minh; BCTC scan phải OCR toàn bộ nên nạp lâu hơn.">
            <label className="check">
              <input type="checkbox" checked={form.rag.index_full_text} onChange={(e) => set("rag", { index_full_text: e.target.checked })} />
              Bật
            </label>
          </Field>
          <Field label="Số trang tối đa mỗi tài liệu" path="rag.max_pages" overrides={o}>
            <input type="number" min={1} value={form.rag.max_pages} onChange={(e) => set("rag", { max_pages: num(e.target.value) })} />
          </Field>
          <Field label="Độ dài đoạn (ký tự)" path="rag.chunk_chars" overrides={o}>
            <input type="number" min={300} max={4000} step={100} value={form.rag.chunk_chars} onChange={(e) => set("rag", { chunk_chars: num(e.target.value) })} />
          </Field>
          <Field label="Số đoạn trả về mỗi lần tìm" path="rag.top_k" overrides={o}>
            <input type="number" min={1} max={30} value={form.rag.top_k} onChange={(e) => set("rag", { top_k: num(e.target.value) })} />
          </Field>
          <Field label="Lịch sử giá mặc định (ngày)" path="market.history_days" overrides={o}>
            <input type="number" min={30} value={form.market.history_days} onChange={(e) => set("market", { history_days: num(e.target.value) })} />
          </Field>
        </div>
      </section>

      <div className="settings-actions">
        <ErrorAlert error={save.error} title="Không lưu được cấu hình" />
        {saved && !changed && <span className="ok-text">✓ Đã lưu. Áp dụng từ lần chạy tiếp theo.</span>}
        <button type="button" className="button" onClick={() => setForm(data.settings)} disabled={!changed}>
          Hoàn tác
        </button>
        <button type="button" className="button button--primary" onClick={() => save.mutate()} disabled={!changed || save.isPending}>
          {save.isPending ? "Đang lưu…" : "Lưu cấu hình"}
        </button>
      </div>

      <section className="card settings-card">
        <h2>Thông tin</h2>
        <dl className="facts-grid">
          <dt>Thư mục dữ liệu</dt>
          <dd>
            <code>{data.data_dir}</code>
          </dd>
          <dt>File cấu hình</dt>
          <dd>
            <code>{data.config_path || "—"}</code>
          </dd>
          <dt>Ghi đè bởi biến môi trường</dt>
          <dd>{o.length ? o.join(", ") : "Không có"}</dd>
        </dl>
      </section>
    </>
  );
}

export function SettingsView() {
  const ready = useBackendReady();
  const settings = useSettings();
  return (
    <section className="panel">
      <SecretsCard />
      <TeamCard />
      {!ready || settings.isPending ? (
        <Loading label="Đang chờ backend…" />
      ) : settings.error ? (
        <ErrorAlert error={settings.error} title="Không đọc được cấu hình" />
      ) : (
        <SettingsForm data={settings.data} />
      )}
    </section>
  );
}
