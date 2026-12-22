# ADR 0012 — Danh mục đầu tư: sổ giao dịch local, tính lại từ sổ

- Trạng thái: Chấp nhận về thiết kế (2026-12-21). Triển khai theo giai đoạn P1–P3, mỗi giai đoạn
  chờ xác nhận.
- Thiết kế chi tiết: [`docs/portfolio.md`](../portfolio.md).

## Bối cảnh

Tới S7, spinxstock đã có watchlist, BCTC đã bóc tách, bộ tính chỉ số, giá EOD và agent phân tích.
App vẫn chưa có khái niệm **danh mục**: chưa có vị thế, giá vốn, lãi/lỗ hay hiệu suất. Trong repo
chưa có mã nào về chuyện này.

Người dùng muốn quản trị danh mục ngay trên app local, gắn với thế mạnh sẵn có là phân tích cơ
bản: mỗi mã đang nắm có số liệu BCTC, chỉ số và định giá đi kèm.

Giới hạn dữ liệu hiện có:

- **Giá DNSE chưa điều chỉnh** theo sự kiện quyền (`adjusted = null`, ADR 0006).
- **Không có dữ liệu sự kiện quyền:** cổ tức, chia tách, phát hành thêm.
- Không có dữ liệu chỉ số (VNINDEX).
- Không có lịch nghỉ lễ.
- DNSE không trả ngành.
- Prompt của agent cấm khuyến nghị mua/bán/nắm giữ và tỷ trọng danh mục (`agent/prompt.py`).

Lựa chọn người dùng chốt ngày 2026-12-21:

1. Ghi nhận bằng **sổ giao dịch**, không chỉ nhập vị thế hiện tại.
2. Dữ liệu vào bằng **nhập tay** và **file sao kê của CTCK**, làm trước **DNSE, file Excel**.
3. **Không dùng AI** cho danh mục ở giai đoạn đầu. Không gửi danh mục cho LLM.
4. Khi đã đăng nhập máy chủ nhóm, việc cập nhật giá cho các mã trong danh mục **đi chung luồng
   hiện có** (máy chủ nhóm trước, rồi DNSE). Máy chủ thấy mã và khoảng ngày; số lượng, giá vốn và
   giao dịch không bao giờ rời máy.

## Quyết định

### Sổ giao dịch là nguồn duy nhất, mọi thứ khác tính lại

- Chỉ lưu **giao dịch**, không lưu vị thế. Vị thế, giá vốn, lãi/lỗ, cổ tức và tiền mặt là kết quả
  của một hàm thuần `replay(transactions)`. Hàm này phát lại sổ theo ngày. Trong một ngày, phần
  được hưởng ở ngày GDKHQ tính trước, rồi tới các khoản vào (mua, số dư đầu kỳ, nộp tiền), rồi
  các khoản ra (bán, chuyển ra, rút tiền). Cùng nhóm thì theo thứ tự nhập (`seq`). Nhờ vậy bán
  T+0 hay bán đúng ngày GDKHQ không bị báo âm giả.
- Sổ cá nhân nhỏ (vài trăm đến vài nghìn dòng), nên phát lại mỗi lần đọc vẫn nhanh. Nhờ vậy không
  có trạng thái dẫn xuất nào bị lệch khi người dùng sửa một giao dịch cũ.
- Mỗi lần thêm, sửa hay xoá đều phát lại cả sổ. Nếu ở bất kỳ thời điểm nào số lượng một mã bị âm
  thì thao tác bị từ chối (422) với thông báo nêu rõ mã, ngày và số đang nắm.

### Loại giao dịch

| Loại | Ý nghĩa |
|---|---|
| `BUY`, `SELL` | Mua, bán |
| `OPENING` | Số dư đầu kỳ hoặc chuyển vào, kèm giá vốn. Đây là đường khởi tạo nhanh cho cổ phiếu đang nắm mà không có lịch sử |
| `TRANSFER_OUT` | Chuyển chứng khoán ra |
| `DIVIDEND_CASH` | Cổ tức tiền |
| `DIVIDEND_STOCK` | Cổ tức cổ phiếu, cổ phiếu thưởng, tách cổ phiếu |
| `RIGHTS` | Mua cổ phiếu phát hành thêm theo quyền |
| `DEPOSIT`, `WITHDRAW` | Nộp, rút tiền |
| `FEE`, `INTEREST` | Phí khác (lưu ký, lãi vay…), lãi tiền gửi |

