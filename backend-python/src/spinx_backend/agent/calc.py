"""Arithmetic over cited values, so the model never does mental math.

``(c12 - c8) / c8 * 100`` is parsed with :mod:`ast` and evaluated in :class:`~decimal.Decimal`
with a whitelist: numbers, citation ids, + - * /, unary minus, parentheses, ``abs``/``min``/
``max``. Money is in đồng, percentages as percent numbers (12.34 for 12,34 %).
"""

from __future__ import annotations

import ast
import re
from decimal import Decimal, DivisionByZero, InvalidOperation, localcontext

from spinx_backend.agent.citations import CitationRegistry

MAX_LENGTH = 300
MAX_NODES = 120
_CITE = re.compile(r"^c\d+$")


class CalcError(ValueError):
    pass


def evaluate(expression: str, registry: CitationRegistry) -> tuple[Decimal, list[str]]:
    """Value of ``expression`` and the citation ids it used."""
    if len(expression) > MAX_LENGTH:
        raise CalcError(f"Biểu thức dài quá {MAX_LENGTH} ký tự.")
    try:
        tree = ast.parse(expression.replace("×", "*").replace("÷", "/"), mode="eval")
    except SyntaxError as exc:
        raise CalcError(f"Biểu thức không hợp lệ: {exc.msg}") from None
    if sum(1 for _ in ast.walk(tree)) > MAX_NODES:
        raise CalcError("Biểu thức quá phức tạp.")
    used: list[str] = []

    def ev(node: ast.AST) -> Decimal:
        match node:
            case ast.Expression(body=body):
                return ev(body)
            case ast.Constant(value=bool()):
                raise CalcError("Không dùng giá trị logic.")
            case ast.Constant(value=int() | float() as number):
                return Decimal(str(number))
            case ast.Name(id=name) if _CITE.match(name):
                entry = registry.get(name)
                if entry is None:
                    raise CalcError(f"Không có trích dẫn {name}.")
                quantity = entry.single
                if quantity is None:
                    raise CalcError(
                        f"{name} là đoạn văn bản, không phải một giá trị; dùng số liệu bảng."
                    )
                used.append(name)
                return quantity.value
            case ast.UnaryOp(op=ast.USub(), operand=operand):
                return -ev(operand)
            case ast.UnaryOp(op=ast.UAdd(), operand=operand):
                return ev(operand)
            case ast.BinOp(left=left, op=op, right=right):
                a, b = ev(left), ev(right)
                if isinstance(op, ast.Add):
                    return a + b
                if isinstance(op, ast.Sub):
                    return a - b
                if isinstance(op, ast.Mult):
                    return a * b
                if isinstance(op, ast.Div):
                    if b == 0:
                        raise CalcError("Chia cho 0.")
                    return a / b
                raise CalcError("Chỉ hỗ trợ + - * /.")
            case ast.Call(func=ast.Name(id=fn), args=args, keywords=[]) if fn in (
                "abs",
                "min",
                "max",
            ):
                values = [ev(a) for a in args]
                if not values or (fn == "abs" and len(values) != 1):
                    raise CalcError(f"Sai số tham số cho {fn}.")
                return (
                    abs(values[0]) if fn == "abs" else min(values) if fn == "min" else max(values)
                )
            case _:
                raise CalcError(f"Không hỗ trợ cú pháp: {type(node).__name__}.")

    with localcontext() as ctx:
        ctx.prec = 28
        try:
            result = ev(tree)
        except (InvalidOperation, DivisionByZero) as exc:
            raise CalcError(f"Lỗi tính toán: {exc}") from None
    return result, list(dict.fromkeys(used))
