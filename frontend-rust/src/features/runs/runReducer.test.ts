import { describe, expect, it } from "vitest";

import type { UiStreamMessage } from "../../ipc/commands";
import type { TaskEvent } from "../../ipc/generated/contracts";
import { initialRunView, runReducer, type RunAction, type RunView } from "./runReducer";

const TASK = "task-1";
let ts = 0;

function event(seq: number, payload: TaskEvent["payload"], taskId = TASK): RunAction {
  const message: UiStreamMessage = {
    kind: "event",
    event: { task_id: taskId, seq, ts: new Date(Date.UTC(2026, 0, 1, 0, 0, ts++)).toISOString(), payload },
  };
  return { type: "message", message };
}

function fold(actions: RunAction[], from: RunView = initialRunView): RunView {
  return actions.reduce(runReducer, from);
}

const started = event(1, {
  type: "run.started",
  kind: "demo",
  ticker: "FPT",
  provider: "demo",
  model: null,
});

describe("runReducer", () => {
  it("folds a full demo run", () => {
    const view = fold([
      { type: "start" },
      started,
      { type: "accepted", taskId: TASK },
      event(2, { type: "step.started", step_id: "s1", step_kind: "tool", title: "Tra cứu" }),
      event(3, {
        type: "tool.call",
        call_id: "c1",
        step_id: "s1",
        tool_name: "get_company_profile",
        arguments: { ticker: "FPT" },
      }),
      event(4, {
        type: "tool.result",
        call_id: "c1",
        step_id: "s1",
        tool_name: "get_company_profile",
        outcome: "ok",
        duration_ms: 12,
        summary: "DEMO",
        error: null,
        sources: [{ kind: "computed", formula_id: "demo.noop", description: null, input_fact_ids: [] }],
      }),
      event(5, { type: "step.completed", step_id: "s1", outcome: "ok", duration_ms: 20 }),
      event(6, { type: "message.delta", text: "Xin ", message_id: null }),
      event(7, { type: "message.delta", text: "chào", message_id: null }),
      event(8, {
        type: "run.completed",
        report_id: null,
        usage: {
          input_tokens: 0,
          output_tokens: 0,
          cache_creation_input_tokens: 0,
          cache_read_input_tokens: 0,
        },
      }),
    ]);
    expect(view.phase).toBe("completed");
    expect(view.taskId).toBe(TASK);
    expect(view.lastSeq).toBe(8);
    expect(view.answer).toBe("Xin chào");
    expect(view.deltaCount).toBe(2);
    expect(view.timeline.map((e) => e.seq)).toEqual([1, 2, 3, 4, 5, 8]);
    expect(view.steps).toEqual([
      expect.objectContaining({ stepId: "s1", outcome: "ok", durationMs: 20 }),
    ]);
    expect(view.tools[0].result?.summary).toBe("DEMO");
  });

  it("ignores duplicates replayed after a reconnect", () => {
    const delta = event(2, { type: "message.delta", text: "a", message_id: null });
    const view = fold([{ type: "start" }, started, delta, delta, started]);
    expect(view.answer).toBe("a");
    expect(view.timeline).toHaveLength(1);
  });

  it("ignores events from another task once the task id is known", () => {
    const view = fold([
      { type: "start" },
      { type: "accepted", taskId: TASK },
      event(1, { type: "message.delta", text: "cũ", message_id: null }, "other-task"),
    ]);
    expect(view.answer).toBe("");
    expect(view.phase).toBe("running");
  });

  it("does not move a finished run back to running when accepted arrives late", () => {
    const view = fold([
      { type: "start" },
      started,
      event(2, { type: "run.cancelled", reason: "Người dùng huỷ" }),
      { type: "accepted", taskId: TASK },
    ]);
    expect(view.phase).toBe("cancelled");
    expect(view.cancelReason).toBe("Người dùng huỷ");
  });

  it("turns a stream error into a failed run, but not after a terminal event", () => {
    const streamError: RunAction = {
      type: "message",
      message: {
        kind: "stream_error",
        error: {
          code: "STREAM_INTERRUPTED",
          message: "Mất kết nối",
          detail: null,
          retryable: true,
        },
      },
    };
    expect(fold([{ type: "start" }, started, streamError]).error?.code).toBe("STREAM_INTERRUPTED");

    const done = fold([
      { type: "start" },
      started,
      event(2, { type: "run.cancelled", reason: "x" }),
      streamError,
    ]);
    expect(done.phase).toBe("cancelled");
    expect(done.error).toBeNull();
  });

  it("keeps only the latest assistant message and the saved report id", () => {
    const view = fold([
      { type: "start" },
      started,
      event(2, { type: "message.delta", text: "Nháp ", message_id: "m1" }),
      event(3, { type: "message.delta", text: "đầu", message_id: "m1" }),
      event(4, { type: "message.delta", text: "Bản ", message_id: "m2" }),
      event(5, { type: "message.delta", text: "sửa", message_id: "m2" }),
      event(6, {
        type: "run.completed",
        report_id: "rpt_0123456789abcdef",
        usage: {
          input_tokens: 10,
          output_tokens: 5,
          cache_creation_input_tokens: 0,
          cache_read_input_tokens: 0,
        },
      }),
    ]);
    expect(view.answer).toBe("Bản sửa");
    expect(view.answerMessageId).toBe("m2");
    expect(view.reportId).toBe("rpt_0123456789abcdef");
  });

  it("a new start resets the view", () => {
    const view = fold([{ type: "start" }, started, { type: "start" }]);
    expect(view).toEqual({ ...initialRunView, phase: "starting" });
  });
});
