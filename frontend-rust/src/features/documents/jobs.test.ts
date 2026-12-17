import { describe, expect, it, vi } from "vitest";

vi.mock("../../ipc/commands", () => ({ cancelRun: vi.fn(), followRun: vi.fn() }));
vi.mock("../../ipc/api", () => ({ api: {}, invalidateDocumentData: vi.fn() }));

import type { TaskEvent } from "../../ipc/generated/contracts";
import { applyJobEvent, applyJobMessage, type JobView } from "./jobs";

const TASK = "0".repeat(32);

const job: JobView = {
  taskId: TASK,
  kind: "ingest",
  label: "HPG_2025.pdf",
  phase: "running",
  lastSeq: 0,
  stage: null,
  current: 0,
  total: null,
  message: null,
  result: null,
  error: null,
  startedAt: 0,
};

function event(seq: number, payload: unknown, taskId = TASK): TaskEvent {
  return { task_id: taskId, seq, ts: "2026-12-17T00:00:00Z", payload } as TaskEvent;
}

describe("job events", () => {
  it("tracks progress, the artifact and completion", () => {
    let view = applyJobEvent(job, event(1, { type: "job.progress", stage: "reading", current: 3, total: 40, message: "Trang 3" }));
    expect(view).toMatchObject({ stage: "reading", current: 3, total: 40, message: "Trang 3", lastSeq: 1 });
    view = applyJobEvent(view, event(2, { type: "artifact.created", artifact_id: "x", kind: "document", title: "HPG Q3/2025" }));
    view = applyJobEvent(view, event(3, { type: "run.completed", report_id: null, usage: null }));
    expect(view.result).toBe("HPG Q3/2025");
    expect(view.phase).toBe("completed");
  });

  it("ignores replayed and foreign events", () => {
    const progressed = applyJobEvent(job, event(2, { type: "job.progress", stage: "saving", current: 1, total: 1, message: null }));
    expect(applyJobEvent(progressed, event(1, { type: "run.completed", report_id: null, usage: null }))).toBe(progressed);
    expect(applyJobEvent(job, event(5, { type: "run.completed", report_id: null, usage: null }, "f".repeat(32)))).toBe(job);
  });

  it("fails on a stream error only while running", () => {
    const error = { code: "STREAM_INTERRUPTED", message: "Mất kết nối", detail: null, retryable: true } as const;
    const failed = applyJobMessage(job, { kind: "stream_error", error });
    expect(failed.phase).toBe("failed");
    const done = { ...job, phase: "completed" as const };
    expect(applyJobMessage(done, { kind: "stream_error", error })).toBe(done);
  });
});
