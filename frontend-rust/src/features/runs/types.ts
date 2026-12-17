export type {
  ApiSource,
  ComputedSource,
  DocumentSource,
  TaskEvent,
} from "../../ipc/generated/contracts";

import type { TaskEvent } from "../../ipc/generated/contracts";

export type EventPayload = TaskEvent["payload"];
export type EventPayloadType = EventPayload["type"];
