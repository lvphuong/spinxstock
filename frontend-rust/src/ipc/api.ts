// Typed calls to the sidecar routes the UI uses, and their React Query hooks.
import { keepPreviousData, useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";

import { useSidecarStore, isBackendUsable } from "../features/system/sidecarStore";
import { apiRequest } from "./commands";
import type {
  CompanyProfile,
  DocumentDetail,
  DocumentIngestRequest,
  DocumentListItem,
  EditableSettings,
  FinancialsView,
  ForeignTradingDay,
  Health,
  MarketStatus,
  MetricSet,
  PriceBarEOD,
  Report,
  ReportScope,
  ReportShareStatus,
  ReportSummary,
  RunCreated,
  SettingsView,
  TeamPreferences,
  TeamQueued,
  TeamReportListing,
  TeamStatus,
  TeamSyncResult,
  WatchlistItem,
} from "./generated/contracts";

export const api = {
  health: () => apiRequest<Health>("GET", "/v1/health"),

  watchlist: (refresh = false) =>
    apiRequest<WatchlistItem[]>("GET", "/v1/watchlist", { query: { refresh } }),
  addToWatchlist: (ticker: string) => apiRequest<WatchlistItem>("PUT", `/v1/watchlist/${ticker}`),
  removeFromWatchlist: (ticker: string) => apiRequest<null>("DELETE", `/v1/watchlist/${ticker}`),

  documents: (ticker?: string) =>
    apiRequest<DocumentListItem[]>("GET", "/v1/documents", { query: { ticker } }),
  document: (id: string) => apiRequest<DocumentDetail>("GET", `/v1/documents/${id}`),
  ingest: (request: DocumentIngestRequest) =>
    apiRequest<RunCreated>("POST", "/v1/documents", { body: request }),
  deleteDocument: (id: string) => apiRequest<null>("DELETE", `/v1/documents/${id}`),
  rebuildIndex: (id: string) => apiRequest<RunCreated>("POST", `/v1/documents/${id}/index`),

  financials: (ticker: string, scope: ReportScope) =>
    apiRequest<FinancialsView>("GET", `/v1/financials/${ticker}`, { query: { scope } }),
  metrics: (ticker: string, scope: ReportScope) =>
    apiRequest<MetricSet>("GET", `/v1/analytics/${ticker}`, { query: { scope } }),

  marketStatus: () => apiRequest<MarketStatus>("GET", "/v1/market/status"),
  profile: (ticker: string, refresh = false) =>
    apiRequest<CompanyProfile>("GET", `/v1/market/${ticker}/profile`, { query: { refresh } }),
  prices: (ticker: string, start?: string, end?: string) =>
    apiRequest<PriceBarEOD[]>("GET", `/v1/market/${ticker}/prices`, { query: { start, end } }),
  foreign: (ticker: string, start?: string, end?: string) =>
    apiRequest<ForeignTradingDay[]>("GET", `/v1/market/${ticker}/foreign`, {
      query: { start, end },
    }),

  reports: (ticker?: string) =>
    apiRequest<ReportSummary[]>("GET", "/v1/reports", { query: { ticker } }),
  report: (id: string) => apiRequest<Report>("GET", `/v1/reports/${id}`),
  deleteReport: (id: string) => apiRequest<null>("DELETE", `/v1/reports/${id}`),

  settings: () => apiRequest<SettingsView>("GET", "/v1/settings"),
  saveSettings: (settings: EditableSettings) =>
    apiRequest<SettingsView>("PUT", "/v1/settings", { body: settings }),

  // team server (ADR 0011); sign-in and sign-out are Rust commands, see ipc/commands.ts
  teamStatus: () => apiRequest<TeamStatus>("GET", "/v1/team/status"),
  teamPreferences: (preferences: TeamPreferences) =>
    apiRequest<TeamStatus>("PUT", "/v1/team/preferences", { body: preferences }),
  teamSync: (ticker: string, force = false) =>
    apiRequest<TeamSyncResult>("POST", `/v1/team/sync/${ticker}`, { query: { force } }),
  teamBackfill: () => apiRequest<TeamQueued>("POST", "/v1/team/outbox/backfill"),
  teamRetry: () => apiRequest<TeamQueued>("POST", "/v1/team/outbox/retry"),
  fetchOriginal: (id: string) => apiRequest<DocumentDetail>("POST", `/v1/team/documents/${id}/fetch`),
  teamReports: (ticker?: string, q?: string) =>
    apiRequest<TeamReportListing>("GET", "/v1/team/reports", { query: { ticker, q } }),
  teamReport: (id: string) => apiRequest<Report>("GET", `/v1/team/reports/${id}`),
  reportShare: (id: string) => apiRequest<ReportShareStatus>("GET", `/v1/team/reports/${id}/share`),
  shareReport: (id: string) => apiRequest<ReportShareStatus>("POST", `/v1/team/reports/${id}/share`),
  withdrawReport: (id: string) =>
    apiRequest<ReportShareStatus>("DELETE", `/v1/team/reports/${id}/share`),
};

/** Query keys, so mutations can invalidate exactly what they change. */
export const keys = {
  health: ["health"] as const,
  watchlist: ["watchlist"] as const,
  documents: (ticker?: string) => ["documents", ticker ?? "*"] as const,
  allDocuments: ["documents"] as const,
  document: (id: string) => ["document", id] as const,
  financials: (ticker: string, scope: ReportScope) => ["financials", ticker, scope] as const,
  metrics: (ticker: string, scope: ReportScope) => ["metrics", ticker, scope] as const,
  marketStatus: ["market-status"] as const,
  profile: (ticker: string) => ["profile", ticker] as const,
  prices: (ticker: string, start: string) => ["prices", ticker, start] as const,
  foreign: (ticker: string, start: string) => ["foreign", ticker, start] as const,
  reports: (ticker?: string) => ["reports", ticker ?? "*"] as const,
  allReports: ["reports"] as const,
  report: (id: string) => ["report", id] as const,
  settings: ["settings"] as const,
  secrets: ["secrets"] as const,
  teamStatus: ["team-status"] as const,
  teamSync: (ticker: string) => ["team-sync", ticker] as const,
  teamReports: (ticker?: string, q?: string) => ["team-reports", ticker ?? "*", q ?? ""] as const,
  allTeamReports: ["team-reports"] as const,
  teamReport: (id: string) => ["team-report", id] as const,
  reportShare: (id: string) => ["report-share", id] as const,
};

/** Queries run only while the backend answers. */
export function useBackendReady(): boolean {
  return useSidecarStore((s) => isBackendUsable(s.status));
}

export function useWatchlist() {
  const ready = useBackendReady();
  return useQuery({ queryKey: keys.watchlist, queryFn: () => api.watchlist(), enabled: ready });
}

export function useDocuments(ticker?: string) {
  const ready = useBackendReady();
  return useQuery({
    queryKey: keys.documents(ticker),
    queryFn: () => api.documents(ticker),
    enabled: ready,
  });
}

export function useDocument(id: string | null) {
  const ready = useBackendReady();
  return useQuery({
    queryKey: keys.document(id ?? ""),
    queryFn: () => api.document(id ?? ""),
    enabled: ready && id !== null,
  });
}

export function useFinancials(ticker: string, scope: ReportScope) {
  const ready = useBackendReady();
  return useQuery({
    queryKey: keys.financials(ticker, scope),
    queryFn: () => api.financials(ticker, scope),
    enabled: ready,
  });
}

export function useMetrics(ticker: string, scope: ReportScope) {
  const ready = useBackendReady();
  return useQuery({
    queryKey: keys.metrics(ticker, scope),
    queryFn: () => api.metrics(ticker, scope),
    enabled: ready,
  });
}

export function useMarketStatus() {
  const ready = useBackendReady();
  return useQuery({ queryKey: keys.marketStatus, queryFn: api.marketStatus, enabled: ready });
}

export function useProfile(ticker: string, enabled = true) {
  const ready = useBackendReady();
  return useQuery({
    queryKey: keys.profile(ticker),
    queryFn: () => api.profile(ticker),
    enabled: ready && enabled,
    retry: false,
  });
}

export function usePrices(ticker: string, start: string, enabled = true) {
  const ready = useBackendReady();
  return useQuery({
    queryKey: keys.prices(ticker, start),
    queryFn: () => api.prices(ticker, start),
    enabled: ready && enabled,
    retry: false,
  });
}

export function useForeign(ticker: string, start: string, enabled = true) {
  const ready = useBackendReady();
  return useQuery({
    queryKey: keys.foreign(ticker, start),
    queryFn: () => api.foreign(ticker, start),
    enabled: ready && enabled,
    retry: false,
  });
}

export function useReports(ticker?: string) {
  const ready = useBackendReady();
  return useQuery({
    queryKey: keys.reports(ticker),
    queryFn: () => api.reports(ticker),
    enabled: ready,
  });
}

export function useReport(id: string | null) {
  const ready = useBackendReady();
  return useQuery({
    queryKey: keys.report(id ?? ""),
    queryFn: () => api.report(id ?? ""),
    enabled: ready && id !== null,
  });
}

export function useSettings() {
  const ready = useBackendReady();
  return useQuery({ queryKey: keys.settings, queryFn: api.settings, enabled: ready });
}

/** Team server session; state `off` when not signed in (nothing team-related is shown then). */
export function useTeamStatus() {
  const ready = useBackendReady();
  return useQuery({
    queryKey: keys.teamStatus,
    queryFn: api.teamStatus,
    enabled: ready,
    // the upload queue drains in the background: poll only while signed in
    refetchInterval: (query) => (query.state.data && query.state.data.state !== "off" ? 15_000 : false),
  });
}

/** True while signed in to a team server (whether or not it answers right now). */
export function useTeamSignedIn(): boolean {
  const status = useTeamStatus();
  return status.data !== undefined && status.data.state !== "off";
}

/** What members shared, or those with every word of `q` (only asked while signed in). */
export function useTeamReports(ticker: string | undefined, enabled: boolean, q?: string) {
  const ready = useBackendReady();
  return useQuery({
    queryKey: keys.teamReports(ticker, q),
    queryFn: () => api.teamReports(ticker, q),
    enabled: ready && enabled,
    placeholderData: keepPreviousData, // no flash of "loading" while typing
  });
}

export function useTeamReport(id: string | null) {
  const ready = useBackendReady();
  return useQuery({
    queryKey: keys.teamReport(id ?? ""),
    queryFn: () => api.teamReport(id ?? ""),
    enabled: ready && id !== null,
    retry: false,
  });
}

/** Where one of this machine's reports stands on the team server; polled while it is queued. */
export function useReportShare(id: string, enabled: boolean) {
  const ready = useBackendReady();
  return useQuery({
    queryKey: keys.reportShare(id),
    queryFn: () => api.reportShare(id),
    enabled: ready && enabled,
    refetchInterval: (query) => (query.state.data?.state === "queued" ? 2_000 : false),
  });
}

/** After an ingest/index task: everything derived from documents may have changed. */
export function invalidateDocumentData(client: QueryClient): void {
  for (const key of ["documents", "document", "financials", "metrics", "watchlist"]) {
    void client.invalidateQueries({ queryKey: [key] });
  }
}

export function useInvalidateDocumentData(): () => void {
  const client = useQueryClient();
  return () => invalidateDocumentData(client);
}

/** ISO date `days` before today (local), for price windows. */
export function daysAgo(days: number): string {
  const date = new Date();
  date.setDate(date.getDate() - days);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}
