# Danh mục đầu tư — thiết kế

Quyết định và lý do: [ADR 0012](adr/0012-portfolio-ledger.md). Tài liệu này mô tả chi tiết nghiệp
vụ, dữ liệu, API, giao diện và kiểm thử.

Ràng buộc chung, áp dụng ở mọi giai đoạn:

- **Chế độ chạy độc lập không đổi.** Danh mục chạy được khi không đăng nhập máy chủ nhóm và khi
  chưa có key DNSE (dùng giá đã cache, thiếu thì báo rõ).
- **Không bịa số.** Thiếu giá thì giá trị là `null`, kèm lý do; không bao giờ tính bằng 0.
- **Tiền là `DecimalStr`, đơn vị VND.** Tính toán bằng `Decimal`.
- **Dữ liệu danh mục không rời máy.** Không lên máy chủ nhóm, không vào LLM.

## 1. Danh mục

- Có thể có nhiều danh mục, ví dụ mỗi tài khoản CTCK một danh mục.
- Mỗi danh mục có:
  - tên;
  - CTCK (tuỳ chọn);
  - `track_cash`: có theo dõi tiền mặt không;
  - tỷ lệ phí mua, phí bán, thuế bán (%).
- Các tỷ lệ **chỉ dùng để điền sẵn form** và để trống mặc định. App không tự đoán biểu phí hay thuế
  suất.
- Khi tắt `track_cash`, danh mục chỉ gồm cổ phiếu. Dòng tiền của nhà đầu tư khi đó là tiền mua,
  tiền bán và cổ tức nhận được.

## 2. Giao dịch

### 2.1 Loại và trường

| Loại | Nhãn | Trường bắt buộc | Tuỳ chọn | Tác động |
|---|---|---|---|---|
| `BUY` | Mua | mã, ngày, SL, giá | phí | SL tăng; giá vốn tăng `SL×giá + phí`; tiền giảm cùng số đó |
| `SELL` | Bán | mã, ngày, SL, giá | phí, thuế | SL giảm; lãi đã thực hiện = `SL×giá − phí − thuế − SL×giá BQ`; tiền tăng `SL×giá − phí − thuế` |
| `OPENING` | Số dư đầu kỳ / chuyển vào | mã, ngày, SL, giá vốn BQ (được bằng 0) | — | Như mua nhưng không động tới tiền |
| `TRANSFER_OUT` | Chuyển ra | mã, ngày, SL | — | SL giảm; giá vốn giảm `SL×giá BQ`; không tính lãi/lỗ |
| `DIVIDEND_CASH` | Cổ tức tiền | mã, ngày nhận, số tiền | ngày GDKHQ, thuế khấu trừ | Thu nhập `số tiền − thuế`. Từ GDKHQ tới ngày nhận là phải thu; tiền tăng ở ngày nhận |
| `DIVIDEND_STOCK` | Cổ tức CP / thưởng / tách | mã, ngày về, SL nhận | ngày GDKHQ | SL tăng từ GDKHQ ("chờ về" tới ngày về); giá vốn giữ nguyên nên giá BQ giảm |
| `RIGHTS` | Mua CP phát hành thêm | mã, ngày nộp tiền, SL, giá phát hành | ngày GDKHQ, ngày về, phí | Như mua, ở ngày nộp tiền; "chờ về" tới ngày về nếu có |
| `DEPOSIT` / `WITHDRAW` | Nộp / rút tiền | ngày, số tiền | — | Tiền tăng / giảm; là dòng tiền ngoài |
| `FEE` | Phí khác | ngày, số tiền | — | Tiền giảm, cộng vào phí khác. Dùng cho phí lưu ký, lãi vay… Không gắn mã |
| `INTEREST` | Lãi tiền gửi | ngày, số tiền | thuế khấu trừ | Tiền tăng `số tiền − thuế`; thu nhập |

- Ngày GDKHQ để trống thì tính như ngày nhận (ngày giao dịch). GDKHQ phải trước hoặc bằng ngày
  nhận; ngày về của quyền mua phải sau hoặc bằng ngày nộp tiền.
- Trường không thuộc loại giao dịch bị từ chối ("Giao dịch Mua không dùng số tiền."), để sổ
  không chứa số thừa gây hiểu nhầm.

Trường chung: `note`; `source` (`manual` | `import`); `import_id`; `created_at`, `updated_at`.

### 2.2 Quy ước tính

- **Giá vốn bình quân gia quyền di động, đã gồm phí mua.** Phí và thuế khi bán trừ vào tiền bán.
- **Cổ tức tiền là thu nhập**, không trừ vào giá vốn.
- **Lãi/lỗ tổng** = chưa thực hiện + đã thực hiện + cổ tức (sau thuế) + lãi tiền gửi − phí khác.
- **Số học:**
  - Tính bằng `Decimal`.
  - Số lượng là số nguyên dương; lô lẻ hợp lệ.
  - Số tiền làm tròn tới đồng.
  - Giá BQ giữ đủ độ chính xác, chỉ làm tròn khi hiển thị.
- **Thứ tự phát lại:** theo ngày. Trong một ngày:
  1. phần được hưởng của cổ tức và quyền có GDKHQ là ngày đó;
  2. các khoản vào: mua, số dư đầu kỳ, quyền mua, cổ phiếu về, nộp tiền, nhận cổ tức, lãi;
  3. các khoản ra: bán, chuyển ra, rút tiền, phí.

  Cùng nhóm thì theo `seq` (thứ tự nhập trong ngày; khi nhập sao kê thì theo thứ tự dòng). Nhờ
  vậy mua rồi bán trong ngày, hay bán đúng ngày GDKHQ, không bị báo âm giả.
