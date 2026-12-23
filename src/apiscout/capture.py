"""Three ways to learn which requests a page makes."""

from __future__ import annotations

import asyncio
import base64
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
import structlog
from pydantic import BaseModel, Field, ValidationError

from apiscout.errors import ApiscoutError
from apiscout.exchange import Exchange
from apiscout.request import Request
from apiscout.settings import Settings

if TYPE_CHECKING:
    from playwright.async_api import Response

log = structlog.get_logger()
_LIMIT = 20_000_000


# -- a HAR file, saved from the Network tab of any browser ---------------------


class _Pair(BaseModel):
    name: str
    value: str = ""


class _PostData(BaseModel):
    text: str | None = None


class _HarRequest(BaseModel):
    method: str
    url: str
    headers: list[_Pair] = []
    postData: _PostData | None = None


class _Content(BaseModel):
    mimeType: str = ""
    text: str | None = None
    encoding: str | None = None


class _HarResponse(BaseModel):
    status: int
    content: _Content = Field(default_factory=_Content)


class _Entry(BaseModel):
    request: _HarRequest
    response: _HarResponse


class _Log(BaseModel):
    entries: list[_Entry]


class Har(BaseModel):
    log: _Log


def from_har(path: Path) -> list[Exchange]:
    try:
        har = Har.model_validate_json(path.read_bytes())
    except OSError as error:
        raise ApiscoutError(f"cannot read {path}: {error.strerror}") from error
    except ValidationError as error:
        raise ApiscoutError(f"{path} is not a HAR file") from error
    found = []
    for entry in har.log.entries:
        text = entry.response.content.text or ""
        if entry.response.content.encoding == "base64":
            text = base64.b64decode(text).decode("utf-8", "replace")
        if not text:
            continue
        asked = entry.request
        found.append(
            Exchange(
                request=Request.build(
                    asked.method,
                    asked.url,
                    {pair.name: pair.value for pair in asked.headers},
                    asked.postData.text if asked.postData else None,
                ),
                status=entry.response.status,
                text=text,
                kind=entry.response.content.mimeType,
            )
        )
    if not found:
        raise ApiscoutError(f"{path} has no response bodies; export it 'with content'")
    return found


# -- a plain request ------------------------------------------------------------


async def from_page(client: httpx.AsyncClient, url: str) -> Exchange:
    try:
        response = await client.get(url, headers={"accept": "text/html,application/json"})
    except (httpx.HTTPError, httpx.InvalidURL) as error:
        raise ApiscoutError(f"cannot open {url}: {error or type(error).__name__}") from error
    if not response.is_success:
        raise ApiscoutError(f"{url} answered {response.status_code}")
    return Exchange(
        request=Request.build("GET", str(response.url)),
        status=response.status_code,
        text=response.text,
        kind=response.headers.get("content-type", ""),
    )


# -- a real browser -------------------------------------------------------------


async def from_browser(url: str, settings: Settings) -> list[Exchange]:
    try:
        from playwright.async_api import Error, async_playwright
    except ImportError as error:
        raise ApiscoutError(
            "the page builds itself with JavaScript; install apiscout[browser], "
            "or save a HAR file in your browser and use `apiscout har`"
        ) from error

    exchanges: list[Exchange] = []
    reading: set[asyncio.Task[None]] = set()

    async def keep(response: Response) -> None:
        kind = response.headers.get("content-type", "")
        asked = response.request
        if asked.resource_type not in ("xhr", "fetch", "document") and "json" not in kind:
            return
        try:
            body = await response.body()
            headers = await asked.all_headers()
        except Error:
            return  # Redirects and cancelled requests have no body.
        if body and len(body) < _LIMIT:
            exchanges.append(
                Exchange(
                    request=Request.build(asked.method, asked.url, headers, asked.post_data),
                    status=response.status,
                    text=body.decode("utf-8", "replace"),
                    kind=kind,
                )
            )

    def on_response(response: Response) -> None:
        task = asyncio.create_task(keep(response))
        reading.add(task)
        task.add_done_callback(reading.discard)

    options: dict[str, Any] = (
        {} if settings.browser == "chromium" else {"channel": settings.browser}
    )
    try:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(**options)
            page = await browser.new_page()
            page.on("response", on_response)
            await page.goto(url, timeout=settings.timeout * 1000)
            for _ in range(settings.scrolls + 1):
                try:
                    await page.wait_for_load_state("networkidle", timeout=5000)
                except Error:
                    log.info("the page never went quiet", url=url)
                await page.mouse.wheel(0, 20_000)
                await page.wait_for_timeout(300)
            await asyncio.gather(*reading)
            await browser.close()
    except Error as error:
        raise ApiscoutError(f"browser: {str(error).splitlines()[0]}") from error
    return exchanges
