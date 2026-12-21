// End-to-end, two machines and a team server: two instances of the desktop app (separate data
// folders, sidecars and WebView2 profiles) sign in to a team server running on localhost.
// A reads a BCTC and shares an analysis; B, which never had the file, gets the numbers, the
// original page and the report from the server. Signing out leaves B working on its own.
//
// Needs SPINX_SERVER_TEST_DATABASE_URL (the test PostgreSQL, see server/README.md) and a
// release build; the sidecar runs from source (backend-python/.venv) unless
// SPINX_E2E_BACKEND_CMD says otherwise. Accounts and passwords are made up per run.
import { randomBytes } from "node:crypto";
import { existsSync } from "node:fs";

import { expect, type Page, test } from "@playwright/test";

import { type AppSession, HPG_2025, launchApp, sourceBackendCmd } from "./harness";
import {
  startTeamServer,
  type TeamAccount,
  type TeamServer,
  TEST_DATABASE_ENV,
} from "./team-server";

test.describe.configure({ mode: "serial" });

const HPG_FILE = "HPG_Baocaotaichinh_2025_Kiemtoan_Hopnhat.pdf";

function account(username: string, display_name: string, role: TeamAccount["role"]): TeamAccount {
  return { username, display_name, role, password: randomBytes(18).toString("base64url") };
}

const alice = account("alice", "Alice", "member");
const bob = account("bob", "Bob", "member");
const checker = account("kiemtra", "Kiểm tra", "reader");

let server: TeamServer;
let a: AppSession;
let b: AppSession;

test.beforeAll(async () => {
  test.skip(!existsSync(HPG_2025), "thiếu BCTC mẫu trong samples/ (xem README, mục Kiểm tra)");
  test.skip(!process.env[TEST_DATABASE_ENV], `${TEST_DATABASE_ENV} chưa đặt: không có PostgreSQL test`);
  server = await startTeamServer([alice, bob, checker]);
  const backendCmd = sourceBackendCmd();
  a = await launchApp({ pickFiles: [HPG_2025], backendCmd });
  b = await launchApp({ pickFiles: [], backendCmd });
});

test.afterAll(async () => {
  await a?.close();
  await b?.close();
  await server?.close();
});

async function nav(page: Page, label: string) {
  // the company item also shows the open ticker ("Doanh nghiệp HPG")
  await page.locator(".sidebar nav").getByRole("button").filter({ hasText: label }).click();
}

async function signIn(page: Page, who: TeamAccount) {
  await nav(page, "Cài đặt");
  await page.getByLabel("Địa chỉ máy chủ").fill(server.url);
  await page.getByLabel("Tài khoản").fill(who.username);
  await page.getByLabel("Mật khẩu").fill(who.password);
  await page.getByRole("button", { name: "Đăng nhập", exact: true }).click();
  await expect(page.getByText("Đã kết nối")).toBeVisible({ timeout: 30_000 });
  await expect(page.getByText(`${who.display_name} (`)).toBeVisible();
  await expect(page.getByRole("button", { name: /^Nhóm:/ })).toBeVisible();
}

async function openTicker(page: Page, ticker: string) {
  await nav(page, "Doanh nghiệp");
  await page.getByLabel("Mở mã cổ phiếu").fill(ticker);
  await page.getByLabel("Mở mã cổ phiếu").press("Enter");
  await expect(page.getByText(`Doanh nghiệp · ${ticker}`)).toBeVisible();
}

test("hai máy khởi động, chưa đăng nhập: không có gì của nhóm", async () => {
  for (const app of [a, b]) {
    await expect(app.page.getByText("Backend: Sẵn sàng")).toBeVisible({ timeout: 120_000 });
    await expect(app.page.getByRole("button", { name: /^Nhóm:/ })).toHaveCount(0);
  }
});

test("máy A đăng nhập, nạp BCTC: tài liệu, số liệu và chỉ mục lên máy chủ", async () => {
  const { page } = a;
  await signIn(page, alice);
  await nav(page, "Tài liệu");
  await page.getByPlaceholder("Tự đoán").fill("HPG");
  await page.getByRole("button", { name: "Chọn file PDF/Excel…" }).click();
  await expect(page.locator(".job").first().locator(".job__state")).toHaveText("Xong", {
    timeout: 300_000,
  });
  const row = page.getByRole("row").filter({ hasText: HPG_FILE });
  await expect(row).toContainText("Máy này");

  // checked on the server itself, with a reader's token
  const token = await server.token(checker);
  await expect
    .poll(
      async () => {
        const docs = await server.get<
          { has_file: boolean; fact_set_version: number | null; chunker_version: number | null }[]
        >(token, "/tickers/HPG/documents");
        return docs.length === 1 && docs[0].has_file && docs[0].fact_set_version !== null && docs[0].chunker_version !== null;
      },
      { timeout: 180_000, intervals: [1_000] },
    )
    .toBe(true);
  await nav(page, "Cài đặt");
  await expect(page.getByText("0 đang chờ")).toBeVisible({ timeout: 60_000 });
});