- **Sửa ngày một giao dịch** thì nó xếp cuối ngày mới; giữ nguyên ngày thì giữ thứ tự.
- **Kiểm tra:** mỗi lần thêm, sửa hoặc xoá đều phát lại toàn bộ sổ. Nếu ở bất kỳ thời điểm nào số
  lượng một mã bị âm thì từ chối với 422, ví dụ: "Bán 500 HPG ngày 12/03/2026 vượt số đang nắm
  (300)."

  Khi `track_cash` bật, tiền mặt âm **không bị chặn** vì có thể do người dùng chưa nhập khoản nộp
  tiền. Thay vào đó app ghi chú "tiền mặt âm từ ngày …".
- **Sự kiện quyền:** số chính thức là số người dùng nhập hoặc số trên sao kê. Form có ô trợ giúp:
  - cổ tức tiền: `đ/cp × SL nắm tại ngày trước GDKHQ`;
  - cổ tức CP: `tỷ lệ a:b × SL nắm`, làm tròn xuống.

  Ô trợ giúp chỉ gợi ý, người dùng sửa được.

### 2.3 Kết quả phát lại (`LedgerState`)

Theo từng mã:

- SL được hưởng;
- SL chờ về;
- giá vốn;
- giá BQ;
- lãi đã thực hiện;
- cổ tức đã nhận và phải thu;
- id các giao dịch của mã (để mở chi tiết).

Toàn danh mục:

- tiền mặt (nếu theo dõi);
- tổng phí, tổng thuế;
- lãi tiền gửi;
- vốn góp ròng;
- danh sách vị thế đã đóng (SL = 0 nhưng còn lãi đã thực hiện hoặc cổ tức).

## 3. Định giá

- **Giá trị mã** = SL được hưởng (gồm phần chờ về đã qua GDKHQ) × giá đóng cửa mới nhất.
  - Giá là `LastClose`, mang `ApiSource` và hiển thị qua `Cited`.
  - Giá chưa điều chỉnh là đúng cho phép tính này, vì số lượng đã được sổ điều chỉnh theo sự kiện
    quyền.
- **Lãi/lỗ chưa thực hiện** = giá trị − giá vốn.
- **Tỷ trọng** = giá trị ÷ tổng giá trị cổ phiếu.
- **Mã chưa có giá:** giá trị và lãi/lỗ của mã đó là `null`. Vì tổng giá trị khi đó chưa biết,
  **tỷ trọng của mọi mã cũng là `null`** (chia cho tổng các mã có giá sẽ làm tỷ trọng sai). Tổng
  mang `partial = true` và `missing_prices`; giá trị, NAV và lãi/lỗ tổng là `null`. UI ghi "thiếu
  giá N mã".
- **Mã có giá cũ** hơn phiên cuối, ví dụ do ngừng giao dịch, thì có ghi chú kèm ngày giá.
- **Cách lấy giá** giống watchlist:
  - Khi `refresh` và có key DNSE hoặc máy chủ nhóm sẵn sàng (`market().available`), gọi
    `MarketService.prices`.
  - Nếu không thì chỉ đọc cache.
  - Lỗi lấy giá ghi thành ghi chú, không làm hỏng cả màn.
- **Phân bổ:** theo mã và theo sàn (từ hồ sơ). Theo ngành để sau, vì DNSE không trả ngành.

## 4. Hiệu suất (P3, đã làm)

Mã: `portfolio/performance.py` (hàm thuần), `services/portfolio.performance_view`.

- **Lịch phiên** là hợp các ngày có nến giá của mọi mã trong sổ, từ ngày đầu tiên sổ có sự kiện, nên
  không cần danh sách ngày lễ. Sổ được phát lại một lượt qua các phiên (`ledger.replay_days`).
- **NAV cuối phiên t** = Σ SL_i(t) × giá đóng cửa_i(t) + cổ tức tiền phải thu(t) + tiền mặt(t)
  (nếu theo dõi).
  - Mã không có phiên hôm đó (tạm ngừng giao dịch): dùng giá đóng cửa gần nhất và đánh dấu
    (`carried`), tối đa **30 ngày** khi sau đó còn có giá, **7 ngày** ở cuối dữ liệu.
  - Quá các mức đó, hoặc trước nến đầu tiên của mã: NAV phiên đó là `null` (không bao giờ tính bằng
    0), mã nằm trong `missing_prices`.
- **Vốn vào / ra** (phía nhà đầu tư), gán vào phiên đầu tiên từ ngày giao dịch trở đi:

  | Chế độ | Vào | Ra |
  |---|---|---|
  | `track_cash` | nộp tiền; `OPENING` theo giá đóng cửa phiên đó | rút tiền; `TRANSFER_OUT` theo giá đóng cửa |
  | không theo dõi tiền | tiền mua và quyền mua (gồm phí), phí khác, `OPENING` | tiền bán (trừ phí, thuế), cổ tức tiền và lãi nhận về, `TRANSFER_OUT` |

  Giao dịch sau phiên cuối có giá chưa được tính, có ghi chú.
