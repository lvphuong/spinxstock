"""Per-run citation registry: every value a tool shows the model gets an id (c1, c2, ...).

The model cites ``[^c7]`` after each number; the grounding check then compares the number with
the quantities registered under that id. A document passage registers every number printed in
it, so a figure quoted from the notes or an AGM resolution is checkable too.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from spinx_backend.agent.numbers import Quantity, find_numbers
from spinx_contracts.common import SourceRef
from spinx_contracts.report import Citation, CitedQuantity

CITE_MARK = re.compile(r"\[\^(c\d+)\]")


@dataclass(frozen=True, slots=True)
class CitedValue:
    id: str
    label: str
    source: SourceRef
    quantities: tuple[Quantity, ...]
    display: str | None = None
    fact_ids: tuple[str, ...] = ()

    @property
    def single(self) -> Quantity | None:
        return self.quantities[0] if len(self.quantities) == 1 else None


class CitationRegistry:
    def __init__(self) -> None:
        self._entries: dict[str, CitedValue] = {}
        self._keys: dict[str, str] = {}

    def __len__(self) -> int:
        return len(self._entries)

    def _add(self, key: str, entry: CitedValue) -> str:
        if key in self._keys:
            return self._keys[key]
        self._entries[entry.id] = entry
        self._keys[key] = entry.id
        return entry.id

    def _next_id(self) -> str:
        return f"c{len(self._entries) + 1}"

    def cite_value(
        self,
        *,
        label: str,
        quantity: Quantity,
        source: SourceRef,
        display: str | None = None,
        fact_ids: tuple[str, ...] = (),
    ) -> str:
        key = f"v|{source.model_dump_json()}|{label}|{quantity.value}|{quantity.kind}"
        entry = CitedValue(self._next_id(), label, source, (quantity,), display, fact_ids)
        return self._add(key, entry)

    def cite_text(self, *, label: str, text: str, source: SourceRef) -> str:
        quantities = tuple(
            Quantity(value, w.kind)
            for w in find_numbers(text, keep_small_plain=True)
            for value, _ in w.readings
        )
        key = f"t|{source.model_dump_json()}"
        entry = CitedValue(self._next_id(), label, source, quantities)
        return self._add(key, entry)

    def get(self, cite_id: str) -> CitedValue | None:
        return self._entries.get(cite_id)

    def entries(self) -> Iterable[CitedValue]:
        return self._entries.values()

    def citations(self, used: Iterable[str]) -> list[Citation]:
        """The cited entries as saved in the report: source plus what the model was shown and
        what the grounding check compared, so a reader can re-check without this registry."""
        ids = sorted({i for i in used if i in self._entries}, key=lambda i: int(i[1:]))
        return [_citation(self._entries[i]) for i in ids]


def _citation(entry: CitedValue) -> Citation:
    quantities = dict.fromkeys((q.value, q.kind) for q in entry.quantities)
    return Citation(
        id=entry.id,
        source=entry.source,
        label=entry.label,
        display=entry.display,
        quantities=[CitedQuantity(value=value, kind=kind) for value, kind in quantities],
        fact_ids=list(entry.fact_ids),
    )


def cited_ids(markdown: str) -> list[str]:
    return CITE_MARK.findall(markdown)
