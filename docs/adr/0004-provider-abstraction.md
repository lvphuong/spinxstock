# ADR 0004 — Trừu tượng hoá provider: LLM, embedding, dữ liệu thị trường

- Trạng thái: Chấp nhận (GĐ1: chỉ interface; cài đặt ở GĐ2–3)

## Bối cảnh

Mặc định dùng Claude qua Anthropic API, nhưng phải để ngỏ model chạy offline trên máy. Embedding
cần chạy được cả cục bộ (bge-m3) lẫn qua API. Dữ liệu thị trường ban đầu dự kiến lấy qua vnstock; GĐ2
chuyển sang gọi thẳng DNSE OpenAPI (xem [ADR 0006](0006-market-data-dnse-openapi.md)), và có thể đổi nguồn sau này.

## Quyết định

- `LLMProvider` (Protocol): kiểu nội bộ trung lập (`ChatMessage`, `ToolSpec`, sự kiện `TextDelta`,
  `ToolUseRequested`, `UsageReport`…), `capabilities(model)` (tools, thinking, citations, context),
  `stream(request)`. Cài đặt: `AnthropicProvider` (SDK `anthropic` chính thức, mặc định
  `claude-opus-5-5`), `OllamaProvider` (GĐ3: model chạy trên máy qua Ollama, xem ADR 0008).
- Kiểm tra trích dẫn/số liệu nằm ở **tầng ứng dụng**, nên áp dụng như nhau cho mọi provider.
- `EmbeddingProvider`: mỗi chỉ mục lưu `IndexSignature` (`model_id`, `dim`);
  `ensure_compatible` chặn truy vấn bằng model khác → đổi model bắt buộc re-index.
- `MarketDataProvider`: giá EOD, hồ sơ doanh nghiệp, giao dịch khối ngoại; trả kèm `ApiSource`.
  BCTC không lấy từ provider này mà bóc tách từ tài liệu công bố (ADR 0007). Định giá (P/E, P/B)
  do bộ tính chỉ số tính từ giá đóng cửa + số liệu BCTC.
- Cấu hình theo profile: `[llm]`, `[llm.agents.<tên>]`, `[embeddings]`, `[market]`, `[tools.<tên>]`.

## Hệ quả

- (+) Đổi model/nhà cung cấp không đụng tới logic agent và kiểm tra dữ liệu.
- (−) Tính năng riêng của từng provider phải đi qua `capabilities`, có thể không dùng hết.
