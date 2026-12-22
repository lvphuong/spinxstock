import { describe, expect, it } from "vitest";

import type { Portfolio, Transaction } from "../../ipc/generated/contracts";
import {
  buildInput,
  dividendAmount,
  emptyForm,
  exportFileName,
  monthGrid,
  parseQuantity,
  parseVnNumber,
  percentOf,
  rangeStart,
  signedMoney,
  stockDividendShares,
  suggestedCharges,
  toForm,
  toMillions,
  type TxForm,
} from "./portfolio";

const form = (patch: Partial<TxForm>): TxForm => ({ ...emptyForm("buy", "2026-03-02"), ...patch });

const portfolio: Portfolio = {
  id: "pf_0123456789abcdef",
  name: "DNSE",
  broker: "DNSE",
  track_cash: false,
  buy_fee_pct: "0.15",
  sell_fee_pct: "0.15",
  sell_tax_pct: "0.1",
  created_at: "2026-12-21T00:00:00Z",
};

describe("parseVnNumber", () => {
  it("reads dots as thousands and a comma as the decimal point", () => {
    expect(parseVnNumber("25.000")).toBe("25000");
    expect(parseVnNumber("1.234.567")).toBe("1234567");
    expect(parseVnNumber("25000")).toBe("25000");
    expect(parseVnNumber("25,5")).toBe("25.5");
    expect(parseVnNumber("1.234,50")).toBe("1234.5");
    expect(parseVnNumber("0.15")).toBe("0.15"); // not three digits after the dot: a decimal
    expect(parseVnNumber("0.100")).toBe("0.1"); // a group never starts with 0
    expect(parseVnNumber(" 37 500 ")).toBe("37500");
    expect(parseVnNumber("007")).toBe("7");
    expect(parseVnNumber("")).toBe("");
  });

  it("refuses what is not a number", () => {
    for (const text of ["abc", "1,2,3", "-5", "1e5", "25.000,5,1"]) {
      expect(parseVnNumber(text), text).toBeNull();
    }
  });

  it("takes whole shares only", () => {
    expect(parseQuantity("1.000")).toBe(1000);
    expect(parseQuantity("15")).toBe(15);
    expect(parseQuantity("1,5")).toBeNull();
    expect(parseQuantity("0")).toBeNull();
    expect(parseQuantity("")).toBeNull();
  });
});

describe("prefills", () => {
  it("rounds a percentage of the value half up to the đồng", () => {
    expect(percentOf(1000, "25000", "0.15")).toBe("37500");
    expect(percentOf(333, "10050", "0.15")).toBe("5020"); // 5 019,975
    expect(percentOf(1, "1", "50")).toBe("1"); // 0,5 → 1
    expect(percentOf(null, "25000", "0.15")).toBeNull();
    expect(percentOf(1000, "25000", null)).toBeNull();
  });

  it("suggests the fee and the sale tax from the portfolio's rates", () => {
    const buy = form({ quantity: "1.000", price: "25.000" });
    expect(suggestedCharges(portfolio, buy)).toEqual({ fee: "37500", tax: null });
    const sell = form({ kind: "sell", quantity: "600", price: "30.000" });
    expect(suggestedCharges(portfolio, sell)).toEqual({ fee: "27000", tax: "18000" });
    expect(suggestedCharges({ ...portfolio, sell_tax_pct: null }, sell).tax).toBeNull();
    expect(suggestedCharges(portfolio, form({ kind: "opening", quantity: "1", price: "1" }))).toEqual({
      fee: null,
      tax: null,
    });
  });

  it("helps with dividends", () => {
    expect(dividendAmount("1.800", 2000)).toBe("3600000");
    expect(dividendAmount("", 2000)).toBeNull();
    expect(stockDividendShares("100:15", 1000)).toBe(150);
    expect(stockDividendShares("3:1", 1000)).toBe(333); // fractions dropped
    expect(stockDividendShares("0:1", 1000)).toBeNull();
    expect(stockDividendShares("15%", 1000)).toBeNull();
  });
});

