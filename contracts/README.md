# contracts/ — hợp đồng dữ liệu (file sinh tự động)

**Không sửa tay các file trong `schema/`.** Nguồn duy nhất là model Pydantic trong
`backend-python/src/spinx_backend/contracts/`.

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

- Đầu vào (chế độ validation): `BootstrapMessage`, `RunRequest`.
- Đầu ra (chế độ serialization): `ErrorBody`, `Handshake`, `Health`, `SidecarStatus`, `RunCreated`,
  `RunStatus`, `TaskEvent`, `StreamEventMessage`, `StreamErrorMessage`, `FinancialFact`,
  `FinancialStatement`, `DocumentMeta`, `PriceBarEOD`, `CompanyProfile`, `ValuationSnapshot`, `Report`
  (và mọi kiểu chúng tham chiếu).

Thêm model mới vào `INPUT_MODELS` / `OUTPUT_MODELS` trong `contracts/__init__.py`.

## Quy ước

- JSON `snake_case` ở cả ba phía; ngày giờ ISO 8601.
- Tiền tệ: chuỗi thập phân, đơn vị VND (`"1234567890123.5"`); float bị từ chối.
- Kỳ báo cáo: `2025Q3`, `2025H1`, `20259M` (9 tháng), `2025FY`.
- Union phân biệt bằng `type` (payload sự kiện) hoặc `kind` (`SourceRef`, `UiStreamMessage`).
- Trường không có giá trị luôn có mặt với `null` (schema đánh dấu required), không bị lược bỏ.
