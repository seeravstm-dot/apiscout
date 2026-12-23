"""Sites that page in different ways. Each scraper is generated, run and counted."""

from __future__ import annotations

import csv
import json
import os
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from apiscout.codegen import generate
from apiscout.exchange import Exchange, rank
from apiscout.probe import Report, probe, send
from apiscout.request import Request

ROWS = [{"id": i, "name": f"Item number {i}", "price": 100 + i} for i in range(1, 58)]
WANTED = ["Item number 3", "103"]
Answer = tuple[int, str, str]


class Call:
    def __init__(self, handler: BaseHTTPRequestHandler, body: str) -> None:
        split = urlsplit(handler.path)
        self.path = split.path
        self.query = {k: v[0] for k, v in parse_qs(split.query).items()}
        self.headers = {k.lower(): v for k, v in handler.headers.items()}
        self.body = body

    def number(self, name: str, default: int) -> int:
        return int(self.query.get(name, default))


def ok(value: Any) -> Answer:
    return 200, "application/json", json.dumps(value)


@contextmanager
def serve(answer: Callable[[Call], Answer]) -> Iterator[tuple[str, list[Call]]]:
    calls: list[Call] = []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self) -> None:
            body = self.rfile.read(int(self.headers.get("content-length", 0))).decode()
            call = Call(self, body)
            calls.append(call)
            status, kind, text = answer(call)
            data = text.encode()
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_POST = do_GET

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", calls
    finally:
        server.shutdown()
        server.server_close()


async def scout(
    request: Request, *, max_requests: int = 80, allow_post: bool = True
) -> tuple[Report, str]:
    async with httpx.AsyncClient() as client:
        response = await send(client, request)
        exchange = Exchange(
            request, response.status_code, response.text, response.headers["content-type"]
        )
        found = rank([exchange], WANTED)
        report = await probe(
            client, found[0], delay=0, max_requests=max_requests, allow_post=allow_post
        )
    return report, generate(found[0], report, name="scraper.py", delay=0)