describe("buildInput", () => {
  it("sends only the fields the kind uses, as decimal strings", () => {
    const result = buildInput(
      form({ ticker: " hpg ", quantity: "1.000", price: "25.000", fee: "37.500", amount: "9", note: "  " }),
    );
    expect(result).toEqual({
      input: {
        kind: "buy",
        trade_date: "2026-03-02",
        ticker: "HPG",
        quantity: 1000,
        price: "25000",
        fee: "37500",
      },
    });
  });

  it("names what is missing or wrong in Vietnamese", () => {
    expect(buildInput(form({ ticker: "HPG" }))).toEqual({ error: "Cần nhập: Số lượng, Giá khớp (đ/cp)." });
    expect(buildInput(form({ ticker: "H!", quantity: "1", price: "1" }))).toEqual({
      error: "Mã CK “H!” không hợp lệ.",
    });
    expect(buildInput(form({ ticker: "HPG", quantity: "1,5", price: "1" }))).toEqual({
      error: "Số lượng phải là số nguyên dương.",
    });
    expect(buildInput({ ...emptyForm("deposit", ""), amount: "1" })).toEqual({ error: "Chưa có ngày." });
    const dividend = { ...emptyForm("dividend_cash", "2026-06-01"), ticker: "VCB", amount: "3.600.000", ex_date: "2026-05-10" };
    expect(buildInput(dividend)).toEqual({
      input: { kind: "dividend_cash", trade_date: "2026-06-01", ticker: "VCB", amount: "3600000", ex_date: "2026-05-10" },
    });
  });

  it("round-trips a stored transaction through the form", () => {
    const tx: Transaction = {
      id: "tx_0123456789abcdef",
      portfolio_id: portfolio.id,
      seq: 1,
      source: "manual",
      import_id: null,
      created_at: "2026-12-21T00:00:00Z",
      updated_at: "2026-12-21T00:00:00Z",
      kind: "sell",
      trade_date: "2026-03-02",
      ex_date: null,
      settle_date: null,
      ticker: "HPG",
      quantity: 1500,
      price: "30000.5",
      amount: null,
      fee: "27000",
      tax: "18000",
      note: "chốt lời",
    };
    const shown = toForm(tx);
    expect([shown.quantity, shown.price, shown.fee]).toEqual(["1.500", "30.000,5", "27.000"]);
    expect(buildInput(shown)).toEqual({
      input: {
        kind: "sell",
        trade_date: "2026-03-02",
        ticker: "HPG",
        quantity: 1500,
        price: "30000.5",
        fee: "27000",
        tax: "18000",
        note: "chốt lời",
      },
    });
  });
});

it("signs profits and losses", () => {
  expect(signedMoney("11973000")).toBe("+11.973.000");
  expect(signedMoney("-500")).toBe("-500");
  expect(signedMoney("0")).toBe("0");
  expect(signedMoney("-0.4")).toBe("0");
});

describe("exportFileName", () => {
  const day = new Date(2026, 11, 21);
  it("keeps Vietnamese names and dates the file", () => {
    expect(exportFileName("DNSE dài hạn", day)).toBe("DNSE dài hạn-2026-12-21.csv");
  });
  it("replaces what a file system would refuse", () => {
    expect(exportFileName('a/b\\c:"d"', day)).toBe("a-b-c-d-2026-12-21.csv");
    expect(exportFileName("  ..  ", day)).toBe("danh-muc-2026-12-21.csv");
  });
});

describe("rangeStart", () => {
  const today = new Date(2026, 11, 22);
  it("counts back from today, from the first of January, or not at all", () => {
    expect(rangeStart("all", today)).toBeUndefined();
    expect(rangeStart("ytd", today)).toBe("2026-01-01");
    expect(rangeStart("1y", today)).toBe("2025-12-22");
    expect(rangeStart("6m", today)).toBe("2026-06-22");
    expect(rangeStart("3m", today)).toBe("2026-09-22");
  });
  it("keeps the last day of a shorter month", () => {
    expect(rangeStart("3m", new Date(2026, 4, 31))).toBe("2026-02-28");
  });
});

describe("monthGrid", () => {
  it("lays months out by year and chains each year", () => {
    const rows = monthGrid([
      { month: "2025-12", return_pct: 2, partial: true },
      { month: "2026-01", return_pct: 10, partial: false },
      { month: "2026-02", return_pct: -10, partial: false },
      { month: "2026-03", return_pct: null, partial: true },
    ]);
    expect(rows.map((r) => r.year)).toEqual([2025, 2026]);
    expect(rows[0].months[11]).toEqual({ pct: 2, partial: true });
    expect(rows[0].months[0]).toBeNull();
    expect(rows[1].total).toEqual({ pct: -1, partial: true }); // 1.1 × 0.9 − 1
  });
});

describe("toMillions", () => {
  it("scales VND for charts and keeps gaps", () => {
    expect(toMillions("2420000")).toBe(2.42);
    expect(toMillions(null)).toBeNull();
  });
});
