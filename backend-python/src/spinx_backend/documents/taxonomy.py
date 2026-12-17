"""Line-item taxonomy: printed "Mã số" per accounting regime -> canonical code, plus the
accounting identities used to verify extracted numbers.

Enterprise templates:

* TT200/2014 (B01-DN, B02-DN, B03-DN; consolidated adds 24 associates, 61/62, 269, 429);
* TT99/2025 (effective for fiscal years from 01/01/2026). Codes cross-checked against the TT99
  forms reproduced on ketoanthienung.net and against FPT's Q3/2026 consolidated statements.
  Notable moves: other current assets 150 -> 160, total assets 270 -> 280, financial income
  21 -> 22 (21 is now "gain/loss on disposal of investment property"), associates 24 -> 27.

Canonical codes are regime-independent so analytics work across the TT200 -> TT99 switch.
Rules are written as text ("100 = 110 + 120"); ``|11|`` means "absolute value", used for expense
lines that some companies print in parentheses and others print positive.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from spinx_backend.contracts.financials import AccountingRegime, StatementType


@dataclass(frozen=True, slots=True)
class LineDef:
    canonical: str  # full canonical code, e.g. "BS.TOTAL_ASSETS"
    label: str  # standard Vietnamese label


@dataclass(frozen=True, slots=True)
class Term:
    sign: int  # +1 / -1
    code: str
    absolute: bool = False


@dataclass(frozen=True, slots=True)
class Rule:
    target: str
    terms: tuple[Term, ...]
    text: str


_RULE_TERM = re.compile(r"([+-])\s*(\|?)([\w.]+)\|?")


def parse_rule(text: str) -> Rule:
    target, expr = (part.strip() for part in text.split("=", 1))
    expr = expr if expr.startswith(("+", "-")) else f"+ {expr}"
    terms = tuple(
        Term(1 if sign == "+" else -1, code, bool(bar))
        for sign, bar, code in _RULE_TERM.findall(expr)
    )
    return Rule(target, terms, text)


def _defs(prefix: str, rows: list[tuple[str, str, str]]) -> dict[str, LineDef]:
    return {code: LineDef(f"{prefix}.{name}", label) for code, name, label in rows}


# --------------------------------------------------------------------------- balance sheet

_BS_COMMON: list[tuple[str, str, str]] = [
    ("100", "CURRENT_ASSETS", "Tài sản ngắn hạn"),
    ("110", "CASH_AND_EQUIVALENTS", "Tiền và các khoản tương đương tiền"),
    ("111", "CASH", "Tiền"),
    ("112", "CASH_EQUIVALENTS", "Các khoản tương đương tiền"),
    ("120", "ST_FINANCIAL_INVESTMENTS", "Đầu tư tài chính ngắn hạn"),
    ("121", "TRADING_SECURITIES", "Chứng khoán kinh doanh"),
    ("122", "TRADING_SECURITIES_PROVISION", "Dự phòng giảm giá chứng khoán kinh doanh"),
    ("123", "HTM_INVESTMENTS_ST", "Đầu tư nắm giữ đến ngày đáo hạn ngắn hạn"),
    ("130", "ST_RECEIVABLES", "Các khoản phải thu ngắn hạn"),
    ("131", "TRADE_RECEIVABLES_ST", "Phải thu ngắn hạn của khách hàng"),
    ("132", "PREPAYMENTS_TO_SUPPLIERS_ST", "Trả trước cho người bán ngắn hạn"),
    ("133", "INTERNAL_RECEIVABLES_ST", "Phải thu nội bộ ngắn hạn"),
    ("134", "CONSTRUCTION_CONTRACT_RECEIVABLES", "Phải thu theo tiến độ hợp đồng xây dựng"),
    ("140", "INVENTORIES", "Hàng tồn kho"),
    ("141", "INVENTORIES_GROSS", "Hàng tồn kho (giá gốc)"),
    ("200", "NON_CURRENT_ASSETS", "Tài sản dài hạn"),
    ("210", "LT_RECEIVABLES", "Các khoản phải thu dài hạn"),
    ("211", "TRADE_RECEIVABLES_LT", "Phải thu dài hạn của khách hàng"),
    ("212", "PREPAYMENTS_TO_SUPPLIERS_LT", "Trả trước cho người bán dài hạn"),
    ("213", "CAPITAL_IN_SUBUNITS", "Vốn kinh doanh ở đơn vị trực thuộc"),
    ("214", "INTERNAL_RECEIVABLES_LT", "Phải thu nội bộ dài hạn"),
    ("220", "FIXED_ASSETS", "Tài sản cố định"),
    ("221", "TANGIBLE_FIXED_ASSETS", "Tài sản cố định hữu hình"),
    ("222", "TANGIBLE_FA_COST", "Nguyên giá TSCĐ hữu hình"),
    ("223", "TANGIBLE_FA_DEPRECIATION", "Giá trị hao mòn lũy kế TSCĐ hữu hình"),
    ("224", "FINANCE_LEASE_FIXED_ASSETS", "Tài sản cố định thuê tài chính"),
    ("225", "FINANCE_LEASE_FA_COST", "Nguyên giá TSCĐ thuê tài chính"),
    ("226", "FINANCE_LEASE_FA_DEPRECIATION", "Giá trị hao mòn lũy kế TSCĐ thuê tài chính"),
    ("227", "INTANGIBLE_FIXED_ASSETS", "Tài sản cố định vô hình"),
    ("228", "INTANGIBLE_FA_COST", "Nguyên giá TSCĐ vô hình"),
    ("229", "INTANGIBLE_FA_AMORTISATION", "Giá trị hao mòn lũy kế TSCĐ vô hình"),
    ("300", "LIABILITIES", "Nợ phải trả"),
    ("310", "CURRENT_LIABILITIES", "Nợ ngắn hạn"),
    ("311", "TRADE_PAYABLES_ST", "Phải trả người bán ngắn hạn"),
    ("312", "ADVANCES_FROM_CUSTOMERS_ST", "Người mua trả tiền trước ngắn hạn"),
    ("330", "NON_CURRENT_LIABILITIES", "Nợ dài hạn"),
    ("331", "TRADE_PAYABLES_LT", "Phải trả người bán dài hạn"),
    ("332", "ADVANCES_FROM_CUSTOMERS_LT", "Người mua trả tiền trước dài hạn"),
    ("400", "EQUITY", "Vốn chủ sở hữu"),
    ("411", "CHARTER_CAPITAL", "Vốn góp của chủ sở hữu"),
    ("411a", "ORDINARY_SHARES", "Cổ phiếu phổ thông có quyền biểu quyết"),
    ("411b", "PREFERRED_SHARES", "Cổ phiếu ưu đãi"),
    ("412", "SHARE_PREMIUM", "Thặng dư vốn cổ phần"),
    ("413", "BOND_CONVERSION_OPTION", "Quyền chọn chuyển đổi trái phiếu"),
    ("414", "OTHER_OWNER_CAPITAL", "Vốn khác của chủ sở hữu"),
    ("415", "TREASURY_SHARES", "Cổ phiếu quỹ"),
    ("416", "ASSET_REVALUATION_DIFFERENCE", "Chênh lệch đánh giá lại tài sản"),
    ("417", "FX_DIFFERENCE", "Chênh lệch tỷ giá hối đoái"),
    ("418", "DEVELOPMENT_FUND", "Quỹ đầu tư phát triển"),
    ("429", "NON_CONTROLLING_INTERESTS", "Lợi ích cổ đông không kiểm soát"),
    ("440", "TOTAL_LIABILITIES_AND_EQUITY", "Tổng cộng nguồn vốn"),
]

_BS_TT200: list[tuple[str, str, str]] = [
    ("135", "LOAN_RECEIVABLES_ST", "Phải thu về cho vay ngắn hạn"),
    ("136", "OTHER_RECEIVABLES_ST", "Phải thu ngắn hạn khác"),
    ("137", "DOUBTFUL_RECEIVABLES_PROVISION_ST", "Dự phòng phải thu ngắn hạn khó đòi"),
    ("139", "SHORTAGE_ASSETS", "Tài sản thiếu chờ xử lý"),
    ("149", "INVENTORY_PROVISION", "Dự phòng giảm giá hàng tồn kho"),
    ("150", "OTHER_CURRENT_ASSETS", "Tài sản ngắn hạn khác"),
    ("151", "PREPAID_EXPENSES_ST", "Chi phí trả trước ngắn hạn"),
    ("152", "VAT_DEDUCTIBLE", "Thuế GTGT được khấu trừ"),
    ("153", "TAX_RECEIVABLES", "Thuế và các khoản khác phải thu Nhà nước"),
    ("154", "GOV_BOND_REPO_ASSETS", "Giao dịch mua bán lại trái phiếu Chính phủ"),
    ("155", "OTHER_CURRENT_ASSETS_OTHER", "Tài sản ngắn hạn khác (chi tiết)"),
    ("215", "LOAN_RECEIVABLES_LT", "Phải thu về cho vay dài hạn"),
    ("216", "OTHER_RECEIVABLES_LT", "Phải thu dài hạn khác"),
    ("219", "DOUBTFUL_RECEIVABLES_PROVISION_LT", "Dự phòng phải thu dài hạn khó đòi"),
    ("230", "INVESTMENT_PROPERTY", "Bất động sản đầu tư"),
    ("231", "INVESTMENT_PROPERTY_COST", "Nguyên giá bất động sản đầu tư"),
    ("232", "INVESTMENT_PROPERTY_DEPRECIATION", "Giá trị hao mòn lũy kế BĐSĐT"),
    ("240", "LT_ASSETS_IN_PROGRESS", "Tài sản dở dang dài hạn"),
    ("241", "LT_WORK_IN_PROGRESS", "Chi phí sản xuất, kinh doanh dở dang dài hạn"),
    ("242", "CONSTRUCTION_IN_PROGRESS", "Chi phí xây dựng cơ bản dở dang"),
    ("250", "LT_FINANCIAL_INVESTMENTS", "Đầu tư tài chính dài hạn"),
    ("251", "INVESTMENTS_IN_SUBSIDIARIES", "Đầu tư vào công ty con"),
    ("252", "INVESTMENTS_IN_ASSOCIATES", "Đầu tư vào công ty liên doanh, liên kết"),
    ("253", "INVESTMENTS_IN_OTHER_ENTITIES", "Đầu tư góp vốn vào đơn vị khác"),
    ("254", "LT_INVESTMENT_PROVISION", "Dự phòng đầu tư tài chính dài hạn"),
    ("255", "HTM_INVESTMENTS_LT", "Đầu tư nắm giữ đến ngày đáo hạn dài hạn"),
    ("260", "OTHER_LT_ASSETS", "Tài sản dài hạn khác"),
    ("261", "PREPAID_EXPENSES_LT", "Chi phí trả trước dài hạn"),
    ("262", "DEFERRED_TAX_ASSETS", "Tài sản thuế thu nhập hoãn lại"),
    ("263", "LT_SPARE_PARTS", "Thiết bị, vật tư, phụ tùng thay thế dài hạn"),
    ("268", "OTHER_LT_ASSETS_OTHER", "Tài sản dài hạn khác (chi tiết)"),
    ("269", "GOODWILL", "Lợi thế thương mại"),
    ("270", "TOTAL_ASSETS", "Tổng cộng tài sản"),
    ("313", "TAXES_PAYABLE_ST", "Thuế và các khoản phải nộp Nhà nước"),
    ("314", "PAYABLES_TO_EMPLOYEES", "Phải trả người lao động"),
    ("315", "ACCRUED_EXPENSES_ST", "Chi phí phải trả ngắn hạn"),
    ("316", "INTERNAL_PAYABLES_ST", "Phải trả nội bộ ngắn hạn"),
    ("317", "CONSTRUCTION_CONTRACT_PAYABLES", "Phải trả theo tiến độ hợp đồng xây dựng"),
    ("318", "UNEARNED_REVENUE_ST", "Doanh thu chưa thực hiện ngắn hạn"),
    ("319", "OTHER_PAYABLES_ST", "Phải trả ngắn hạn khác"),
    ("320", "BORROWINGS_ST", "Vay và nợ thuê tài chính ngắn hạn"),
    ("321", "PROVISIONS_ST", "Dự phòng phải trả ngắn hạn"),
    ("322", "BONUS_AND_WELFARE_FUND", "Quỹ khen thưởng, phúc lợi"),
    ("323", "PRICE_STABILISATION_FUND", "Quỹ bình ổn giá"),
    ("324", "GOV_BOND_REPO_LIABILITIES", "Giao dịch mua bán lại trái phiếu Chính phủ"),
    ("333", "ACCRUED_EXPENSES_LT", "Chi phí phải trả dài hạn"),
    ("334", "INTERNAL_CAPITAL_PAYABLES", "Phải trả nội bộ về vốn kinh doanh"),
    ("335", "INTERNAL_PAYABLES_LT", "Phải trả nội bộ dài hạn"),
    ("336", "UNEARNED_REVENUE_LT", "Doanh thu chưa thực hiện dài hạn"),
    ("337", "OTHER_PAYABLES_LT", "Phải trả dài hạn khác"),
    ("338", "BORROWINGS_LT", "Vay và nợ thuê tài chính dài hạn"),
    ("339", "CONVERTIBLE_BONDS", "Trái phiếu chuyển đổi"),
    ("340", "PREFERRED_SHARES_LIABILITY", "Cổ phiếu ưu đãi (nợ phải trả)"),
    ("341", "DEFERRED_TAX_LIABILITIES", "Thuế thu nhập hoãn lại phải trả"),
    ("342", "PROVISIONS_LT", "Dự phòng phải trả dài hạn"),
    ("343", "SCIENCE_TECH_FUND", "Quỹ phát triển khoa học và công nghệ"),
    ("410", "OWNERS_EQUITY", "Vốn chủ sở hữu (mục I)"),
    ("419", "RESTRUCTURING_SUPPORT_FUND", "Quỹ hỗ trợ sắp xếp doanh nghiệp"),
    ("420", "OTHER_EQUITY_FUNDS", "Quỹ khác thuộc vốn chủ sở hữu"),
    ("421", "RETAINED_EARNINGS", "Lợi nhuận sau thuế chưa phân phối"),
    ("421a", "RETAINED_EARNINGS_PRIOR", "LNST chưa phân phối lũy kế đến cuối kỳ trước"),
    ("421b", "RETAINED_EARNINGS_CURRENT", "LNST chưa phân phối kỳ này"),
    ("422", "CAPEX_FUND", "Nguồn vốn đầu tư XDCB"),
    ("430", "OTHER_FUNDS", "Nguồn kinh phí và quỹ khác"),
    ("431", "SUBSIDY_FUNDS", "Nguồn kinh phí"),
    ("432", "FUNDS_FOR_FIXED_ASSETS", "Nguồn kinh phí đã hình thành TSCĐ"),
]

_BS_TT99: list[tuple[str, str, str]] = [
    ("124", "HTM_INVESTMENTS_ST_PROVISION", "Dự phòng đầu tư nắm giữ đến ngày đáo hạn ngắn hạn"),
    ("125", "OTHER_ST_INVESTMENTS", "Đầu tư ngắn hạn khác"),
    ("126", "OTHER_ST_INVESTMENTS_PROVISION", "Dự phòng tổn thất các khoản đầu tư ngắn hạn khác"),
    ("135", "OTHER_RECEIVABLES_ST", "Phải thu ngắn hạn khác"),
    ("136", "DOUBTFUL_RECEIVABLES_PROVISION_ST", "Dự phòng phải thu ngắn hạn khó đòi"),
    ("137", "SHORTAGE_ASSETS", "Tài sản thiếu chờ xử lý"),
    ("142", "INVENTORY_PROVISION", "Dự phòng giảm giá hàng tồn kho"),
    ("150", "BIOLOGICAL_ASSETS_ST", "Tài sản sinh học ngắn hạn"),
    ("151", "LIVESTOCK_SINGLE_HARVEST_ST", "Súc vật nuôi lấy sản phẩm một lần ngắn hạn"),
    ("152", "SEASONAL_CROPS_ST", "Cây trồng theo mùa vụ hoặc lấy sản phẩm một lần ngắn hạn"),
    ("153", "BIOLOGICAL_ASSETS_ST_PROVISION", "Dự phòng tổn thất tài sản sinh học ngắn hạn"),
    ("160", "OTHER_CURRENT_ASSETS", "Tài sản ngắn hạn khác"),
    ("161", "PREPAID_EXPENSES_ST", "Chi phí chờ phân bổ ngắn hạn"),
    ("162", "VAT_DEDUCTIBLE", "Thuế GTGT được khấu trừ"),
    ("163", "TAX_RECEIVABLES", "Thuế và các khoản khác phải thu Nhà nước"),
    ("164", "GOV_BOND_REPO_ASSETS", "Giao dịch mua bán lại trái phiếu Chính phủ"),
    ("165", "OTHER_CURRENT_ASSETS_OTHER", "Tài sản ngắn hạn khác (chi tiết)"),
    ("215", "OTHER_RECEIVABLES_LT", "Phải thu dài hạn khác"),
    ("216", "DOUBTFUL_RECEIVABLES_PROVISION_LT", "Dự phòng phải thu dài hạn khó đòi"),
    ("230", "BIOLOGICAL_ASSETS_LT", "Tài sản sinh học dài hạn"),
    ("231", "LIVESTOCK_PERIODIC", "Súc vật nuôi cho sản phẩm định kỳ"),
    (
        "232",
        "LIVESTOCK_PERIODIC_IMMATURE",
        "Súc vật nuôi cho sản phẩm định kỳ chưa đến giai đoạn trưởng thành",
    ),
    (
        "233",
        "LIVESTOCK_PERIODIC_MATURE",
        "Súc vật nuôi cho sản phẩm định kỳ đến giai đoạn trưởng thành",
    ),
    ("234", "LIVESTOCK_PERIODIC_MATURE_COST", "Nguyên giá súc vật nuôi trưởng thành"),
    (
        "235",
        "LIVESTOCK_PERIODIC_MATURE_DEPRECIATION",
        "Giá trị khấu hao lũy kế súc vật nuôi trưởng thành",
    ),
    ("236", "LIVESTOCK_SINGLE_HARVEST_LT", "Súc vật nuôi lấy sản phẩm một lần dài hạn"),
    ("237", "SEASONAL_CROPS_LT", "Cây trồng theo mùa vụ hoặc lấy sản phẩm một lần dài hạn"),
    ("238", "BIOLOGICAL_ASSETS_LT_PROVISION", "Dự phòng tổn thất tài sản sinh học dài hạn"),
    ("240", "INVESTMENT_PROPERTY", "Bất động sản đầu tư"),
    ("241", "INVESTMENT_PROPERTY_COST", "Nguyên giá bất động sản đầu tư"),
    ("242", "INVESTMENT_PROPERTY_DEPRECIATION", "Giá trị hao mòn lũy kế BĐSĐT"),
    ("250", "LT_ASSETS_IN_PROGRESS", "Tài sản dở dang dài hạn"),
    ("251", "LT_WORK_IN_PROGRESS", "Chi phí sản xuất, kinh doanh dở dang dài hạn"),
    ("252", "CONSTRUCTION_IN_PROGRESS", "Chi phí xây dựng cơ bản dở dang"),
    ("260", "LT_FINANCIAL_INVESTMENTS", "Đầu tư tài chính dài hạn"),
    ("261", "INVESTMENTS_IN_SUBSIDIARIES", "Đầu tư vào công ty con"),
    ("262", "INVESTMENTS_IN_ASSOCIATES", "Đầu tư vào công ty liên doanh, liên kết"),
    ("263", "INVESTMENTS_IN_OTHER_ENTITIES", "Đầu tư góp vốn vào đơn vị khác"),
    ("264", "LT_INVESTMENT_PROVISION", "Dự phòng tổn thất đầu tư vào đơn vị khác dài hạn"),
    ("265", "HTM_INVESTMENTS_LT", "Đầu tư nắm giữ đến ngày đáo hạn dài hạn"),
    ("266", "HTM_INVESTMENTS_LT_PROVISION", "Dự phòng đầu tư nắm giữ đến ngày đáo hạn dài hạn"),
    ("270", "OTHER_LT_ASSETS", "Tài sản dài hạn khác"),
    ("271", "PREPAID_EXPENSES_LT", "Chi phí chờ phân bổ dài hạn"),
    ("272", "DEFERRED_TAX_ASSETS", "Tài sản thuế thu nhập hoãn lại"),
    ("273", "LT_SPARE_PARTS", "Thiết bị, vật tư, phụ tùng thay thế dài hạn"),
    ("274", "OTHER_LT_ASSETS_OTHER", "Tài sản dài hạn khác (chi tiết)"),
    ("279", "GOODWILL", "Lợi thế thương mại"),
    ("280", "TOTAL_ASSETS", "Tổng cộng tài sản"),
    ("313", "DIVIDENDS_PAYABLE", "Phải trả cổ tức, lợi nhuận"),
    ("314", "TAXES_PAYABLE_ST", "Thuế và các khoản phải nộp Nhà nước ngắn hạn"),
    ("315", "PAYABLES_TO_EMPLOYEES", "Phải trả người lao động"),
    ("316", "ACCRUED_EXPENSES_ST", "Chi phí phải trả ngắn hạn"),
    ("317", "INTERNAL_PAYABLES_ST", "Phải trả nội bộ ngắn hạn"),
    ("318", "CONSTRUCTION_CONTRACT_PAYABLES", "Phải trả theo tiến độ hợp đồng xây dựng ngắn hạn"),
    ("319", "UNEARNED_REVENUE_ST", "Doanh thu chờ phân bổ ngắn hạn"),
    ("320", "OTHER_PAYABLES_ST", "Phải trả ngắn hạn khác"),
    ("321", "BORROWINGS_ST", "Vay và nợ thuê tài chính ngắn hạn"),
    ("322", "PROVISIONS_ST", "Dự phòng phải trả ngắn hạn"),
    ("323", "BONUS_AND_WELFARE_FUND", "Quỹ khen thưởng, phúc lợi"),
    ("324", "PRICE_STABILISATION_FUND", "Quỹ bình ổn giá"),
    ("325", "GOV_BOND_REPO_LIABILITIES", "Giao dịch mua bán lại trái phiếu Chính phủ"),
    ("333", "TAXES_PAYABLE_LT", "Thuế và các khoản phải nộp Nhà nước dài hạn"),
    ("334", "ACCRUED_EXPENSES_LT", "Chi phí phải trả dài hạn"),
    ("335", "INTERNAL_CAPITAL_PAYABLES", "Phải trả nội bộ về vốn kinh doanh"),
    ("336", "INTERNAL_PAYABLES_LT", "Phải trả nội bộ dài hạn"),
    ("337", "UNEARNED_REVENUE_LT", "Doanh thu chờ phân bổ dài hạn"),
    ("338", "OTHER_PAYABLES_LT", "Phải trả dài hạn khác"),
    ("339", "BORROWINGS_LT", "Vay và nợ thuê tài chính dài hạn"),
    ("340", "CONVERTIBLE_BONDS", "Trái phiếu chuyển đổi"),
    ("341", "PREFERRED_SHARES_LIABILITY", "Cổ phiếu ưu đãi (nợ phải trả)"),
    ("342", "DEFERRED_TAX_LIABILITIES", "Thuế thu nhập hoãn lại phải trả"),
    ("343", "PROVISIONS_LT", "Dự phòng phải trả dài hạn"),
    ("344", "SCIENCE_TECH_FUND", "Quỹ phát triển khoa học và công nghệ"),
    ("419", "OTHER_EQUITY_FUNDS", "Quỹ khác thuộc vốn chủ sở hữu"),
    ("420", "RETAINED_EARNINGS", "Lợi nhuận sau thuế chưa phân phối"),
    ("420a", "RETAINED_EARNINGS_PRIOR", "LNST chưa phân phối lũy kế đến cuối kỳ trước"),
    ("420b", "RETAINED_EARNINGS_CURRENT", "LNST chưa phân phối kỳ này"),
]

# --------------------------------------------------------------------------- income statement

_IS_COMMON: list[tuple[str, str, str]] = [
    ("01", "GROSS_REVENUE", "Doanh thu bán hàng và cung cấp dịch vụ"),
    ("02", "REVENUE_DEDUCTIONS", "Các khoản giảm trừ doanh thu"),
    ("10", "NET_REVENUE", "Doanh thu thuần về bán hàng và cung cấp dịch vụ"),
    ("11", "COST_OF_GOODS_SOLD", "Giá vốn hàng bán"),
    ("20", "GROSS_PROFIT", "Lợi nhuận gộp về bán hàng và cung cấp dịch vụ"),
    ("25", "SELLING_EXPENSES", "Chi phí bán hàng"),
    ("26", "GA_EXPENSES", "Chi phí quản lý doanh nghiệp"),
    ("30", "OPERATING_PROFIT", "Lợi nhuận thuần từ hoạt động kinh doanh"),
    ("31", "OTHER_INCOME", "Thu nhập khác"),
    ("32", "OTHER_EXPENSES", "Chi phí khác"),
    ("40", "OTHER_PROFIT", "Lợi nhuận khác"),
    ("50", "PROFIT_BEFORE_TAX", "Tổng lợi nhuận kế toán trước thuế"),
    ("51", "CURRENT_TAX_EXPENSE", "Chi phí thuế TNDN hiện hành"),
    ("52", "DEFERRED_TAX_EXPENSE", "Chi phí (thu nhập) thuế TNDN hoãn lại"),
    ("60", "NET_PROFIT", "Lợi nhuận sau thuế thu nhập doanh nghiệp"),
    ("61", "NET_PROFIT_PARENT", "Lợi nhuận sau thuế của cổ đông công ty mẹ"),
    ("62", "NET_PROFIT_NCI", "Lợi nhuận sau thuế của cổ đông không kiểm soát"),
    ("70", "EPS_BASIC", "Lãi cơ bản trên cổ phiếu"),
    ("71", "EPS_DILUTED", "Lãi suy giảm trên cổ phiếu"),
]
_IS_TT200: list[tuple[str, str, str]] = [
    ("21", "FINANCIAL_INCOME", "Doanh thu hoạt động tài chính"),
    ("22", "FINANCIAL_EXPENSES", "Chi phí tài chính"),
    ("23", "INTEREST_EXPENSE", "Trong đó: chi phí lãi vay"),
    ("24", "SHARE_OF_ASSOCIATES_PROFIT", "Phần lãi (lỗ) trong công ty liên doanh, liên kết"),
]
_IS_TT99: list[tuple[str, str, str]] = [
    ("21", "INVESTMENT_PROPERTY_DISPOSAL_GAIN", "Lãi/lỗ bán, thanh lý bất động sản đầu tư"),
    ("22", "FINANCIAL_INCOME", "Doanh thu hoạt động tài chính"),
    ("23", "FINANCIAL_EXPENSES", "Chi phí tài chính"),
    ("24", "INTEREST_EXPENSE", "Trong đó: chi phí đi vay"),
    ("27", "SHARE_OF_ASSOCIATES_PROFIT", "Lợi nhuận từ công ty liên doanh, liên kết"),
]

# --------------------------------------------------------------------------- cash flow

_CF_INDIRECT: list[tuple[str, str, str]] = [
    ("01", "PROFIT_BEFORE_TAX", "Lợi nhuận trước thuế"),
    ("02", "DEPRECIATION_AMORTISATION", "Khấu hao TSCĐ và BĐSĐT"),
    ("03", "PROVISIONS", "Các khoản dự phòng"),
    (
        "04",
        "FX_REVALUATION_GAIN_LOSS",
        "Lãi, lỗ chênh lệch tỷ giá do đánh giá lại khoản mục tiền tệ",
    ),
    ("05", "INVESTING_GAIN_LOSS", "Lãi, lỗ từ hoạt động đầu tư"),
    ("06", "INTEREST_EXPENSE", "Chi phí lãi vay / chi phí đi vay"),
    ("07", "OTHER_ADJUSTMENTS", "Các khoản điều chỉnh khác"),
    ("08", "OPERATING_PROFIT_BEFORE_WC", "Lợi nhuận từ HĐKD trước thay đổi vốn lưu động"),
    ("09", "CHANGE_RECEIVABLES", "Tăng, giảm các khoản phải thu"),
    ("10", "CHANGE_INVENTORIES", "Tăng, giảm hàng tồn kho"),
    ("11", "CHANGE_PAYABLES", "Tăng, giảm các khoản phải trả"),
    ("12", "CHANGE_PREPAID_EXPENSES", "Tăng, giảm chi phí trả trước / chờ phân bổ"),
    ("13", "CHANGE_TRADING_SECURITIES", "Tăng, giảm chứng khoán kinh doanh"),
    ("14", "INTEREST_PAID", "Tiền lãi vay / chi phí đi vay đã trả"),
    ("15", "INCOME_TAX_PAID", "Thuế thu nhập doanh nghiệp đã nộp"),
    ("16", "OTHER_OPERATING_RECEIPTS", "Tiền thu khác từ hoạt động kinh doanh"),
    ("17", "OTHER_OPERATING_PAYMENTS", "Tiền chi khác cho hoạt động kinh doanh"),
]
_CF_DIRECT: list[tuple[str, str, str]] = [
    ("01", "RECEIPTS_FROM_CUSTOMERS", "Tiền thu từ bán hàng, cung cấp dịch vụ và doanh thu khác"),
    ("02", "PAYMENTS_TO_SUPPLIERS", "Tiền chi trả cho người cung cấp hàng hóa và dịch vụ"),
    ("03", "PAYMENTS_TO_EMPLOYEES", "Tiền chi trả cho người lao động"),
    ("04", "INTEREST_PAID", "Tiền lãi vay / chi phí đi vay đã trả"),
    ("05", "INCOME_TAX_PAID", "Thuế thu nhập doanh nghiệp đã nộp"),
    ("06", "OTHER_OPERATING_RECEIPTS", "Tiền thu khác từ hoạt động kinh doanh"),
    ("07", "OTHER_OPERATING_PAYMENTS", "Tiền chi khác cho hoạt động kinh doanh"),
]
_CF_COMMON: list[tuple[str, str, str]] = [
    ("20", "NET_CASH_OPERATING", "Lưu chuyển tiền thuần từ hoạt động kinh doanh"),
    ("21", "CAPEX", "Tiền chi mua sắm, xây dựng TSCĐ và tài sản dài hạn khác"),
    ("22", "PROCEEDS_FROM_ASSET_DISPOSALS", "Tiền thu thanh lý, nhượng bán TSCĐ và TSDH khác"),
    ("23", "LOANS_GRANTED_DEBT_PURCHASED", "Tiền chi cho vay, mua công cụ nợ của đơn vị khác"),
    ("24", "LOANS_COLLECTED_DEBT_SOLD", "Tiền thu hồi cho vay, bán lại công cụ nợ"),
    ("25", "EQUITY_INVESTMENTS_MADE", "Tiền chi đầu tư góp vốn vào đơn vị khác"),
    ("26", "EQUITY_INVESTMENTS_RECOVERED", "Tiền thu hồi đầu tư góp vốn vào đơn vị khác"),
    ("27", "INTEREST_DIVIDENDS_RECEIVED", "Tiền thu lãi cho vay, cổ tức và lợi nhuận được chia"),
    ("30", "NET_CASH_INVESTING", "Lưu chuyển tiền thuần từ hoạt động đầu tư"),
    ("31", "PROCEEDS_FROM_SHARE_ISSUES", "Tiền thu từ phát hành cổ phiếu, nhận vốn góp"),
    ("32", "SHARE_BUYBACKS_CAPITAL_RETURNED", "Tiền trả lại vốn góp, mua lại cổ phiếu"),
    ("33", "PROCEEDS_FROM_BORROWINGS", "Tiền thu từ đi vay"),
    ("34", "REPAYMENTS_OF_BORROWINGS", "Tiền trả nợ gốc vay"),
    ("35", "FINANCE_LEASE_PRINCIPAL_PAID", "Tiền trả nợ gốc thuê tài chính"),
    ("36", "DIVIDENDS_PAID", "Cổ tức, lợi nhuận đã trả cho chủ sở hữu"),
    ("40", "NET_CASH_FINANCING", "Lưu chuyển tiền thuần từ hoạt động tài chính"),
    ("50", "NET_CHANGE_IN_CASH", "Lưu chuyển tiền thuần trong kỳ"),
    ("60", "CASH_BEGINNING", "Tiền và tương đương tiền đầu kỳ"),
    ("61", "FX_EFFECT_ON_CASH", "Ảnh hưởng của thay đổi tỷ giá hối đoái"),
    ("70", "CASH_ENDING", "Tiền và tương đương tiền cuối kỳ"),
]

_ENTERPRISE_REGIMES = (AccountingRegime.TT200_2014, AccountingRegime.TT99_2025)

LINE_DEFS: dict[tuple[AccountingRegime, StatementType], dict[str, LineDef]] = {
    (AccountingRegime.TT200_2014, StatementType.BALANCE_SHEET): _defs("BS", _BS_COMMON + _BS_TT200),
    (AccountingRegime.TT99_2025, StatementType.BALANCE_SHEET): _defs("BS", _BS_COMMON + _BS_TT99),
    (AccountingRegime.TT200_2014, StatementType.INCOME_STATEMENT): _defs(
        "IS", _IS_COMMON + _IS_TT200
    ),
    (AccountingRegime.TT99_2025, StatementType.INCOME_STATEMENT): _defs(
        "IS", _IS_COMMON + _IS_TT99
    ),
}
CASH_FLOW_DEFS: dict[str, dict[str, LineDef]] = {
    "indirect": _defs("CF", _CF_INDIRECT + _CF_COMMON),
    "direct": _defs("CF", _CF_DIRECT + _CF_COMMON),
}

# --------------------------------------------------------------------------- rules

_BS_RULES_TT200 = [
    "110 = 111 + 112",
    "120 = 121 + 122 + 123",
    "130 = 131 + 132 + 133 + 134 + 135 + 136 + 137 + 139",
    "140 = 141 + 149",
    "150 = 151 + 152 + 153 + 154 + 155",
    "100 = 110 + 120 + 130 + 140 + 150",
    "210 = 211 + 212 + 213 + 214 + 215 + 216 + 219",
    "221 = 222 + 223",
    "224 = 225 + 226",
    "227 = 228 + 229",
    "220 = 221 + 224 + 227",
    "230 = 231 + 232",
    "240 = 241 + 242",
    "250 = 251 + 252 + 253 + 254 + 255",
    "260 = 261 + 262 + 263 + 268 + 269",
    "200 = 210 + 220 + 230 + 240 + 250 + 260",
    "270 = 100 + 200",
    "310 = 311 + 312 + 313 + 314 + 315 + 316 + 317 + 318 + 319 + 320 + 321 + 322 + 323 + 324",
    "330 = 331 + 332 + 333 + 334 + 335 + 336 + 337 + 338 + 339 + 340 + 341 + 342 + 343",
    "300 = 310 + 330",
    "411 = 411a + 411b",
    "421 = 421a + 421b",
    "410 = 411 + 412 + 413 + 414 + 415 + 416 + 417 + 418 + 419 + 420 + 421 + 422 + 429",
    "430 = 431 + 432",
    "400 = 410 + 430",
    "440 = 300 + 400",
    "440 = 270",
]
_BS_RULES_TT99 = [
    "110 = 111 + 112",
    "120 = 121 + 122 + 123 + 124 + 125 + 126",
    "130 = 131 + 132 + 133 + 134 + 135 + 136 + 137",
    "140 = 141 + 142",
    "150 = 151 + 152 + 153",
    "160 = 161 + 162 + 163 + 164 + 165",
    "100 = 110 + 120 + 130 + 140 + 150 + 160",
    "210 = 211 + 212 + 213 + 214 + 215 + 216",
    "221 = 222 + 223",
    "224 = 225 + 226",
    "227 = 228 + 229",
    "220 = 221 + 224 + 227",
    "231 = 232 + 233",
    "233 = 234 + 235",
    "230 = 231 + 236 + 237 + 238",
    "240 = 241 + 242",
    "250 = 251 + 252",
    "260 = 261 + 262 + 263 + 264 + 265 + 266",
    "270 = 271 + 272 + 273 + 274 + 279",
    "200 = 210 + 220 + 230 + 240 + 250 + 260 + 270",
    "280 = 100 + 200",
    "310 = 311 + 312 + 313 + 314 + 315 + 316 + 317 + 318 + 319 + 320 + 321 + 322 + 323 + 324 + 325",
    "330 = 331 + 332 + 333 + 334 + 335 + 336 + 337 + 338 + 339 + 340 + 341 + 342 + 343 + 344",
    "300 = 310 + 330",
    "411 = 411a + 411b",
    "420 = 420a + 420b",
    "400 = 411 + 412 + 413 + 414 + 415 + 416 + 417 + 418 + 419 + 420 + 429",
    "440 = 300 + 400",
    "440 = 280",
]
_IS_RULES_COMMON_HEAD = ["10 = 01 - |02|", "20 = 10 - |11|"]
_IS_RULES_COMMON_TAIL = [
    "40 = 31 - |32|",
    "50 = 30 + 40",
    # Deferred tax keeps its sign (income in parentheses); some companies instead print every
    # expense line negative, which flips both tax lines: the second variant covers that.
    "60 = 50 - |51| - 52",
    "60 = 50 + 51 + 52",
    "60 = 61 + 62",
]
_IS_RULES = {
    AccountingRegime.TT200_2014: [
        *_IS_RULES_COMMON_HEAD,
        "30 = 20 + 21 - |22| + 24 - |25| - |26|",
        *_IS_RULES_COMMON_TAIL,
    ],
    AccountingRegime.TT99_2025: [
        *_IS_RULES_COMMON_HEAD,
        "30 = 20 + 21 + 22 - |23| - |25| - |26| + 27",
        *_IS_RULES_COMMON_TAIL,
    ],
}
_CF_RULES_TAIL = [
    "30 = 21 + 22 + 23 + 24 + 25 + 26 + 27",
    "40 = 31 + 32 + 33 + 34 + 35 + 36",
    "50 = 20 + 30 + 40",
    "70 = 50 + 60 + 61",
]
CASH_FLOW_RULES: dict[str, list[Rule]] = {
    "indirect": [
        parse_rule(r)
        for r in [
            "08 = 01 + 02 + 03 + 04 + 05 + 06 + 07",
            "20 = 08 + 09 + 10 + 11 + 12 + 13 + 14 + 15 + 16 + 17",
            *_CF_RULES_TAIL,
        ]
    ],
    "direct": [parse_rule(r) for r in ["20 = 01 + 02 + 03 + 04 + 05 + 06 + 07", *_CF_RULES_TAIL]],
}

RULES: dict[tuple[AccountingRegime, StatementType], list[Rule]] = {
    (AccountingRegime.TT200_2014, StatementType.BALANCE_SHEET): [
        parse_rule(r) for r in _BS_RULES_TT200
    ],
    (AccountingRegime.TT99_2025, StatementType.BALANCE_SHEET): [
        parse_rule(r) for r in _BS_RULES_TT99
    ],
    **{
        (regime, StatementType.INCOME_STATEMENT): [parse_rule(r) for r in rules]
        for regime, rules in _IS_RULES.items()
    },
}


def line_defs(
    regime: AccountingRegime, statement: StatementType, cash_flow_method: str | None = None
) -> dict[str, LineDef]:
    if statement is StatementType.CASH_FLOW and regime in _ENTERPRISE_REGIMES:
        return CASH_FLOW_DEFS[cash_flow_method or "indirect"]
    return LINE_DEFS.get((regime, statement), {})


def rules_for(
    regime: AccountingRegime, statement: StatementType, cash_flow_method: str | None = None
) -> list[Rule]:
    if statement is StatementType.CASH_FLOW and regime in _ENTERPRISE_REGIMES:
        return CASH_FLOW_RULES[cash_flow_method or "indirect"]
    return RULES.get((regime, statement), [])


STATEMENT_PREFIX = {
    StatementType.BALANCE_SHEET: "BS",
    StatementType.INCOME_STATEMENT: "IS",
    StatementType.CASH_FLOW: "CF",
    StatementType.EQUITY_CHANGES: "EQ",
    StatementType.OFF_BALANCE_SHEET: "OB",
    StatementType.NOTES: "NT",
}


def unmapped_canonical(statement: StatementType, source_code: str | None, label_key: str) -> str:
    """Canonical code for a row the taxonomy does not know (kept, never dropped)."""
    prefix = STATEMENT_PREFIX[statement]
    if source_code:
        return f"{prefix}.UNMAPPED.C{source_code.upper()}"
    slug = re.sub(r"[^A-Z0-9]+", "_", label_key.upper()).strip("_")[:48] or "ROW"
    return f"{prefix}.UNMAPPED.{slug}"
