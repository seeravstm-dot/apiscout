"""Compare what a person sees on a page with what a machine sent to it.

The page says `1 299,00 €`; the response says `1299`, `"1299.00"` or `129900`.
"""

from __future__ import annotations

import html
import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

_NUMBER = re.compile(r"[-+]?\d[\d\s.,'\u00a0\u202f]*")


@dataclass(frozen=True, slots=True)
class Match:
    score: float
    note: str = ""


def clean(text: str) -> str:
    text = unicodedata.normalize("NFKC", html.unescape(text)).casefold()
    return " ".join(text.split())


def as_number(text: str) -> Decimal | None:
    """The one number in a text such as `$1,299.00`, `1.299,00 €` or `1 299 kr`"""
    found = _NUMBER.findall(text)
    if len(found) != 1:
        return None
    digits = re.sub(r"[\s'\u00a0\u202f]", "", found[0]).rstrip(".,")
    comma, dot = digits.rfind(","), digits.rfind(".")
    if comma >= 0 and dot >= 0:
        # Whichever comes last separates the decimals.
        grouping = "," if dot > comma else "."
        digits = digits.replace(grouping, "").replace(",", ".")
    elif comma >= 0 or dot >= 0:
        mark = "," if comma >= 0 else "."
        head, _, tail = digits.rpartition(mark)
        # `1,299` and `1.299.000` group thousands, `12,99` and `12.9` do not.
        grouped = digits.count(mark) > 1 or (len(tail) == 3 and mark == "," and head != "0")
        digits = digits.replace(mark, "") if grouped else f"{head}.{tail}"
    try:
        return Decimal(digits)
    except InvalidOperation:
        return None


def compare(seen: str, sent: object) -> Match | None:
    """How well a value from a response explains the text seen on the page."""
    if sent is None or isinstance(sent, bool | dict | list):
        return None
    wanted, text = clean(seen), clean(str(sent))
    if not wanted or not text:
        return None
    if wanted == text:
        return Match(1.0)
    number = as_number(wanted)
    if number is not None:
        value = as_number(text) if re.fullmatch(r"[-+\d.,\s'$€£¥₽a-z]{1,24}", text) else None
        if isinstance(sent, int | float):
            value = Decimal(str(sent))
        if value is not None:
            if value == number:
                return Match(0.95, "" if isinstance(sent, int | float) else "number stored as text")
            if value == number * 100 and value == value.to_integral():
                return Match(0.8, "stored in cents")
    if len(wanted) >= 4 and wanted in text:
        return Match(0.5 + 0.3 * len(wanted) / len(text), "part of a longer text")
    return None
