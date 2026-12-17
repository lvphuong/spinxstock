# ADR 0008 — Agent phân tích, trích dẫn và kiểm tra số liệu

- Trạng thái: Chấp nhận (GĐ3)

## Bối cảnh

Báo cáo phân tích do LLM viết phải giữ được ba cam kết của app:

- mọi con số đều có nguồn đối chiếu được;
- thiếu dữ liệu thì ghi "Chưa có dữ liệu" chứ không bịa;
- phần dữ liệu, phần phân tích và phần rủi ro/miễn trừ tách riêng.

App chạy được với Claude (Anthropic API) và với model cục bộ (Ollama). Model cục bộ không có
tính năng trích dẫn gốc. Vì vậy các bảo đảm trên phải nằm ở tầng ứng dụng.

## Quyết định

### Vòng lặp agent tự viết (`tasks/analysis.py`)

Vòng lặp dựa trên `LLMProvider` trung lập, gồm các lượt model xen kẽ lời gọi công cụ, tối đa
`llm.max_agent_turns` lượt. Lý do tự viết thay vì dùng tool runner của SDK:

- ghi log đầy đủ từng lời gọi công cụ;
- phát sự kiện SSE chi tiết;
- kiểm tra số liệu trước khi lưu báo cáo;
- dùng chung cho cả hai provider.

Mỗi lượt model là một step `planning` (tóm tắt suy luận phát qua `thinking.summary`). Mỗi lời gọi
công cụ là một step `tool`. Bước kiểm tra là step `validation`.

### Công cụ (`agent/tools.py`)

| Công cụ | Dữ liệu |
|---|---|
| `list_documents` | Tài liệu đã nạp, kỳ, kiểm toán, đã có chỉ mục chưa |
| `get_financial_statement` | BCĐKT/KQKD/LCTT theo kỳ (fact tốt nhất theo thứ tự ưu tiên của GĐ2) |
| `get_metrics` | Chỉ số từ engine GĐ2 (kèm công thức, lý do thiếu) |
| `get_price_summary` | Giá EOD: đóng cửa, thay đổi 1/3/6/12 tháng, cao/thấp 52 tuần, thanh khoản |
| `get_foreign_trading` | Khối ngoại N phiên |
| `get_company_profile` | Hồ sơ doanh nghiệp |
| `search_documents` | Đoạn văn từ toàn văn tài liệu (RAG), kèm trang |
| `calc` | Phép tính trên mã trích dẫn |

- Tham số đầu vào là model pydantic (`extra="forbid"`). Schema gửi cho model được sinh từ đó.
  Mọi lời gọi được kiểm tra trước khi chạy. Lỗi kiểm tra, lỗi dữ liệu hay quá thời gian đều
  thành kết quả lỗi để model tự xử lý, không làm hỏng cả lượt chạy.
- Bật/tắt và timeout cho từng công cụ đặt ở `[tools.<tên>]`.
- Kết quả công cụ là JSON gọn. Mỗi giá trị đã định dạng kiểu Việt Nam và gắn sẵn dấu trích dẫn,
  ví dụ `"156.116 tỷ đồng [^c7]"`, để model chép nguyên văn.

### Sổ trích dẫn theo lượt chạy (`agent/citations.py`)

Mỗi giá trị công cụ trả về được đăng ký thành `c1`, `c2`, … gồm:

- nhãn;
- `SourceRef` (document/api/computed);
- đại lượng chuẩn hoá: tiền theo đồng, tỷ lệ theo %, lần, cổ phiếu, ngày;
- id fact gốc.

Một đoạn văn từ `search_documents` đăng ký *mọi* con số in trong đoạn. Nhờ vậy số trích từ
thuyết minh hay nghị quyết ĐHĐCĐ cũng kiểm tra được. Báo cáo chỉ lưu các trích dẫn thực sự xuất
hiện trong bài.

### Không để model tự tính toán (`agent/calc.py`)

Con số suy ra (tăng trưởng, tỷ trọng, chênh lệch) phải tính qua `calc`. Biểu thức là phép tính
trên mã trích dẫn, ví dụ `(c12 - c8) / c8 * 100`. Biểu thức được phân tích bằng `ast` với danh
sách cho phép: số, mã trích dẫn, `+ - * /`, dấu âm, `abs/min/max`. Phép tính chạy bằng `Decimal`.
Kết quả được đăng ký thành trích dẫn `computed`, trong đó `description` ghi lại biểu thức và
`input_fact_ids` ghi các fact đầu vào.

### Kiểm tra số liệu (`agent/grounding.py`, `agent/numbers.py`)

Báo cáo cuối phải có đúng ba tiêu đề theo thứ tự: `## 1. Dữ liệu thực tế`, `## 2. Phân tích`,
`## 3. Rủi ro`. Không có đủ cấu trúc này thì bài coi như chưa đạt.

Ứng dụng tìm mọi con số trong bài:

- Hiểu được dấu chấm hay dấu phẩy theo cả kiểu Việt Nam và kiểu Anh. Số viết mơ hồ như "1.234"
  được thử cả hai cách đọc.
- Hiểu đơn vị: tỷ/triệu/nghìn, đồng, %, lần, cp, ngày.
- Bỏ qua năm, kỳ báo cáo, ngày tháng, mã trích dẫn, số thứ tự danh sách, "Mã số …" và số nguyên
  dưới 1.000 không có đơn vị.

Quy tắc so khớp xét theo từng dòng (một gạch đầu dòng, một dòng bảng hoặc một đoạn):

- **Mục 1**: con số phải có trích dẫn trên cùng dòng, và phải bằng một đại lượng của trích dẫn
  đó.