test("máy A phân tích (model giả lập) rồi chia sẻ báo cáo lên nhóm", async () => {
  const { page } = a;
  await nav(page, "Phân tích AI");
  await page.getByLabel("Mã CK").fill("HPG");
  await page.getByRole("button", { name: "Phân tích", exact: true }).click();
  const report = page.locator(".report").first();
  await expect(report.getByText("Số liệu đã được đối chiếu")).toBeVisible({ timeout: 120_000 });
  await page.getByRole("button", { name: "Chia sẻ lên nhóm" }).click();
  await expect(page.getByText(/✓ Đã chia sẻ lên nhóm/)).toBeVisible({ timeout: 120_000 });
});

test("máy B đăng nhập, mở HPG: số liệu từ nhóm, trang PDF gốc tải từ máy chủ", async () => {
  const { page } = b;
  await signIn(page, bob);
  await openTicker(page, "HPG");
  await page.getByRole("tab", { name: "Báo cáo tài chính", exact: true }).click();
  const revenue = page.getByRole("row").filter({ hasText: /Doanh thu thuần/ }).first();
  await expect(revenue).toBeVisible({ timeout: 120_000 });
  await revenue.getByRole("button").first().click();
  const drawer = page.locator(".drawer");
  await expect(drawer).toContainText(HPG_FILE);
  const image = drawer.locator("img");
  await expect(image).toBeVisible({ timeout: 120_000 });
  await expect
    .poll(() => image.evaluate((img: HTMLImageElement) => img.naturalWidth), { timeout: 60_000 })
    .toBeGreaterThan(300);
  await drawer.getByRole("button", { name: "Đóng" }).click();

  await nav(page, "Tài liệu");
  await expect(page.getByRole("row").filter({ hasText: HPG_FILE })).toContainText("Nhóm · Alice");
});

test("máy B xem báo cáo nhóm, mở trích dẫn, tìm theo từ", async () => {
  const { page } = b;
  await nav(page, "Phân tích AI");
  await page.getByRole("radio", { name: "Nhóm" }).click();
  const item = page.locator(".report-item").filter({ hasText: "Alice" }).first();
  await expect(item).toBeVisible({ timeout: 60_000 });
  await expect(item).toContainText("✓ đã đối chiếu");
  await item.click();
  const card = page.locator(".report-card").first();
  await expect(card).toContainText("Chia sẻ bởi Alice");
  const report = card.locator(".report").first();
  await expect(report).toContainText("model giả lập");
  await report.locator(".cite").first().click();
  await expect(page.locator(".drawer")).toContainText("HPG");
  await page.locator(".drawer").getByRole("button", { name: "Đóng" }).click();

  const search = page.getByLabel("Tìm trong báo cáo nhóm");
  await search.fill("giả lập");
  await expect(page.locator(".report-item").filter({ hasText: "Alice" })).toHaveCount(1);
  await search.fill("khongcotunay");
  await expect(page.getByText(/Không có báo cáo nhóm nào chứa mọi từ/)).toBeVisible();
  await expect(page.locator(".report-item").filter({ hasText: "Alice" })).toHaveCount(0);
});

test("máy B đăng xuất: app chạy như chưa từng đăng nhập, dữ liệu đã chép vẫn còn", async () => {
  const { page } = b;
  await nav(page, "Cài đặt");
  await page.getByRole("button", { name: "Đăng xuất", exact: true }).click();
  await expect(page.getByRole("button", { name: "Đăng nhập", exact: true })).toBeVisible({
    timeout: 30_000,
  });
  await expect(page.getByRole("button", { name: /^Nhóm:/ })).toHaveCount(0);
  await nav(page, "Phân tích AI");
  await expect(page.getByRole("radio", { name: "Nhóm" })).toHaveCount(0);
  await expect(page.getByText("Báo cáo đã lưu")).toBeVisible();
  await openTicker(page, "HPG");
  await page.getByRole("tab", { name: "Báo cáo tài chính", exact: true }).click();
  await expect(page.getByRole("row").filter({ hasText: /Doanh thu thuần/ }).first()).toBeVisible();
});

test("đóng hai app: thoát sạch, không lỗi console", async () => {
  for (const app of [a, b]) {
    const errors = [...app.consoleErrors];
    const { exitCode } = await app.close();
    expect(exitCode).toBe(0);
    expect(errors).toEqual([]);
  }
});
