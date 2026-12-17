// Ingest / index tasks followed in the background, so progress survives switching screens.
import { create } from "zustand";

import { api, invalidateDocumentData } from "../../ipc/api";
import { cancelRun, followRun, type UiStreamMessage } from "../../ipc/commands";
import { toErrorBody } from "../../ipc/errors";
import type { DocumentMeta, ErrorBody, TaskEvent } from "../../ipc/generated/contracts";
import { queryClient } from "../../state/queryClient";

export type JobPhase = "running" | "completed" | "failed" | "cancelled";

export interface JobView {
  taskId: string;
  kind: "ingest" | "index";
  label: string;
  phase: JobPhase;
  lastSeq: number;
  stage: string | null;
  current: number;
  total: number | null;
  message: string | null;
  result: string | null;
  error: ErrorBody | null;
  startedAt: number;
}

export const STAGE_LABEL: Record<string, string> = {
  queued: "Đang chờ",
  hashing: "Kiểm tra file",
  reading: "Đọc trang",
  saving: "Lưu số liệu",
  indexing: "Tạo chỉ mục",
  embedding: "Tạo vector",
};

/** Fold one task event into the job (pure, unit-tested). */
export function applyJobEvent(job: JobView, event: TaskEvent): JobView {
  if (event.task_id !== job.taskId || event.seq <= job.lastSeq) return job;
  const next = { ...job, lastSeq: event.seq };
  const p = event.payload;
  switch (p.type) {
    case "job.progress":
      return { ...next, stage: p.stage, current: p.current, total: p.total, message: p.message };
    case "artifact.created":
      return { ...next, result: p.title };
    case "run.completed":
      return { ...next, phase: "completed" };
    case "run.failed":
      return { ...next, phase: "failed", error: p.error };
    case "run.cancelled":
      return { ...next, phase: "cancelled", message: p.reason };
    default:
      return next;
  }
}

export function applyJobMessage(job: JobView, message: UiStreamMessage): JobView {
  if (message.kind === "stream_error") {
    return job.phase === "running" ? { ...job, phase: "failed", error: message.error } : job;
  }
  return applyJobEvent(job, message.event);
}

interface JobStore {
  jobs: JobView[];
  /** Errors from requests that never became a task (bad path, backend down). */
  startError: ErrorBody | null;
  ingest: (paths: string[], ticker: string | null, fullScan: boolean) => Promise<void>;
  rebuildIndex: (meta: DocumentMeta) => Promise<void>;
  cancel: (taskId: string) => Promise<void>;
  dismiss: (taskId: string) => void;
  clearFinished: () => void;
}

function fileName(path: string): string {
  return path.split(/[\\/]/).pop() ?? path;
}

export const useJobs = create<JobStore>()((set) => {
  function track(taskId: string, kind: JobView["kind"], label: string) {
    const job: JobView = {
      taskId,
      kind,
      label,
      phase: "running",
      lastSeq: 0,
      stage: null,
      current: 0,
      total: null,
      message: null,
      result: null,
      error: null,
      startedAt: Date.now(),
    };
    set((s) => ({ jobs: [job, ...s.jobs] }));
    const onMessage = (message: UiStreamMessage) => {
      let finished = false;
      set((s) => ({
        jobs: s.jobs.map((j) => {
          if (j.taskId !== taskId) return j;
          const updated = applyJobMessage(j, message);
          finished = j.phase === "running" && updated.phase !== "running";
          return updated;
        }),
      }));
      if (finished) invalidateDocumentData(queryClient);
    };
    followRun(taskId, onMessage).catch((error: unknown) =>
      onMessage({ kind: "stream_error", error: toErrorBody(error) }),
    );
  }

  return {
    jobs: [],
    startError: null,
    ingest: async (paths, ticker, fullScan) => {
      set({ startError: null });
      for (const path of paths) {
        try {
          const created = await api.ingest({ path, ticker, full_scan: fullScan });
          track(created.task_id, "ingest", fileName(path));
        } catch (error) {
          set({ startError: { ...toErrorBody(error), detail: `${fileName(path)}: ${toErrorBody(error).detail ?? ""}` } });
        }
      }
    },
    rebuildIndex: async (meta) => {
      set({ startError: null });
      try {
        const created = await api.rebuildIndex(meta.id);
        track(created.task_id, "index", meta.file_name);
      } catch (error) {
        set({ startError: toErrorBody(error) });
      }
    },
    cancel: async (taskId) => {
      try {
        await cancelRun(taskId);
      } catch (error) {
        const body = toErrorBody(error);
        if (body.code !== "TASK_FINISHED") set({ startError: body });
      }
    },
    dismiss: (taskId) => set((s) => ({ jobs: s.jobs.filter((j) => j.taskId !== taskId) })),
    clearFinished: () => set((s) => ({ jobs: s.jobs.filter((j) => j.phase === "running") })),
  };
});

export function runningJobCount(): number {
  return useJobs.getState().jobs.filter((j) => j.phase === "running").length;
}
