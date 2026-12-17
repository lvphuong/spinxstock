// End-to-end: the packaged desktop app, its Python sidecar and the real UI, driven through
// WebView2. One app instance for the whole file; the steps build on each other.
import { existsSync, readFileSync } from "node:fs";
import path from "node:path";

import { expect, test } from "@playwright/test";

import { type AppSession, HPG_2025, isAlive, launchApp } from "./harness";

test.describe.configure({ mode: "serial" });

let app: AppSession;

test.beforeAll(async () => {
  test.skip(!existsSync(HPG_2025), "thiếu BCTC mẫu trong samples/ (xem README, mục Kiểm tra)");
  app = await launchApp({ pickFiles: [HPG_2025] });
});

test.afterAll(async () => {
  await app?.close();
});

async function nav(label: string) {
  await app.page.getByRole("button", { name: label, exact: true }).click();
}

test("khởi động: sidecar sẵn sàng", async () => {
  await expect(app.page.getByText("Backend: Sẵn sàng")).toBeVisible({ timeout: 120_000 });
  expect(await app.sidecarPid()).toBeGreaterThan(0);
  // desktop mode, not the browser dev transport
  await expect(app.page.getByText("Chế độ trình duyệt (dev)")).toHaveCount(0);
});

test("nạp BCTC qua nút chọn file, có tiến trình và kết quả", async () => {
  const { page } = app;
  await nav("Tài liệu");
  await page.getByPlaceholder("Tự đoán").fill("HPG");
  await page.getByRole("button", { name: "Chọn file PDF/Excel…" }).click();
  const job = page.locator(".job").first();
  await expect(job).toBeVisible();
  await expect(job.locator(".job__state")).toHaveText("Xong", { timeout: 300_000 });
  const row = page.getByRole("row").filter({ hasText: "HPG_Baocaotaichinh_2025_Kiemtoan_Hopnhat.pdf" });
  await expect(row).toBeVisible();
  await expect(row).toContainText("HPG");
});

test("BCTC: ô số liệu mở đúng trang PDF gốc", async () => {
  const { page } = app;
  await nav("Doanh nghiệp");
  await page.getByLabel("Mở mã cổ phiếu").fill("HPG");
  await page.getByLabel("Mở mã cổ phiếu").press("Enter");
  await expect(page.getByText("Doanh nghiệp · HPG")).toBeVisible();
  await page.getByRole("tab", { name: "Báo cáo tài chính", exact: true }).click();
  const revenue = page.getByRole("row").filter({ hasText: /Doanh thu thuần/ }).first();
  await revenue.getByRole("button").first().click();
  const drawer = page.locator(".drawer");
  await expect(drawer).toContainText("HPG_Baocaotaichinh_2025_Kiemtoan_Hopnhat.pdf");
  await expect(drawer).toContainText("Trang");
  const image = drawer.locator("img");
  await expect(image).toBeVisible({ timeout: 30_000 });
  await expect
    .poll(() => image.evaluate((img: HTMLImageElement) => img.naturalWidth), { timeout: 30_000 })
    .toBeGreaterThan(300);
  await drawer.getByRole("button", { name: "Đóng" }).click();
});

test("phân tích AI (model giả lập): báo cáo qua kiểm tra số liệu, chip mở nguồn", async () => {
  const { page, stub } = app;
  await nav("Phân tích AI");
  await page.getByLabel("Mã CK").fill("HPG");
  await page.getByRole("button", { name: "Phân tích", exact: true }).click();
  const report = page.locator(".report").first();
  await expect(report.getByText("Số liệu đã được đối chiếu")).toBeVisible({ timeout: 120_000 });
  await expect(report).toContainText("model giả lập");
  expect(stub.chats()).toBeGreaterThanOrEqual(2);
  await report.locator(".cite").first().click();
  await expect(page.locator(".drawer")).toContainText("HPG");
  await page.locator(".drawer").getByRole("button", { name: "Đóng" }).click();
  await expect(page.getByText(/đã đối chiếu/).first()).toBeVisible(); // listed in saved reports
});

test("cài đặt: lưu cấu hình vào settings.toml; key không đọc từ Credential Manager", async () => {
  const { page } = app;
  await nav("Cài đặt");
  await expect(page.getByText("Chưa có").first()).toBeVisible();
  const topK = page.getByLabel("Số đoạn trả về mỗi lần tìm");
  await topK.fill("11");
  await page.getByRole("button", { name: "Lưu cấu hình" }).click();
  await expect(page.getByText("✓ Đã lưu. Áp dụng từ lần chạy tiếp theo.")).toBeVisible();
  const toml = readFileSync(path.join(app.dataDir, "config", "settings.toml"), "utf8");
  expect(toml).toMatch(/top_k\s*=\s*11/);
});

test("khởi động lại backend: tiến trình mới, giao diện vẫn dùng được", async () => {
  const { page } = app;
  const before = await app.sidecarPid();
  await page.getByRole("button", { name: "Khởi động lại", exact: true }).click();
  await expect
    .poll(async () => (await app.sidecarPid()) ?? before, { timeout: 120_000 })
    .not.toBe(before);
  await expect(page.getByText("Backend: Sẵn sàng")).toBeVisible({ timeout: 120_000 });
  await nav("Tài liệu");
  await expect(
    page.getByRole("row").filter({ hasText: "HPG_Baocaotaichinh_2025_Kiemtoan_Hopnhat.pdf" }),
  ).toBeVisible();
});

test("đóng app: thoát sạch, sidecar tắt theo, không lỗi console", async () => {
  const errors = [...app.consoleErrors];
  const { exitCode, sidecarPid, appLog } = await app.close();
  expect(exitCode).toBe(0);
  expect(sidecarPid).toBeGreaterThan(0);
  await expect.poll(() => isAlive(sidecarPid as number), { timeout: 15_000 }).toBe(false);
  expect(errors).toEqual([]);
  // Both sidecars (before and after the restart) exited on their own after /v1/shutdown,
  // without the supervisor killing them when the grace period ran out.
  expect(appLog).toContain('"sidecar_stopped"');
  expect(appLog.split("\n").filter((line) => line.includes("sidecar_force_kill"))).toEqual([]);
});
