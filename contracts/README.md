# contracts/ — hợp đồng dữ liệu (file sinh tự động)

**Không sửa tay các file trong `schema/`.** Nguồn duy nhất là model Pydantic trong package
`spinx_contracts` (`packages/spinx-contracts/src/spinx_contracts/`), dùng chung cho sidecar và máy
chủ nhóm. Riêng hợp đồng màn hình Cài đặt nằm ở `backend-python/src/spinx_backend/contracts/settings.py`
vì nhúng model cấu hình của sidecar.

| File | Sinh bởi | Dùng ở |
|---|---|---|
| `schema/contracts.schema.json` | `spinx_backend.tools.export_schema` | Rust (`typify::import_types!`), TS codegen |
| `schema/openapi.json` | như trên (`app.openapi()`) | tài liệu API, công cụ debug |
| `../frontend-rust/src/ipc/generated/contracts.ts` | `frontend-rust/scripts/gen-contracts-ts.mjs` | giao diện React |

## Sau khi sửa model

```powershell
./scripts/gen-contracts.ps1          # sinh lại JSON Schema + TypeScript
cd frontend-rust/src-tauri; cargo build   # Rust nhận schema mới lúc biên dịch
./scripts/gen-contracts.ps1 -Check   # kiểm tra không còn file cũ (trước khi commit)
```

## Model nào được xuất

Danh sách nằm ở `INPUT_MODELS` (Python nhận, schema chế độ validation) và `OUTPUT_MODELS` (Python
hoặc Rust tạo ra, chế độ serialization) trong `backend-python/src/spinx_backend/contracts/__init__.py`,
kèm mọi kiểu chúng tham chiếu. Thêm model mới vào đó.

Thêm trường vào model đã có: dùng trường tuỳ chọn có giá trị mặc định, để dữ liệu lưu từ bản cũ
(báo cáo, tài liệu trong SQLite) vẫn đọc được.

## Quy ước

- JSON `snake_case` ở cả ba phía; ngày giờ ISO 8601.
- Tiền tệ: chuỗi thập phân, đơn vị VND (`"1234567890123.5"`); float bị từ chối.
- Kỳ báo cáo: `2025Q3`, `2025H1`, `20259M` (9 tháng), `2025FY`.
- Union phân biệt bằng `type` (payload sự kiện) hoặc `kind` (`SourceRef`, `UiStreamMessage`).
- Trường không có giá trị luôn có mặt với `null` (schema đánh dấu required), không bị lược bỏ.
