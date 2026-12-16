# ADR 0005 — API key lưu ở Windows Credential Manager, truyền qua bootstrap

- Trạng thái: Chấp nhận (GĐ1: đọc; màn hình nhập key ở GĐ4)

## Quyết định

- Rust đọc key bằng crate `keyring` (service `com.spinxstock.app`, account `anthropic_api_key`,
  `embedding_api_key`) và chỉ gửi cho Python trong dòng bootstrap stdin (`ProviderSecrets`).
- Không ghi key vào `settings.toml`, biến môi trường, dòng lệnh hay log; webview không bao giờ thấy key.
- Khi chưa có key (lúc dev), SDK `anthropic` dùng chuỗi credential mặc định của máy
  (`ant auth login` hoặc `ANTHROPIC_API_KEY`).

## Hệ quả

- (+) Key được Windows mã hoá theo tài khoản người dùng; sao chép thư mục dữ liệu không lộ key.
- (−) Đổi key cần khởi động lại sidecar (nút “Khởi động lại” đã có sẵn).
