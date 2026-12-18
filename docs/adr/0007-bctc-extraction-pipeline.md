# ADR 0007 — Bóc tách BCTC từ tài liệu công bố (PDF, ảnh quét, Excel)

- Trạng thái: Chấp nhận (GĐ2)

## Bối cảnh

Số liệu BCTC phải trích dẫn được tới trang, bảng và ô của tài liệu gốc. Thực tế các file có
nhiều dạng:

- PDF có lớp chữ;
- PDF scan, hoặc PDF có font cũ không trích được chữ;
- Excel.

Mẫu biểu cũng khác nhau: doanh nghiệp theo TT200/2014 hoặc TT99/2025 (hiệu lực từ 01/01/2026),
ngân hàng theo mẫu NHNN không có cột "Mã số". Ngoài ra còn gặp cột kỳ quý/luỹ kế, cột trình bày
lại và phụ lục đối chiếu.

## Quyết định

Pipeline nằm trong `documents/`. Một trang (PDF, OCR hay sheet Excel) đều quy về `PageText`, tức
một danh sách hộp chữ có toạ độ:

1. **Đọc trang** (`pdf.py`):
   - Ưu tiên lớp chữ.
   - Nếu trang được phân loại là scan hoặc font hỏng thì OCR bằng **RapidOCR PP-OCRv5**.
   - Kết quả OCR được cache theo `sha256/trang/engine`, để lần nạp lại không phải OCR nữa.
   - Trên Windows, sidecar tắt EcoQoS throttling cho chính nó. Nếu không tắt, OCR chạy nền chậm
     đi nhiều lần.
2. **Excel** (`excel.py`):
   - Ô được dàn thành hộp chữ theo độ rộng cột: số căn phải, chữ căn trái.
   - Một sheet có nhiều báo cáo thì được cắt thành nhiều trang ảo tại mỗi tiêu đề.
   - Giá trị lấy từ kết quả công thức Excel đã lưu.
   - Trích dẫn ghi "Sheet 'CDKT', dòng 23".
   - File `.xls` cũ: yêu cầu lưu lại thành `.xlsx`.
3. **Phân loại** (`classify.py`):
   - tiêu đề báo cáo, kỳ báo cáo, chế độ kế toán, phạm vi hợp nhất/riêng lẻ;
   - trạng thái kiểm toán/soát xét (so khớp mờ để chịu lỗi OCR).
4. **Bảng** (`statements.py`):
   - cột giá trị, cột mã số, cột thuyết minh;
   - tiêu đề cột, kể cả tiêu đề nhóm như "Quý III" phủ lên nhiều cột;
   - dòng nhãn bị xuống dòng;
   - số dính nhau do OCR, ví dụ "(a)(b)";
   - sửa dấu phân cách thừa, ví dụ "24.615.031.864.1.40".
5. **Kỳ của cột** (`periods.py`):
   - Lấy từ tiêu đề riêng của cột trước, rồi tới tiêu đề nhóm, rồi ngữ cảnh trang.
   - Hai cột cùng kỳ trên một trang: bỏ cột trùng và cảnh báo.
6. **Chuẩn hoá chỉ tiêu** (`mapping.py`, `taxonomy.py`, `bank_taxonomy.py`):
   - Doanh nghiệp: theo mã số in trên báo cáo, đối chiếu thêm tên.
   - Ngân hàng: không có mã số, nên căn dòng với mẫu chuẩn bằng quy hoạch động trên độ giống tên.
7. **Kiểm tra** (`validate.py`):
   - Các đẳng thức kế toán, ví dụ 270 = 100 + 200, 440 = 300 + 400, LCTT cuối kỳ = BCĐKT 110.
   - Mỗi số có một trạng thái:

     | Trạng thái | Nghĩa |
     |---|---|
     | `verified` | Có đẳng thức xác nhận |
     | `unverified` | Không có đẳng thức nào kiểm được |
     | `conflict` | Đẳng thức sai |
     | `missing` | Ô không đọc được |

   - Với ô không đọc được, giá trị suy ra từ đẳng thức chỉ ghi vào phần ghi chú để tham khảo.
     Nó **không** thay số in trên báo cáo.
8. **Phụ lục đối chiếu và trình bày lại** ("đã công bố", "chênh lệch") bị bỏ qua, có cảnh báo.
   Cột được ghi "trình bày lại" thì đánh dấu trên fact.
9. **Lưu trữ** (`storage/db.py`):
   - Nạp lại cùng một file thì thay thế bản cũ.
   - Khi nhiều tài liệu cùng có một chỉ tiêu cho một kỳ, chọn theo thứ tự:
     1. số dùng được (`verified`, rồi `unverified`) thắng `conflict`/`missing`;
     2. số trình bày lại thắng số công bố ban đầu;
     3. tài liệu của chính kỳ đó thắng cột so sánh ở tài liệu khác;
     4. đã kiểm toán, rồi soát xét, thắng chưa kiểm toán;
     5. tài liệu mới hơn thắng: kỳ báo cáo kết thúc muộn hơn (9 tháng thắng bán niên; báo cáo
        năm ngang báo cáo quý 4), rồi tới lần nạp muộn hơn. Trước S1 bước này so kỳ theo chuỗi
        nên `2025Q4` thắng `2025FY` và `2025H1` thắng `20259M`.
   - Mỗi tài liệu ghi `extractor_version` (hằng `EXTRACTOR_VERSION`); tăng hằng này mỗi khi
     kết quả bóc tách đổi ([ADR 0011](0011-team-server.md)).

**Bộ tính chỉ số** (`analytics/engine.py`) chỉ dùng fact `verified`/`unverified`. Chỉ số nào có
đầu vào `unverified` thì cũng là `unverified`. Thiếu đầu vào thì chỉ số là `missing` kèm lý do.

Cách suy ra kỳ:

- Quý suy từ luỹ kế: Q3 = 9T − 6T, Q1 = 6T − Q2, Q4 = Năm − 9T.
- TTM = luỹ kế năm nay + năm trước − luỹ kế cùng kỳ năm trước.

Ngân hàng có thêm các chỉ số:

| Chỉ số | Ghi chú |
|---|---|
| NIM | Xấp xỉ trên tài sản sinh lãi |
| CIR | |
| Cho vay / Tiền gửi khách hàng | Giản đơn, không phải LDR theo quy định NHNN |
| Chi phí tín dụng | |

## Hệ quả

- (+) Số nào cũng truy được tới trang/ô gốc, kèm trạng thái kiểm chứng. LLM không làm toán.
- (+) PDF, ảnh quét và Excel dùng chung một pipeline và một bộ test.
- (−) Chưa bóc tách báo cáo thay đổi vốn chủ sở hữu, mẫu công ty chứng khoán (TT334) và mẫu
  bảo hiểm.
- (−) Ô OCR sai mà không có đẳng thức nào kiểm thì vẫn là `unverified`. UI và agent phải hiển thị
  rõ trạng thái này.