- Sự kiện quyền có **ngày GDKHQ** (tuỳ chọn, để trống thì tính như ngày nhận) và **ngày nhận**.
  Từ GDKHQ, số cổ phiếu hoặc số tiền được hưởng
  được tính vào giá trị danh mục ("chờ về" / "phải thu"). Nhờ vậy NAV không bị tụt giả khi giá
  điều chỉnh ở ngày GDKHQ.
- **Số chính thức là số người dùng nhập hoặc số trên sao kê.** Form có ô trợ giúp ("đ/cp × SL",
  "tỷ lệ a:b") nhưng chỉ gợi ý. App không tự áp quy tắc làm tròn phần lẻ.

### Quy ước tính

- **Giá vốn bình quân gia quyền di động, đã gồm phí mua.** Phí và thuế khi bán trừ vào tiền bán.
  Lãi đã thực hiện = `SL × giá − phí − thuế − SL × giá vốn BQ`.
- **Cổ tức tiền là thu nhập**, không trừ vào giá vốn. Cổ tức cổ phiếu tăng số lượng, giữ nguyên
  tổng giá vốn, nên giá BQ giảm.
- Tính bằng `Decimal`. Số lượng là số nguyên. Tiền làm tròn tới đồng. Qua IPC dùng `DecimalStr`.
- **Không đoán biểu phí hay thuế suất.** Tỷ lệ phí và thuế của từng danh mục để trống mặc định, chỉ
  dùng để điền sẵn form. Số thật lấy từ người dùng hoặc từ sao kê.

### Định giá và hiệu suất

- Giá trị = số lượng được hưởng × giá đóng cửa mới nhất (`LastClose`, có `ApiSource`). Giá chưa
  điều chỉnh là đúng cho việc này, vì số lượng đã được sổ điều chỉnh theo sự kiện quyền.
- **Thiếu giá thì `null`, không tính bằng 0.** Tổng danh mục khi đó mang `partial = true` và danh
  sách mã thiếu giá.
- Hiệu suất (P3):
  - NAV hằng ngày, lấy lịch giao dịch từ chính các ngày có nến giá;
  - TWR nối chuỗi theo dòng tiền ngoài;
  - XIRR từ dòng tiền của nhà đầu tư.

  Chưa so sánh với VNINDEX vì chưa có dữ liệu chỉ số.
- Chỉ số cơ bản gộp (P3), mỗi chỉ số có `ComputedSource` và ghi độ phủ:
  - **P/E** = Σ giá trị / Σ(giá trị ÷ P/E), chỉ tính các mã có P/E > 0;
  - **P/B** gộp tương tự;
  - **ROE** bình quân theo giá trị.
- *Ghi chú khi làm P3 (22/12/2026):*
  - Lợi suất phiên = (NAV + vốn ra) / (NAV phiên trước + vốn vào) − 1: tiền vào tính từ đầu phiên,
    tiền ra rời đi cuối phiên. Công thức `(NAV_t − CF_t) / NAV_{t−1}` trong thiết kế không dùng
    được ở ngày mua đầu tiên (NAV trước bằng 0).
  - Chỉ số gộp là model riêng `PortfolioMetric`, không phải `Metric`, vì `Metric` bắt buộc có mã
    và kỳ báo cáo.
  - Mã không có phiên được giữ giá gần nhất tối đa 30 ngày (7 ngày ở cuối dữ liệu); lâu hơn thì
    NAV là `null`. Ngưỡng cảnh báo sự kiện quyền là giảm hơn 15% trong một phiên (vượt biên độ
    của mọi sàn), thay cho 20% trong thiết kế.
  - Giá lịch sử chỉ tải khi người dùng bấm. Khoảng hỏi bắt đầu từ đầu quý và kết thúc hôm nay,
    để máy chủ nhóm không suy ra được ngày mua hay ngày bán.

### Nhập sao kê

- Bộ đọc theo giao diện `StatementParser` (`detect`, `parse`). Bộ đầu tiên là **DNSE `.xlsx`**,
  dựng từ một file thật của người dùng. Fixture trong repo là bản giả cùng cấu trúc, không chứa số
  tài khoản hay số liệu thật.
