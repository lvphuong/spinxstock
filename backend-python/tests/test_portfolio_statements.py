"""Importing statements into a portfolio (P2): DNSE Excel exports and the spinxstock CSV.

The DNSE workbooks here are synthetic: same layout as the EntradeX exports (an account block,
a two-row header starting with "STT", numbered rows, a footer), made-up account and trades.
Set ``SPINX_DNSE_SAMPLES_DIR`` to a folder of real exports to also read those (kept outside the
repository: they carry the account number and the holder's name).
"""

from __future__ import annotations

import datetime as dt
import os
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from openpyxl import Workbook

from spinx_backend.portfolio.statements import parse_statement, read_bytes
from spinx_backend.runtime import Runtime
from spinx_contracts.portfolio import StatementPreview

ACCOUNT = "064C771234"
SUB_ACCOUNT = "0001771234"
HOLDER = "NGUYEN VAN THU NGHIEM"

_ORDER_TOP = [
    "STT", "Thời gian đặt", " Ngày giao dịch", "Lệnh", "Mã", "Số tiểu khoản", "Tỷ lệ tiền mặt",
    "Chi tiết giao dịch", None, None, None, None, "Tỷ lệ phí", "Phí", None, "Thuế",
    "Trạng thái", "Kênh",
]  # fmt: skip
_ORDER_SUB = [
    None, None, None, None, None, None, None, "KL đặt", "KL khớp", "Giá đặt", "Giá khớp",
    "Giá trị khớp", None, "Phí trả Sở", "Phí DNSE", None, None, None,
]  # fmt: skip


def _account_block(ws: Any, title: str) -> None:
    ws.append([])
    ws.append([])
    ws.append(["CÔNG TY CỔ PHẦN CHỨNG KHOÁN DNSE"])
    ws.append([title])
    ws.append([f"Số tài khoản: {ACCOUNT}"])
    ws.append([])
    ws.append([f"Họ tên: {HOLDER}"])
    ws.append(["Từ ngày 01/01/2026 đến ngày 31/03/2026"])
    ws.append([])


def dnse_orders(path: Path, orders: Sequence[dict[str, Any]]) -> Path:
    """Orders as EntradeX lists them, newest first. Keys: placed (datetime), side, ticker,
    ordered, filled, price, value (default q×p), rate, fee, tax, status."""
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "KH - LS KHỚP LỆNH"
    _account_block(ws, "BÁO CÁO LỊCH SỬ KHỚP LỆNH")
    ws.append(["Tiểu khoản: Tất cả"])
    ws.append([])
    ws.append([])
    ws.append(_ORDER_TOP)
    ws.append(_ORDER_SUB)
    for n, o in enumerate(orders, start=1):
        placed: dt.datetime = o["placed"]
        filled = o.get("filled", o["ordered"])
        price = o["price"] if filled else 0
        ws.append(
            [
                float(n), placed, dt.datetime.combine(placed.date(), dt.time()), o["side"],
                o["ticker"], SUB_ACCOUNT, 1.0, float(o["ordered"]), float(filled),
                float(o.get("order_price", o["price"])), float(price),
                float(o.get("value", filled * price)), o.get("rate", 0.0015),
                float(o.get("fee", 0)), 0.0, float(o.get("tax", 0)),
                o.get("status", "Đã khớp" if filled else "Hết hiệu lực"), "EntradeX",
            ]
        )  # fmt: skip
    ws.append([None] * 18)
    ws.append([None] * 15 + ["Ngày 31 tháng 03 năm 2026"])
    wb.save(path)
    return path


def dnse_cash(path: Path, lines: Sequence[tuple[str, int, str]], opening: int = 5_000_000) -> Path:
    """Cash lines oldest first: (dd/mm/yyyy, signed amount, description)."""
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "KH - LS tiền"
    _account_block(ws, "SAO KÊ TIỀN")
    ws.append(["Tiểu khoản: Tất cả", "Mã chứng khoán:", "Tất cả"])
    ws.append([])
    ws.append([])
    ws.append([])
    ws.append(["STT", "Ngày GD", "Phát sinh", None, "Số dư", "Mô tả"])
    ws.append([None, None, "Tăng", "Giảm", None, None])
    ws.append([None, None, None, None, opening, "Dư đầu kỳ"])
    balance = opening
    for n, (day, amount, text) in enumerate(lines, start=1):
        balance += amount
        ws.append([n, day, max(amount, 0), min(amount, 0), balance, text])
    ws.append(["Tổng cộng", None, None, None, balance, "Dư cuối kỳ"])
    ws.append([None] * 6)
    ws.append([None] * 5 + ["Ngày 31 tháng 03 năm 2026"])
    wb.save(path)
    return path


