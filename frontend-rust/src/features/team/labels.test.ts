import { describe, expect, it } from "vitest";

import type { TeamStatus } from "../../ipc/generated/contracts";
import { serverLabel } from "./labels";

const status = (patch: Partial<TeamStatus>): TeamStatus => ({
  auto_share_reports: false,
  last_error: null,
  market_shared: null,
  outbox_failed: 0,
  outbox_pending: 0,
  server_name: null,
  server_url: null,
  state: "online",
  upload_documents: true,
  upload_market: true,
  user: null,
  ...patch,
});

describe("serverLabel", () => {
  it("prefers the server's own name, then the host of its address", () => {
    expect(serverLabel(status({ server_name: "Nhóm A", server_url: "https://spinx.example.vn" }))).toBe("Nhóm A");
    expect(serverLabel(status({ server_url: "https://spinx.example.vn:8443/" }))).toBe("spinx.example.vn:8443");
    expect(serverLabel(status({ server_url: "not a url" }))).toBe("not a url");
    expect(serverLabel(status({}))).toBe("máy chủ nhóm");
  });
});