- **Lợi suất phiên** r_t = (NAV_t + Ra_t) / (NAV_{t−1} + Vào_t) − 1: tiền vào làm việc từ đầu phiên,
  tiền ra rời đi cuối phiên. Nhờ vậy ngày mua đầu tiên (NAV trước bằng 0) và ngày bán hết (NAV sau
  bằng 0) đều tính đúng. Phiên NAV `null` thì phiên có NAV kế tiếp nối thẳng với phiên có NAV
  trước đó, cộng dồn vốn vào/ra ở giữa. Mẫu ≤ 0 hoặc NAV âm (tiền mặt âm) thì bỏ qua phiên đó và
  cảnh báo.
- **TWR** = Π (1 + r_t) − 1, tính từ cuối phiên liền trước ngày bắt đầu khoảng. Chỉ năm hoá khi
  khoảng dài từ 365 ngày.
- **XIRR**: −NAV đầu khoảng (nếu > 0), vốn vào (âm) và ra (dương) theo phiên, +NAV cuối. Cơ sở 365
  ngày như Excel. Newton, không hội tụ thì chia đôi; không có nghiệm, thiếu NAV đầu/cuối hoặc khoảng
  dòng tiền ngắn hơn 30 ngày thì `null` kèm lý do.
- **Lợi suất theo tháng**: nối các r_t trong tháng. Tháng đầu (sổ bắt đầu giữa tháng hoặc khoảng bắt
  đầu giữa tháng), tháng đang chạy và tháng có phiên thiếu NAV được đánh dấu chưa trọn.
- **Cảnh báo sự kiện quyền có thể bị quên:** một mã đang nắm có giá đóng cửa giảm **hơn 15%** so
  với phiên trước (vượt biên độ của mọi sàn), và sổ không có cổ tức cổ phiếu/quyền mua với ngày
  GDKHQ trong khoảng đó → gợi ý thêm "Cổ tức cổ phiếu". Tối đa 10 gợi ý. App không tự sửa sổ.
- **Giá lịch sử:** mặc định chỉ đọc cache. "Tải giá lịch sử" (`refresh=true`) gọi
  `MarketService.prices` cho từng mã, chỉ lấy phần còn thiếu. Khoảng hỏi bắt đầu từ **đầu quý**
  chứa (ngày đầu tiên của mã − 30 ngày) và kết thúc hôm nay, nên khi hỏi qua máy chủ nhóm, khoảng
  ngày không trùng ngày mua hay ngày bán nào.
- **Chưa so sánh với VNINDEX** vì chưa có dữ liệu chỉ số; ghi chú luôn hiện.

## 5. Cơ bản gộp (P3, đã làm)

Mã: `portfolio/fundamentals.py`, gọi trong `portfolio_view`.

- **Mỗi mã:** các chỉ số chính qua `latest_key_metrics`, kỳ BCTC mới nhất, số tài liệu. Thiếu BCTC
  thì bảng ghi "Chưa nạp BCTC" kèm nút sang màn Tài liệu.
- **Danh mục:**

  | Chỉ số | Công thức | `formula_id` |
  |---|---|---|
  | P/E | Σ giá trị / Σ (giá trị ÷ P/E), chỉ mã có P/E > 0 | `portfolio.pe_weighted` |
  | P/B | Σ giá trị / Σ (giá trị ÷ P/B), chỉ mã có P/B > 0 | `portfolio.pb_weighted` |
  | ROE | Σ (giá trị × ROE) / Σ giá trị (ROE âm vẫn tính) | `portfolio.roe_weighted` |

- Mỗi chỉ số gộp là một **`PortfolioMetric`**, không phải `Metric`: `Metric` bắt buộc có mã và kỳ
  báo cáo, mà danh mục không có. Gồm:
  - `ComputedSource` với `input_fact_ids` là id các `Metric` theo mã đã dùng;
  - **độ phủ**: % giá trị (phần đã có giá) nằm trong phép tính;
  - mã bị loại kèm lý do: chưa có giá, chưa có BCTC, lỗ 4 quý (EPS ≤ 0), vốn chủ sở hữu ≤ 0, hoặc
    lý do engine ghi cho chỉ số thiếu;
  - `SHARES_NOTE` cho P/E và P/B.

  Không mã nào tính được thì `value = null`.

## 6. Dữ liệu (SQLite, migration v5 `_portfolio_tables`)

```sql
CREATE TABLE IF NOT EXISTS portfolios (
    id TEXT PRIMARY KEY,                 -- pf_<16 hex>
    name TEXT NOT NULL,
    position INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    portfolio_json TEXT NOT NULL         -- hợp đồng Portfolio
);
CREATE TABLE IF NOT EXISTS portfolio_imports (
    id TEXT PRIMARY KEY,                 -- imp_<16 hex>
    portfolio_id TEXT NOT NULL REFERENCES portfolios(id) ON DELETE CASCADE,
    file_name TEXT NOT NULL,
    file_sha256 TEXT NOT NULL,
    parser TEXT NOT NULL,
    imported_at TEXT NOT NULL,
    added INTEGER NOT NULL,
    skipped INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS portfolio_transactions (
    id TEXT PRIMARY KEY,                 -- tx_<16 hex>
    portfolio_id TEXT NOT NULL REFERENCES portfolios(id) ON DELETE CASCADE,
    trade_date TEXT NOT NULL,
    seq INTEGER NOT NULL,
    kind TEXT NOT NULL,
    ticker TEXT,
    dedup_key TEXT,
    import_id TEXT REFERENCES portfolio_imports(id) ON DELETE SET NULL,
    tx_json TEXT NOT NULL,               -- hợp đồng Transaction
    UNIQUE (portfolio_id, dedup_key)
);
CREATE INDEX IF NOT EXISTS portfolio_tx_order ON portfolio_transactions(portfolio_id, trade_date, seq);
CREATE INDEX IF NOT EXISTS portfolio_tx_ticker ON portfolio_transactions(portfolio_id, ticker);
```