def _at(day: int, month: int, hour: int = 9, minute: int = 15) -> dt.datetime:
    return dt.datetime(2026, month, day, hour, minute, 7, 123000)


ORDERS = [
    # newest first, as exported
    {"placed": _at(20, 3, 10, 5), "side": "BÁN", "ticker": "HPG", "ordered": 500,
     "price": 28000, "fee": 21000, "tax": 14000},
    {"placed": _at(12, 3), "side": "MUA", "ticker": "FPT", "ordered": 200, "filled": 0,
     "price": 95000},
    {"placed": _at(5, 3, 9, 30), "side": "MUA", "ticker": "HPG", "ordered": 1000, "filled": 600,
     "price": 25000, "value": 0, "fee": 22500, "status": "Hết hiệu lực"},
    {"placed": _at(5, 3, 9, 1), "side": "MUA", "ticker": "HPG", "ordered": 400, "price": 24800,
     "fee": 14880},
    {"placed": _at(2, 3), "side": "MUA", "ticker": "VNM", "ordered": 100, "filled": 0,
     "price": 61000, "status": "Đã huỷ"},
]  # fmt: skip

CASH = [
    ("02/03/2026", 300_000, "Nộp tiền vào tài khoản"),
    ("05/03/2026", -9_920_000, "Trả tiền mua 400 HPG ngày 05/03/2026"),
    ("05/03/2026", -14_880, "Thu phí trả sở Mua 400 HPG ngày 05/03/2026"),
    ("16/03/2026", 950_000, "Cổ tức bằng tiền sau thuế TNCN VNM 1000 đ/cp ngày ĐKCC 02/03/2026 "),
    ("31/03/2026", 2_150, "Lãi tiền gửi tháng 03/2026"),
    ("31/03/2026", -11_000, "Phí lưu ký tháng 03/2026"),
    ("31/03/2026", -108, "Thu thuế TNCN từ lãi tài khoản không ngủ tháng 03/2026 (Online)"),
    ("31/03/2026", -5_000, "Lãi tiền gửi tháng 03/2026"),
]


# ---------------------------------------------------------------------- readers


def _read(path: Path) -> Any:
    return parse_statement(read_bytes(path), path.suffix)


def test_order_history_counts_what_was_matched_not_the_status(tmp_path: Path) -> None:
    statement = _read(dnse_orders(tmp_path / "orders.xlsx", ORDERS))
    assert statement.parser.value == "dnse_orders"
    assert (statement.period_start, statement.period_end) == (
        dt.date(2026, 3, 2),
        dt.date(2026, 3, 20),
    )
    rows = {r.row_no: r for r in statement.rows}
    assert sorted(rows) == [15, 17, 18]  # the two unmatched orders are left out
    assert all(r.status.value == "new" for r in rows.values())

    sell = rows[15].transaction
    assert (sell.kind.value, sell.ticker, sell.quantity, sell.price, sell.fee, sell.tax) == (
        "sell", "HPG", 500, 28000, 21000, 14000
    )  # fmt: skip
    # expired after 600 of 1 000 matched, value column left at 0: still a buy of 600
    partial = rows[17].transaction
    assert (partial.kind.value, partial.quantity, partial.price, partial.fee) == (
        "buy", 600, 25000, 22500
    )  # fmt: skip
    assert partial.note == "DNSE: khớp một phần 600/1.000 cp."
    assert rows[17].dedup_key != rows[18].dedup_key
    assert rows[18].order_key < rows[17].order_key  # placed earlier the same day

    assert statement.warnings[:2] == [
        "Bỏ qua 2 lệnh không khớp (hết hiệu lực hoặc đã huỷ, KL khớp = 0).",
        "1 lệnh khớp một phần được nhập theo khối lượng đã khớp.",
    ]


