// "Danh mục": the local portfolio ledger (ADR 0012). Positions, cost and profit are replayed
// from the transactions on this machine; prices come from the same market flow as the
// watchlist. Nothing here is sent to the team server or to an AI model.
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";

import { ErrorAlert, Loading, Notice, Tabs } from "../../components/common";
import { api, keys, useBackendReady, useMarketStatus, usePortfolio, usePortfolios } from "../../ipc/api";
import type { Portfolio, PortfolioInput, PortfolioTotals } from "../../ipc/generated/contracts";
import { formatChangePct, formatDate, formatMoney, MISSING } from "../../lib/format";
import { HoldingsTab } from "./HoldingsTab";
import { PortfolioForm } from "./PortfolioForm";
import { FundamentalsTab } from "./FundamentalsTab";
import { PerformanceTab } from "./PerformanceTab";
import { plClass } from "./portfolio";
import { TransactionsTab } from "./TransactionsTab";
import { usePortfolioUi } from "./uiStore";

const signedShort = (value: string) => {
  const text = formatMoney(value);
  return Number(value) > 0 ? `+${text}` : text;
};

function Tile({ label, children, sub, className }: { label: string; children: ReactNode; sub?: ReactNode; className?: string }) {
  return (
    <div className="tile">
      <div className="tile__label">{label}</div>
      <div className={`tile__value ${className ?? ""}`}>{children}</div>
      <div className="tile__sub">{sub ?? " "}</div>
    </div>
  );
}

const missing = <span className="missing">{MISSING}</span>;

function Totals({ portfolio, totals }: { portfolio: Portfolio; totals: PortfolioTotals }) {
  const receivable = Number(totals.dividend_receivable) > 0;
  const priceSub = totals.partial
    ? `thiếu giá ${totals.missing_prices.length} mã`
    : totals.price_date
      ? `giá đóng cửa ${formatDate(totals.price_date)}`
      : undefined;
  return (
    <div className="tiles" aria-label="Tổng quan danh mục">
      {portfolio.track_cash && (
        <Tile label="Tài sản ròng (NAV)" sub={priceSub}>
          {totals.nav === null ? missing : formatMoney(totals.nav)}
        </Tile>
      )}
      <Tile label="Giá trị cổ phiếu" sub={priceSub}>
        {totals.market_value === null ? missing : formatMoney(totals.market_value)}
      </Tile>
      {portfolio.track_cash && totals.cash !== null && (
        <Tile
          label="Tiền mặt"
          className={Number(totals.cash) < 0 ? "down" : ""}
          sub={totals.net_deposits !== null ? `nộp ròng ${formatMoney(totals.net_deposits)}` : undefined}
        >
          {formatMoney(totals.cash)}
        </Tile>
      )}
      <Tile label="Giá vốn" sub={`${totals.holding_count} mã đang nắm`}>
        {formatMoney(totals.cost_value)}
      </Tile>
      <Tile
        label="Lãi/lỗ chưa thực hiện"
        className={plClass(totals.unrealized_pl)}
        sub={formatChangePct(totals.unrealized_pct) ?? undefined}
      >
        {totals.unrealized_pl === null ? missing : signedShort(totals.unrealized_pl)}
      </Tile>
      <Tile label="Lãi/lỗ đã thực hiện" className={plClass(totals.realized_pl)}>
        {signedShort(totals.realized_pl)}
      </Tile>
      <Tile
        label="Cổ tức tiền"
        sub={receivable ? `chờ nhận ${formatMoney(totals.dividend_receivable)}` : "sau thuế"}
      >
        {formatMoney(totals.dividend_income)}
      </Tile>
      <Tile label="Tổng lãi/lỗ" className={plClass(totals.total_pl)} sub="gồm cổ tức, lãi tiền gửi, trừ phí khác">
        {totals.total_pl === null ? missing : signedShort(totals.total_pl)}
      </Tile>
      <Tile
        label="Phí giao dịch"
        sub={`thuế ${formatMoney(totals.taxes)} · phí khác ${formatMoney(totals.other_fees)}`}
      >
        {formatMoney(totals.trading_fees)}
      </Tile>
    </div>
  );
}