- **Migration:** theo quy tắc hiện có, chỉ thêm và idempotent. `SCHEMA_VERSION` từ 4 lên 5.
- **Không lưu vị thế.** Mọi thứ tính lại từ sổ.
- **Không chép file sao kê.** Chỉ giữ tên file và sha256.
- **Lưu trữ:** `portfolio/store.py` (`PortfolioStore`, theo mẫu `rag/store.py`: một lớp riêng
  dùng `Database.transaction()` và `query()`, không thêm hàm vào `Database`). Hàm: `portfolios()`,
  `get()`, `name_taken()`, `create()`, `update()`, `delete()`, `transactions()`, `add()`,
  `update_transaction()`, `delete_transaction()`. P2 thêm ghi lần nhập và `dedup_keys`.
  - Mọi thay đổi sổ chạy trong một transaction.
  - Việc kiểm tra bằng phát lại làm ngay trong transaction đó, nên một lần nhập sao kê hoặc thành
    công trọn vẹn, hoặc không thay đổi gì.

## 7. Hợp đồng (`spinx_contracts/portfolio.py`)

| Model | Nội dung |
|---|---|
| `PortfolioId`, `TransactionId` | `^pf_[0-9a-f]{16}$`, `^tx_[0-9a-f]{16}$` |
| `PortfolioInput`, `Portfolio` | tên, CTCK, `track_cash`, tỷ lệ phí/thuế (`DecimalStr`, %, tuỳ chọn); `Portfolio` thêm `id`, `created_at` |
| `TransactionKind` | enum ở mục 2.1 |
| `TransactionInput`, `Transaction` | các trường ở mục 2.1. `model_validator` kiểm trường bắt buộc theo loại, SL nguyên dương, giá/tiền ≥ 0, ngày nhận ≥ GDKHQ. `Transaction` thêm `id`, `portfolio_id`, `seq`, `source`, `import_id`, thời điểm |
| `Holding` | mã, tên, sàn, SL, SL chờ về, giá BQ, giá vốn, `LastClose`, giá trị, lãi/lỗ (đ, %), tỷ trọng, lãi đã thực hiện, cổ tức, `key_metrics`, kỳ mới nhất, số tài liệu, ghi chú |
| `PortfolioTotals` | `as_of`, giá trị, giá vốn, tiền mặt, NAV, lãi/lỗ chưa và đã thực hiện, cổ tức, lãi tiền gửi, phí, thuế, vốn góp ròng, lãi/lỗ tổng, `partial`, `missing_prices` |
| `PortfolioView` | `portfolio`, `holdings`, `closed`, `totals`, `aggregates: list[PortfolioMetric]` (P3), `notes` |
| `PortfolioMetric`, `AggregateExclusion` (P3) | chỉ số gộp: giá trị, đơn vị, công thức, độ phủ, mã được tính, mã bị loại kèm lý do, nguồn, ghi chú |
| `PerformanceView`, `NavPoint`, `MonthReturn` (P3) | chuỗi `NavPoint` (phiên, NAV, vốn vào, vốn ra, vốn góp ròng luỹ kế, TWR luỹ kế, mã tính theo giá cũ), NAV đầu/cuối, tổng vốn vào/ra, lãi/lỗ, `twr_pct`, `twr_annualized_pct`, `xirr_pct`, lợi suất theo tháng, `missing_prices`, `warnings`, `notes` |
| `TickerPosition` (P3) | vị thế của một danh mục ở một mã: SL, chờ về, giá vốn BQ, giá trị, lãi/lỗ, đã thực hiện, cổ tức, ngày giá |
| `StatementPreviewRequest`, `StatementPreview`, `ImportRow`, `TransactionDraft` (P2) | đường dẫn; bộ đọc (`StatementParser`) và nhãn, tên file, sha256, khoảng ngày, các dòng (`row_no`, `status` mới/trùng/bỏ qua/lỗi, `transaction: TransactionDraft`, `source_text`, `message`), số đếm theo trạng thái, cảnh báo. `TransactionDraft` là `TransactionInput` dùng ở đầu ra, để `TransactionInput` giữ schema đầu vào |
| `StatementCommitRequest`, `StatementCommitResult` (P2) | đường dẫn, sha256, các dòng chấp nhận; `import_id`, số đã thêm, số bỏ qua |

- Các model trên được đăng ký trong `spinx_backend/contracts/__init__.py`, rồi sinh TypeScript và
  Rust bằng `scripts/gen-contracts.ps1`.
- **Không thêm biến thể vào `SourceRef`.** Số liệu từ sổ truy về giao dịch gốc qua màn chi tiết.

## 8. API sidecar (`/v1/portfolios`)

