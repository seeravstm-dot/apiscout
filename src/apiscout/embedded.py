"""JSON that arrives inside the HTML page itself.

Each reader takes the page and yields (name, document). The readers use only the
standard library and stand alone, because a generated scraper carries a copy.
"""

from __future__ import annotations

import html
import json
import re
from collections.abc import Callable, Iterator
from typing import Any

Reader = Callable[[str], Iterator[tuple[str, Any]]]


def script_tags(page: str) -> Iterator[tuple[str, Any]]:
    """<script type="application/json"> and application/ld+json, `__NEXT_DATA__` included."""
    pattern = r"<script\b([^>]*)>(.*?)</script\s*>"
    counts: dict[str, int] = {}
    for attributes, text in re.findall(pattern, page, re.S | re.I):
        if not re.search(r"type\s*=\s*[\"']?application/(?:[\w.-]+\+)?json", attributes, re.I):
            continue
        identity = re.search(r"\bid\s*=\s*[\"']?([\w:.-]+)", attributes)
        name = identity[1] if identity else "ld+json" if "ld+json" in attributes else "json"
        counts[name] = counts.get(name, 0) + 1
        try:
            document = json.loads(text)
        except ValueError:
            try:
                document = json.loads(html.unescape(text))
            except ValueError:
                continue
        yield (name if counts[name] == 1 else f"{name}#{counts[name]}"), document


def assignments(page: str) -> Iterator[tuple[str, Any]]:
    """`window.__STATE__ = {...}` and `var data = JSON.parse("...")`."""
    decoder = json.JSONDecoder()
    pattern = r"([\w$.\[\]\"']{1,80})\s*=\s*(JSON\.parse\(\s*)?(?=[\[{\"'])"
    for text in re.findall(r"<script\b[^>]*>(.*?)</script\s*>", page, re.S | re.I):
        end = 0
        for match in re.finditer(pattern, text):
            if match.start() < end:
                continue
            rest = text[match.end() :]
            if match[2]:
                literal = re.match(r"\"(?:[^\"\\]|\\.)*\"", rest, re.S)
                try:
                    document = json.loads(json.loads(literal[0])) if literal else None
                except ValueError:
                    continue
                size = literal.end() if literal else 0
            else:
                try:
                    document, size = decoder.raw_decode(rest)
                except ValueError:
                    # A JavaScript literal that is JSON except for `undefined`.
                    try:
                        document, size = decoder.raw_decode(re.sub(r"\bundefined\b", "null", rest))
                    except ValueError:
                        continue
            if isinstance(document, dict | list) and document:
                end = match.end() + size
                yield match[1], document


def next_flight(page: str) -> Iterator[tuple[str, Any]]:
    """`self.__next_f.push([1, "..."])`, the stream of the Next.js app router."""
    stream = ""
    for chunk in re.findall(r"self\.__next_f\.push\((\[.*?\])\)\s*</script", page, re.S):
        try:
            item = json.loads(chunk)
        except ValueError:
            continue
        if len(item) > 1 and isinstance(item[1], str):
            stream += item[1]
    for name, text in re.findall(r"^([0-9a-f]+):([\[{].*)$", stream, re.M):
        try:
            yield f"flight:{name}", json.loads(text)
        except ValueError:
            continue


def next_link(page: str) -> str | None:
    """The address behind rel="next", or behind a link or item with the class "next"."""
    tag = (
        r"<(?:a|link)\b[^>]*\brel\s*=\s*[\"']?next\b[^>]*>"
        r"|<a\b[^>]*\bclass\s*=\s*[\"'][^\"']*\bnext\b[^>]*>"
        r"|(?<=>)(?<!</a>)\s*<a\b[^>]*>(?=\s*(?:next|older)\b)"
    )
    item = r"\bclass\s*=\s*[\"'][^\"']*\bnext\b[^>]*>\s*(<a\b[^>]*>)"
    found = re.search(item, page, re.I) or re.search(tag, page, re.I)
    if not found:
        return None
    address = re.search(r"\bhref\s*=\s*[\"']?([^\"'\s>]+)", found[0], re.I)
    return html.unescape(address[1]) if address else None


READERS: dict[str, Reader] = {
    "script_tags": script_tags,
    "assignments": assignments,
    "next_flight": next_flight,
}


def documents(page: str) -> Iterator[tuple[str, str, Any]]:
    """Every document in a page as (reader, name, document)."""
    for reader, read in READERS.items():
        for name, document in read(page):
            yield reader, name, document
