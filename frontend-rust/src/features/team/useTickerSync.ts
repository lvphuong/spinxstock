// Opening a company while signed in asks the team server for that ticker's documents. The
// sidecar keeps a per-ticker TTL, so reopening the screen does not call the server again.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";

import { api, invalidateDocumentData, keys, useTeamSignedIn } from "../../ipc/api";

export function useTickerSync(ticker: string | null) {
  const signedIn = useTeamSignedIn();
  const client = useQueryClient();
  const sync = useQuery({
    queryKey: keys.teamSync(ticker ?? ""),
    queryFn: () => api.teamSync(ticker ?? ""),
    enabled: signedIn && ticker !== null,
    staleTime: 5 * 60_000,
    retry: false,
    refetchOnWindowFocus: false,
  });
  const result = sync.data;
  useEffect(() => {
    if (result && result.imported + result.updated > 0) invalidateDocumentData(client);
  }, [result, client]);
  return sync;
}
