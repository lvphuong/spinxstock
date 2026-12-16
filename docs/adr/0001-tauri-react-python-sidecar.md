# ADR 0001 — Tauri v2 + React/TS cho giao diện, Python sidecar cho AI/dữ liệu

- Trạng thái: Chấp nhận (GĐ1)

## Bối cảnh

Yêu cầu: frontend Rust, backend Python cho AI/dữ liệu (pandas, PDF, embeddings, SDK Anthropic, vnstock),
chạy trên máy cá nhân (Windows). Hệ sinh thái phân tích dữ liệu/LLM của Python không có tương đương
trong Rust; ngược lại, Rust phù hợp để quản lý tiến trình, bảo mật token và làm vỏ ứng dụng.

## Quyết định

- Vỏ ứng dụng: **Tauri v2** (lõi Rust + WebView2). Giao diện: **React + TypeScript** (Vite, zustand).
- Toàn bộ AI/dữ liệu chạy trong **một tiến trình Python sidecar** do lõi Rust khởi động và giám sát.
- Webview chỉ gọi lệnh Tauri; Rust là cổng duy nhất tới Python.

## Hệ quả

- (+) Dùng thẳng thư viện Python tốt nhất; UI hiện đại; gói cài nhỏ hơn Electron.
- (+) Lỗi/treo ở Python không làm sập UI; Rust tự khởi động lại sidecar.
- (−) Hai runtime phải đóng gói (PyInstaller ở GĐ5) và giữ hợp đồng đồng bộ (ADR 0003).
- (−) Thêm một bước nhảy IPC cho mỗi lời gọi (không đáng kể trên loopback).

## Phương án đã cân nhắc

- UI thuần Rust (egui/iced/Slint): biểu đồ, bảng, markdown kém hơn hẳn hệ sinh thái web.
- Nhúng Python vào Rust (PyO3): khó đóng gói, lỗi Python có thể làm sập cả app, GIL chặn luồng UI.
