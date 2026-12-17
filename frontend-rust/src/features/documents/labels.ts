import type {
  AccountingRegime,
  AuditStatus,
  DocumentType,
  IngestStatus,
  ReportScope,
} from "../../ipc/generated/contracts";

export const DOC_TYPE_LABEL: Record<DocumentType, string> = {
  bctc_quarterly: "BCTC quý",
  bctc_semiannual: "BCTC bán niên",
  bctc_annual: "BCTC năm",
  annual_report: "Báo cáo thường niên",
  agm_resolution: "Nghị quyết ĐHĐCĐ",
  other: "Khác",
};

export const SCOPE_LABEL: Record<ReportScope, string> = {
  consolidated: "Hợp nhất",
  separate: "Riêng lẻ",
};

export const AUDIT_LABEL: Record<AuditStatus, string> = {
  audited: "Đã kiểm toán",
  reviewed: "Đã soát xét",
  unaudited: "Chưa kiểm toán",
  unknown: "Không rõ",
};

export const REGIME_LABEL: Record<AccountingRegime, string> = {
  TT200_2014: "TT200/2014",
  TT99_2025: "TT99/2025",
  BANK_SBV: "Ngân hàng (NHNN)",
  SECURITIES_TT334: "Chứng khoán (TT334)",
  INSURANCE: "Bảo hiểm",
  UNKNOWN: "Không rõ",
};

export const INGEST_LABEL: Record<IngestStatus, string> = {
  pending: "Chờ xử lý",
  parsing: "Đang đọc",
  extracting: "Đang bóc tách",
  indexing: "Đang tạo chỉ mục",
  done: "Xong",
  needs_review: "Cần kiểm tra",
  failed: "Lỗi",
};