def test_the_price_unit_is_confirmed_by_the_file_never_guessed(tmp_path: Path) -> None:
    in_thousands = [
        {"placed": _at(5, 3), "side": "MUA", "ticker": "HPG", "ordered": 100, "price": 25.5,
         "value": 2_550_000, "fee": 3825},
        {"placed": _at(6, 3), "side": "MUA", "ticker": "HPG", "ordered": 100, "price": 26,
         "value": 0, "fee": 0},
    ]  # fmt: skip
    rows = _read(dnse_orders(tmp_path / "k.xlsx", in_thousands)).rows
    assert [(r.status.value, r.transaction.price) for r in rows] == [("new", 25500), ("new", 26000)]

    nothing_to_check = [
        {"placed": _at(5, 3), "side": "MUA", "ticker": "HPG", "ordered": 100, "price": 25000,
         "value": 0, "fee": 0},
    ]  # fmt: skip
    [row] = _read(dnse_orders(tmp_path / "none.xlsx", nothing_to_check)).rows
    assert row.status.value == "error"
    assert row.message.startswith("Không xác định được đơn vị giá")

    inconsistent = [
        {"placed": _at(5, 3), "side": "MUA", "ticker": "HPG", "ordered": 100, "price": 25000},
        {"placed": _at(6, 3), "side": "MUA", "ticker": "HPG", "ordered": 100, "price": 25000,
         "value": 2_600_000},
    ]  # fmt: skip
    rows = _read(dnse_orders(tmp_path / "bad.xlsx", inconsistent)).rows
    assert [r.status.value for r in rows] == ["new", "error"]
    assert rows[1].message == "KL khớp × giá khớp không khớp với giá trị khớp hoặc phí trên sao kê."


def test_cash_history_imports_income_and_fees_and_skips_trades(tmp_path: Path) -> None:
    statement = _read(dnse_cash(tmp_path / "KH - LS tiền.xlsx", CASH))
    assert statement.parser.value == "dnse_cash"
    got = [
        (
            r.status.value,
            r.transaction.kind.value if r.transaction else None,
            r.transaction.ticker if r.transaction else None,
            str(r.transaction.amount) if r.transaction else None,
        )
        for r in statement.rows
    ]
    assert got == [
        ("skipped", None, None, None),  # deposits are not recognised yet: entered by hand
        ("skipped", None, None, None),  # the buy itself comes from the order history
        ("skipped", None, None, None),
        ("new", "dividend_cash", "VNM", "950000"),
        ("new", "interest", None, "2150"),
        ("new", "fee", None, "11000"),
        ("new", "fee", None, "108"),
        ("error", None, None, None),  # "interest" taking money out
    ]
    dividend = statement.rows[3].transaction
    assert dividend.trade_date == dt.date(2026, 3, 16)
    assert dividend.ex_date is None
    assert dividend.tax is None
    assert (
        dividend.note == "DNSE: cổ tức 1000 đ/cp, ĐKCC 02/03/2026; số tiền thực nhận sau thuế TNCN."
    )
    assert statement.rows[0].message.startswith("Chưa nhận diện được")
    assert statement.rows[7].message == "Chiều tiền (tăng/giảm) không khớp với diễn giải."
    assert statement.warnings[0].startswith("Bỏ qua 2 dòng tiền của lệnh mua/bán")
    assert "5.000.000 đ" in statement.warnings[1]
    # each line has its own key (date, amounts, running balance, description)
    keys = [r.dedup_key for r in statement.rows if r.dedup_key]
    assert len(keys) == len(set(keys)) == 4


@pytest.mark.skipif(
    not os.environ.get("SPINX_DNSE_SAMPLES_DIR"), reason="real DNSE exports not provided"
)
def test_real_dnse_exports_are_read_without_errors() -> None:
    folder = Path(os.environ["SPINX_DNSE_SAMPLES_DIR"])
    files = [p for p in folder.glob("*.xlsx") if p.stat().st_size > 1000]
    assert files
    for path in files:
        statement = _read(path)
        errors = [r for r in statement.rows if r.status.value == "error"]
        assert not errors, (path.name, [(r.row_no, r.message) for r in errors])
        keys = [r.dedup_key for r in statement.rows if r.dedup_key]
        assert len(keys) == len(set(keys)), path.name


