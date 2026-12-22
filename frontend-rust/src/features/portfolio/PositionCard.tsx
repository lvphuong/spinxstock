// "Vị thế của bạn" on the company screen: what each portfolio on this machine holds of the
// ticker, valued at the latest stored close. Shown only when some portfolio holds it.
import { useTickerPositions } from "../../ipc/api";
import { formatDecimal } from "../../lib/decimal";
import { formatChangePct, formatDate, formatPrice } from "../../lib/format";
import { plClass, signedMoney } from "./portfolio";
import { openPortfolio } from "./uiStore";

const money = (value: string) => formatDecimal(value, 0) ?? value;

export function PositionCard({ ticker }: { ticker: string }) {
  const positions = useTickerPositions(ticker);
  const list = positions.data ?? [];
  if (list.length === 0) return null;
  const priceDate = list.find((p) => p.price_date)?.price_date;
  return (
    <section className="card card--flush" aria-label="Vị thế của bạn">
      <header className="card__head">
        <h2 className="section-title">Vị thế của bạn</h2>
        <span className="hint">
          Chỉ lưu trên máy này{priceDate ? ` · giá đóng cửa ${formatDate(priceDate)}` : ""}
        </span>
      </header>
      <div className="table-wrap">
        <table className="table table--compact">
          <thead>
            <tr>
              <th>Danh mục</th>
              <th className="num">Số lượng</th>
              <th className="num">Giá vốn BQ</th>
              <th className="num">Giá trị</th>
              <th className="num">Lãi/lỗ</th>
              <th className="num">%</th>
              <th className="num">Đã thực hiện</th>
              <th className="num">Cổ tức</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {list.map((p) => (
              <tr key={p.portfolio_id}>
                <th scope="row">{p.portfolio_name}</th>
                <td className="num">
                  {money(String(p.quantity))}
                  {(p.pending_quantity ?? 0) > 0 && (
                    <div className="row-note">chờ về {money(String(p.pending_quantity))}</div>
                  )}
                </td>
                <td className="num">{formatPrice(p.avg_cost)}</td>
                <td className="num">{p.market_value == null ? <span className="muted">—</span> : money(p.market_value)}</td>
                <td className={`num ${plClass(p.unrealized_pl)}`}>
                  {p.unrealized_pl == null ? <span className="muted">—</span> : signedMoney(p.unrealized_pl)}
                </td>
                <td className={`num ${plClass(p.unrealized_pct)}`}>
                  {formatChangePct(p.unrealized_pct) ?? <span className="muted">—</span>}
                </td>
                <td className={`num ${plClass(p.realized_pl)}`}>{signedMoney(p.realized_pl)}</td>
                <td className="num">{money(p.dividend_income)}</td>
                <td className="actions">
                  <button
                    type="button"
                    className="button button--small button--ghost"
                    onClick={() => openPortfolio(p.portfolio_id)}
                  >
                    Mở danh mục
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
