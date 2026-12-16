"""Vietnamese text normalisation that tolerates OCR noise.

OCR of scanned BCTC keeps digits reliably but often drops or confuses diacritics
("Tiền và các khoản" -> "Tin và các khoån"). Matching therefore works on a *folded* form:
NFC, diacritics removed, đ -> d, lower case, punctuation collapsed to single spaces.
"""

from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher

_NON_ALNUM = re.compile(r"[^0-9a-z]+")
_VIET_MARKS = frozenset("ăâđêôơư")


def fold(text: str) -> str:
    """'Tổng cộng TÀI SẢN (270=100+200)' -> 'tong cong tai san 270 100 200'."""
    decomposed = unicodedata.normalize("NFD", text.replace("đ", "d").replace("Đ", "D"))
    stripped = "".join(c for c in decomposed if unicodedata.category(c) != "Mn")
    return _NON_ALNUM.sub(" ", stripped.lower()).strip()


def contains_any(folded_text: str, needles: tuple[str, ...] | list[str]) -> bool:
    """Word-boundary containment on folded text (needles must already be folded)."""
    padded = f" {folded_text} "
    return any(f" {needle} " in padded for needle in needles)


def similarity(a: str, b: str) -> float:
    """0..1 similarity of two folded strings (difflib ratio)."""
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a, b, autojunk=False).ratio()


def vietnamese_mark_ratio(text: str) -> float:
    """Share of letters that carry a Vietnamese diacritic or are ă/â/đ/ê/ô/ơ/ư.

    Real Vietnamese prose is ~25-40 %; a junk OCR layer from a non-Vietnamese engine is ~0 %.
    """
    letters = [c for c in unicodedata.normalize("NFC", text.lower()) if c.isalpha()]
    if not letters:
        return 0.0
    marked = 0
    for c in letters:
        if c in _VIET_MARKS:
            marked += 1
            continue
        base = unicodedata.normalize("NFD", c)
        if len(base) > 1:
            marked += 1
    return marked / len(letters)


# Characters that only show up when a TCVN3 (ABC) or VNI font is read without a Unicode map.
_LEGACY_MARKERS = frozenset("¸µ¶·¹¨©ª«¬®¯§¦¥¤£¢¡ð¼½¾ÆÇËÏÐÑ×ØÞßæçëïñ÷øþÿ")


def legacy_font_ratio(text: str) -> float:
    letters = [c for c in text if c.isalpha() or c in _LEGACY_MARKERS]
    if not letters:
        return 0.0
    return sum(1 for c in letters if c in _LEGACY_MARKERS) / len(letters)
