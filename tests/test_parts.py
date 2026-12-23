from __future__ import annotations

import json
from typing import Any

import pytest

from apiscout.embedded import documents, next_link
from apiscout.exchange import Exchange, Locator, rank
from apiscout.records import describe, find, show
from apiscout.request import Request, is_secret
from apiscout.values import as_number, compare


@pytest.mark.parametrize(
    ("text", "number"),
    [
        ("$1,299.00", "1299.00"),
        ("1.299,00 \u20ac", "1299.00"),
        ("1 299,00 \u20ac", "1299.00"),
        ("1\u202f299 \u20bd", "1299"),
        ("1'299.50 CHF", "1299.50"),
        ("12,99", "12.99"),
        ("1,299", "1299"),
        ("1.299.000", "1299000"),
        ("0,125", "0.125"),
        ("-7", "-7"),
        ("from 5 to 9", None),
        ("none", None),
    ],
)
def test_prices_as_people_write_them(text: str, number: str | None) -> None:
    found = as_number(text)
    assert (None if found is None else str(found)) == number


@pytest.mark.parametrize(
    ("seen", "sent", "note"),
    [
        ("Blue Mug", "Blue  mug", ""),
        ("Fish &amp; Chips", "Fish & Chips", ""),
        ("91,50 \u20ac", 91.5, ""),
        ("91,50 \u20ac", "91.50", "number stored as text"),
        ("91,50 \u20ac", 9150, "stored in cents"),
        ("Stoneware", "Stoneware Teapot", "part of a longer text"),
    ],
)
def test_what_is_seen_matches_what_was_sent(seen: str, sent: object, note: str) -> None:
    match = compare(seen, sent)
    assert match is not None
    assert match.note == note


@pytest.mark.parametrize(
    ("seen", "sent"),
    [("12", "120 pieces"), ("Mug", "Smug"), ("1", True), ("", ""), ("5", None), ("12.99", 13)],
)
def test_what_must_not_match(seen: str, sent: object) -> None:
    assert compare(seen, sent) is None


def test_the_record_that_holds_all_values_wins() -> None:
    document = {
        "featured": {"title": "Mug"},
        "groups": [
            {"items": [{"title": "Bowl", "price": 5}, {"title": "Cup", "price": 9}]},
            {"items": [{"title": "Mug", "price": 9}, {"title": "Jug", "price": 7}]},
        ],
    }
    found = find(document, ["Mug", "9"])
    assert found is not None
    assert found.record == ("groups", 1, "items", 0)
    assert show(found.list_path or ()) == "groups[].items"
    assert found.size == 2


def test_a_price_inside_a_variant_belongs_to_the_product() -> None:
    document = [{"title": "Mug", "variants": [{"price": 9}, {"price": 11}]}, {"title": "Jug"}]
    found = find(document, ["Mug", "11"])
    assert found is not None
    assert found.record == (0,)
    assert found.fields["11"][0] == ("variants", 1, "price")


def test_a_single_object_is_a_record_too() -> None:
    found = find({"product": {"title": "Mug", "price": 9}}, ["Mug", "9"])
    assert found is not None
    assert found.list_path is None


def test_describe_finds_types_gaps_and_the_id() -> None:
    shape = describe(
        [{"n": 1, "sku": "a", "x": None}, {"n": "2", "sku": "b"}, {"n": 3, "sku": "c"}]
    )
    assert [(show(f.path), f.types, round(f.present, 2)) for f in shape.fields] == [
        ("n", ["int", "str"], 1.0),
        ("sku", ["str"], 1.0),
        ("x", ["null"], 0.0),
    ]
    assert shape.id_field == ("sku",)


def test_a_repeated_id_is_not_an_id() -> None:
    assert describe([{"id": 1}, {"id": 1}]).id_field is None


NEXT_FLIGHT = json.dumps([1, '5:["$","div",null,{"items":[{"name":"Mug"}]}]\n6:"x"\n'])


