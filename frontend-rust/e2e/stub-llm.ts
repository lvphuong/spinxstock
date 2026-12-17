// A stand-in for Ollama's /api/show and /api/chat, so the analysis agent runs end to end
// without a real model or a billed API. Turn 1 asks for the `get_metrics` tool; the next turn
// writes a three-section report that quotes, verbatim, cited values the tool returned, so the
// app's own grounding check (not the stub) decides whether the report passes.
import http from "node:http";
import type { AddressInfo } from "node:net";

export const STUB_MODEL = "e2e-stub";

export interface StubLlm {
  url: string;
  chats: () => number;
  close: () => Promise<void>;
}

interface ChatMessage {
  role: string;
  content?: string;
}

// a JSON string value ending in a citation marker: "15.515,0 tỷ đồng [^c3]"
const CITED_VALUE = /"([^"\\]*\[\^c\d+\])"/g;

export function citedValues(messages: ChatMessage[]): string[] {
  const out: string[] = [];
  for (const message of messages) {
    if (message.role !== "tool" || !message.content) continue;
    for (const match of message.content.matchAll(CITED_VALUE)) {
      if (!out.includes(match[1])) out.push(match[1]);
    }
  }
  return out;
}

export function stubReport(values: string[]): string {
  const facts = values.slice(0, 3).map((value, i) => `- Chỉ tiêu ${"ABC"[i]}: ${value}`);
  return [
    "## 1. Dữ liệu thực tế",
    ...(facts.length > 0 ? facts : ["- Chưa có dữ liệu."]),
    "",
    "## 2. Phân tích",
    "Báo cáo kiểm thử tự động do model giả lập viết, không phải phân tích thật.",
    "",
    "## 3. Rủi ro",
    "- Đây là dữ liệu kiểm thử.",
  ].join("\n");
}

function readBody(req: http.IncomingMessage): Promise<string> {
  return new Promise((resolve, reject) => {
    let body = "";
    req.setEncoding("utf8");
    req.on("data", (chunk: string) => (body += chunk));
    req.on("end", () => resolve(body));
    req.on("error", reject);
  });
}

export async function startStubLlm(): Promise<StubLlm> {
  let chats = 0;
  const server = http.createServer((req, res) => {
    void (async () => {
      const raw = await readBody(req);
      if (req.method === "POST" && req.url === "/api/show") {
        res.writeHead(200, { "content-type": "application/json" });
        res.end(JSON.stringify({ capabilities: ["completion", "tools"] }));
        return;
      }
      if (req.method === "POST" && req.url === "/api/chat") {
        chats += 1;
        const body = JSON.parse(raw) as { messages: ChatMessage[] };
        const toolSeen = body.messages.some((m) => m.role === "tool");
        res.writeHead(200, { "content-type": "application/x-ndjson" });
        const line = (value: unknown) => res.write(`${JSON.stringify(value)}\n`);
        if (!toolSeen) {
          line({
            message: {
              role: "assistant",
              content: "",
              tool_calls: [{ function: { name: "get_metrics", arguments: { ticker: "HPG" } } }],
            },
            done: false,
          });
        } else {
          for (const piece of stubReport(citedValues(body.messages)).split(/(?<=\n)/)) {
            line({ message: { role: "assistant", content: piece }, done: false });
          }
        }
        line({ done: true, done_reason: "stop", prompt_eval_count: 100, eval_count: 50 });
        res.end();
        return;
      }
      res.writeHead(404, { "content-type": "application/json" });
      res.end(JSON.stringify({ error: `stub: ${req.method} ${req.url} không hỗ trợ` }));
    })().catch((err: unknown) => {
      res.writeHead(500);
      res.end(String(err));
    });
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const { port } = server.address() as AddressInfo;
  return {
    url: `http://127.0.0.1:${port}`,
    chats: () => chats,
    close: () => new Promise((resolve) => server.close(() => resolve())),
  };
}
