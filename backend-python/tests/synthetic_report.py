"""A small, internally consistent TT200 annual report (FY2025) built from positioned boxes."""

from __future__ import annotations

from spinx_backend.documents.layout import PageText
from tests.pagebuilder import Row, statement_page, text_page

BALANCE_SHEET: list[Row] = [
    ("100", "A. TÀI SẢN NGẮN HẠN", None, "1.000.000.000", "800.000.000"),
    ("110", "I. Tiền và các khoản tương đương tiền", "5", "600.000.000", "500.000.000"),
    ("111", "1. Tiền", None, "400.000.000", "350.000.000"),
    ("112", "2. Các khoản tương đương tiền", None, "200.000.000", "150.000.000"),
    ("130", "II. Các khoản phải thu ngắn hạn", None, "400.000.000", "300.000.000"),
    ("131", "1. Phải thu ngắn hạn của khách hàng", "6", "450.000.000", "330.000.000"),
    ("137", "2. Dự phòng phải thu ngắn hạn khó đòi", None, "(50.000.000)", "(30.000.000)"),
    ("200", "B. TÀI SẢN DÀI HẠN", None, "500.000.000", "400.000.000"),
    ("220", "I. Tài sản cố định", None, "500.000.000", "400.000.000"),
    ("221", "1. Tài sản cố định hữu hình", "7", "500.000.000", "400.000.000"),
    ("222", "- Nguyên giá", None, "800.000.000", "600.000.000"),
    ("223", "- Giá trị hao mòn lũy kế", None, "(300.000.000)", "(200.000.000)"),
    ("270", "TỔNG CỘNG TÀI SẢN (270 = 100 + 200)", None, "1.500.000.000", "1.200.000.000"),
    ("300", "C. NỢ PHẢI TRẢ", None, "600.000.000", "500.000.000"),
    ("310", "I. Nợ ngắn hạn", None, "600.000.000", "500.000.000"),
    ("311", "1. Phải trả người bán ngắn hạn", None, "600.000.000", "500.000.000"),
    ("400", "D. VỐN CHỦ SỞ HỮU", None, "900.000.000", "700.000.000"),
    ("410", "I. Vốn chủ sở hữu", "8", "900.000.000", "700.000.000"),
    ("411", "1. Vốn góp của chủ sở hữu", None, "500.000.000", "500.000.000"),
    ("421", "2. Lợi nhuận sau thuế chưa phân phối", None, "400.000.000", "200.000.000"),
    ("440", "TỔNG CỘNG NGUỒN VỐN (440 = 300 + 400)", None, "1.500.000.000", "1.200.000.000"),
]

INCOME_STATEMENT: list[Row] = [
    ("01", "1. Doanh thu bán hàng và cung cấp dịch vụ", "9", "2.000.000.000", "1.500.000.000"),
    ("02", "2. Các khoản giảm trừ doanh thu", None, "20.000.000", "-"),
    (
        "10",
        "3. Doanh thu thuần về bán hàng và cung cấp dịch vụ",
        None,
        "1.980.000.000",
        "1.500.000.000",
    ),
    ("11", "4. Giá vốn hàng bán", None, "1.400.000.000", "1.100.000.000"),
    ("20", "5. Lợi nhuận gộp về bán hàng và cung cấp dịch vụ", None, "580.000.000", "400.000.000"),
    ("21", "6. Doanh thu hoạt động tài chính", None, "20.000.000", "10.000.000"),
    ("22", "7. Chi phí tài chính", None, "30.000.000", "20.000.000"),
    ("23", "Trong đó: Chi phí lãi vay", None, "25.000.000", "15.000.000"),
    ("25", "8. Chi phí bán hàng", None, "100.000.000", "80.000.000"),
    ("26", "9. Chi phí quản lý doanh nghiệp", None, "220.000.000", "110.000.000"),
    ("30", "10. Lợi nhuận thuần từ hoạt động kinh doanh", None, "250.000.000", "200.000.000"),
    ("31", "11. Thu nhập khác", None, "10.000.000", "5.000.000"),
    ("32", "12. Chi phí khác", None, "10.000.000", "5.000.000"),
    ("40", "13. Lợi nhuận khác", None, "-", "-"),
    ("50", "14. Tổng lợi nhuận kế toán trước thuế", None, "250.000.000", "200.000.000"),
    ("51", "15. Chi phí thuế TNDN hiện hành", None, "50.000.000", "40.000.000"),
    ("52", "16. Chi phí thuế TNDN hoãn lại", None, "-", "-"),
    ("60", "17. Lợi nhuận sau thuế thu nhập doanh nghiệp", None, "200.000.000", "160.000.000"),
    ("70", "18. Lãi cơ bản trên cổ phiếu", None, "4.000", "3.200"),
]

