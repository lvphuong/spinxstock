// End-to-end: the portfolio screen (ADR 0012) on a machine without a DNSE key. A portfolio is
// created, an opening balance, a buy and a sale are typed in by hand, and the holdings show the
// replayed quantity and average cost; with no price nothing is valued (never as zero); a sale
// beyond what is held, or a delete that would leave one, is refused with the ledger's reason.
// A statement (spinxstock CSV) is previewed and imported once; the ledger is exported as CSV.
// Without closes the performance and fundamentals tabs say what is missing; the company screen
// shows the position and opens the portfolio.
//
// The sidecar runs from source (backend-python/.venv): build the app with
// `pnpm tauri build --no-bundle`. Prices and fundamentals are covered by the sidecar tests.
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";

import { expect, type Page, test } from "@playwright/test";

import { type AppSession, launchApp, sourceBackendCmd } from "./harness";

test.describe.configure({ mode: "serial" });

let app: AppSession;
let files: string;
let statement: string;
let exported: string;

test.beforeAll(async () => {
  files = mkdtempSync(path.join(tmpdir(), "spinx-e2e-files-"));
  statement = path.join(files, "so-giao-dich.csv");
  exported = path.join(files, "xuat.csv");
  writeFileSync(
    statement,
    "kind,trade_date,ticker,quantity,price,amount,fee,note\n" +
      "buy,2026-03-10,FPT,100,95000,,142500,Nhập từ CSV E2E\n" +
      "dividend_cash,2026-03-20,HPG,,,750000,,\n" +
      "swap,2026-03-21,FPT,1,1,,,\n",
    "utf8",
  );
  app = await launchApp({ pickFiles: [statement], saveFile: exported, backendCmd: sourceBackendCmd() });
});

test.afterAll(async () => {
  await app?.close();
  if (files) rmSync(files, { recursive: true, force: true });
});

async function nav(page: Page, label: string) {
  await page.locator(".sidebar nav").getByRole("button", { name: label, exact: true }).click();
}

function addForm(page: Page) {
  return page.getByRole("form", { name: "Thêm giao dịch" });
}

async function record(
  page: Page,
  kind: string,
  dateLabel: string,
  fields: { date: string; ticker: string; quantity: string; price: string; priceLabel: string },
) {
  const form = addForm(page);
  await form.getByLabel("Loại giao dịch").selectOption({ label: kind });
  await form.getByLabel(dateLabel, { exact: true }).fill(fields.date);
  await form.getByLabel("Mã CK").fill(fields.ticker);
  await form.getByLabel("Số lượng").fill(fields.quantity);
  await form.getByLabel(fields.priceLabel).fill(fields.price);
}

test("tạo danh mục", async () => {
  const { page } = app;
  await expect(page.getByText("Backend: Sẵn sàng")).toBeVisible({ timeout: 120_000 });
  await nav(page, "Danh mục");
  await expect(page.getByRole("heading", { name: "Tạo danh mục đầu tiên" })).toBeVisible();
  await expect(page.getByText("Danh mục chỉ lưu trên máy này.")).toBeVisible();
  await page.getByLabel("Tên danh mục").fill("Thử E2E");
  await page.getByLabel("Phí mua (%)").fill("0,15");
  await page.getByRole("button", { name: "Tạo danh mục" }).click();
  // straight to the ledger, the form open
  await expect(addForm(page)).toBeVisible();
  // a <label> around a <select> names it with the selected option too: "Danh mục Thử E2E"
  await expect(page.getByRole("combobox", { name: /^Danh mục/ })).toHaveValue(/^pf_/);
});

test("nhập số dư đầu kỳ, mua (phí điền sẵn) và bán", async () => {
  const { page } = app;
  const form = addForm(page);

  await record(page, "Số dư đầu kỳ", "Ngày", {
    date: "2026-01-05",
    ticker: "hpg",
    quantity: "1.000",
    price: "20.000",
    priceLabel: "Giá vốn BQ (đ/cp)",
  });
  await form.getByRole("button", { name: "Lưu giao dịch" }).click();
  await expect(form.getByRole("status")).toHaveText("Đã lưu: Số dư đầu kỳ 1.000 HPG.");

  await record(page, "Mua", "Ngày khớp", {
    date: "2026-02-03",
    ticker: "HPG",
    quantity: "500",
    price: "26.000",
    priceLabel: "Giá khớp (đ/cp)",
  });
  await expect(form.getByLabel("Phí (đ) (tuỳ chọn)")).toHaveValue("19.500"); // 0,15% of 13 000 000
  await form.getByRole("button", { name: "Lưu giao dịch" }).click();
  await expect(form.getByRole("status")).toHaveText("Đã lưu: Mua 500 HPG.");

  await record(page, "Bán", "Ngày khớp", {
    date: "2026-03-02",
    ticker: "HPG",
    quantity: "600",
    price: "30.000",
    priceLabel: "Giá khớp (đ/cp)",
  });
  await form.getByRole("button", { name: "Lưu giao dịch" }).click();
  await expect(form.getByRole("status")).toHaveText("Đã lưu: Bán 600 HPG.");

  const ledger = page.getByRole("table", { name: "Sổ giao dịch" });
  await expect(ledger.getByRole("row")).toHaveCount(4); // header + 3, newest first
  await expect(ledger.getByRole("row").nth(1)).toContainText("02/03/2026");
  await expect(ledger.getByRole("row").nth(1)).toContainText("Bán");
});

