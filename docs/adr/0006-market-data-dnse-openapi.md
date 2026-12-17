# ADR 0006 — Dữ liệu thị trường: gọi thẳng DNSE OpenAPI bằng key của người dùng

- Trạng thái: Chấp nhận (GĐ2)
- Thay thế phần "vnstock" trong ADR 0004.

## Bối cảnh

Kế hoạch GĐ1 dự kiến dùng thư viện `vnstock`. Khi cài ở GĐ2 thì gặp mấy vấn đề:

- Bản `vnstock` thế hệ mới không còn trên PyPI công khai. Thư viện chỉ phát hành qua chỉ mục
  riêng của vnstocks.com, cần đăng ký key, có cơ chế gắn thiết bị và gửi dữ liệu sử dụng.
- Lệnh `uv add vnstock` thất bại vì PyPI không có gói.
- Các nguồn phía sau (KBS/VCI…) là API web không chính thức của công ty chứng khoán, có thể đổi
  bất kỳ lúc nào.

Người dùng chọn **gọi thẳng Open API chính thức của công ty chứng khoán** và có (hoặc sẽ mở) tài
khoản tại **DNSE** và **TCBS**.

## Quyết định

**DNSE OpenAPI** (`https://openapi.dnse.com.vn`, tài liệu tại developers.dnse.com.vn, SDK chính
thức tại github.com/dnse-tech/openapi-sdk) là nhà cung cấp đầu tiên, cài đặt trong
`providers/market/dnse.py`.

- **Ký request** theo đúng SDK: HMAC-SHA256 trên `(request-target)`, header `Date`
  (RFC 1123, giờ UTC, lệch tối đa ±1 phút so với máy chủ) và `nonce` ngẫu nhiên. Header gửi đi:
  `X-Signature`, `x-api-key`, `version: 2026-07-23`. Query string không nằm trong chuỗi ký.
- **Endpoint dùng:**

  | Endpoint | Dữ liệu |
  |---|---|
  | `GET /price/ohlc?resolution=1D` | Nến ngày, phân trang theo `nextTime` |
  | `GET /market/instruments` | Tên công ty, sàn (`STO`/`STX`/`UPX` → HOSE/HNX/UPCOM) |
  | `GET /price/{symbol}/foreign-trading?boardId=G1` | Khối ngoại: mỗi phiên một lần gọi, lấy bản chụp cuối phiên có số luỹ kế cả ngày |
- **Retry** theo hướng dẫn mã lỗi của DNSE:
  - không retry 400/401/403/422;
  - 500/503/timeout: lùi dần theo cấp số nhân, tối đa 3 lần;
  - 429: chờ tới `X-RateLimit-Reset`.
- **Hạn mức** (theo key, theo endpoint):

  | Endpoint | Mỗi giờ | Mỗi ngày |
  |---|---|---|
  | OHLC | 50.000 | 100.000 |
  | Khối ngoại | 10.000 | 100.000 |
  | Danh mục mã | 1.000 | 10.000 |

  Cache SQLite (`services/market.py`) giữ mọi phiên đã lấy, nên chỉ gọi lại phần còn thiếu.
- **Đơn vị không được tài liệu nêu rõ thì không đoán:**
  - Giá: ví dụ trong tài liệu (HPG 94.1, ACB 23.8) là nghìn đồng, nên nhân 1.000 và ghi
    `price_scale` vào `ApiSource.params`. `tests/test_dnse_live.py` kiểm tra lại khi có key thật.
  - Giá trị giao dịch khối ngoại: hiệu chỉnh theo từng phiên. Chỉ nhận thang đo (1, 1.000 hay
    1.000.000) cho ra giá bình quân nằm trong biên độ cao/thấp của phiên. Không thang nào khớp thì
    trả `null`, nhưng vẫn giữ khối lượng.
  - Điều chỉnh giá theo sự kiện quyền: tài liệu không nói rõ, nên `adjusted = null`.
- **Chỉ giá cuối ngày:** một phiên được coi là chốt sau 15:30 giờ Việt Nam.
- **Khoá API:**
  - Rust đọc từ Windows Credential Manager (tài khoản `dnse_api_key`, `dnse_api_secret`) rồi
    gửi qua dòng bootstrap.
  - Khi phát triển (trước khi có màn hình Cài đặt ở GĐ4), có thể dùng biến môi trường
    `SPINX_DNSE_API_KEY` / `SPINX_DNSE_API_SECRET`.
  - Không bao giờ ghi khoá ra file.
- **TCBS (iFlash Open API) để sau**, vì hai lý do:
  - token cần OTP, sống tối đa 8 giờ, endpoint lấy token giới hạn khoảng 10 lần/ngày;
  - tài liệu chỉ có lịch sử khớp lệnh trong ngày, không có lịch sử giá ngày.

  Interface `MarketDataProvider` cho phép thêm adapter TCBS khi cần (ví dụ làm nguồn đối chiếu).

## Hệ quả

- (+) Nguồn chính thức, có hợp đồng sử dụng, tài liệu hạn mức rõ ràng. Không phụ thuộc thư viện
  bên thứ ba có telemetry.
- (+) Mọi số liệu thị trường mang `ApiSource` (provider `dnse`, dataset, tham số, thời điểm lấy,
  thang đơn vị).
- (−) Người dùng phải tự tạo API key trong tài khoản DNSE (theo developers.dnse.com.vn). Chưa có key thì các endpoint
  thị trường trả 409, còn chỉ số định giá hiện "Chưa có dữ liệu" kèm lý do.
- (−) DNSE không cung cấp số cổ phiếu lưu hành. EPS/BVPS/P/E/P/B tạm dùng vốn điều lệ / 10.000
  (mệnh giá), chưa trừ cổ phiếu quỹ, và ghi chú điều này trên từng chỉ số.
- (−) Khối ngoại tốn một request mỗi phiên, nên API giới hạn mỗi lần gọi tối đa 120 ngày.