| Method | Đường dẫn | Kết quả |
|---|---|---|
| GET | `/v1/portfolios` | `list[Portfolio]` |
| POST | `/v1/portfolios` | `Portfolio` (201) |
| PUT | `/v1/portfolios/{pid}` | `Portfolio` |
| DELETE | `/v1/portfolios/{pid}` | 204 (xoá cả sổ; UI xác nhận hai bước) |
| GET | `/v1/portfolios/{pid}?refresh=` | `PortfolioView` |
| GET | `/v1/portfolios/{pid}/transactions?ticker=&kind=&from=&to=` | `list[Transaction]` |
| POST | `/v1/portfolios/{pid}/transactions` | `Transaction` (201) hoặc 422 |
| PUT | `/v1/portfolios/{pid}/transactions/{tid}` | `Transaction` hoặc 422 |
| DELETE | `/v1/portfolios/{pid}/transactions/{tid}` | 204 hoặc 422 (xoá làm âm số lượng về sau) |
| GET | `/v1/portfolios/{pid}/performance?from=&refresh=` (P3) | `PerformanceView`; `refresh` tải giá còn thiếu |
| GET | `/v1/portfolios/positions/{ticker}` (P3) | `list[TickerPosition]` cho màn Doanh nghiệp |
| POST | `/v1/portfolios/{pid}/imports/preview` (P2) | `StatementPreview` |
| POST | `/v1/portfolios/{pid}/imports` (P2) | `StatementCommitResult` |
| GET | `/v1/portfolios/{pid}/export.csv` (P2) | CSV mẫu. **Chỉ Rust gọi**, không nằm trong danh sách trắng |

- **Kiểm tra đường dẫn file nhập:** file thường, đuôi `.xlsx` hoặc `.csv`, tối đa 10 MB. Cùng tinh
  thần với `check_source` của tài liệu.
- **Lỗi:** dùng `ErrorBody` với thông báo tiếng Việt. Id không tồn tại → 404.
- **Log:** chỉ ghi id và số đếm, không ghi số lượng hay số tiền.

## 9. Nhập và xuất file (P2, đã làm)

### 9.1 Luồng

1. **Chọn file** (Rust, `pick_statement_file`): hộp thoại lọc `.xlsx`/`.csv`. Webview chỉ nhận
   đường dẫn.
2. **Xem trước** (`POST /imports/preview`): đọc file, trả từng dòng với trạng thái:
   - **mới**: chưa có trong sổ, được chọn sẵn;
   - **trùng**: khoá đã có trong sổ, hoặc trùng một dòng phía trên trong cùng file;
   - **bỏ qua**: dòng không phải giao dịch cần nhập (lệnh không khớp, tiền mua đã có trong lịch sử
     lệnh, diễn giải chưa nhận diện), kèm lý do;
   - **lỗi**: dòng có vấn đề (thiếu cột, số sai dạng, không xác nhận được đơn vị giá…), kèm lý do.

   Xem trước còn **chạy thử phát lại sổ** với mọi dòng mới. Nếu sổ sẽ không hợp lệ (bán vượt số
   đang nắm vì cổ phiếu mua trước khoảng ngày của sao kê) thì có cảnh báo, gợi ý nhập Số dư đầu kỳ.
   Dòng mới trông giống một giao dịch nhập tay sẵn có (cùng ngày, loại, mã, SL) được ghi chú "có thể
   trùng" nhưng vẫn là dòng mới: người dùng tự quyết.
3. **Nhập** (`POST /imports`): gửi lại đường dẫn, sha256 của lần xem trước và số dòng đã chọn.
   Sidecar đọc lại file; sha256 khác → 422 "File đã thay đổi sau khi xem trước". Dòng đã chọn mà
   nay không còn là dòng mới thì bỏ qua và đếm vào `skipped`. Ghi một bản ghi `portfolio_imports`
   và các giao dịch trong **một transaction**, phát lại sổ trong đó; sổ không hợp lệ → 422, không
   ghi gì.

Không giữ trạng thái giữa hai lần gọi. Không chép file sao kê; chỉ lưu tên file và sha256. Log chỉ
có số đếm.

### 9.2 Kiểm tra file

- Đường dẫn tuyệt đối, đuôi `.xlsx` hoặc `.csv`, là file thường, tối đa 10 MB.
- `.xlsx`: phải là file zip (EntradeX đôi khi trả về một trang lỗi JSON mang đuôi `.xlsx`; app báo
  rõ "hãy xuất lại"), tổng dung lượng giải nén tối đa 200 MB, chỉ đọc sheet hiện, đọc giá trị (không
  chạy công thức), tối đa 20 000 dòng.
- File không khớp bộ đọc nào → 422 kèm danh sách định dạng đọc được. File `.xls` đời cũ → 422 kèm
  hướng dẫn lưu lại thành `.xlsx` (đọc trực tiếp cần thêm thư viện; chưa làm).

### 9.3 DNSE EntradeX (`statements/dnse.py`)

Dựng từ file thật xuất ngày 21/12/2026; fixture trong test là bản giả cùng cấu trúc (số tài khoản,
họ tên giả).

**Lịch sử lệnh** (báo cáo Lịch sử lệnh xuất Excel từ EntradeX, sheet "KH - LS KHỚP LỆNH"):

- Mỗi lần xuất tối đa 90 ngày; mới nhất ở trên. Tiêu đề hai tầng (dòng 13–14), dữ liệu từ dòng 15.
- Nhận theo **khối lượng khớp > 0**, không theo trạng thái: lệnh khớp một phần có trạng thái
  "Hết hiệu lực" nhưng vẫn có cổ phiếu. Lệnh không khớp được đếm và bỏ qua. Khớp một phần có ghi
  chú "khớp một phần 600/1.000 cp".
