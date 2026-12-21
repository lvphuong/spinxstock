"""Text folding shared by the app and the team server, so keyword search matches the same words
on both sides.

OCR of scanned BCTC keeps digits reliably but often drops or confuses diacritics, so keyword
search works on a *folded* form: diacritics removed, đ -> d, lower case, everything that is not a
letter or digit collapsed to single spaces.
"""

from __future__ import annotations

import re
import unicodedata

_NON_ALNUM = re.compile(r"[^0-9a-z]+")
_WORD = re.compile(r"[0-9a-z]+")


def fold(text: str) -> str:
    """'Tổng cộng TÀI SẢN (270=100+200)' -> 'tong cong tai san 270 100 200'."""
    decomposed = unicodedata.normalize("NFD", text.replace("đ", "d").replace("Đ", "D"))
    stripped = "".join(c for c in decomposed if unicodedata.category(c) != "Mn")
    return _NON_ALNUM.sub(" ", stripped.lower()).strip()


def search_words(text: str) -> list[str]:
    """The distinct folded words of a query, in order; one-letter words are dropped (digits
    kept). Only ``[0-9a-z]`` survive, so the words are safe in FTS5 and tsquery syntax."""
    words = [w for w in _WORD.findall(fold(text)) if len(w) > 1 or w.isdigit()]
    return list(dict.fromkeys(words))


def chunk_search_text(heading: str | None, text: str) -> str:
    """What the keyword index holds for a chunk (FTS5 in the app, tsvector on the server)."""
    return fold(f"{heading or ''} {text}")