def run(script: str, folder: Path, **environment: str) -> list[dict[str, str]]:
    path = folder / "scraper.py"
    path.write_text(script, encoding="utf-8")
    ruff = [sys.executable, "-m", "ruff", "check", "--isolated"]
    lint = subprocess.run(
        [*ruff, "--select", "E,F,I,B,ASYNC", "--ignore", "E501", str(path)],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert lint.returncode == 0, lint.stdout
    done = subprocess.run(
        [sys.executable, str(path)], cwd=folder, capture_output=True, text=True, check=False,
        env={**os.environ, **environment}, timeout=60,
    )  # fmt: skip
    assert done.returncode == 0, done.stderr
    with (folder / "scraper.csv").open(encoding="utf-8-sig", newline="") as file:
        return list(csv.DictReader(file))


def by_page(call: Call) -> Answer:
    page, size = call.number("page", 1), min(call.number("limit", 10), 25)
    return ok({"items": ROWS[(page - 1) * size : page * size], "total": len(ROWS)})


def by_page_ending_in_404(call: Call) -> Answer:
    page = call.number("page", 1)
    rows = ROWS[(page - 1) * 10 : page * 10]
    return ok(rows) if rows else (404, "application/json", "{}")


def by_page_repeating_the_last(call: Call) -> Answer:
    page = min(call.number("p", 1), 6)
    return ok({"r": ROWS[(page - 1) * 10 : page * 10]})


def by_offset(call: Call) -> Answer:
    start = call.number("from", 0)
    return ok({"result": {"rows": ROWS[start : start + 10], "found": len(ROWS)}})


def by_cursor(call: Call) -> Answer:
    start = int(call.query.get("cursor", "c0")[1:])
    end = start + 10
    return ok({"data": ROWS[start:end], "next_cursor": f"c{end}" if end < len(ROWS) else None})


def by_link(call: Call) -> Answer:
    start = call.number("s", 0)
    following = f"/list?s={start + 10}" if start + 10 < len(ROWS) else None
    return ok({"results": ROWS[start : start + 10], "next": following})


def by_embedded_page(call: Call) -> Answer:
    page = call.number("page", 1)
    data = json.dumps({"props": {"list": ROWS[(page - 1) * 10 : page * 10]}})
    html = f'<!doctype html><script id="__NEXT_DATA__" type="application/json">{data}</script>'
    return 200, "text/html", html


def by_next_link(call: Call) -> Answer:
    page = int(call.path.rsplit("/", 1)[-1]) if "/page/" in call.path else 1
    data = json.dumps(ROWS[(page - 1) * 10 : page * 10])
    more = f'<li class="next"><a href="/list/page/{page + 1}">Next</a>' if page < 6 else ""
    return 200, "text/html", f"<!doctype html><script>var data = {data};</script><ul>{more}</ul>"


@pytest.mark.parametrize(
    ("site", "path", "kind"),
    [
        (by_page, "/list?page=1&limit=10&_=17724420001", "page"),
        (by_page, "/list", "page"),
        (by_page_ending_in_404, "/list?page=1", "page"),
        (by_page_repeating_the_last, "/list?p=1", "page"),
        (by_offset, "/list?from=0&size=10", "offset"),
        (by_cursor, "/list", "cursor"),
        (by_link, "/list", "link"),
        (by_embedded_page, "/list?page=1", "page"),
        (by_next_link, "/list", "markup"),
    ],
)
async def test_every_record_is_collected(
    site: Callable[[Call], Answer], path: str, kind: str, tmp_path: Path
) -> None:
    with serve(site) as (base, _):
        report, script = await scout(Request.build("GET", base + path))
        assert report.paging.kind == kind
        rows = run(script, tmp_path)
    assert [int(row["id"]) for row in rows] == [row["id"] for row in ROWS]


async def test_a_larger_page_size_is_used_when_the_server_allows_it(tmp_path: Path) -> None:
    with serve(by_page) as (base, calls):
        report, script = await scout(Request.build("GET", f"{base}/list?page=1&limit=10"))
        assert (report.size_part, report.largest_page) == (("query", "limit"), 25)
        assert report.total == 57
        calls.clear()
        assert len(run(script, tmp_path)) == 57
        assert len(calls) == 4  # 25 + 25 + 7, then the empty page


async def test_only_what_the_server_checks_is_kept_and_secrets_stay_out(tmp_path: Path) -> None:
    def guarded(call: Call) -> Answer:
        allowed = call.headers.get("x-token") == "T0P" and "session=abc" in call.headers.get(
            "cookie", ""
        )
        if not allowed or call.query.get("shop") != "7":
            return 401, "application/json", "{}"
        return by_page(call)

    noise = {f"x-noise-{n}": str(n) for n in range(12)}
    headers = {**noise, "X-Token": "T0P", "Cookie": "a=1; session=abc; b=2", "User-Agent": "B"}
    with serve(guarded) as (base, _):
        url = f"{base}/list?shop=7&page=1&limit=10&utm_source=mail"
        report, script = await scout(Request.build("GET", url, headers))
        assert set(report.needed) == {
            ("header", "x-token"),
            ("cookie", "session"),
            ("query", "shop"),
        }
        assert "T0P" not in script
        assert "abc" not in script
        names = {line.split('"')[1] for line in script.splitlines() if "os.environ" in line}
        assert names == {"x-token", "session"}
        secrets = {
            line.split('os.environ["')[1].split('"')[0]: "T0P" if "x-token" in line else "abc"
            for line in script.splitlines()
            if "os.environ[" in line
        }
        assert len(run(script, tmp_path, **secrets)) == 57


async def test_graphql_over_post_is_paged_through_its_variables(tmp_path: Path) -> None:
    def graphql(call: Call) -> Answer:
        variables = json.loads(call.body)["variables"]
        start = int(variables.get("after") or 0)
        end = start + int(variables["first"])
        info = {"endCursor": str(end), "hasNextPage": end < len(ROWS)}
        return ok({"data": {"items": {"nodes": ROWS[start:end], "pageInfo": info}}})

    body = json.dumps(
        {
            "query": "query ($first: Int, $after: String) {...}",
            "variables": {"first": 10, "after": None},
        }
    )
    with serve(graphql) as (base, _):
        request = Request.build(
            "POST", f"{base}/graphql", {"content-type": "application/json"}, body
        )
        report, script = await scout(request)
        assert report.paging.kind == "cursor"
        assert report.paging.part == ("json", "variables.after")
        assert len(run(script, tmp_path)) == 57


async def test_post_is_never_replayed_without_permission() -> None:
    with serve(by_page) as (base, calls):
        request = Request.build("POST", f"{base}/list", {}, "{}")
        report, _ = await scout(request, allow_post=False)
        assert len(calls) == 1  # the capture itself
        assert "--allow-post" in report.note


async def test_a_429_ends_the_probing_at_once() -> None:
    state = {"calls": 0}

    def strict(call: Call) -> Answer:
        state["calls"] += 1
        return by_page(call) if state["calls"] <= 2 else (429, "application/json", "{}")

    with serve(strict) as (base, calls):
        report, script = await scout(Request.build("GET", f"{base}/list?page=1&shop=2"))
        assert len(calls) == 3
        assert "429" in report.note
        assert "http" in script


async def test_the_request_limit_holds() -> None:
    headers = {f"x-{n}": "v" for n in range(30)}

    def picky(call: Call) -> Answer:
        return by_page(call) if call.headers.get("x-17") else (403, "application/json", "{}")

    with serve(picky) as (base, calls):
        await scout(Request.build("GET", f"{base}/list", headers), max_requests=5)
        assert len(calls) == 6