- **Đơn vị giá không đoán.** Cột "Giá trị khớp" có thể bằng 0 ngay cả với lệnh đã khớp, nên đơn vị
  (đồng hay nghìn đồng) được xác nhận bằng `SL × giá ≈ giá trị khớp`, nếu không có thì bằng
  `phí ≈ giá trị × tỷ lệ phí` (sai số 1 đồng). Đơn vị của file theo đa số dòng đã xác nhận; dòng
  mâu thuẫn hoặc không xác nhận được thì là lỗi.
- Phí = phí trả Sở + phí DNSE. Thuế bán vào `tax`; thuế ở lệnh mua (nếu có) cộng vào phí kèm ghi chú.
- Không có số hiệu lệnh, nên `dedup_key` là băm của (thời điểm đặt lệnh đến mili giây, ngày, loại,
  mã, SL khớp, giá khớp) với tiền tố `dnse-order:`. Các lần xuất chồng ngày nhau được nhận ra là
  trùng.
- Cùng ngày, các lệnh được xếp theo thời điểm đặt.

**Giao dịch tiền** (báo cáo lịch sử tiền xuất Excel từ EntradeX, sheet "KH - LS tiền"):

- Cho phép khoảng 1 năm; cũ nhất ở trên; dòng "Dư đầu kỳ" và "Tổng cộng / Dư cuối kỳ".
- Nhận theo diễn giải:

  | Diễn giải | Loại |
  |---|---|
  | "Cổ tức bằng tiền sau thuế TNCN … đ/cp ngày ĐKCC …" | Cổ tức tiền (số thực nhận, không có ngày GDKHQ) |
  | "Lãi tiền gửi tháng …", "Lãi tài khoản không ngủ" | Lãi tiền gửi |
  | "Phí lưu ký tháng …", "Thu thuế TNCN từ lãi …" | Phí khác |
  | "Trả tiền mua …", "Thu phí trả sở Mua …" | Bỏ qua: đã có trong lịch sử lệnh |
  | Khác (nộp/rút tiền, ứng trước…) | Bỏ qua: chưa nhận diện, gợi ý nhập tay |

- Chiều tiền (tăng/giảm) ngược với diễn giải → lỗi.
- `dedup_key` là băm của (ngày, tăng, giảm, số dư, diễn giải) với tiền tố `dnse-cash:`.
- Số dư đầu kỳ khác 0 → cảnh báo, gợi ý nhập "Nộp tiền" cho phần tiền có trước khoảng ngày.

**Những gì EntradeX không xuất được** (kiểm ngày 21/12/2026):

- Sự kiện quyền (cổ tức cổ phiếu, quyền mua): không có nút xuất → nhập tay.
- Lãi/lỗ thực hiện: trống. Danh mục hiện tại (Tổng quan): không có nút xuất.
- Lịch sử lệnh chỉ còn khoảng một năm: cổ phiếu mua trước đó cần **Số dư đầu kỳ**.

### 9.4 CSV của spinxstock (`statements/template.py`)

- Cột: `kind, trade_date, ex_date, settle_date, ticker, quantity, price, amount, fee, tax, note, ref`.
  `kind` nhận giá trị enum hoặc nhãn tiếng Việt. Số dạng thuần `1234567.5`, không dấu phân cách
  nghìn. Ngày ISO.
- Ghi UTF-8 có BOM, xuống dòng CRLF, để Excel mở đúng tiếng Việt. Ghi chú bắt đầu bằng `= + - @`,
  tab, CR được thêm dấu `'` (chống chèn công thức) và bỏ đi khi đọc lại.
- `ref` mang khoá `dnse-order:`/`dnse-cash:` của giao dịch nhập từ sao kê, nên khôi phục từ CSV rồi
  nhập lại sao kê DNSE vẫn nhận ra trùng. Dòng không có `ref` chống trùng theo nội dung (đếm theo
  bội: hai dòng giống hệt nhau trong file là hai giao dịch).
- **Xuất** (`export_portfolio`): Rust mở hộp thoại lưu, gọi `GET /export.csv` qua client nội bộ
  (route không có trong danh sách trắng của webview) và tự ghi file. Webview chỉ gợi ý tên file và
  nhận lại đường dẫn đã ghi. Xuất rồi nhập lại vào danh mục trống cho đúng sổ cũ.

### 9.5 Test

- `SPINX_TEST_PICK_FILES` (mảng JSON) thay hộp thoại chọn file; `SPINX_TEST_SAVE_FILE` thay hộp
  thoại lưu.
- `SPINX_DNSE_SAMPLES_DIR`: test tuỳ chọn đọc các file DNSE thật trong thư mục đó (chỉ in số đếm).
  File thật không bao giờ vào repo.

## 10. Giao diện

Màn **"Danh mục"** (`src/features/portfolio/`), đặt ngay sau Watchlist trong `SCREENS`.

- **Thanh trên:**
  - chọn danh mục; nút "Danh mục mới", "Cập nhật giá";
  - "Giá đóng cửa ngày dd/mm";
  - `Notice` khi thiếu key DNSE (cùng nội dung với watchlist);
  - dòng riêng tư: *"Danh mục chỉ lưu trên máy này. Khi đăng nhập máy chủ nhóm, app chỉ hỏi giá
    theo mã."*
- **Ô số (`.tiles`):** tổng giá trị / NAV, giá vốn, lãi/lỗ chưa thực hiện (đ, %), đã thực hiện, cổ
  tức, phí và thuế, tiền mặt. Khi `partial` thì có nhãn "thiếu giá N mã".
