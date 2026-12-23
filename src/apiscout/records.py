"""Find the list a value belongs to, and describe its records."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any

from apiscout.values import Match, compare

Path = tuple[str | int, ...]
_ID = re.compile(r"^(?:_?id|uuid|guid|sku|slug|code|url|href|link|permalink|.*_id|.*Id)$")


@dataclass(slots=True)
class Finding:
    """One record that contains what the user saw."""

    list_path: Path | None
    """Where the list of records is. None if the document is a single record."""
    record: Path
    fields: dict[str, tuple[Path, Match]]
    """For each value that was looked for: where it is inside the record."""
    size: int

    @property
    def score(self) -> float:
        return sum(match.score for _, match in self.fields.values())


@dataclass(slots=True)
class Field:
    path: Path
    types: list[str]
    present: float
    sample: Any


@dataclass(slots=True)
class Shape:
    fields: list[Field] = field(default_factory=list)
    id_field: Path | None = None


def leaves(value: Any, path: Path = ()) -> Iterator[tuple[Path, Any]]:
    stack: list[tuple[Path, Any]] = [(path, value)]
    while stack:
        here, node = stack.pop()
        if isinstance(node, dict):
            stack += [((*here, key), item) for key, item in node.items()]
        elif isinstance(node, list):
            stack += [((*here, index), item) for index, item in enumerate(node)]
        else:
            yield here, node


def dig(value: Any, path: Path) -> Any:
    """Follow a path; None if it ends early."""
    for step in path:
        if isinstance(value, dict):
            value = value.get(str(step))
        elif isinstance(value, list) and isinstance(step, int) and -len(value) <= step < len(value):
            value = value[step]
        else:
            return None
    return value


def show(path: Path) -> str:
    """`data.items[].price`"""
    text = ""
    for step in path:
        text += "[]" if isinstance(step, int) else f".{step}" if text else str(step)
    return text or "(top level)"


def find(document: Any, wanted: Sequence[str]) -> Finding | None:
    """The smallest record that explains the most of the wanted values."""
    hits: dict[Path, dict[str, tuple[Path, Match]]] = {}
    for path, value in leaves(document):
        for text in wanted:
            match = compare(text, value)
            if match is None:
                continue
            # The value belongs to every record around it: a variant, the
            # product it is a variant of, and the document as a whole.
            borders = [i + 1 for i, step in enumerate(path) if isinstance(step, int)]
            for border in (0, *borders):
                if border == len(path):
                    continue
                found = hits.setdefault(path[:border], {})
                inside = path[border:]
                known = found.get(text)
                # Prefer the better match, then the one closest to the record.
                if known is None or (match.score, -len(inside)) > (known[1].score, -len(known[0])):
                    found[text] = (inside, match)
    if not hits:
        return None

    def rank(record: Path) -> tuple[float, bool, int, int]:
        siblings = dig(document, record[:-1]) if record else None
        size = len(siblings) if isinstance(siblings, list) else 0
        total = sum(match.score for _, match in hits[record].values())
        return round(total, 2), size > 1, len(record), size

    best = max(hits, key=rank)
    siblings = dig(document, best[:-1]) if best else None
    return Finding(
        list_path=best[:-1] if best else None,
        record=best,
        fields=hits[best],
        size=len(siblings) if isinstance(siblings, list) else 1,
    )


def _name(value: Any) -> str:
    return "null" if value is None else type(value).__name__


def flat(record: Any) -> dict[Path, Any]:
    """The scalar fields of a record, nested objects included, lists left out."""
    return {
        path: value
        for path, value in leaves(record)
        if path and not any(isinstance(step, int) for step in path)
    }


def describe(records: Sequence[Any]) -> Shape:
    """Fields, types and how often each is filled, over all records."""
    seen: dict[Path, Counter[str]] = {}
    samples: dict[Path, Any] = {}
    order: list[Path] = []
    rows = [flat(record) for record in records]
    for record, row in zip(records, rows, strict=True):
        # `leaves` walks a stack; keep the order the server used.
        for path in sorted(row, key=lambda p: _position(record, p)):
            if path not in seen:
                seen[path] = Counter()
                order.append(path)
            seen[path][_name(row[path])] += 1
            if samples.get(path) is None:
                samples[path] = row[path]
    shape = Shape(
        fields=[
            Field(
                path=path,
                types=sorted(name for name in seen[path] if name != "null") or ["null"],
                present=sum(n for name, n in seen[path].items() if name != "null") / len(records),
                sample=samples[path],
            )
            for path in order
        ]
    )
    shape.id_field = _identity(rows, order)
    return shape


def _position(record: Any, path: Path) -> list[int]:
    found = []
    for step in path:
        found.append(list(record).index(step) if isinstance(record, dict) else 0)
        record = dig(record, (step,))
    return found


def _identity(rows: list[dict[Path, Any]], order: list[Path]) -> Path | None:
    def unique(path: Path) -> bool:
        values = [row.get(path) for row in rows]
        return None not in values and len({str(v) for v in values}) == len(rows)

    named = sorted((p for p in order if _ID.match(str(p[-1]))), key=len)
    return next((p for p in named if unique(p)), None)


def identities(records: Sequence[Any], id_field: Path | None) -> list[str]:
    """What makes each record itself, to compare two responses."""
    if id_field is not None:
        return [str(dig(record, id_field)) for record in records]
    return [str(sorted((show(p), v) for p, v in flat(r).items()) or r) for r in records]
