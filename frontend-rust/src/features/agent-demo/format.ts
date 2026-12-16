import type {
  ApiSource,
  ComputedSource,
  DocumentSource,
  EventPayloadType,
  TaskEvent,
} from "./types";

type SourceRef = DocumentSource | ApiSource | ComputedSource;

/** Citation text for a source, following the rule: file + period + page/table, or API/tool. */
export function formatSource(source: SourceRef): string {
  switch (source.kind) {
    case "document": {
      const parts = [source.file_name];
      if (source.period) parts.push(source.period);
      parts.push(`tr. ${source.page}`);
      if (source.table_id) parts.push(`bảng ${source.table_id}`);
      if (source.cell) parts.push(source.cell);
      return parts.join(", ");
    }
    case "api":
      return [
        `API ${source.provider}/${source.dataset}`,
        source.upstream && `nguồn ${source.upstream}`,
        `lấy lúc ${formatTime(source.fetched_at)}`,
      ]
        .filter(Boolean)
        .join(", ");
    case "computed":
      return `Tính toán ${source.formula_id}${source.description ? ` (${source.description})` : ""}`;
  }
}

export function formatTime(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  const pad = (n: number, width = 2) => String(n).padStart(width, "0");
  return `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}.${pad(date.getMilliseconds(), 3)}`;
}

export function formatDuration(ms: number): string {
  return ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} s`;
}

export const EVENT_LABEL: Record<EventPayloadType, string> = {
  "run.started": "Bắt đầu",
  "step.started": "Bước",
  "step.completed": "Xong bước",
  "thinking.summary": "Suy luận",
  "tool.call": "Gọi tool",
  "tool.result": "Kết quả tool",
  "message.delta": "Trả lời",
  "artifact.created": "Artifact",
  "job.progress": "Tiến độ",
  "run.completed": "Hoàn tất",
  "run.failed": "Thất bại",
  "run.cancelled": "Đã huỷ",
};

/** One-line description of an event for the timeline. */
export function describeEvent(event: TaskEvent): string {
  const p = event.payload;
  switch (p.type) {
    case "run.started":
      return [p.kind, p.ticker, p.provider && `provider ${p.provider}`, p.model]
        .filter(Boolean)
        .join(" · ");
    case "step.started":
      return `${p.title} (${p.step_kind})`;
    case "step.completed":
      return `${p.outcome === "ok" ? "OK" : "Lỗi"} · ${formatDuration(p.duration_ms)}`;
    case "thinking.summary":
      return p.text;
    case "tool.call":
      return `${p.tool_name}(${JSON.stringify(p.arguments)})`;
    case "tool.result":
      return `${p.tool_name}: ${p.outcome === "ok" ? p.summary : (p.error?.message ?? p.summary)} · ${formatDuration(p.duration_ms)}`;
    case "message.delta":
      return p.text;
    case "artifact.created":
      return `${p.artifact_kind}: ${p.title}`;
    case "job.progress":
      return `${p.stage} ${p.current}${p.total != null ? `/${p.total}` : ""}${p.message ? ` · ${p.message}` : ""}`;
    case "run.completed":
      return `token vào ${p.usage.input_tokens}, ra ${p.usage.output_tokens}`;
    case "run.failed":
      return `${p.error.code}: ${p.error.message}`;
    case "run.cancelled":
      return p.reason;
  }
}