- **Mục 2 và 3**: con số phải bằng một đại lượng nào đó đã truy xuất (được nhắc lại số đã trích
  dẫn ở trên).
- Mọi `[^cN]` phải tồn tại trong sổ trích dẫn.

"Bằng" nghĩa là chênh lệch không vượt quá độ chính xác của cách viết. Ví dụ "138.855 tỷ" khớp
138.855.123.456.789 đồng, nhưng "138.900 tỷ" thì không. Dấu được bỏ qua, vì bài thường viết
"giảm 12,3%" cho giá trị −12,3%.

Nếu không đạt, model được thêm **một** lượt sửa, kèm danh sách con số lỗi. Nếu vẫn không đạt,
báo cáo vẫn được lưu nhưng `grounding.passed = false` và liệt kê từng con số lỗi. Mục 1 mở đầu
bằng cảnh báo. Không có số chưa kiểm chứng nào được trình bày như số đã kiểm chứng.

Lời miễn trừ `DISCLAIMER_VI` do ứng dụng nối vào cuối mục 3, không để model tự viết.

### Provider

- **Claude** (`providers/llm/anthropic_provider.py`, SDK `anthropic`, mặc định `claude-opus-5-5`):
  - Thinking dạng adaptive với `display: "summarized"`. Effort lấy từ cấu hình, mặc định `high`.
    Model này mặc định `medium`, nên effort luôn được gửi tường minh.
  - `tool_choice` để `auto`, vì model từ chối forced tool use.
  - `eager_input_streaming` cho công cụ.
  - Khối thinking được giữ nguyên giữa các lượt (`OpaquePart`) với
    `block_binding.prefix_mismatch_behavior = "drop_block"`. System prompt và danh sách công cụ cố
    định suốt lượt chạy; lịch sử hội thoại chỉ nối thêm, không sửa.
  - Cache prompt tự động (`cache_control` cấp cao nhất).
  - **Fallback phía máy chủ khi model từ chối vì chính sách** (`fallbacks: "default"`, beta
    `server-side-fallback-2026-07-01`): **bật mặc định**, tắt bằng `llm.fallbacks = false`. Model
    dự phòng không đọc được khối thinking của Opus 5.5, nên các lượt sau khi chuyển chạy thiếu
    phần suy luận trước đó. Kết quả vẫn qua cùng bước kiểm tra số liệu.
  - Nếu vẫn bị từ chối thì báo lỗi rõ cho người dùng (`LLMRefusalError` → 422).
  - SDK được import khi dùng lần đầu, để sidecar khởi động nhanh (~1,4 s thay vì ~3,4 s).
- **Model cục bộ** (`providers/llm/ollama.py`): dùng `/api/chat` native của Ollama, có tool
  calling.
  - Kiểm tra `capabilities` qua `/api/show`: model không hỗ trợ `tools` thì báo lỗi; có
    `thinking` thì bật `think`.
  - Luôn đặt `num_ctx` (mặc định 32k).
  - Lời gọi công cụ của Ollama không có id, nên app tự sinh id. Kết quả công cụ gửi lại bằng
    `role: "tool"` kèm `tool_name`.
  - Model mặc định `qwen3:14b`, đổi trong Cài đặt.

### RAG (`rag/`)

- Sau khi bóc tách số liệu, khâu nạp thêm hai bước:
  - `indexing`: đọc toàn văn tối đa `rag.max_pages` trang. Trang scan lấy lại từ cache OCR của
    bước bóc tách; trang chưa OCR thì OCR thêm.
  - `embedding`.
- Đoạn văn (`chunking.py`) không vượt quá ranh giới trang, nên trích dẫn trang luôn chính xác.
  Đoạn được cắt ở tiêu đề mục hoặc khi đủ độ dài, và mang theo tiêu đề mục gần nhất.
- Lưu trong SQLite (`store.py`):
  - bảng `chunks`;
  - FTS5 trên văn bản đã bỏ dấu, để chịu được OCR mất dấu;
  - vector float32 trong `chunk_vectors`, kèm `model_id`. Chỉ vector của model embedding đang
    dùng mới được tìm.
- Tìm kiếm kết hợp BM25 và cosine bằng reciprocal rank fusion.
- Khi embedding không có thì chỉ tìm theo từ khoá và báo rõ: chọn API nhưng chưa có key, hoặc
  Ollama chưa chạy. Vector còn thiếu được bổ sung sau, qua lệnh CLI `index` hoặc lần nạp kế
  tiếp.
- Lỗi ở bước chỉ mục không làm hỏng lần nạp, vì số liệu đã lưu trước đó.
- Embedding:
  - Cục bộ: `bge-m3` qua Ollama `/api/embed`, 1024 chiều, đa ngôn ngữ.
  - API: Voyage `voyage-4`, 1024 chiều, có `input_type` document/query. Tài liệu Voyage chưa liệt
    kê rõ tiếng Việt, cần thử thực tế trước khi chọn làm mặc định.

## Hệ quả

- Số liệu trong báo cáo kiểm tra được như nhau dù dùng Claude hay model cục bộ. Model yếu hơn có
  thể bị đánh dấu nhiều hơn, nhưng không có số nào lọt qua mà không bị đánh dấu.
- Bước kiểm tra hiểu theo kiểu Việt Nam. Con số viết bằng chữ ("mười hai phần trăm") không được
  kiểm tra. System prompt yêu cầu viết bằng chữ số.
- So khớp bỏ qua dấu. Sai dấu (tăng ghi thành giảm) không bị bắt ở bước này; người đọc phát hiện
  qua trích dẫn.
- Nạp tài liệu scan lâu hơn vì OCR toàn văn. Có thể tắt bằng `rag.index_full_text = false`, hoặc
  giới hạn bằng `rag.max_pages`.
