// Folds the run's event stream into view state. Pure, so it can be unit-tested and replayed.
import type { UiStreamMessage } from "../../ipc/commands";
import type {
  ErrorBody,
  RunStartedPayload,
  StepKind,
  StepOutcome,
  TaskEvent,
  ToolCallPayload,
  ToolResultPayload,
  Usage,
} from "../../ipc/generated/contracts";

export type RunPhase = "idle" | "starting" | "running" | "completed" | "failed" | "cancelled";

export interface StepView {
  stepId: string;
  kind: StepKind;
  title: string;
  outcome: StepOutcome | null;
  durationMs: number | null;
  thinking: string[];
}

export interface ToolView {
  call: ToolCallPayload;
  result: ToolResultPayload | null;
}

export interface RunView {
  phase: RunPhase;
  taskId: string | null;
  lastSeq: number;
  /** Every event except `message.delta` (those are folded into `answer`). */
  timeline: TaskEvent[];
  deltaCount: number;
  meta: RunStartedPayload | null;
  steps: StepView[];
  tools: ToolView[];
  /** Text of the latest assistant message (a new `message_id` replaces the previous draft). */
  answer: string;
  answerMessageId: string | null;
  usage: Usage | null;
  /** Saved report of an analysis run (`run.completed.report_id`). */
  reportId: string | null;
  error: ErrorBody | null;
  cancelReason: string | null;
}

export type RunAction =
  | { type: "start" }
  | { type: "accepted"; taskId: string }
  | { type: "rejected"; error: ErrorBody }
  | { type: "message"; message: UiStreamMessage };

export const initialRunView: RunView = {
  phase: "idle",
  taskId: null,
  lastSeq: 0,
  timeline: [],
  deltaCount: 0,
  meta: null,
  steps: [],
  tools: [],
  answer: "",
  answerMessageId: null,
  usage: null,
  reportId: null,
  error: null,
  cancelReason: null,
};

export function isTerminal(phase: RunPhase): boolean {
  return phase === "completed" || phase === "failed" || phase === "cancelled";
}

export function runReducer(state: RunView, action: RunAction): RunView {
  switch (action.type) {
    case "start":
      return { ...initialRunView, phase: "starting" };
    case "accepted":
      // Events may already have arrived (and set the phase further than "running").
      return {
        ...state,
        taskId: action.taskId,
        phase: state.phase === "starting" ? "running" : state.phase,
      };
    case "rejected":
      return { ...state, phase: "failed", error: action.error };
    case "message":
      if (action.message.kind === "stream_error") {
        if (isTerminal(state.phase)) return state;
        return { ...state, phase: "failed", error: action.message.error };
      }
      return applyEvent(state, action.message.event);
  }
}

function applyEvent(state: RunView, event: TaskEvent): RunView {
  if (state.taskId !== null && event.task_id !== state.taskId) return state; // stale run
  if (event.seq <= state.lastSeq) return state; // duplicate after a reconnect

  const base: RunView = {
    ...state,
    taskId: state.taskId ?? event.task_id,
    lastSeq: event.seq,
    phase: state.phase === "starting" ? "running" : state.phase,
  };
  const payload = event.payload;
  if (payload.type === "message.delta") {
    const id = payload.message_id ?? null;
    const sameMessage = id === null || id === base.answerMessageId;
    return {
      ...base,
      answer: sameMessage ? base.answer + payload.text : payload.text,
      answerMessageId: id ?? base.answerMessageId,
      deltaCount: base.deltaCount + 1,
    };
  }

  const next: RunView = { ...base, timeline: [...base.timeline, event] };
  switch (payload.type) {
    case "run.started":
      return { ...next, meta: payload };
    case "step.started":
      return {
        ...next,
        steps: [
          ...next.steps,
          {
            stepId: payload.step_id,
            kind: payload.step_kind,
            title: payload.title,
            outcome: null,
            durationMs: null,
            thinking: [],
          },
        ],
      };
    case "step.completed":
      return {
        ...next,
        steps: next.steps.map((s) =>
          s.stepId === payload.step_id
            ? { ...s, outcome: payload.outcome, durationMs: payload.duration_ms }
            : s,
        ),
      };
    case "thinking.summary":
      return {
        ...next,
        steps: next.steps.map((s) =>
          s.stepId === payload.step_id ? { ...s, thinking: [...s.thinking, payload.text] } : s,
        ),
      };
    case "tool.call":
      return { ...next, tools: [...next.tools, { call: payload, result: null }] };
    case "tool.result":
      return {
        ...next,
        tools: next.tools.map((t) =>
          t.call.call_id === payload.call_id ? { ...t, result: payload } : t,
        ),
      };
    case "artifact.created":
    case "job.progress":
      return next;
    case "run.completed":
      return { ...next, phase: "completed", usage: payload.usage, reportId: payload.report_id };
    case "run.failed":
      return { ...next, phase: "failed", error: payload.error };
    case "run.cancelled":
      return { ...next, phase: "cancelled", cancelReason: payload.reason };
    default:
      // Compile-time exhaustiveness; at runtime an unknown event is kept in the timeline only.
      unhandledEvent(payload);
      return next;
  }
}

function unhandledEvent(_payload: never): void {}
