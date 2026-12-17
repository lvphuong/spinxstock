// Which screen is shown, and the citation drawer. No router: a desktop app with five screens.
import { create } from "zustand";

import type { SourceRef } from "../lib/sources";

export type Screen = "watchlist" | "company" | "documents" | "analysis" | "settings";
export type CompanyTab = "overview" | "statements" | "metrics" | "documents" | "reports";

interface NavStore {
  screen: Screen;
  /** Ticker of the company screen (and default for analysis / documents filters). */
  ticker: string | null;
  companyTab: CompanyTab;
  /** Report opened on the analysis screen. */
  reportId: string | null;
  go: (screen: Screen) => void;
  openCompany: (ticker: string, tab?: CompanyTab) => void;
  setCompanyTab: (tab: CompanyTab) => void;
  openReport: (reportId: string | null, ticker?: string | null) => void;
}

export const useNav = create<NavStore>()((set) => ({
  screen: "watchlist",
  ticker: null,
  companyTab: "overview",
  reportId: null,
  go: (screen) => set({ screen }),
  openCompany: (ticker, tab = "overview") => set({ screen: "company", ticker, companyTab: tab }),
  setCompanyTab: (companyTab) => set({ companyTab }),
  openReport: (reportId, ticker) =>
    set((s) => ({ screen: "analysis", reportId, ticker: ticker ?? s.ticker })),
}));

export interface CitationRequest {
  title: string;
  /** The value as displayed, repeated at the top of the drawer. */
  value?: string | null;
  sources: SourceRef[];
  notes?: string[];
}

interface CitationStore {
  current: CitationRequest | null;
  show: (request: CitationRequest) => void;
  close: () => void;
}

export const useCitation = create<CitationStore>()((set) => ({
  current: null,
  show: (current) => set({ current }),
  close: () => set({ current: null }),
}));
