// Which portfolio and tab are open; kept while the user visits other screens, and set from the
// company screen's position card.
import { create } from "zustand";

import { useNav } from "../../state/nav";

export type PortfolioTab = "holdings" | "transactions" | "performance" | "fundamentals";

export const usePortfolioUi = create<{
  selected: string | null;
  tab: PortfolioTab;
  select: (id: string | null) => void;
  setTab: (tab: PortfolioTab) => void;
}>()((set) => ({
  selected: null,
  tab: "holdings",
  select: (selected) => set({ selected }),
  setTab: (tab) => set({ tab }),
}));

/** Open a portfolio's holdings from elsewhere in the app. */
export function openPortfolio(id: string): void {
  usePortfolioUi.setState({ selected: id, tab: "holdings" });
  useNav.getState().go("portfolio");
}
