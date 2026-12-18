**spinxstock 0.2.0** có thêm bản cho **macOS** và sửa vài lỗi của 0.1.0. Đây là app desktop phân tích **cơ bản** cổ phiếu Việt Nam (HOSE/HNX/UPCOM), dùng cá nhân.

## Có gì mới
- **Bản cho macOS**, chạy trên máy Mac chip Apple (M1 trở về sau) với macOS 15 trở lên. API key được lưu trong Keychain của macOS.
- **Tệp `SHA256SUMS.txt`** đi kèm mỗi bản phát hành, chứa mã SHA-256 của các bộ cài.

## Sửa lỗi
- **Thứ tự kỳ báo cáo:** app giờ so kỳ theo ngày kết thúc thật. Trước đây kỳ được so theo chữ, nên BCTC bán niên có thể bị coi là mới hơn BCTC cả năm của cùng năm. Việc này ảnh hưởng hai chỗ:
  - Danh sách tài liệu đưa kỳ mới nhất lên đầu, theo đúng thời gian: cả năm, rồi 9 tháng, bán niên, quý 1. Với các kỳ kết thúc cùng ngày, như quý 4 và cả năm, BCTC nạp sau đứng trước.
  - Khi cùng một con số có trong nhiều BCTC và các tiêu chí khác ngang nhau, app lấy số của BCTC có kỳ kết thúc muộn hơn.
- **Tìm kiếm trùng lặp:** nạp lại một BCTC từng để sót các đoạn cũ trong chỉ mục tìm kiếm, nên agent AI có thể nhận kết quả trùng. Lỗi này đã được sửa. Chỉ mục của dữ liệu hiện có được dựng lại tự động khi mở bản mới lần đầu.

## Nâng cấp từ 0.1.0
Trên Windows, cài đè bộ cài mới lên bản cũ. Dữ liệu và API key đã lưu giữ nguyên. Lần mở đầu tiên app tự nâng cấp cơ sở dữ liệu; bước này chỉ thêm, không xoá gì.

## Tải về

| Máy | Tệp | Yêu cầu |
|---|---|---|
| Windows | `spinxstock_0.2.0_x64-setup.exe` | Windows 10/11 64-bit và WebView2 (Windows 11 có sẵn) |
| macOS | `spinxstock_0.2.0_aarch64.dmg` | macOS 15 trở lên, máy Mac chip Apple |

Chưa có bản cho máy Mac chip Intel.

Kiểm tra tệp tải về bằng `SHA256SUMS.txt`:
- macOS, trong thư mục chứa tệp: `shasum -a 256 -c SHA256SUMS.txt --ignore-missing`
- Windows, trong PowerShell: `Get-FileHash .\spinxstock_0.2.0_x64-setup.exe`, rồi so với dòng tương ứng trong `SHA256SUMS.txt`.

## Tính năng
- **Báo cáo tài chính:**
  - Nạp BCTC dạng PDF hoặc Excel; bản scan được OCR.
  - App bóc tách bảng và kiểm tra các đẳng thức kế toán.
  - Bấm vào con số nào cũng mở được đúng trang PDF gốc.
  - Hỗ trợ doanh nghiệp theo TT200/TT99 và ngân hàng.
- **Dữ liệu thị trường:** giá cuối ngày, hồ sơ doanh nghiệp và giao dịch khối ngoại, lấy qua DNSE OpenAPI.
- **Chỉ số và định giá:** P/E, P/B, ROE, ROA, EPS, BVPS, nợ vay/VCSH…, theo quý, theo năm và 4 quý gần nhất (TTM). Mỗi chỉ số ghi rõ công thức và số liệu đầu vào.
- **Phân tích AI:**
  - Chạy bằng Claude hoặc một model cục bộ qua Ollama.
  - Báo cáo chia 3 phần tách biệt: dữ liệu thực tế, phân tích, rủi ro.
  - Mọi con số trong báo cáo đều được đối chiếu với nguồn trước khi lưu. Thiếu dữ liệu thì báo "Chưa có dữ liệu".

## Cài trên Windows
- Tải `spinxstock_0.2.0_x64-setup.exe` rồi chạy. Bộ cài chỉ cài cho người dùng hiện tại, không cần quyền admin.
- Bộ cài **chưa ký số**, nên Windows SmartScreen sẽ cảnh báo ở lần chạy đầu. Chọn **More info** › **Run anyway**.

## Cài trên macOS
1. Mở `spinxstock_0.2.0_aarch64.dmg` rồi kéo **spinxstock** vào thư mục **Applications**.
2. App **chưa được Apple công chứng (notarize)**, nên macOS chặn lần mở đầu tiên. Cách chắc chắn nhất là mở **Terminal**, chạy lệnh sau, rồi mở app như bình thường:

   ```sh
   xattr -dr com.apple.quarantine /Applications/spinxstock.app
   ```

3. Nếu không muốn dùng Terminal:
   - Mở app một lần rồi bấm **Done** ở hộp thoại cảnh báo.
   - Vào **System Settings** › **Privacy & Security**, kéo xuống dưới và bấm **Open Anyway**.
   - Nếu sau đó góc trên báo **Backend: Lỗi**, chạy lệnh ở bước 2.

## Sau khi cài
Vào **Cài đặt** để nhập API key:
- **DNSE:** để lấy giá và hồ sơ doanh nghiệp.
- **Anthropic:** để dùng Claude. Nếu dùng model cục bộ thì chọn Ollama thay thế.
- **Voyage:** chỉ cần nếu dùng embedding qua API. Embedding cục bộ cần Ollama và model `bge-m3`.

Key được lưu trong Windows Credential Manager hoặc Keychain của macOS, không ghi vào file. Lưu key xong thì bấm **Khởi động lại backend**.

Khi báo lỗi, gửi kèm log của app. Log nằm ở:
- Windows: `%APPDATA%\com.spinxstock.app\logs`
- macOS: `~/Library/Application Support/com.spinxstock.app/logs`

## Kiểm thử bản này
- Trên mỗi máy, trước khi build, đã chạy toàn bộ test Python, Rust và giao diện.
- Sau khi đóng gói, backend được kiểm thử thêm: khởi động, kết nối với app và tự tắt khi app đóng.
- **Bản macOS mới, được kiểm thử ít hơn bản Windows.** Trên Mac, các test cần BCTC mẫu được bỏ qua. Chưa chạy kiểm thử tổng thể và chưa thử nạp BCTC có OCR trên bản đã đóng gói, vì phần kiểm thử này hiện chỉ có trên Windows.

## Lưu ý
- Thông tin chỉ để tham khảo, **không phải khuyến nghị đầu tư**.
- Gọi Claude sẽ tính phí vào tài khoản Anthropic của bạn.
