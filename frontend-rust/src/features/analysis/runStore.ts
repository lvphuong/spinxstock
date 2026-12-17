// The current analysis run, kept outside the screen so it keeps streaming while the user looks
// at other screens.
import { create } from "zustand";

import { keys } from "../../ipc/api";
import { cancelRun, startRun, type UiStreamMessage } from "../../ipc/commands";
import { toErrorBody } from "../../ipc/errors";
import type { RunRequest } from "../../ipc/generated/contracts";
import { useNav } from "../../state/nav";
import { queryClient } from "../../state/queryClient";
import { initialRunView, runReducer, type RunAction, type RunView } from "../runs/runReducer";

interface AnalysisRunStore {
  run: RunView;
  request: RunRequest | null;
  cancelling: boolean;
  start: (request: RunRequest) => Promise<void>;
  cancel: () => Promise<void>;
  reset: () => void;
}

let generation = 0;

export const useAnalysisRun = create<AnalysisRunStore>()((set, get) => {
  function dispatch(action: RunAction) {
    const before = get().run;
    const after = runReducer(before, action);
    set({ run: after });
    if (before.phase !== "completed" && after.phase === "completed") {
      void queryClient.invalidateQueries({ queryKey: keys.allReports });
      void queryClient.invalidateQueries({ queryKey: keys.watchlist });
      if (after.reportId) useNav.setState({ reportId: after.reportId });
    }
  }

  return {
    run: initialRunView,
    request: null,
    cancelling: false,
    start: async (request) => {
      const current = ++generation;
      set({ request });
      useNav.setState({ reportId: null });
      dispatch({ type: "start" });
      const onMessage = (message: UiStreamMessage) => {
        if (generation === current) dispatch({ type: "message", message });
      };
      try {
        const taskId = await startRun(request, onMessage);
        if (generation === current) dispatch({ type: "accepted", taskId });
      } catch (error) {
        if (generation === current) dispatch({ type: "rejected", error: toErrorBody(error) });
      }
    },
    cancel: async () => {
      const taskId = get().run.taskId;
      if (!taskId) return;
      set({ cancelling: true });
      try {
        await cancelRun(taskId); // the stream then delivers run.cancelled
      } catch (error) {
        const body = toErrorBody(error);
        if (body.code !== "TASK_FINISHED") dispatch({ type: "rejected", error: body });
      } finally {
        set({ cancelling: false });
      }
    },
    reset: () => {
      generation++;
      set({ run: initialRunView, request: null });
    },
  };
});