- Có thêm **CSV mẫu của spinxstock**, dùng chung cho xuất và nhập lại, tức là sao lưu và khôi phục.
- Luồng hai bước, không giữ trạng thái giữa hai lần gọi:
  1. **xem trước**: từng dòng có trạng thái mới / trùng / lỗi / không hỗ trợ;
  2. **nhập**: đọc lại file và đối chiếu sha256 với lần xem trước.
- **Chống trùng** bằng `dedup_key`. Khoá này lấy từ số hiệu lệnh trên sao kê nếu có, nếu không thì
  là băm của (ngày, loại, mã, SL, giá, tiền). Ràng buộc `UNIQUE(portfolio_id, dedup_key)`.
- **Thang đơn vị giá không đoán.** Chỉ nhận thang (1 hoặc 1.000) làm `SL × giá` khớp cột giá trị;
  không khớp thì đánh dấu dòng lỗi.
- **Không chép file sao kê** vào thư mục dữ liệu. Chỉ lưu tên file và sha256.
- *Ghi chú khi làm P2 (21/12/2026), từ file DNSE thật:*
  - Lịch sử lệnh DNSE **không có số hiệu lệnh**, nên khoá chống trùng là băm của thời điểm đặt lệnh
    (đến mili giây) cùng ngày, loại, mã, SL và giá khớp.
  - Lệnh được nhận theo **khối lượng khớp**, không theo trạng thái (khớp một phần vẫn mang trạng
    thái "Hết hiệu lực").
  - Cột "Giá trị khớp" có thể bằng 0, nên đơn vị giá được xác nhận bằng giá trị hoặc bằng phí ×
    tỷ lệ; không xác nhận được thì là lỗi, vẫn không đoán.
  - Trạng thái "không hỗ trợ" trong thiết kế đổi thành **bỏ qua** (kèm lý do): dòng không phải giao
    dịch cần nhập, ví dụ tiền mua đã có trong lịch sử lệnh.
  - Giao dịch tiền cho cổ tức tiền (số thực nhận, không có ngày GDKHQ), lãi tiền gửi và phí. Sự
    kiện quyền và danh mục hiện tại không xuất được từ EntradeX, nên vẫn nhập tay hoặc dùng Số dư
    đầu kỳ.

### Riêng tư

- Tính năng danh mục **không có mã nào của máy chủ nhóm**. Nó chỉ gọi `MarketService` như mọi màn
  khác. Bảng danh mục không có `OutboxKind` và không bao giờ vào outbox.
- Agent không đọc bảng danh mục: không thêm công cụ, không đổi prompt.
- Log chỉ ghi id và số đếm, không ghi số lượng hay số tiền.
- Xuất CSV do **Rust** làm: Rust mở hộp thoại lưu, gọi route xuất nội bộ của sidecar rồi tự ghi
  file. Route xuất không nằm trong danh sách trắng của webview, và đường dẫn ghi không bao giờ đến
  từ webview.

## Hệ quả

- (+) Một nguồn sự thật duy nhất. Sửa sai ở một giao dịch cũ thì mọi số liệu sau đó tự đúng lại.
- (+) Danh mục nằm cạnh BCTC và chỉ số: thấy ngay mã nào chưa có BCTC, P/E/P/B/ROE gộp kèm độ phủ.
- (+) Không lộ dữ liệu cá nhân ra máy chủ nhóm hay LLM. Chế độ chạy độc lập không đổi.
- (−) **Sự kiện quyền phải nhập tay** hoặc lấy từ sao kê. Quên nhập thì số lượng và NAV sai từ ngày
  GDKHQ. P3 thêm gợi ý kiểm tra khi giá giảm mạnh qua đêm mà sổ không có sự kiện quyền.
- (−) **Định dạng sao kê DNSE có thể đổi.** `detect()` phải báo rõ khi không nhận ra file. File
  `.xls` cũ cần thêm thư viện; việc đó phải hỏi trước.
- (−) **Giá vốn có thể lệch số CTCK hiển thị**, vì cách tính phí khác nhau. Màn xem trước ghi rõ
  quy ước của app.
- (−) Chưa có so sánh VNINDEX, phân bổ theo ngành, ký quỹ/margin.
