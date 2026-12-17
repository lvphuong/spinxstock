# ADR 0009 — Kiến trúc giao diện (GĐ4)

- Trạng thái: Chấp nhận (GĐ4)

## Bối cảnh

GĐ4 thay màn hình demo bằng giao diện thật gồm năm màn hình: Watchlist, Doanh nghiệp (tổng quan,
BCTC, chỉ số, tài liệu, báo cáo AI), Tài liệu, Phân tích AI, Cài đặt. Giao diện phải giữ các cam kết của
app:

- con số nào cũng mở được nguồn;
- thiếu dữ liệu thì hiện "Chưa có dữ liệu";
- dữ liệu, phân tích và rủi ro tách riêng.

Webview vẫn không được thấy token backend hay API key.

## Quyết định

### Một lệnh chung `api_request`, có danh sách trắng route

Có khoảng 20 endpoint đọc/ghi. Viết một lệnh Tauri riêng cho từng endpoint thì phải sửa Rust mỗi lần
thêm màn hình. Thay vào đó webview gọi `api_request(method, path, query, body)`.

- Rust chỉ cho qua route có trong `api_routes.rs`, khớp method và từng đoạn path theo kiểu
  (mã CK, id tài liệu, id báo cáo, id task).
- Khoá query bị giới hạn ký tự và độ dài.
- Không mở các route nguy hiểm hoặc có lệnh riêng: `shutdown`, tạo run (`start_run`), luồng sự kiện
  (`follow_run`), huỷ (`cancel_run`), ảnh trang (`document_page` trả byte thô).
- Token vẫn chỉ nằm trong Rust.

### API key qua lệnh riêng, không đi qua backend

`secret_status`, `set_secret` và `delete_secret` làm việc thẳng với Windows Credential Manager
(ADR 0005). Sau khi lưu key, người dùng bấm khởi động lại backend để áp dụng.

### Chọn file từ Rust

`pick_document_files` mở hộp thoại Windows bằng `tauri-plugin-dialog` phía Rust và chỉ trả về đường
dẫn. Webview không được cấp quyền dialog/fs nào. Kéo thả dùng sự kiện drag-drop của webview, vốn đã
cho đường dẫn tuyệt đối.

### Trạng thái phía client

- `@tanstack/react-query` giữ dữ liệu server, với một `QueryClient` dùng chung
  (`state/queryClient.ts`). Khi backend khởi động lại, mọi query bị làm mới. Khi một tác vụ
  nạp/chỉ mục xong, các query tài liệu, BCTC, chỉ số và watchlist bị làm mới.
- `zustand` giữ trạng thái giao diện:
  - điều hướng (`state/nav.ts`; không dùng router vì app desktop không có URL);
  - ngăn trích dẫn;
  - tác vụ nạp tài liệu (`features/documents/jobs.ts`);
  - run phân tích đang chạy (`features/analysis/runStore.ts`).

  Hai store tác vụ nằm ngoài component, nên tiến trình không mất khi chuyển màn hình.

### Hiển thị số và trích dẫn

- Tiền tệ đến dưới dạng chuỗi thập phân. `lib/decimal.ts` định dạng bằng `BigInt`, làm tròn
  half-up giống backend (`agent/numbers.py`), nên UI và báo cáo của agent ghi cùng một con số.
  Chỉ biểu đồ mới đổi sang float.
- `Cited` là nút mở ngăn nguồn, gồm tài liệu (file, kỳ, trang, ô, trích đoạn và ảnh trang PDF thật),
  API (provider, dataset, thời điểm lấy) hoặc công thức (fact đầu vào). Giá trị `null` hiện
  "Chưa có dữ liệu".
- Báo cáo AI hiển thị bằng `react-markdown` + `remark-gfm`.
  - Dấu `[^cN]` được đổi thành chip mở đúng `Citation` của báo cáo.
  - Link ra ngoài chỉ hiện dạng chữ, không mở trình duyệt.
  - Kết quả kiểm tra số liệu (`GroundingCheck`) luôn hiện ở đầu báo cáo, kèm danh sách số chưa khớp.

### Biểu đồ SVG tự vẽ

Biểu đồ không dùng thư viện. Chỉ có ba dạng (cột nhóm, đường, cột phân kỳ), và cần đúng các quy ước
sau:

- cột ≤ 24 px, đầu dữ liệu bo 4 px, khe 2 px;
- đường 2 px;
- một trục y;
- chú thích khi có ≥ 2 chuỗi;
- tooltip khi rê chuột;
- nút xem dạng bảng ở mọi biểu đồ;
- bấm cột để mở nguồn.

Bảng màu là bảng tham chiếu đã kiểm tra mù màu (light/dark chọn riêng). Kỳ thiếu dữ liệu vẫn có chỗ
trên trục và hiện "Chưa có dữ liệu" trong tooltip. Không nối hai kỳ không liền nhau như thể liên tục.

### Chạy giao diện trong trình duyệt khi phát triển

Khi không có Tauri, `ipc/web.ts` gọi `/v1/*` qua proxy của Vite. Proxy gắn token từ biến môi trường,
và SSE được đọc bằng fetch stream. Cách này cho phép kiểm tra giao diện với backend thật. Các lệnh chỉ
có ở desktop (key, chọn file) báo lỗi rõ ràng.

## Hệ quả

- (+) Thêm màn hình mới chỉ cần thêm một dòng vào danh sách trắng route, không cần lệnh Rust mới.
- (+) Bundle không có thư viện biểu đồ. Mọi định dạng số có test đối chiếu với backend.
- (−) Danh sách trắng route phải được cập nhật cùng lúc với API backend (test Rust kiểm tra các route
  đã khai báo).
- (−) Bundle JS khoảng 530 kB (chủ yếu React + markdown). Không chia nhỏ vì app nạp từ đĩa.