function DeletePortfolio({ portfolio, onDeleted }: { portfolio: Portfolio; onDeleted: () => void }) {
  const client = useQueryClient();
  const [confirming, setConfirming] = useState(false);
  const remove = useMutation({
    mutationFn: () => api.deletePortfolio(portfolio.id),
    onSuccess: () => {
      client.removeQueries({ queryKey: keys.portfolio(portfolio.id) });
      client.removeQueries({ queryKey: keys.allTransactions(portfolio.id) });
      void client.invalidateQueries({ queryKey: keys.portfolios });
      onDeleted();
    },
  });
  return (
    <span className="form-card__danger">
      {confirming ? (
        <>
          <span>Xoá “{portfolio.name}” cùng toàn bộ sổ giao dịch? Không khôi phục được.</span>
          <button
            type="button"
            className="button button--danger"
            onClick={() => remove.mutate()}
            disabled={remove.isPending}
          >
            {remove.isPending ? "Đang xoá…" : "Xác nhận xoá"}
          </button>
          <button type="button" className="button" onClick={() => setConfirming(false)} disabled={remove.isPending}>
            Không xoá
          </button>
        </>
      ) : (
        <button type="button" className="button button--ghost" onClick={() => setConfirming(true)}>
          Xoá danh mục…
        </button>
      )}
      <ErrorAlert error={remove.error} title="Không xoá được danh mục" />
    </span>
  );
}

