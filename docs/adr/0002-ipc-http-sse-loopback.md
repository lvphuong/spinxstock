# ADR 0002 — IPC bằng HTTP + SSE trên loopback, bootstrap qua stdin

- Trạng thái: Chấp nhận (GĐ1)

## Bối cảnh

Rust cần: gọi API kiểu request/response, nhận luồng sự kiện dài (agent chạy hàng phút, ingest BCTC),
huỷ tác vụ, nối lại khi đứt, và đảm bảo không tiến trình lạ nào gọi được backend.

## Quyết định

- Python bind `127.0.0.1:0` (cổng ngẫu nhiên, `SO_EXCLUSIVEADDRUSE` trên Windows) và chạy FastAPI.
- Rust ghi **một dòng JSON bootstrap vào stdin** (token, data_dir, secrets…); Python trả **một dòng**
  `SPINX_READY {…}` trên stdout. Không dùng biến môi trường hay file để truyền token/API key.
- Mọi request mang `Authorization: Bearer <token>` (so sánh hằng thời gian).
- Luồng sự kiện: **SSE** với `id: seq`, buffer phát lại theo `Last-Event-ID`, heartbeat 15 s.
- Stdin là dây sinh tồn (EOF → Python tự tắt) + Job Object `KILL_ON_JOB_CLOSE` trên Windows.

## Hệ quả

- (+) Debug dễ: chạy backend độc lập, gọi bằng curl/Swagger, attach app vào (`SPINX_BACKEND_URL`).
- (+) SSE đơn giản, một chiều đúng nhu cầu; huỷ là một POST riêng.
- (+) Không trùng cổng, không lộ token qua dòng lệnh hay môi trường tiến trình.
- (−) Phần mềm khác trên cùng máy vẫn thấy cổng mở (bị chặn bởi token).

## Phương án đã cân nhắc

- JSON-RPC qua stdio: không có sẵn stream/nối lại/huỷ, khó debug độc lập, stdout dễ bị thư viện in bậy.
- gRPC: nặng codegen ở cả ba phía (Python/Rust/TS), không cần thiết cho loopback.
- WebSocket: hai chiều không cần thiết; tự làm nối lại và phát lại.
- Named pipe: đặc thù Windows, ít công cụ debug.
