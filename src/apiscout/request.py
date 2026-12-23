"""A request as a set of named parts that can be removed or changed one by one."""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field, replace
from typing import Any, Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

Place = Literal["query", "json", "form", "header", "cookie"]
Part = tuple[Place, str]

# Set by the HTTP client itself, or meaningless outside the original browser.
_TRANSPORT = {
    "host", "connection", "content-length", "accept-encoding", "transfer-encoding", "cookie",
    "te", "upgrade", "keep-alive", "proxy-connection", "if-none-match", "if-modified-since",
}  # fmt: skip
SECRET_WORDS = (
    "auth",
    "token",
    "secret",
    "session",
    "key",
    "csrf",
    "xsrf",
    "jwt",
    "sid",
    "password",
)


def is_secret(part: Part) -> bool:
    place, name = part
    if place == "cookie":
        return True
    return place in ("header", "query") and any(word in name.lower() for word in SECRET_WORDS)


def _flatten(value: Any, prefix: str = "") -> dict[str, Any]:
    if isinstance(value, dict) and value:
        found: dict[str, Any] = {}
        for key, item in value.items():
            found |= _flatten(item, f"{prefix}.{key}" if prefix else str(key))
        return found
    return {prefix: value}


@dataclass(slots=True)
class Request:
    method: str
    url: str
    """Without the query string."""
    query: dict[str, str] = field(default_factory=dict)
    headers: dict[str, str] = field(default_factory=dict)
    cookies: dict[str, str] = field(default_factory=dict)
    body: Any = None
    """A decoded JSON document, a dict of form fields, or None."""
    form: bool = False

    @classmethod
    def build(
        cls, method: str, url: str, headers: dict[str, str] | None = None, body: str | None = None
    ) -> Request:
        split = urlsplit(url)
        lowered = {k.lower(): v for k, v in (headers or {}).items() if not k.startswith(":")}
        cookies = dict(
            piece.strip().split("=", 1)
            for piece in lowered.get("cookie", "").split(";")
            if "=" in piece
        )
        kept = {k: v for k, v in lowered.items() if k not in _TRANSPORT}
        kind = lowered.get("content-type", "")
        decoded: Any = None
        form = False
        if body:
            if "x-www-form-urlencoded" in kind:
                decoded, form = dict(parse_qsl(body, keep_blank_values=True)), True
                kept.pop("content-type", None)
            else:
                try:
                    decoded = json.loads(body)
                    kept.pop("content-type", None)
                except ValueError:
                    decoded = body
        return cls(
            method=method.upper(),
            url=urlunsplit((split.scheme, split.netloc, split.path, "", "")),
            query=dict(parse_qsl(split.query, keep_blank_values=True)),
            headers=kept,
            cookies=cookies,
            body=decoded,
            form=form,
        )

    @property
    def full_url(self) -> str:
        return f"{self.url}?{urlencode(self.query)}" if self.query else self.url

    def parts(self) -> list[Part]:
        found: list[Part] = [("query", name) for name in self.query]
        if isinstance(self.body, dict):
            place: Place = "form" if self.form else "json"
            found += [(place, name) for name in _flatten(self.body)]
        found += [("header", name) for name in self.headers]
        found += [("cookie", name) for name in self.cookies]
        return found

    def get(self, part: Part) -> Any:
        place, name = part
        if place == "json":
            return _flatten(self.body).get(name) if isinstance(self.body, dict) else None
        return self._table(place).get(name)

    def _table(self, place: Place) -> dict[str, Any]:
        tables: dict[Place, dict[str, Any]] = {
            "query": self.query,
            "header": self.headers,
            "cookie": self.cookies,
            "form": self.body if self.form else {},
        }
        return tables[place]

    def _copy(self) -> Request:
        return replace(
            self,
            query=dict(self.query),
            headers=dict(self.headers),
            cookies=dict(self.cookies),
            body=copy.deepcopy(self.body),
        )

    def with_part(self, part: Part, value: Any) -> Request:
        made = self._copy()
        place, name = part
        if place != "json":
            made._table(place)[name] = value if place == "form" else str(value)
            return made
        *path, last = name.split(".")
        node = made.body
        for step in path:
            node = node.setdefault(step, {})
        node[last] = value
        return made

    def without(self, parts: set[Part]) -> Request:
        made = self._copy()
        for place, name in parts:
            if place != "json":
                made._table(place).pop(name, None)
                continue
            *path, last = name.split(".")
            node = made.body
            for step in path:
                node = node.get(step, {})
            if isinstance(node, dict):
                node.pop(last, None)
        return made