@pytest.mark.parametrize(
    ("page", "reader"),
    [
        (
            '<script id="__NEXT_DATA__" type="application/json">{"a":[{"name":"Mug"}]}</script>',
            "script_tags",
        ),
        ('<script type=\'application/ld+json\'>[{"name":"Mug"}]</script>', "script_tags"),
        (
            '<script>window.__STATE__ = {"a":{"name":"Mug","b":undefined}};go()</script>',
            "assignments",
        ),
        ('<script>var s = JSON.parse("{\\"name\\":\\"Mug\\"}")</script>', "assignments"),
        (f"<script>self.__next_f.push({NEXT_FLIGHT})</script>", "next_flight"),
    ],
)
def test_json_inside_a_page_is_read(page: str, reader: str) -> None:
    exchange = Exchange(Request.build("GET", "http://x/"), 200, page, "text/html")
    (best, *_) = rank([exchange], ["Mug"])
    assert best.locator.reader == reader
    assert best.locator.read(page) == best.document


@pytest.mark.parametrize(
    "markup",
    [
        '<link rel="next" href="/p/2">',
        '<a class="btn next" href="/p/2">more</a>',
        '<li class="next"><a href="/p/2">Next</a></li>',
        '<p><a href="/p/2">Next</a></p>',
        "<a rel=next href=/p/2>",
    ],
)
def test_the_next_link_is_recognised(markup: str) -> None:
    assert next_link(f'<a href="/about">About</a> <div>{markup}</div>') == "/p/2"


def test_no_next_link() -> None:
    assert next_link('<a href="/about" class="nextdoor">Our nextdoor shop</a>') is None


def test_broken_scripts_are_skipped() -> None:
    page = '<script type="application/json">{oops</script><script>x = {y: 1}; z = "</script>'
    assert list(documents(page)) == []


def test_guarded_json_is_read() -> None:
    assert Locator().read(')]}\',\n{"a": 1}') == {"a": 1}
    assert Locator().read("not json") is None


def test_a_request_of_its_own_beats_the_same_data_in_the_page() -> None:
    data = '[{"name": "Mug"}, {"name": "Jug"}]'
    page = Exchange(
        Request.build("GET", "http://x/"), 200,
        f'<script type="application/json">{data}</script>', "text/html",
    )  # fmt: skip
    api = Exchange(Request.build("GET", "http://x/api"), 200, data, "application/json")
    assert rank([page, api], ["Mug"])[0].exchange is api


def test_failed_responses_are_not_sources() -> None:
    bad = Exchange(Request.build("GET", "http://x/"), 500, '{"name": "Mug"}', "application/json")
    assert rank([bad], ["Mug"]) == []


def test_request_parts_can_be_removed_and_replaced() -> None:
    body = '{"query": "q", "variables": {"first": 12, "after": null}}'
    request = Request.build(
        "POST", "http://x/g?a=1", {"Cookie": "s=1; t=2", "X-A": "b", "Host": "x"}, body
    )
    names = {f"{place}:{name}" for place, name in request.parts()}
    assert names == {
        "query:a", "json:query", "json:variables.first", "json:variables.after",
        "header:x-a", "cookie:s", "cookie:t",
    }  # fmt: skip
    changed = request.with_part(("json", "variables.after"), "z").without({("cookie", "s")})
    assert changed.body["variables"] == {"first": 12, "after": "z"}
    assert changed.cookies == {"t": "2"}
    assert request.body["variables"]["after"] is None


@pytest.mark.parametrize(
    ("part", "secret"),
    [
        (("header", "authorization"), True),
        (("header", "x-api-key"), True),
        (("cookie", "anything"), True),
        (("query", "page"), False),
        (("header", "accept"), False),
    ],
)
def test_secrets_are_recognised(part: Any, secret: bool) -> None:
    assert is_secret(part) is secret
