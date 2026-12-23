"""A shop whose HTML is empty: the catalogue arrives through a request.

The server insists on one custom header, sends prices in cents, caps the page
size and puts a decoy with the same product name into another response.
"""

from __future__ import annotations

import json
import random
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx

from apiscout.exchange import Exchange
from apiscout.request import Request

_THINGS = ("Mug", "Teapot", "Bowl", "Vase", "Plate", "Jug", "Lamp", "Tray", "Candle", "Clock")
_LOOKS = ("Blue", "Stoneware", "Speckled", "Walnut", "Matte", "Ribbed", "Smoked", "Linen", "Copper")
_MAKERS = ("Atelier Nord", "Klint", "Osaka Works", "Casa Verde")


def _catalogue() -> list[dict[str, Any]]:
    rng = random.Random(4)
    names = [f"{look} {thing}" for thing in _THINGS for look in _LOOKS]
    rng.shuffle(names)
    names += [f"{name} XL" for name in names[:47]]
    return [
        {
            "id": 40_000 + index * 7,
            "title": name,
            "price": {"amount": rng.randrange(900, 24_000, 50), "currency": "EUR"},
            "stock": rng.randrange(0, 60),
            "maker": rng.choice(_MAKERS),
            "url": f"/p/{40_000 + index * 7}",
            "images": [f"/i/{40_000 + index * 7}-{n}.jpg" for n in range(2)],
        }
        for index, name in enumerate(names)
    ]


PRODUCTS = _catalogue()
HEADER = "x-shop-client"

_PAGE = """<!doctype html><html lang="en"><meta charset="utf-8"><title>Tableware</title>
<script type="application/ld+json">{"@type":"Organization","name":"Tableware"}</script>
<script>window.__CONFIG__={"locale":"en","currency":"EUR","build":"7f3c"}</script>
<style>body{font:16px system-ui;margin:40px}main{display:grid;grid-template-columns:repeat(4,1fr);
gap:16px}article{border:1px solid #ccc;border-radius:8px;padding:16px}</style>
<h1>Tableware</h1><main></main><script src="/app.js"></script></html>"""
_SCRIPT = """
const money = c => new Intl.NumberFormat('de-DE', {style: 'currency', currency: 'EUR'}).format(c / 100);
async function load() {
  fetch('/api/config');
  fetch('/collect', {method: 'POST', body: JSON.stringify({event: 'view'})});
  const answer = await fetch('/api/v2/catalog?page=1&per_page=12&sort=popular&_=' + Date.now(),
    {headers: {'X-Shop-Client': 'web', 'Accept': 'application/json'}});
  const {data} = await answer.json();
  document.querySelector('main').innerHTML = data.items.map(p =>
    `<article><h2>${p.title}</h2><p>${money(p.price.amount)}</p></article>`).join('');
}
load();
"""


class _Shop(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send(self, body: str, kind: str = "application/json", status: int = 200) -> None:
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self._send("{}")

    def do_GET(self) -> None:
        split = urlsplit(self.path)
        if split.path == "/":
            self._send(_PAGE, "text/html; charset=utf-8")
        elif split.path == "/app.js":
            self._send(_SCRIPT, "text/javascript")
        elif split.path == "/api/config":
            self._send(json.dumps({"banner": {"title": PRODUCTS[0]["title"], "until": "Sunday"}}))
        elif split.path == "/api/v2/catalog":
            self._catalogue(parse_qs(split.query))
        else:
            self._send("{}", status=404)

    def _catalogue(self, query: dict[str, list[str]]) -> None:
        if self.headers.get(HEADER) != "web":
            self._send('{"error": "unknown client"}', status=403)
            return
        page = int(query.get("page", ["1"])[0])
        size = min(int(query.get("per_page", ["12"])[0]), 50)
        rows = PRODUCTS if query.get("sort", ["popular"])[0] == "popular" else PRODUCTS[::-1]
        items = rows[(page - 1) * size : page * size]
        self._send(
            json.dumps({"data": {"items": items, "paging": {"page": page, "total": len(rows)}}})
        )

    def log_message(self, format: str, *args: object) -> None:
        pass


@contextmanager
def shop() -> Iterator[str]:
    """Serve the shop on a free local port."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Shop)
    server.daemon_threads = True
    thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def recorded_visit(base: str) -> list[Exchange]:
    """The requests `app.js` makes, with the headers a browser adds to them.

    This stands in for a browser so that the demo runs without one.
    """
    browser = {
        "user-agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/143.0 Safari/537.36",
        "accept-language": "en-US,en;q=0.9",
        "referer": f"{base}/",
        "sec-ch-ua": '"Chromium";v="143"',
        "sec-ch-ua-mobile": "?0",
        "sec-ch-ua-platform": '"Linux"',
        "sec-fetch-dest": "empty",
        "sec-fetch-mode": "cors",
        "sec-fetch-site": "same-origin",
        "cookie": "visitor=8c1f; consent=essential",
    }
    asked: list[tuple[str, str, dict[str, str], str | None]] = [
        ("GET", "/", {}, None),
        ("GET", "/api/config", {}, None),
        ("POST", "/collect", {}, '{"event": "view"}'),
        (
            "GET", "/api/v2/catalog?page=1&per_page=12&sort=popular&_=1772442000123",
            {"x-shop-client": "web", "accept": "application/json"}, None,
        ),
    ]  # fmt: skip
    exchanges = []
    with httpx.Client(base_url=base) as client:
        for method, path, extra, body in asked:
            headers = {**browser, **extra}
            response = client.request(method, path, headers=headers, content=body)
            exchanges.append(
                Exchange(
                    Request.build(method, base + path, headers, body),
                    response.status_code,
                    response.text,
                    response.headers.get("content-type", ""),
                )
            )
    return exchanges
