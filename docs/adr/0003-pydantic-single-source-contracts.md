# ADR 0003 — Pydantic là nguồn duy nhất của hợp đồng dữ liệu; sinh TS và Rust

- Trạng thái: Chấp nhận (GĐ1)

## Bối cảnh

Cùng một dữ liệu (FinancialFact, TaskEvent, ErrorBody…) đi qua Python, Rust và TypeScript.
Viết tay ba lần sẽ lệch nhau; sai lệch ở số liệu tài chính là không chấp nhận được.

## Quyết định

- Model **Pydantic v2** trong package `spinx_contracts` (`packages/spinx-contracts/`) là nguồn duy
  nhất (`extra="forbid"`, union phân biệt theo `type`/`kind`). Package chỉ phụ thuộc Pydantic, dùng
  chung cho sidecar và máy chủ nhóm ([ADR 0011](0011-team-server.md)). Riêng hợp đồng màn hình
  Cài đặt (`spinx_backend/contracts/settings.py`) ở lại sidecar vì nhúng model cấu hình của nó;
  danh sách model được xuất nằm ở `spinx_backend/contracts/__init__.py`.
- `tools/export_schema.py` sinh `contracts/schema/contracts.schema.json` (draft-07, ổn định, có sắp xếp)
  và `openapi.json`. Model đầu vào xuất ở chế độ validation, model đầu ra ở chế độ serialization.
- TypeScript: `json-schema-to-typescript` → `frontend-rust/src/ipc/generated/contracts.ts`.
- Rust: `typify::import_types!` đọc schema lúc biên dịch (`src-tauri/src/contracts.rs`).
- `scripts/gen-contracts.ps1 [-Check]` chạy cả chuỗi; test Python kiểm tra schema đã commit khớp code.
- **Tiền tệ là chuỗi thập phân VND** (`DecimalStr`, từ chối float); kỳ báo cáo là chuỗi `2025Q3`,
  `2025H1`, `20259M`, `2025FY`.

## Hệ quả

- (+) Đổi model một chỗ → trình biên dịch Rust/TS báo mọi chỗ cần sửa.
- (+) Rust tự kiểm tra dòng bootstrap theo kiểu sinh ra trước khi gửi.
- (−) Phải chạy codegen sau khi sửa model (bước `-Check` bắt được nếu quên).
- (−) Kiểu sinh ra đôi khi lạ (ví dụ cổng là `NonZeroU64`), cần hàm chuyển đổi nhỏ.
