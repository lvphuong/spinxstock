# ADR 0004 — Trừu tượng hoá provider: LLM, embedding, dữ liệu thị trường

- Trạng thái: Chấp nhận (GĐ1: chỉ interface; cài đặt ở GĐ2–3)

## Bối cảnh

Mặc định dùng Claude qua Anthropic API, nhưng phải để ngỏ model chạy offline trên máy. Embedding
cần chạy được cả cục bộ (bge-m3) lẫn qua API. Dữ liệu thị trường lấy qua vnstock (KBS, dự phòng VCI)
và có thể đổi nguồn sau này.

## Quyết định

- `LLMProvider` (Protocol): kiểu nội bộ trung lập (`ChatMessage`, `ToolSpec`, sự kiện `TextDelta`,
  `ToolUseRequested`, `UsageReport`…), `capabilities(model)` (tools, thinking, citations, context),
  `stream(request)`. Cài đặt: `AnthropicProvider` (SDK `anthropic` chính thức, mặc định
  `claude-opus-5-5`), `LocalProvider` (chọn runtime ở GĐ3).
- Kiểm tra trích dẫn/số liệu nằm ở **tầng ứng dụng**, nên áp dụng như nhau cho mọi provider.
- `EmbeddingProvider`: mỗi chỉ mục lưu `IndexSignature` (`model_id`, `dim`);
  `ensure_compatible` chặn truy vấn bằng model khác → đổi model bắt buộc re-index.
- `MarketDataProvider`: giá EOD, hồ sơ doanh nghiệp, định giá; trả kèm `ApiSource`.
- Cấu hình theo profile: `[llm]`, `[llm.agents.<tên>]`, `[embeddings]`, `[market]`, `[tools.<tên>]`.

## Hệ quả

- (+) Đổi model/nhà cung cấp không đụng tới logic agent và kiểm tra dữ liệu.
- (−) Tính năng riêng của từng provider phải đi qua `capabilities`, có thể không dùng hết.