- **Tab "Nắm giữ":**
  - Bảng: Mã, SL (chờ về), giá BQ, giá đóng cửa (`Cited`, ▲▼), giá trị, lãi/lỗ, %, tỷ trọng. Bấm
    dòng thì mở màn Doanh nghiệp.
  - `ColumnChart` tỷ trọng (một chuỗi, không cần chú giải; có chế độ xem bảng sẵn trong
    `ChartFrame`).
  - Bảng "Đã đóng vị thế".
- **Tab "Giao dịch":**
  - Lọc theo mã, loại, khoảng ngày.
  - Form đổi trường theo loại giao dịch. Phí điền sẵn từ tỷ lệ của danh mục, có ô trợ giúp cổ tức.
  - Sửa và xoá. Xoá bấm hai bước, không dùng `window.confirm`.
  - Lỗi 422 hiện qua `ErrorAlert`.
  - "Nhập sao kê…" (P2): chọn file → bảng xem trước (lọc Tất cả/Mới/Trùng/Bỏ qua/Lỗi) có ô chọn
    cho dòng mới (chọn sẵn) và `StatusTag` → "Nhập N giao dịch". Cảnh báo sổ không hợp lệ hiện
    riêng ở trên. Giao dịch nhập từ sao kê có nhãn "từ sao kê" trong sổ.
  - "Xuất CSV" (P2): lưu cả sổ; báo đường dẫn đã lưu.
- **Tab "Hiệu suất"** (P3):
  - chọn khoảng: từ đầu sổ, từ đầu năm, 1 năm, 6 tháng, 3 tháng; nút "Tải giá lịch sử" (khoá khi
    không có key DNSE hay máy chủ nhóm chia sẻ giá);
  - ô TWR (kèm năm hoá khi đủ một năm), XIRR, lãi/lỗ trong khoảng, NAV cuối, vốn vào/ra;
  - `LineChart` NAV và vốn góp ròng (triệu đồng, một trục); `LineChart` TWR luỹ kế (%) riêng;
  - bảng lợi suất theo tháng (năm × tháng, cột cả năm; `*` là chưa trọn);
  - cảnh báo (thiếu giá, sự kiện quyền có thể bị quên) và ghi chú (giá chưa điều chỉnh, không có
    VNINDEX, cách tính vốn vào/ra).
- **Tab "Cơ bản"** (P3):
  - ô P/E, P/B, ROE danh mục kèm độ phủ; bấm vào để xem công thức, mã được tính và mã bị loại;
  - bảng từng mã: tỷ trọng, P/E, P/B, ROE, LNST so cùng kỳ, Nợ/VCSH (bấm để xem nguồn), kỳ BCTC,
    số tài liệu, nút "Nạp BCTC".
- **Màn Doanh nghiệp** (P3): thẻ "Vị thế của bạn" ở tab Tổng quan khi mã đang được nắm ở ít nhất
  một danh mục (mỗi danh mục một dòng), nút "Mở danh mục".
- **Trạng thái trống:** "Chưa có danh mục" kèm form tạo mới và dòng riêng tư ở trên.
- **Mã nguồn:**
  - Hook react-query và `keys.portfolio*` đặt trong `ipc/api.ts`. Thêm route vào `api_routes.rs`
    (kiểu `Seg::PortfolioId`, `Seg::TransactionId`).
  - Hàm thuần (kiểm form, tính phí điền sẵn, ô trợ giúp cổ tức, nhãn loại) đặt trong
    `features/portfolio/portfolio.ts`, có vitest.

## 11. Riêng tư và chế độ độc lập

- **Không có mã nào của máy chủ nhóm** trong tính năng này. Danh mục chỉ gọi `MarketService`, như
  mọi màn khác.
- **Không đăng nhập:** hành vi y như các màn khác (DNSE hoặc cache), 0 request tới máy chủ nhóm.
- **Đã đăng nhập:** máy chủ nhóm chỉ thấy request giá theo mã và khoảng ngày. Giá EOD lấy từ DNSE
  được chia sẻ lên như ở mọi màn khác; người dùng đã chọn điều này.
- **Bảng danh mục** không có `OutboxKind` và không bao giờ vào outbox.
- **Agent** không đọc bảng danh mục. Không thêm công cụ, không đổi prompt.
- **Sao lưu:**
  - Danh mục nằm trong `db/spinx.sqlite` (mục "Thư mục dữ liệu" của
    [`architecture.md`](architecture.md)).
  - Xuất CSV (P2) là bản sao lưu đọc được.

## 12. Lộ trình

Mỗi giai đoạn xong thì dừng chờ xác nhận. Không tự commit.

| GĐ | Nội dung |
|---|---|
| P0 (xong) | Thiết kế: ADR 0012, tài liệu này, lộ trình trong `architecture.md` |
| P1 (xong) | Sổ giao dịch và vị thế: hợp đồng, migration v5, `portfolio/ledger.py`, `services/portfolio.py` (tách helper dùng chung với watchlist sang `services/ticker_snapshot.py`), API CRUD + view, route Rust, màn Danh mục (Nắm giữ, Giao dịch, form nhập tay) |
| P2 | Nhập và xuất file: khung `statements/`, CSV mẫu, bộ đọc DNSE `.xlsx` (lịch sử lệnh, giao dịch tiền), xem trước / chống trùng / nhập, lệnh Rust chọn file và xuất CSV (**xong**) |
| P3 | Hiệu suất (NAV, TWR, XIRR, cảnh báo sự kiện quyền), tab Cơ bản (chỉ số gộp), thẻ vị thế trên màn Doanh nghiệp (**xong**) |