CASH_FLOW: list[Row] = [
    ("01", "1. Lợi nhuận trước thuế", None, "250.000.000", "200.000.000"),
    ("02", "Khấu hao tài sản cố định", None, "100.000.000", "80.000.000"),
    ("08", "Lợi nhuận kinh doanh trước thay đổi vốn lưu động", None, "350.000.000", "280.000.000"),
    ("09", "Tăng, giảm các khoản phải thu", None, "(100.000.000)", "(50.000.000)"),
    ("11", "Tăng, giảm các khoản phải trả", None, "100.000.000", "70.000.000"),
    ("15", "Thuế thu nhập doanh nghiệp đã nộp", None, "(50.000.000)", "(40.000.000)"),
    ("20", "Lưu chuyển tiền thuần từ hoạt động kinh doanh", None, "300.000.000", "260.000.000"),
    ("21", "1. Tiền chi để mua sắm tài sản cố định", None, "(200.000.000)", "(150.000.000)"),
    ("30", "Lưu chuyển tiền thuần từ hoạt động đầu tư", None, "(200.000.000)", "(150.000.000)"),
    ("36", "1. Cổ tức, lợi nhuận đã trả cho chủ sở hữu", None, "-", "(10.000.000)"),
    ("40", "Lưu chuyển tiền thuần từ hoạt động tài chính", None, "-", "(10.000.000)"),
    ("50", "Lưu chuyển tiền thuần trong năm", None, "100.000.000", "100.000.000"),
    ("60", "Tiền và tương đương tiền đầu năm", None, "500.000.000", "400.000.000"),
    ("70", "Tiền và tương đương tiền cuối năm", "5", "600.000.000", "500.000.000"),
]

FRONT_PAGE = [
    "CÔNG TY CỔ PHẦN ABC",
    "BÁO CÁO TÀI CHÍNH HỢP NHẤT ĐÃ ĐƯỢC KIỂM TOÁN",
    "Cho năm tài chính kết thúc ngày 31 tháng 12 năm 2025",
]
AUDIT_PAGE = [
    "BÁO CÁO KIỂM TOÁN ĐỘC LẬP",
    "Chúng tôi đã kiểm toán báo cáo tài chính hợp nhất kèm theo",
]


def enterprise_report(
    balance_sheet: list[Row] | None = None,
    income_statement: list[Row] | None = None,
) -> list[PageText]:
    return [
        text_page(1, FRONT_PAGE),
        text_page(2, AUDIT_PAGE),
        statement_page(
            3,
            title="BẢNG CÂN ĐỐI KẾ TOÁN HỢP NHẤT",
            subtitle="Tại ngày 31 tháng 12 năm 2025",
            headers=("31/12/2025", "31/12/2024"),
            rows=balance_sheet or BALANCE_SHEET,
        ),
        statement_page(
            4,
            title="BÁO CÁO KẾT QUẢ HOẠT ĐỘNG KINH DOANH HỢP NHẤT",
            subtitle="Cho năm tài chính kết thúc ngày 31 tháng 12 năm 2025",
            headers=("Năm 2025", "Năm 2024"),
            rows=income_statement or INCOME_STATEMENT,
            form_lines=("Mẫu số B 02 - DN/HN",),
        ),
        statement_page(
            5,
            title="BÁO CÁO LƯU CHUYỂN TIỀN TỆ HỢP NHẤT",
            subtitle="(Theo phương pháp gián tiếp)",
            headers=("Năm 2025", "Năm 2024"),
            rows=CASH_FLOW,
            form_lines=("Mẫu số B 03 - DN/HN",),
        ),
        text_page(6, ["THUYẾT MINH BÁO CÁO TÀI CHÍNH HỢP NHẤT", "1. Đặc điểm hoạt động"]),
    ]
