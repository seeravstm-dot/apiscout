"""Ask the server a few careful questions: what does it need, how does it page?"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx
import structlog

from apiscout.embedded import next_link
from apiscout.errors import ApiscoutError
from apiscout.exchange import Candidate, Locator
from apiscout.records import Path, describe, dig, identities, leaves
from apiscout.request import Part, Request

log = structlog.get_logger()

_NEXT = re.compile(r"next|cursor|after|continu|scroll", re.I)
_CURSOR_PARAMS = ("cursor", "after", "page_token", "pageToken", "next", "continuation")
_SIZE = re.compile(r"limit|size|count|per_?page|take|first|rows|^n$", re.I)
_TOTAL = re.compile(r"total|count|found|hits", re.I)
_SAFE = ("GET", "HEAD")


@dataclass(slots=True)
class Paging:
    kind: Literal["page", "offset", "cursor", "link", "markup", "none"]
    part: Part | None = None
    start: int = 1
    step: int = 1
    next_path: Path | None = None


@dataclass(slots=True)
class Report:
    request: Request
    locator: Locator
    list_path: Path | None
    id_field: Path | None
    page_size: int
    dropped: list[Part] = field(default_factory=list)
    needed: list[Part] = field(default_factory=list)
    paging: Paging = field(default_factory=lambda: Paging("none"))
    size_part: Part | None = None
    largest_page: int | None = None
    total: int | None = None
    requests: int = 0
    note: str = ""


async def send(client: httpx.AsyncClient, request: Request) -> httpx.Response:
    headers = dict(request.headers)
    if request.cookies:
        headers["cookie"] = "; ".join(f"{k}={v}" for k, v in request.cookies.items())
    options: dict[str, Any] = {}
    if request.body is not None:
        key = "data" if request.form else "json" if not isinstance(request.body, str) else "content"
        options[key] = request.body
    return await client.request(request.method, request.full_url, headers=headers, **options)


class OutOfRequests(Exception):
    pass


class Prober:
    def __init__(
        self,
        client: httpx.AsyncClient,
        candidate: Candidate,
        *,
        delay: float,
        max_requests: int,
        say: Callable[[str], None] = lambda _: None,
    ) -> None:
        self.client = client
        self.candidate = candidate
        self.delay = delay
        self.left = max_requests
        self.sent = 0
        self.say = say
        shape = describe(candidate.records) if candidate.list_path is not None else None
        self.id_field = shape.id_field if shape else None

    async def fetch(self, request: Request) -> tuple[Any, list[str]] | None:
        """The document and the identities of its records, or None if refused."""
        if self.left <= 0:
            raise OutOfRequests
        if self.sent:
            await asyncio.sleep(self.delay)
        self.left -= 1
        self.sent += 1
        try:
            response = await send(self.client, request)
        except httpx.HTTPError as error:
            log.info("probe failed", url=request.url, error=str(error))
            return None
        if response.status_code == 429:
            # The site asked for silence. Respect it instead of measuring noise.
            raise OutOfRequests
        if not response.is_success:
            return None
        document = self.candidate.locator.read(response.text)
        records = self.records(document)
        return None if records is None else (document, identities(records, self.id_field))

    def records(self, document: Any) -> list[Any] | None:
        path = self.candidate.list_path
        if path is None:
            return [document] if document is not None else None
        found = dig(document, path)
        return found if isinstance(found, list) else None

    async def minimise(self, request: Request, wanted: list[str]) -> Request:
        """Remove every part the answer does not depend on (delta debugging)."""

        async def same(dropped: set[Part]) -> bool:
            answer = await self.fetch(request.without(dropped))
            return answer is not None and answer[1] == wanted

        parts = request.parts()
        if not parts or await same(set(parts)):
            return request.without(set(parts))
        needed = parts
        pieces = 2
        while len(needed) > 1:
            size = max(1, -(-len(needed) // pieces))
            groups = [needed[i : i + size] for i in range(0, len(needed), size)]
            for group in groups:
                rest = [p for p in needed if p not in group]
                if await same(set(parts) - set(rest)):
                    needed, pieces = rest, max(2, pieces - 1)
                    break
            else:
                if size == 1:
                    break
                pieces = min(len(needed), pieces * 2)
        return request.without(set(parts) - set(needed))

    async def paging(self, request: Request, document: Any, first: list[str]) -> Paging:
        seen = set(first)

        async def overlap(candidate: Request) -> int | None:
            answer = await self.fetch(candidate)
            if answer is None or not answer[1]:
                return None
            return len(seen & set(answer[1]))

        # A cursor in the answer is explicit, so it is tried before guessing.
        for path, value in leaves(document):
            if not isinstance(value, str) or len(value) < 2 or not path:
                continue
            if any(isinstance(step, int) for step in path) or not _NEXT.search(
                ".".join(map(str, path))
            ):
                continue
            if value.startswith(("http://", "https://", "/")) and request.method == "GET":
                following = Request.build("GET", str(httpx.URL(request.url).join(value)))
                following.headers, following.cookies = request.headers, request.cookies
                if await overlap(following) == 0:
                    return Paging("link", next_path=path)
                continue
            known = [part for part in request.parts() if part[1].split(".")[-1] in _CURSOR_PARAMS]
            place = "json" if isinstance(request.body, dict) and not request.form else "query"
            names = dict.fromkeys((str(path[-1]).removeprefix("next_"), *_CURSOR_PARAMS))
            guesses: list[Part] = known or [(place, name) for name in names]  # type: ignore[misc]
            for part in guesses[:6]:
                if await overlap(request.with_part(part, value)) == 0:
                    return Paging("cursor", part=part, next_path=path)

        if self.candidate.locator.reader is not None:
            href = next_link(self.candidate.exchange.text)
            if href is not None:
                following = Request.build("GET", str(httpx.URL(request.full_url).join(href)))
                following.headers, following.cookies = request.headers, request.cookies
                if await overlap(following) == 0:
                    return Paging("markup")

        numbers = [
            (part, int(value))
            for part in request.parts()
            if part[0] in ("query", "json", "form")
            and re.fullmatch(r"\d{1,9}", str(value := request.get(part)))
            and not isinstance(value, bool)
        ]
        # A size equal to what came back is a size; try the others first.
        numbers.sort(key=lambda item: (bool(_SIZE.search(item[0][1])), item[1]))
        for part, value in numbers:
            result = await self._number(request, part, value, overlap, len(first))
            if result:
                return result
        if request.method == "GET":
            # The first page often comes without a page number at all.
            for name, value in (("page", 1), ("p", 1), ("offset", 0), ("start", 0)):
                part = ("query", name)
                if part not in request.parts():
                    result = await self._number(request, part, value, overlap, len(first))
                    if result:
                        return result
        return Paging("none")

    async def _number(
        self, request: Request, part: Part, value: int, overlap: Any, size: int
    ) -> Paging | None:
        common = await overlap(request.with_part(part, value + 1))
        if common is None:
            return None
        if common == 0 and size > 1:
            return Paging("page", part=part, start=value, step=1)
        # Moved by one record: this is an offset, so jump by whole pages.
        moved = size > 1 and common == size - 1
        if moved and await overlap(request.with_part(part, value + size)) == 0:
            return Paging("offset", part=part, start=value, step=size)
        return None

    async def page_size(
        self, request: Request, count: int, skip: Part | None
    ) -> tuple[Part, int] | None:
        """Would the server hand out more records at a time?"""
        for part in request.parts():
            if part == skip or part[0] not in ("query", "json", "form"):
                continue
            if str(request.get(part)) == str(count) and _SIZE.search(part[1]):
                for size in (100, 50):
                    if size <= count:
                        continue
                    answer = await self.fetch(request.with_part(part, size))
                    if answer is not None and len(answer[1]) > count:
                        return part, len(answer[1])
        return None


def total_of(document: Any, count: int) -> int | None:
    """A number next to the list that says how many records there are."""
    found = [
        value
        for path, value in leaves(document)
        if isinstance(value, int)
        and not isinstance(value, bool)
        and not any(isinstance(step, int) for step in path)
        and path
        and _TOTAL.search(str(path[-1]))
        and "page" not in str(path[-1]).lower()
        and value >= count
    ]
    return max(found, default=None)


async def probe(
    client: httpx.AsyncClient,
    candidate: Candidate,
    *,
    delay: float,
    max_requests: int,
    allow_post: bool = False,
    say: Callable[[str], None] = lambda _: None,
) -> Report:
    request = candidate.exchange.request
    prober = Prober(client, candidate, delay=delay, max_requests=max_requests, say=say)
    report = Report(
        request=request,
        locator=candidate.locator,
        list_path=candidate.list_path,
        id_field=prober.id_field,
        page_size=len(candidate.records),
        total=total_of(candidate.document, len(candidate.records)),
        needed=request.parts(),
    )
    if request.method not in _SAFE and not allow_post:
        report.note = (
            f"not replayed: {request.method} may change data; pass --allow-post if it only reads"
        )
        return report
    try:
        say("replaying the request")
        answer = await prober.fetch(request)
        if answer is None:
            raise ApiscoutError(
                f"the server refused a replay of {request.method} {request.url}; "
                "the session may have expired, or it accepts browsers only"
            )
        document, first = answer
        say("removing what it does not need")
        smaller = await prober.minimise(request, first)
        report.request = smaller
        report.needed = smaller.parts()
        report.dropped = [part for part in request.parts() if part not in report.needed]
        if candidate.list_path is not None:
            say("looking for the next page")
            # Parts that only matter beyond page one were dropped too; search
            # the original request and keep the pager it reveals.
            report.paging = await prober.paging(_with_numbers(smaller, request), document, first)
            say("asking for larger pages")
            sized = _with_numbers(smaller, request)
            bigger = await prober.page_size(sized, len(first), report.paging.part)
            if bigger:
                report.size_part, report.largest_page = bigger
    except OutOfRequests:
        report.note = "stopped early: request limit reached or the server answered 429"
    report.requests = prober.sent
    return report


def _with_numbers(smaller: Request, original: Request) -> Request:
    """Put numeric and cursor-like parts back: `page=1` changes nothing on page one."""
    made = smaller
    for part in original.parts():
        if part[0] in ("query", "json", "form") and part not in smaller.parts():
            value = original.get(part)
            name = part[1].split(".")[-1]
            short_number = re.fullmatch(r"\d{1,6}", str(value)) is not None
            if short_number or name in _CURSOR_PARAMS:
                made = made.with_part(part, value)
    return made