export function PortfolioScreen() {
  const ready = useBackendReady();
  const client = useQueryClient();
  const portfolios = usePortfolios();
  const market = useMarketStatus();
  // no DNSE key and no team server sharing market data: nothing to refresh from
  const marketOff = market.data !== undefined && !market.data.configured && !market.data.team;
  const { selected, select, tab, setTab } = usePortfolioUi();
  const [mode, setMode] = useState<"view" | "create" | "edit">("view");

  const list = portfolios.data ?? [];
  const current = list.find((p) => p.id === selected) ?? list[0] ?? null;
  const view = usePortfolio(current?.id ?? null);

  const createPortfolio = useMutation({
    mutationFn: (input: PortfolioInput) => api.createPortfolio(input),
    onSuccess: (portfolio) => {
      // listed at once (no flash of the empty-state form), then confirmed by a refetch
      client.setQueryData<Portfolio[]>(keys.portfolios, (old) => [...(old ?? []), portfolio]);
      select(portfolio.id);
      setTab("transactions");
      setMode("view");
      void client.invalidateQueries({ queryKey: keys.portfolios });
    },
  });
  const updatePortfolio = useMutation({
    mutationFn: ({ id, input }: { id: string; input: PortfolioInput }) => api.updatePortfolio(id, input),
    onSuccess: (portfolio) => {
      setMode("view");
      void client.invalidateQueries({ queryKey: keys.portfolios });
      void client.invalidateQueries({ queryKey: keys.portfolio(portfolio.id) });
    },
  });
  const refresh = useMutation({
    mutationFn: (id: string) => api.portfolio(id, true),
    onSuccess: (data) => {
      client.setQueryData(keys.portfolio(data.portfolio.id), data);
      // newer closes: the performance and the position cards change too
      void client.invalidateQueries({ queryKey: keys.allPerformance(data.portfolio.id) });
      void client.invalidateQueries({ queryKey: keys.allPositions });
    },
  });

  if (!ready || portfolios.isPending) {
    return (
      <section className="panel">
        <ErrorAlert error={portfolios.error} title="Không tải được danh mục" />
        <Loading />
      </section>
    );
  }

  const creating = mode === "create" || list.length === 0;
  const data = view.data && view.data.portfolio.id === current?.id ? view.data : undefined;
  const totals = data?.totals;

  return (
    <section className="panel panel--wide">
      <header className="panel__header panel__header--spread">
        <div className="inline-form">
          {list.length > 0 && (
            <label className="field">
              <span>Danh mục</span>
              <select
                value={current?.id ?? ""}
                onChange={(e) => {
                  select(e.target.value);
                  setMode("view");
                  refresh.reset();
                }}
              >
                {list.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                  </option>
                ))}
              </select>
            </label>
          )}
          {list.length > 0 && (
            <>
              <button type="button" className="button" onClick={() => setMode(mode === "create" ? "view" : "create")}>
                Danh mục mới
              </button>
              <button type="button" className="button" onClick={() => setMode(mode === "edit" ? "view" : "edit")}>
                Thiết lập
              </button>
            </>
          )}
        </div>
        {current && (
          <div className="inline-form">
            {totals?.price_date && <span className="hint">Giá đóng cửa ngày {formatDate(totals.price_date)}</span>}
            <button
              type="button"
              className="button"
              onClick={() => refresh.mutate(current.id)}
              disabled={refresh.isPending || marketOff || !data || data.holdings.length === 0}
              title={marketOff ? "Cần API key DNSE" : "Lấy giá đóng cửa mới nhất cho các mã đang nắm"}
            >
              {refresh.isPending ? "Đang cập nhật…" : "Cập nhật giá"}
            </button>
          </div>
        )}
      </header>

      <p className="hint">
        Danh mục chỉ lưu trên máy này. Khi đăng nhập máy chủ nhóm, app chỉ hỏi giá theo mã, không gửi số lượng, giá
        vốn hay giao dịch.
      </p>
      {market.data && !market.data.configured && market.data.team && <Notice>{market.data.message}</Notice>}
      {marketOff && (
        <Notice tone="warn">
          Chưa có API key DNSE nên chưa lấy được giá: giá trị và lãi/lỗ chưa thực hiện sẽ là “{MISSING}”. Nhập key ở
          mục <strong>Cài đặt</strong>.
        </Notice>
      )}
      <ErrorAlert error={portfolios.error} title="Không tải được danh mục" />
      <ErrorAlert error={refresh.error} title="Không cập nhật được giá" />

      {creating && (
        <PortfolioForm
          title={list.length === 0 ? "Tạo danh mục đầu tiên" : "Danh mục mới"}
          submitLabel="Tạo danh mục"
          pending={createPortfolio.isPending}
          onSubmit={(input) => createPortfolio.mutate(input)}
          onCancel={list.length > 0 ? () => setMode("view") : undefined}
        />
      )}
      <ErrorAlert error={createPortfolio.error} title="Không tạo được danh mục" />
      {mode === "edit" && current && (
        <PortfolioForm
          key={current.id}
          initial={current}
          title={`Thiết lập “${current.name}”`}
          submitLabel="Lưu thiết lập"
          pending={updatePortfolio.isPending}
          onSubmit={(input) => updatePortfolio.mutate({ id: current.id, input })}
          onCancel={() => setMode("view")}
        >
          <DeletePortfolio
            portfolio={current}
            onDeleted={() => {
              select(null);
              setMode("view");
            }}
          />
        </PortfolioForm>
      )}
      <ErrorAlert error={updatePortfolio.error} title="Không lưu được thiết lập" />

      {current && (
        <>
          <ErrorAlert error={view.error} title="Không tính được danh mục" />
          {!data ? (
            view.isPending && <Loading />
          ) : (
            <>
              {data.notes.length > 0 && (
                <Notice tone="warn">
                  <ul>
                    {data.notes.map((note) => (
                      <li key={note}>{note}</li>
                    ))}
                  </ul>
                </Notice>
              )}
              {data.totals.partial && (
                <Notice tone="warn">
                  Chưa có giá của {data.totals.missing_prices.join(", ")}: tổng giá trị, lãi/lỗ chưa thực hiện và tỷ
                  trọng chưa tính được (không tính các mã này bằng 0).
                  {!marketOff && " Bấm “Cập nhật giá”."}
                </Notice>
              )}
              <Totals portfolio={data.portfolio} totals={data.totals} />
              <Tabs
                tabs={[
                  { id: "holdings", label: "Nắm giữ", badge: data.totals.holding_count },
                  { id: "transactions", label: "Giao dịch", badge: data.transaction_count },
                  { id: "performance", label: "Hiệu suất" },
                  { id: "fundamentals", label: "Cơ bản" },
                ]}
                value={tab}
                onChange={setTab}
              />
              {tab === "holdings" && <HoldingsTab view={data} />}
              {tab === "transactions" && <TransactionsTab key={data.portfolio.id} view={data} />}
              {tab === "performance" && (
                <PerformanceTab key={data.portfolio.id} portfolio={data.portfolio} marketOff={marketOff} />
              )}
              {tab === "fundamentals" && <FundamentalsTab view={data} />}
            </>
          )}
        </>
      )}
    </section>
  );
}
