import { QueryClient } from "@tanstack/react-query";

/** One client for the app, importable outside React (job store invalidates after a task). */
export const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 60_000,
      refetchOnWindowFocus: false,
      retry: (failureCount, error) => {
        const body = (error as { body?: { retryable?: boolean } }).body;
        return failureCount < 2 && body?.retryable === true;
      },
    },
  },
});