test("nắm giữ: số lượng và giá vốn tính lại từ sổ; chưa có giá thì không tính bằng 0", async () => {
  const { page } = app;
  await page.getByRole("tab", { name: /^Nắm giữ/ }).click();
  const row = page.getByRole("table", { name: "Cổ phiếu đang nắm" }).getByRole("row").filter({ hasText: "HPG" });
  // (20 000 000 + 13 000 000 + 19 500) / 1 500 = 22 013; 600 sold at that average
  await expect(row.locator("td").nth(1)).toHaveText("900");
  await expect(row.locator("td").nth(2)).toHaveText("22.013");
  await expect(row.locator("td").nth(4)).toHaveText("19.811.700");
  await expect(row.locator("td").nth(5)).toHaveText("Chưa có dữ liệu"); // no DNSE key: no value
  await expect(page.getByText("Chưa có giá của HPG")).toBeVisible();

  const tiles = page.getByLabel("Tổng quan danh mục");
  // 600 × 30 000 − 600 × 22 013 = 4 792 200
  await expect(tiles.locator(".tile").filter({ hasText: "Lãi/lỗ đã thực hiện" })).toContainText("+4,8 triệu đồng");
  await expect(tiles.locator(".tile").filter({ hasText: "Giá trị cổ phiếu" })).toContainText("Chưa có dữ liệu");
  await expect(tiles.locator(".tile").filter({ hasText: "Giá trị cổ phiếu" })).toContainText("thiếu giá 1 mã");
});

test("hiệu suất và cơ bản: chưa có giá thì nói rõ, không tính bằng 0", async () => {
  const { page } = app;
  await page.getByRole("tab", { name: "Hiệu suất" }).click();
  await expect(page.getByText("Thiếu giá đóng cửa lịch sử của HPG")).toBeVisible();
  await expect(page.getByRole("button", { name: "Tải giá lịch sử" })).toBeDisabled(); // no DNSE key
  await expect(page.getByText("Chưa có giá đóng cửa lịch sử của các mã trong sổ")).toBeVisible();
  await expect(page.getByText("Chưa so sánh với VNINDEX")).toBeVisible();
  await page.getByRole("radio", { name: "1 năm" }).click();
  await expect(page.getByText("Thiếu giá đóng cửa lịch sử của HPG")).toBeVisible();

  await page.getByRole("tab", { name: "Cơ bản" }).click();
  const tiles = page.getByLabel("Chỉ số cơ bản của danh mục");
  const pe = tiles.locator(".tile").filter({ hasText: "P/E danh mục" });
  await expect(pe).toContainText("Chưa có dữ liệu");
  await expect(pe).toContainText("chưa tính được");
  await expect(page.getByLabel("Mã không tính vào chỉ số danh mục")).toContainText("HPG (chưa có giá)");
  const row = page.getByRole("table", { name: "Chỉ số cơ bản từng mã" }).getByRole("row").filter({ hasText: "HPG" });
  await expect(row).toContainText("Chưa nạp BCTC");
  await expect(row.getByRole("button", { name: "Nạp BCTC" })).toBeVisible();
});

test("màn doanh nghiệp: thẻ vị thế của bạn, mở lại danh mục", async () => {
  const { page } = app;
  await page.getByRole("tab", { name: /^Nắm giữ/ }).click();
  await page.getByRole("table", { name: "Cổ phiếu đang nắm" }).getByRole("row").filter({ hasText: "HPG" }).click();
  const card = page.getByRole("region", { name: "Vị thế của bạn" });
  await expect(card).toContainText("Thử E2E");
  await expect(card.getByRole("row").filter({ hasText: "Thử E2E" }).locator("td").first()).toHaveText("900");
  await expect(card).toContainText("22.013");
  await card.getByRole("button", { name: "Mở danh mục" }).click();
  await expect(page.getByRole("table", { name: "Cổ phiếu đang nắm" })).toBeVisible();
});

