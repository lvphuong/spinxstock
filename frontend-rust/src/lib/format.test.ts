import { describe, expect, it } from "vitest";

import { formatDecimal, integerDigits, parseDecimal, toNumber } from "./decimal";
import {
  formatCell,
  formatChangePct,
  formatDate,
  formatInScale,
  formatMoney,
  formatValue,
  periodLabel,
  periodOrder,
  sourceLabel,
} from "./format";
import { citedIds, citationIdFromHref, linkCitations } from "./citations";

describe("decimal", () => {
  it("parses and rejects", () => {
    expect(parseDecimal("-12.50")).toEqual({ negative: true, digits: BigInt(1250), scale: 2 });
    expect(parseDecimal("1e9")).toBeNull();
    expect(parseDecimal("")).toBeNull();
  });

  it("rounds half away from zero, like the backend's ROUND_HALF_UP", () => {
    expect(formatDecimal("2.345", 2)).toBe("2,35");
    expect(formatDecimal("-2.345", 2)).toBe("-2,35");
    expect(formatDecimal("2.344", 2)).toBe("2,34");
    expect(formatDecimal("0.004", 2)).toBe("0,00");
    expect(formatDecimal("-0.004", 2)).toBe("0,00");
  });

  it("keeps precision beyond 2^53", () => {
    // 9_007_199_254_740_993 is not representable as a double
    expect(formatDecimal("9007199254740993", 0)).toBe("9.007.199.254.740.993");
    expect(formatDecimal("123456789012345678.95", 1)).toBe("123.456.789.012.345.679,0");
  });

  it("shifts by powers of ten", () => {
    expect(formatDecimal("156116300000000", 1, 9)).toBe("156.116,3");
    expect(formatDecimal("0.1834", 2, -2)).toBe("18,34");
  });

  it("counts integer digits", () => {
    expect(integerDigits("138855123456789")).toBe(15);
    expect(integerDigits("-0.5")).toBe(0);
    expect(integerDigits("0")).toBe(0);
    expect(integerDigits("999999999.99")).toBe(9);
  });

  it("converts to float only for charts", () => {
    expect(toNumber("12.5")).toBe(12.5);
    expect(toNumber(null)).toBeNull();
    expect(toNumber("abc")).toBeNull();
  });
});

describe("formatMoney mirrors agent/numbers.py format_money", () => {
  it.each([
    ["138855123456789", "138.855 tỷ đồng"],
    ["5432123456789", "5.432,1 tỷ đồng"],
    ["50000000000", "50,00 tỷ đồng"],
    ["12345678", "12,3 triệu đồng"],
    ["-2500000000000", "-2.500,0 tỷ đồng"],
    ["950000", "950.000 đồng"],
  ])("%s → %s", (value, text) => {
    expect(formatMoney(value)).toBe(text);
  });
});

describe("formatValue / formatCell", () => {
  it("formats each unit", () => {
    expect(formatValue("0.1834", "ratio")).toBe("18,34%");
    expect(formatValue("12.5", "percent")).toBe("12,50%");
    expect(formatValue("8.237", "times")).toBe("8,24 lần");
    expect(formatValue("45.25", "days")).toBe("45,3 ngày");
    expect(formatValue("27500", "VND/share")).toBe("27.500 đồng/cp");
    expect(formatValue("6396250200", "shares")).toBe("6.396.250.200 cp");
    expect(formatValue(null, "VND")).toBeNull();
  });

  it("puts money in the table's scale and leaves other units alone", () => {
    expect(formatInScale("156116312345678", "ty")).toBe("156.116,3");
    expect(formatInScale("156116312345678", "trieu")).toBe("156.116.312,3");
    expect(formatCell("0.1834", "ratio", "ty")).toBe("18,34%");
    expect(formatCell(null, "VND", "ty")).toBeNull();
  });

  it("signs percentage changes", () => {
    expect(formatChangePct(1.254)).toBe("+1,25%");
    expect(formatChangePct(-0.4)).toBe("-0,40%");
    expect(formatChangePct(0)).toBe("0,00%");
    expect(formatChangePct(null)).toBeNull();
  });
});

describe("periods", () => {
  it("labels periods in Vietnamese", () => {
    expect(periodLabel("2025Q3")).toBe("Q3/2025");
    expect(periodLabel("2025FY")).toBe("Năm 2025");
    expect(periodLabel("2025H1")).toBe("6T/2025");
    expect(periodLabel("20259M")).toBe("9T/2025");
    expect(periodLabel("garbage")).toBe("garbage");
  });

  it("orders by period end, then the longer span", () => {
    const sorted = ["2025Q4", "2024FY", "2025FY", "2025Q1", "20259M", "2025H1"].sort(
      (a, b) => periodOrder(a) - periodOrder(b),
    );
    expect(sorted).toEqual(["2024FY", "2025Q1", "2025H1", "20259M", "2025Q4", "2025FY"]);
  });

  it("formats ISO dates", () => {
    expect(formatDate("2026-12-17")).toBe("17/12/2026");
  });
});

describe("sourceLabel", () => {
  it("cites a document page and cell", () => {
    expect(
      sourceLabel({
        kind: "document",
        document_id: "a".repeat(64),
        file_name: "HPG_2025.pdf",
        period: "2025FY",
        page: 12,
        printed_page: "10",
        table_id: null,
        cell: "Mã số 10",
        excerpt: null,
      }),
    ).toBe("HPG_2025.pdf · Năm 2025 · tr. 12 (in: 10) · Mã số 10");
  });

  it("cites a computed value", () => {
    expect(
      sourceLabel({ kind: "computed", formula_id: "roe", description: "ROE = LNST / VCSH bình quân", input_fact_ids: [] }),
    ).toBe("Tính toán: ROE = LNST / VCSH bình quân");
  });
});

describe("citations in report markdown", () => {
  it("links markers and lists them in order of first use", () => {
    const md = "Doanh thu 138.855 tỷ đồng[^c2], LNST 12.020 tỷ đồng[^c1][^c2].";
    expect(linkCitations(md)).toBe(
      "Doanh thu 138.855 tỷ đồng[c2](#cite-c2), LNST 12.020 tỷ đồng[c1](#cite-c1)[c2](#cite-c2).",
    );
    expect(citedIds(md)).toEqual(["c2", "c1"]);
    expect(citationIdFromHref("#cite-c12")).toBe("c12");
    expect(citationIdFromHref("https://example.com")).toBeNull();
  });
});
