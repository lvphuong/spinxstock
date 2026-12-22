// Small shared pieces: values with citations, loading/error states, tabs.
import type { ReactNode } from "react";

import { IpcError, toErrorBody } from "../ipc/errors";
import { MISSING } from "../lib/format";
import type { SourceRef } from "../lib/sources";
import { useCitation } from "../state/nav";

/**
 * A displayed number. Missing → "Chưa có dữ liệu". With sources, it is a button that opens
 * the citation drawer, so every figure on screen can be traced to its document page or API.
 */
export function Cited({
  text,
  sources,
  label,
  notes,
  className,
  drawerValue,
}: {
  text: string | null;
  /** Value shown in the source drawer when the cell text has no unit (table scale). */
  drawerValue?: string;
  sources: SourceRef[];
  label: string;
  notes?: string[];
  className?: string;
}) {
  const show = useCitation((s) => s.show);
  if (text === null) {
    return (
      <span className={`missing ${className ?? ""}`} title={notes?.join("\n") || undefined}>
        {MISSING}
      </span>
    );
  }
  if (sources.length === 0) return <span className={className}>{text}</span>;
  return (
    <button
      type="button"
      className={`cited ${className ?? ""}`}
      onClick={() => show({ title: label, value: drawerValue ?? text, sources, notes })}
      title="Xem nguồn"
    >
      {text}
    </button>
  );
}

export function Loading({ label = "Đang tải…" }: { label?: string }) {
  return (
    <p className="loading" role="status">
      <span className="spinner" aria-hidden="true" />
      {label}
    </p>
  );
}

export function ErrorAlert({ error, title }: { error: unknown; title?: string }) {
  if (!error) return null;
  const body = error instanceof IpcError ? error.body : toErrorBody(error);
  return (
    <div className="alert" role="alert">
      <strong>{title ?? body.message}</strong>
      {title && <span> — {body.message}</span>}
      {body.detail && <div className="alert__detail">{body.detail}</div>}
    </div>
  );
}

export function Notice({ children, tone = "info" }: { children: ReactNode; tone?: "info" | "warn" }) {
  return <div className={`notice notice--${tone}`}>{children}</div>;
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="empty">{children}</p>;
}

export function Tabs<T extends string>({
  tabs,
  value,
  onChange,
}: {
  tabs: { id: T; label: string; badge?: string | number }[];
  value: T;
  onChange: (id: T) => void;
}) {
  return (
    <div className="tabs" role="tablist">
      {tabs.map((tab) => (
        <button
          key={tab.id}
          type="button"
          role="tab"
          aria-selected={tab.id === value}
          className={`tab${tab.id === value ? " tab--active" : ""}`}
          onClick={() => onChange(tab.id)}
        >
          {tab.label}
          {tab.badge !== undefined && <span className="tab__badge">{tab.badge}</span>}
        </button>
      ))}
    </div>
  );
}

export function Segmented<T extends string>({
  options,
  value,
  onChange,
  label,
}: {
  options: { id: T; label: string }[];
  value: T;
  onChange: (id: T) => void;
  label: string;
}) {
  return (
    <div className="segmented" role="radiogroup" aria-label={label}>
      {options.map((option) => (
        <button
          key={option.id}
          type="button"
          role="radio"
          aria-checked={option.id === value}
          className={`segmented__item${option.id === value ? " segmented__item--active" : ""}`}
          onClick={() => onChange(option.id)}
        >
          {option.label}
        </button>
      ))}
    </div>
  );
}

/** Verification status of a fact/metric as a small label (never colour alone). */
export function StatusTag({ status }: { status: string }) {
  const label: Record<string, string> = {
    verified: "Đã kiểm",
    unverified: "Chưa kiểm",
    conflict: "Lệch",
    missing: "Thiếu",
    // statement import (portfolio)
    "import-new": "Mới",
    "import-duplicate": "Trùng",
    "import-skipped": "Bỏ qua",
    "import-error": "Lỗi",
  };
  return <span className={`status-tag status-tag--${status}`}>{label[status] ?? status}</span>;
}