test("bán quá số đang nắm, hay xoá làm âm số lượng, đều bị từ chối", async () => {
  const { page } = app;
  await page.getByRole("tab", { name: /^Giao dịch/ }).click();
  await page.getByRole("button", { name: "Thêm giao dịch" }).click();
  await record(page, "Bán", "Ngày khớp", {
    date: "2026-03-10",
    ticker: "HPG",
    quantity: "2.000",
    price: "31.000",
    priceLabel: "Giá khớp (đ/cp)",
  });
  await addForm(page).getByRole("button", { name: "Lưu giao dịch" }).click();
  await expect(addForm(page).getByRole("alert")).toContainText(
    "Bán 2.000 HPG ngày 10/03/2026 vượt số đang nắm (900).",
  );
  await addForm(page).getByRole("button", { name: "Đóng" }).click();

  const ledger = page.getByRole("table", { name: "Sổ giao dịch" });
  const opening = ledger.getByRole("row").filter({ hasText: "Số dư đầu kỳ" });
  await opening.getByRole("button", { name: "Xoá" }).click();
  await opening.getByRole("button", { name: "Xác nhận xoá" }).click();
  await expect(page.getByRole("alert").filter({ hasText: "Không xoá được giao dịch" })).toContainText(
    "Không xoá được: Bán 600 HPG ngày 02/03/2026 vượt số đang nắm (500).",
  );
  await expect(ledger.getByRole("row")).toHaveCount(4);

  // the sale itself can go: the ledger stays consistent
  const sale = ledger.getByRole("row").filter({ hasText: "Bán" });
  await sale.getByRole("button", { name: "Xoá" }).click();
  await sale.getByRole("button", { name: "Xác nhận xoá" }).click();
  await expect(ledger.getByRole("row")).toHaveCount(3);
  await expect(page.getByRole("tab", { name: /^Giao dịch/ })).toContainText("2");
});

test("nhập sao kê: xem trước rồi nhập; nhập lại thì là trùng", async () => {
  const { page } = app;
  await page.getByRole("button", { name: "Nhập sao kê…" }).click();
  const panel = page.getByRole("region", { name: "Nhập sao kê" });
  await expect(panel.getByRole("heading")).toContainText("so-giao-dich.csv");
  await expect(panel).toContainText("2 dòng mới · 0 đã có trong sổ · 0 bỏ qua · 1 lỗi");
  const rows = panel.getByRole("table", { name: "Xem trước sao kê" }).getByRole("row");
  await expect(rows).toHaveCount(4);
  await expect(rows.nth(3)).toContainText("Lỗi");
  await expect(rows.nth(3)).toContainText("Loại giao dịch “swap” không hợp lệ.");
  await panel.getByRole("button", { name: "Nhập 2 giao dịch" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Đã nhập" })).toHaveText(
    "Đã nhập 2 giao dịch từ sao kê.",
  );
  const ledger = page.getByRole("table", { name: "Sổ giao dịch" });
  await expect(ledger.getByRole("row")).toHaveCount(5);
  await expect(ledger.getByRole("row").filter({ hasText: "FPT" })).toContainText("từ sao kê");

  await page.getByRole("button", { name: "Nhập sao kê…" }).click();
  await expect(panel).toContainText("0 dòng mới · 2 đã có trong sổ · 0 bỏ qua · 1 lỗi");
  await expect(panel.getByRole("button", { name: "Nhập 0 giao dịch" })).toBeDisabled();
  await panel.getByRole("button", { name: "Huỷ" }).click();
  await expect(panel).toHaveCount(0);
  await expect(ledger.getByRole("row")).toHaveCount(5);
});

test("xuất CSV: cả sổ, mở được bằng Excel và nhập lại được", async () => {
  const { page } = app;
  await page.getByRole("button", { name: "Xuất CSV" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Đã lưu" })).toHaveText(
    `Đã lưu sổ giao dịch vào ${exported}.`,
  );
  const bytes = readFileSync(exported);
  expect([...bytes.subarray(0, 3)]).toEqual([0xef, 0xbb, 0xbf]);
  const lines = bytes.toString("utf8").slice(1).trim().split("\r\n");
  expect(lines[0]).toBe("kind,trade_date,ex_date,settle_date,ticker,quantity,price,amount,fee,tax,note,ref");
  expect(lines).toHaveLength(5); // header + the 4 transactions, oldest first
  expect(lines[3]).toBe("buy,2026-03-10,,,FPT,100,95000,,142500,,Nhập từ CSV E2E,");
});

test("xoá danh mục, không lỗi console", async () => {
  const { page } = app;
  await page.getByRole("button", { name: "Thiết lập" }).click();
  await page.getByRole("button", { name: "Xoá danh mục…" }).click();
  await page.getByRole("button", { name: "Xác nhận xoá" }).click();
  await expect(page.getByRole("heading", { name: "Tạo danh mục đầu tiên" })).toBeVisible();
  expect(app.consoleErrors).toEqual([]);
});
