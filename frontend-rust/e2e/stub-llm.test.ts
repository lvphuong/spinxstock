import { describe, expect, it } from "vitest";

import { citedValues, stubReport } from "./stub-llm";

describe("stub LLM", () => {
  it("collects cited values from tool messages only, once each", () => {
    const tool = JSON.stringify({ roe: "18,45 % [^c4]", revenue: "156.116,1 tỷ đồng [^c1]", x: "y" });
    const values = citedValues([
      { role: "user", content: '"bỏ qua [^c9]"' },
      { role: "tool", content: tool },
      { role: "tool", content: tool },
    ]);
    expect(values).toEqual(["18,45 % [^c4]", "156.116,1 tỷ đồng [^c1]"]);
  });

  it("writes the three required sections with no number of its own", () => {
    const text = stubReport(["18,45 % [^c4]"]);
    expect(text).toMatch(/## 1\. Dữ liệu thực tế[\s\S]*## 2\. Phân tích[\s\S]*## 3\. Rủi ro/);
    const body = text.replace(/^## \d\. .*$/gm, "").replace("18,45 % [^c4]", "");
    expect(body).not.toMatch(/\d/);
  });
});
