import { create } from "zustand";

import { getSidecarStatus, onSidecarStatus, restartSidecar } from "../../ipc/commands";
import { toErrorBody } from "../../ipc/errors";
import type { ErrorBody, SidecarStatus } from "../../ipc/generated/contracts";

interface SidecarStore {
  status: SidecarStatus | null;
  /** Error from the last command (not the sidecar's own `last_error`). */
  commandError: ErrorBody | null;
  restarting: boolean;
  /** Subscribe to status events and load the current status. Returns the unsubscribe function. */
  connect: () => () => void;
  restart: () => Promise<void>;
}

export const useSidecarStore = create<SidecarStore>()((set) => ({
  status: null,
  commandError: null,
  restarting: false,

  connect: () => {
    let disposed = false;
    let unlisten: (() => void) | null = null;
    let sawEvent = false;

    // Listen first so no transition is lost; a pushed event is always newer than the fetch.
    void onSidecarStatus((status) => {
      sawEvent = true;
      set({ status });
    }).then((fn) => {
      if (disposed) fn();
      else unlisten = fn;
    });

    getSidecarStatus()
      .then((status) => {
        if (!disposed && !sawEvent) set({ status });
      })
      .catch((error: unknown) => {
        if (!disposed) set({ commandError: toErrorBody(error) });
      });

    return () => {
      disposed = true;
      unlisten?.();
    };
  },

  restart: async () => {
    set({ restarting: true, commandError: null });
    try {
      const status = await restartSidecar();
      set({ status });
    } catch (error) {
      set({ commandError: toErrorBody(error) });
    } finally {
      set({ restarting: false });
    }
  },
}));

export function isBackendUsable(status: SidecarStatus | null): boolean {
  return status?.state === "ready" || status?.state === "degraded";
}