# ---------------------------------------------------------------------- API


async def _portfolio(client: httpx.AsyncClient, name: str = "DNSE", **extra: Any) -> str:
    response = await client.post("/v1/portfolios", json={"name": name, **extra})
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


async def _preview(client: httpx.AsyncClient, pid: str, path: Path) -> httpx.Response:
    return await client.post(f"/v1/portfolios/{pid}/imports/preview", json={"path": str(path)})


async def _commit(
    client: httpx.AsyncClient, pid: str, path: Path, sha: str, rows: list[int]
) -> httpx.Response:
    return await client.post(
        f"/v1/portfolios/{pid}/imports",
        json={"path": str(path), "file_sha256": sha, "accept_rows": rows},
    )


async def _import_all(client: httpx.AsyncClient, pid: str, path: Path) -> StatementPreview:
    response = await _preview(client, pid, path)
    assert response.status_code == 200, response.text
    preview = StatementPreview.model_validate(response.json())
    new = [r.row_no for r in preview.rows if r.status.value == "new"]
    committed = await _commit(client, pid, path, preview.file_sha256, new)
    assert committed.status_code == 201, committed.text
    assert committed.json()["added"] == len(new)
    return preview


async def _ledger(client: httpx.AsyncClient, pid: str) -> list[dict[str, Any]]:
    response = await client.get(f"/v1/portfolios/{pid}/transactions")
    assert response.status_code == 200
    return list(reversed(response.json()))  # oldest first


async def test_a_statement_is_previewed_then_imported_once(
    client: httpx.AsyncClient, runtime: Runtime, tmp_path: Path
) -> None:
    pid = await _portfolio(client)
    path = dnse_orders(tmp_path / "DNSE_Báo_cáo_lịch_sử_lệnh.xlsx", ORDERS)
    response = await _preview(client, pid, path)
    assert response.status_code == 200, response.text
    assert ACCOUNT not in response.text
    assert SUB_ACCOUNT not in response.text
    assert HOLDER not in response.text
    preview = StatementPreview.model_validate(response.json())
    assert (preview.parser_label, preview.file_name) == (
        "DNSE – lịch sử lệnh", "DNSE_Báo_cáo_lịch_sử_lệnh.xlsx"
    )  # fmt: skip
    assert (preview.new_count, preview.duplicate_count, preview.error_count) == (3, 0, 0)
    # the sale needs the 1 000 shares held: the 400 + 600 bought just before cover it
    assert not any("không hợp lệ" in w for w in preview.warnings)

    committed = await _commit(client, pid, path, preview.file_sha256, [15, 17, 18, 999])
    assert committed.status_code == 201, committed.text
    assert committed.json()["added"] == 3
    assert committed.json()["skipped"] == 1
    ledger = await _ledger(client, pid)
    assert [(t["trade_date"], t["kind"], t["quantity"], t["seq"], t["source"]) for t in ledger] == [
        ("2026-03-05", "buy", 400, 1, "import"),  # placed 09:01, before the 09:30 order
        ("2026-03-05", "buy", 600, 2, "import"),
        ("2026-03-20", "sell", 500, 1, "import"),
    ]
    import_id = committed.json()["import_id"]
    assert all(t["import_id"] == import_id for t in ledger)
    [record] = runtime.database().query("SELECT * FROM portfolio_imports")
    assert (record["file_name"], record["parser"], record["added"], record["skipped"]) == (
        "DNSE_Báo_cáo_lịch_sử_lệnh.xlsx", "dnse_orders", 3, 1
    )  # fmt: skip
    assert record["file_sha256"] == preview.file_sha256

    # the same file again, or an overlapping export: nothing new
    again = StatementPreview.model_validate((await _preview(client, pid, path)).json())
    assert (again.new_count, again.duplicate_count) == (0, 3)
    assert {r.message for r in again.rows} == {"Đã có trong sổ."}
    nothing = await _commit(client, pid, path, again.file_sha256, [15, 17, 18])
    assert nothing.json() == {"import_id": None, "added": 0, "skipped": 3}
    assert len(await _ledger(client, pid)) == 3


