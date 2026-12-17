# ADR 0005 — API key lưu ở Windows Credential Manager, truyền qua bootstrap

- Trạng thái: Chấp nhận (GĐ1: đọc; GĐ4: màn hình nhập key; GĐ5: công tắc tắt, đọc từ backend chạy tay)

## Quyết định

- Rust đọc key bằng crate `keyring` (service `com.spinxstock.app`, account `anthropic_api_key`,
  `embedding_api_key`, `dnse_api_key`, `dnse_api_secret`) và chỉ gửi cho Python trong dòng bootstrap
  stdin (`ProviderSecrets`). Keyring được đọc lại trước **mỗi** lần spawn (`SecretsLoader`), nên
  “Khởi động lại backend” áp dụng key vừa lưu.
- Màn hình Cài đặt (GĐ4) ghi/xoá key qua lệnh `set_secret` / `delete_secret`; webview chỉ nhận
  `SecretStatus` {account, stored, from_env}, không bao giờ nhận lại giá trị. Giá trị được cắt khoảng
  trắng và giới hạn độ dài trước khi lưu.
- Không ghi key vào `settings.toml`, biến môi trường, dòng lệnh hay log; webview không bao giờ thấy key.
- Khi chưa có key (lúc dev), SDK `anthropic` dùng chuỗi credential mặc định của máy
  (`ant auth login` hoặc `ANTHROPIC_API_KEY`).
- `SPINX_CREDENTIAL_STORE=off` (GĐ5) tắt hẳn Credential Manager trong phiên đó: không đọc, ghi
  hay xoá; key chỉ lấy từ biến `SPINX_<ACCOUNT>`. Kiểm thử tổng thể dùng công tắc này để không bao giờ
  chạm vào key thật.
- Backend chạy tay (attach mode, CLI) chỉ nạp key khi có cờ `--stored-keys` (GĐ5).
  `spinx_backend.credential_store` đọc đúng mục mà Rust đã ghi: target `<account>.com.spinxstock.app`,
  giá trị dạng UTF-16LE, đọc qua `CredReadW`; không thấy thì đọc `SPINX_<ACCOUNT>`. Lệnh chỉ in tên key
  đã nạp.

## Hệ quả

- (+) Key được Windows mã hoá theo tài khoản người dùng; sao chép thư mục dữ liệu không lộ key.
- (−) Đổi key cần khởi động lại sidecar (Cài đặt hiện nút ngay sau khi lưu; task đang chạy bị dừng).
