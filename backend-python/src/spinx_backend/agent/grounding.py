"""Check the agent's report against what its tools returned, and split it into its 3 sections.

Rules (applied per line, which is a bullet, a table row or a paragraph):

* Section 1 (facts): every number needs a citation on the same line, and must equal (within
  the precision it was written with) a quantity registered under one of those citations.
* Sections 2 and 3: a number must equal some registered quantity, cited or not (the analysis may
  refer back to facts cited above).
* Every ``[^cN]`` must exist in the registry.

The model never computes: derived figures come from the ``calc`` tool, which registers them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from spinx_backend.agent.citations import CITE_MARK, CitationRegistry
from spinx_backend.agent.numbers import Quantity, Written, find_numbers, matches
from spinx_backend.contracts.report import GroundingCheck
from spinx_backend.documents.text import fold

SECTION_KEYS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("facts", ("du lieu thuc te", "so lieu thuc te", "du lieu")),
    ("analysis", ("phan tich", "dien giai")),
    ("risks", ("rui ro",)),
)
SECTION_TITLES = {
    "facts": "Dữ liệu thực tế",
    "analysis": "Phân tích",
    "risks": "Rủi ro",
}
_HEADING = re.compile(r"^#{1,3}\s+(?P<title>.+?)\s*$", re.MULTILINE)
MAX_LISTED = 30


@dataclass(frozen=True, slots=True)
class Sections:
    facts: str
    analysis: str
    risks: str


def split_sections(markdown: str) -> Sections | None:
    """The three sections by their headings, or ``None`` when the structure is not there."""
    found: dict[str, tuple[int, int]] = {}
    for m in _HEADING.finditer(markdown):
        title = fold(m["title"])
        for key, needles in SECTION_KEYS:
            if key not in found and any(n in title for n in needles):
                found[key] = (m.start(), m.end())
                break
    if len(found) != len(SECTION_KEYS):
        return None
    order = sorted(found.items(), key=lambda kv: kv[1][0])
    if [k for k, _ in order] != [k for k, _ in SECTION_KEYS]:
        return None
    bodies: dict[str, str] = {}
    for index, (key, (_, end)) in enumerate(order):
        stop = order[index + 1][1][0] if index + 1 < len(order) else len(markdown)
        bodies[key] = markdown[end:stop].strip()
    return Sections(bodies["facts"], bodies["analysis"], bodies["risks"])


def _describe(written: Written, section: str, problem: str) -> str:
    return f"“{written.text}” ({SECTION_TITLES[section]}): {problem}"


def check_grounding(sections: Sections, registry: CitationRegistry) -> GroundingCheck:
    all_quantities: list[Quantity] = [q for e in registry.entries() for q in e.quantities]
    problems: list[str] = []
    checked = 0
    for section, body in (
        ("facts", sections.facts),
        ("analysis", sections.analysis),
        ("risks", sections.risks),
    ):
        for line in body.splitlines():
            ids = CITE_MARK.findall(line)
            for cite_id in ids:
                if registry.get(cite_id) is None:
                    problems.append(f"[^{cite_id}] ({SECTION_TITLES[section]}): không tồn tại")
            cited = [q for i in ids if (e := registry.get(i)) for q in e.quantities]
            for written in find_numbers(line):
                checked += 1
                if any(matches(written, q) for q in cited):
                    continue
                in_data = any(matches(written, q) for q in all_quantities)
                if section != "facts" and in_data:
                    continue
                if not ids:
                    problem = (
                        "thiếu trích dẫn" if in_data else "không có trong dữ liệu đã truy xuất"
                    )
                elif in_data:
                    problem = "trích dẫn trên dòng không chứa con số này"
                else:
                    problem = "không khớp nguồn được trích dẫn"
                problems.append(_describe(written, section, problem))
    unique = list(dict.fromkeys(problems))
    return GroundingCheck(checked_numbers=checked, unmatched=unique[:MAX_LISTED], passed=not unique)


def repair_prompt(check: GroundingCheck | None, structure_ok: bool) -> str:
    lines = ["Bản báo cáo vừa rồi chưa đạt kiểm tra tự động của ứng dụng:"]
    if not structure_ok:
        lines.append(
            "- Thiếu cấu trúc bắt buộc: đúng ba tiêu đề '## 1. Dữ liệu thực tế', "
            "'## 2. Phân tích', '## 3. Rủi ro' theo thứ tự đó."
        )
    if check is not None:
        lines.extend(f"- {item}" for item in check.unmatched)
    lines.append(
        "Hãy viết lại TOÀN BỘ báo cáo. Với mỗi con số bị nêu: sửa cho đúng giá trị hiển thị "
        "trong kết quả công cụ và gắn đúng trích dẫn; con số tự suy ra thì tính bằng công cụ "
        "calc; không có nguồn thì bỏ con số hoặc ghi 'Chưa có dữ liệu'. Có thể gọi thêm công cụ."
    )
    return "\n".join(lines)