**Để sau:** so sánh VNINDEX, phân bổ theo ngành (gắn nhãn tay), ký quỹ/margin, cảnh báo giá, báo
cáo AI về danh mục, sao kê TCBS hoặc PDF, kết nối API tài khoản giao dịch.

## 13. Kiểm thử

**Python (`backend-python`)**

- `test_portfolio_ledger.py`: bộ ca vàng tính tay.
  - mua nhiều lần → giá BQ gồm phí;
  - bán một phần → lãi đã thực hiện;
  - cổ tức CP → giá BQ giảm, tổng giá vốn giữ nguyên;
  - cổ tức tiền có thuế, phải thu từ GDKHQ;
  - quyền mua;
  - số dư đầu kỳ; chuyển ra;
  - bán quá số nắm → lỗi;
  - sửa hoặc xoá giao dịch cũ làm âm số lượng về sau → bị từ chối;
  - thứ tự cùng ngày;
  - tiền mặt âm → ghi chú, không chặn.
- `test_api_portfolio.py` (dùng `FakeProvider`):
  - CRUD; 404; 422 bằng tiếng Việt;
  - thiếu key DNSE → `partial`, giá trị `null`, có ghi chú;
  - `refresh` chỉ gọi provider khi được phép;
  - giá trị và tỷ trọng đúng.
- `test_storage.py`: nâng cấp v4 → v5 giữ nguyên dữ liệu cũ; file của bản mới hơn vẫn mở được.
- `test_portfolio_statements.py` (P2):
  - fixture DNSE giả (lịch sử lệnh, giao dịch tiền); nhận lệnh theo KL khớp; xác nhận đơn vị giá;
  - xem trước → nhập một lần; nhập lại cùng file → toàn bộ là "trùng"; phản hồi không chứa số tài
    khoản hay họ tên;
  - sha256 đổi giữa xem trước và nhập → từ chối;
  - bán vượt số nắm → cảnh báo cần Số dư đầu kỳ;
  - file không phải sao kê (kể cả trang lỗi JSON đuôi `.xlsx`) → thông báo rõ;
  - CSV xuất ra rồi nhập lại → đúng sổ cũ, giữ khoá chống trùng; kiểm tra từng dòng CSV.
- `test_portfolio_performance.py` (P3):
  - XIRR: −1.000 rồi +1.100 sau 365 ngày = 10%; ví dụ trong tài liệu XIRR của Excel (37,34%);
  - TWR có nộp tiền giữa kỳ (không tính là lãi); khoảng bắt đầu giữa chừng;
  - không theo dõi tiền mặt: mua, cổ tức (phải thu từ GDKHQ), bán là dòng vốn;
  - mã tạm ngừng giao dịch dùng giá gần nhất; khoảng trống dài → NAV `null`, nối phiên sau;
  - giá giảm quá biên độ không có sự kiện quyền → cảnh báo; thêm cổ tức cổ phiếu → hết cảnh báo;
  - chỉ số gộp theo giá trị, độ phủ, mã bị loại kèm lý do;
  - API: chỉ tải giá khi được yêu cầu, khoảng hỏi bắt đầu từ đầu quý; không có key → ghi chú; vị
    thế theo mã cho màn Doanh nghiệp.
- **Riêng tư:**
  - Không đăng nhập: mọi thao tác danh mục → 0 request tới máy chủ nhóm, `team_outbox` rỗng (theo
    mẫu `test_team.py`).
  - Đã đăng nhập, với `FakeServer`: chỉ có request giá theo mã và ngày; không request nào chứa số
    lượng hay giá vốn.
  - Tập công cụ của agent không đổi.
- **Không hồi quy:** test watchlist vẫn đạt sau khi tách `ticker_snapshot`; toàn bộ test cũ đạt.

**Hợp đồng:** `scripts/gen-contracts.ps1`, rồi `-Check`.

**Rust:** `cargo clippy --all-features`, `cargo test` (route mới qua được; id sai và route export bị
từ chối).

**Frontend:** `pnpm typecheck`, `pnpm test` (vitest cho `portfolio.ts`), `pnpm build`.

**E2E** `e2e/portfolio.e2e.ts` (exe release, sidecar chạy từ mã nguồn, không có key DNSE):

- tạo danh mục → số dư đầu kỳ, mua, bán → bảng Nắm giữ đúng SL và giá BQ;
- không có giá → "Chưa có dữ liệu" và nhãn thiếu giá;
- bán quá số nắm → thông báo lỗi;
- (P2) nhập một CSV giả qua `SPINX_TEST_PICK_FILES` → xem trước (2 mới, 1 lỗi), rồi nhập; nhập
  lại → các dòng là "trùng", nút nhập bị khoá;
- (P2) xuất CSV qua `SPINX_TEST_SAVE_FILE` → file có BOM, đúng cột, đủ giao dịch;
- (P3) tab Hiệu suất khi chưa có giá → báo thiếu giá, nút "Tải giá lịch sử" bị khoá, ghi chú
  VNINDEX; tab Cơ bản → "Chưa có dữ liệu", mã bị loại kèm lý do, nút "Nạp BCTC";
- (P3) bấm một mã đang nắm → màn Doanh nghiệp có thẻ "Vị thế của bạn" → "Mở danh mục" quay lại.

Chạy lại `app.e2e.ts` và `team.e2e.ts` để chắc không hồi quy.
