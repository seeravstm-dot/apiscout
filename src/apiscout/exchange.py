"""A request with its response, and how to read a document out of the response."""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from typing import Any

from apiscout import embedded
from apiscout.records import Finding, Path, dig, find
from apiscout.request import Request


@dataclass(frozen=True, slots=True)
class Locator:
    """Where in a response body the document is. The default is the body itself."""

    reader: str | None = None
    name: str = ""

    def read(self, text: str) -> Any:
        if self.reader is None:
            # `)]}',` and `while(1);` guard some JSON endpoints.
            start = min((i for i in (text.find("{"), text.find("[")) if i >= 0), default=0)
            body = text[start:] if start <= 16 else text
            try:
                return json.loads(body)
            except ValueError:
                return None
        for name, document in embedded.READERS[self.reader](text):
            if name == self.name:
                return document
        return None

    def __str__(self) -> str:
        return f"JSON inside the page ({self.name})" if self.reader else "JSON response"


@dataclass(slots=True)
class Exchange:
    request: Request
    status: int
    text: str
    kind: str = ""


@dataclass(slots=True)
class Candidate:
    exchange: Exchange
    locator: Locator
    finding: Finding
    document: Any

    @property
    def records(self) -> list[Any]:
        path = self.finding.list_path
        found = dig(self.document, path) if path is not None else [self.document]
        return found if isinstance(found, list) else [found]

    @property
    def list_path(self) -> Path | None:
        return self.finding.list_path


def _documents(exchange: Exchange) -> Iterator[tuple[Locator, Any]]:
    head = exchange.text[:200].lstrip().lower()
    if "html" in exchange.kind or head.startswith(("<!doctype", "<html")):
        for reader, name, document in embedded.documents(exchange.text):
            yield Locator(reader, name), document
        return
    document = Locator().read(exchange.text)
    if isinstance(document, dict | list):
        yield Locator(), document


def rank(exchanges: Iterable[Exchange], wanted: Sequence[str]) -> list[Candidate]:
    """Sources of the wanted values, the most convincing first."""
    found: list[Candidate] = []
    for exchange in exchanges:
        if not 200 <= exchange.status < 300:
            continue
        for locator, document in _documents(exchange):
            finding = find(document, wanted)
            if finding is not None:
                found.append(Candidate(exchange, locator, finding, document))

    def quality(candidate: Candidate) -> tuple[float, bool, bool, int]:
        # More of the values, then a list over a single object, then a request
        # of its own over data baked into a page, then the longer list.
        finding = candidate.finding
        return (
            round(finding.score, 1),
            finding.size > 1,
            candidate.locator.reader is None,
            finding.size,
        )

    return sorted(found, key=quality, reverse=True)