async def test_a_file_changed_after_the_preview_is_refused(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    pid = await _portfolio(client)
    path = dnse_orders(tmp_path / "orders.xlsx", ORDERS)
    preview = StatementPreview.model_validate((await _preview(client, pid, path)).json())
    dnse_orders(path, ORDERS[1:])
    refused = await _commit(client, pid, path, preview.file_sha256, [15])
    assert refused.status_code == 422
    assert refused.json()["message"] == "File đã thay đổi sau khi xem trước; hãy xem trước lại."
    assert await _ledger(client, pid) == []


async def test_a_sale_of_shares_held_before_the_statement_needs_an_opening_balance(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    pid = await _portfolio(client)
    path = dnse_orders(tmp_path / "orders.xlsx", ORDERS[:1])  # only the sale of 500 HPG
    preview = StatementPreview.model_validate((await _preview(client, pid, path)).json())
    assert preview.warnings[0] == (
        "Nếu nhập tất cả dòng mới, sổ sẽ không hợp lệ: Bán 500 HPG ngày 20/03/2026 vượt số đang "
        "nắm (0). Hãy nhập Số dư đầu kỳ cho các mã đã nắm từ trước khoảng ngày của sao kê, hoặc "
        "bỏ chọn dòng đó."
    )
    refused = await _commit(client, pid, path, preview.file_sha256, [15])
    assert refused.status_code == 422
    assert refused.json()["message"].startswith("Không nhập được: Bán 500 HPG")
    assert await _ledger(client, pid) == []

    opening = await client.post(
        f"/v1/portfolios/{pid}/transactions",
        json={"kind": "opening", "trade_date": "2026-01-02", "ticker": "HPG", "quantity": 500,
              "price": "21000"},
    )  # fmt: skip
    assert opening.status_code == 201
    assert (await _commit(client, pid, path, preview.file_sha256, [15])).status_code == 201


async def test_files_that_are_not_statements_are_explained(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    pid = await _portfolio(client)
    error_page = tmp_path / "DNSE_Báo_cáo_lịch_sử_lệnh_2025-01-01_2026-12-21.xlsx"
    error_page.write_text(
        '{"status":400,"code":"INVALID_INPUT","message":"from date is too old"}', encoding="utf-8"
    )
    other = Workbook()
    other.active.append(["Mã", "Giá"])  # type: ignore[union-attr]
    other.save(tmp_path / "other.xlsx")
    (tmp_path / "bank.csv").write_text("date,amount\n2026-01-01,5\n", encoding="utf-8")
    (tmp_path / "report.pdf").write_bytes(b"%PDF-1.7")
    (tmp_path / "old.xls").write_bytes(b"\xd0\xcf\x11\xe0")
    cases = {
        str(error_page): "File không phải Excel .xlsx hợp lệ.",
        str(tmp_path / "other.xlsx"): "Không nhận ra file Excel.",
        str(tmp_path / "bank.csv"): "Không nhận ra file CSV",
        str(tmp_path / "report.pdf"): "Định dạng .pdf chưa hỗ trợ",
        str(tmp_path / "old.xls"): "File Excel đời cũ (.xls) chưa đọc được; hãy mở bằng Excel",
        str(tmp_path / "missing.xlsx"): "Không tìm thấy file: missing.xlsx",
        "orders.xlsx": "Cần đường dẫn tuyệt đối tới file.",
    }
    for path, message in cases.items():
        response = await client.post(f"/v1/portfolios/{pid}/imports/preview", json={"path": path})
        assert response.status_code == 422, path
        assert response.json()["message"].startswith(message), response.json()["message"]
    unknown = await client.post(
        "/v1/portfolios/pf_0000000000000000/imports/preview", json={"path": str(error_page)}
    )
    assert unknown.status_code == 404


async def test_the_csv_export_restores_the_ledger_and_keeps_statement_keys(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    pid = await _portfolio(client, track_cash=True)
    manual = [
        {"kind": "deposit", "trade_date": "2026-03-01", "amount": "50000000"},
        {"kind": "opening", "trade_date": "2026-03-01", "ticker": "VNM", "quantity": 100,
         "price": "60500.5", "note": "=HYPERLINK(\"x\") chuyển từ SSI, ghi chú “có dấu”"},
        {"kind": "dividend_stock", "trade_date": "2026-03-25", "ex_date": "2026-03-10",
         "ticker": "VNM", "quantity": 10},
        {"kind": "deposit", "trade_date": "2026-03-01", "amount": "50000000"},
    ]  # fmt: skip
    for item in manual:
        added = await client.post(f"/v1/portfolios/{pid}/transactions", json=item)
        assert added.status_code == 201, added.text
    orders = dnse_orders(tmp_path / "orders.xlsx", ORDERS)
    cash = dnse_cash(tmp_path / "cash.xlsx", CASH)
    await _import_all(client, pid, orders)
    await _import_all(client, pid, cash)
    original = await _ledger(client, pid)
    assert len(original) == 4 + 3 + 4

    exported = await client.get(f"/v1/portfolios/{pid}/export.csv")
    assert exported.status_code == 200
    assert exported.headers["content-type"].startswith("text/csv")
    assert exported.content.startswith(b"\xef\xbb\xbf")  # BOM: Excel reads the notes right
    text = exported.content.decode("utf-8-sig")
    assert text.splitlines()[0] == (
        "kind,trade_date,ex_date,settle_date,ticker,quantity,price,amount,fee,tax,note,ref"
    )
    assert "'=HYPERLINK" in text  # not a formula when opened in a spreadsheet
    backup = tmp_path / "danh-muc.csv"
    backup.write_bytes(exported.content)

    restored = await _portfolio(client, "Khôi phục", track_cash=True)
    preview = await _import_all(client, restored, backup)
    assert preview.parser.value == "spinx_csv"
    assert preview.new_count == len(original)

    def essence(rows: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
        keep = ("kind", "trade_date", "ex_date", "settle_date", "ticker", "quantity", "price",
                "amount", "fee", "tax", "note", "seq")  # fmt: skip
        return [tuple(t[k] for k in keep) for t in rows]

    assert essence(await _ledger(client, restored)) == essence(original)

    # the statements' keys came along: importing them again finds nothing new
    for path in (orders, cash):
        again = StatementPreview.model_validate((await _preview(client, restored, path)).json())
        assert again.new_count == 0, path.name
    # and the backup itself, compared line by line (two identical deposits stay two)
    again = StatementPreview.model_validate((await _preview(client, restored, backup)).json())
    assert (again.new_count, again.duplicate_count) == (0, len(original))


async def test_csv_lines_are_checked_like_manual_entries(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    pid = await _portfolio(client)
    path = tmp_path / "tay.csv"
    path.write_text(
        "trade_date,kind,ticker,quantity,price,fee,note\n"
        "05/01/2026,Mua,hpg,1000,25000,37500,\n"
        "2026-01-06,buy,HPG,10.5,25000,,\n"
        "2026-01-07,swap,HPG,1,1,,\n"
        '2026-01-08,sell,HPG,100,"25,000",,\n'
        "2026-01-09,deposit,,,,,'=1+1\n",
        encoding="utf-8",
    )
    preview = StatementPreview.model_validate((await _preview(client, pid, path)).json())
    assert [(r.row_no, r.status.value, r.message) for r in preview.rows] == [
        (2, "new", None),
        (3, "error", "Số lượng phải là số nguyên."),
        (4, "error", "Loại giao dịch “swap” không hợp lệ."),
        (5, "error", "Số không hợp lệ: “25,000” (dùng dạng 1234567.5, không dấu phân cách nghìn)."),
        (6, "error", "Giao dịch Nộp tiền cần số tiền."),
    ]
    first = preview.rows[0].transaction
    assert first is not None
    assert (first.ticker, first.trade_date) == ("HPG", dt.date(2026, 1, 5))
    assert first.fee == Decimal(37500)
