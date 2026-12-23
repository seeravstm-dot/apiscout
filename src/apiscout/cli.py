"""Give it a page and a value you can see on it. Get the hidden request behind the value."""

from __future__ import annotations

import asyncio
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Annotated

import httpx
import typer
from pydantic import ValidationError
from rich.console import Console

from apiscout import __version__, logs
from apiscout.capture import from_browser, from_har, from_page
from apiscout.codegen import generate
from apiscout.demo import PRODUCTS, recorded_visit, shop
from apiscout.errors import ApiscoutError
from apiscout.exchange import Candidate, Exchange, rank
from apiscout.probe import Report, probe
from apiscout.render import print_candidate, print_fields, print_report
from apiscout.settings import Settings
from apiscout.values import clean

app = typer.Typer(
    no_args_is_help=True, add_completion=False, pretty_exceptions_enable=False, help=__doc__
)

Values = Annotated[
    list[str],
    typer.Option(
        "--value", "-v", help="Text you see on the page. Give two or three from one item."
    ),
]
Output = Annotated[
    Path, typer.Option("--output", "-o", help="Where to write the generated scraper.")
]
AllowPost = Annotated[
    bool, typer.Option(help="Also replay POST requests. Only if you know they just read.")
]
Probing = Annotated[
    bool,
    typer.Option(
        "--probe/--no-probe", help="Replay the request to minimise it and find the pager."
    ),
]


def _client(settings: Settings) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=settings.timeout,
        follow_redirects=True,
        headers={"user-agent": settings.user_agent},
    )


def _save(output: Path, text: str) -> None:
    try:
        output.write_text(text, encoding="utf-8", newline="\n")
    except OSError as error:
        raise ApiscoutError(f"cannot write {output}: {error.strerror}") from error


async def _examine(
    console: Console,
    settings: Settings,
    found: Sequence[Candidate],
    output: Path,
    *,
    probing: bool,
    allow_post: bool,
    label: str = "",
) -> Report:
    best, *others = found
    print_candidate(console, best, others)
    print_fields(console, best)
    status = Console(stderr=True)
    async with _client(settings) as client:
        with status.status("probing") as spinner:
            report = await probe(
                client,
                best,
                delay=settings.delay,
                max_requests=settings.max_requests if probing else 0,
                allow_post=allow_post,
                say=spinner.update,
            )
    if not probing:
        report.note = ""
    print_report(console, report)
    text = generate(best, report, name=output.name, delay=settings.delay)
    _save(output, text)
    console.print(f"\nScraper  [bold]{label or output}[/]", highlight=False)
    return report


def _in_markup(exchanges: Sequence[Exchange], values: Sequence[str]) -> bool:
    return any(
        all(clean(v) in clean(e.text) for v in values) for e in exchanges if "html" in e.kind
    )


def _nothing(exchanges: Sequence[Exchange], values: Sequence[str]) -> ApiscoutError:
    if _in_markup(exchanges, values):
        return ApiscoutError(
            "the values are plain HTML in the page, there is no request behind them; "
            "parse the markup instead"
        )
    return ApiscoutError(
        f"none of the {len(exchanges)} responses contains these values; "
        "copy them exactly, or try a shorter piece"
    )


@app.command("find")
def find_command(
    url: Annotated[str, typer.Argument(help="The page.")],
    value: Values,
    output: Output = Path("scraper.py"),
    browser: Annotated[
        bool | None,
        typer.Option(help="Force a browser, or forbid it. By default it is used only if needed."),
    ] = None,
    probing: Probing = True,
    allow_post: AllowPost = False,
) -> None:
    """Open a page, find where the values come from, write a scraper."""
    settings = Settings()

    async def work() -> None:
        exchanges: list[Exchange] = []
        found: list[Candidate] = []
        if not browser:
            async with _client(settings) as client:
                exchanges = [await from_page(client, url)]
            found = rank(exchanges, value)
        complete = bool(found) and len(found[0].finding.fields) == len(value)
        if browser or (browser is None and not complete and not _in_markup(exchanges, value)):
            exchanges = await from_browser(url, settings)
            found = rank(exchanges, value)
        if not found:
            raise _nothing(exchanges, value)
        await _examine(Console(), settings, found, output, probing=probing, allow_post=allow_post)

    asyncio.run(work())


@app.command()
def har(
    file: Annotated[Path, typer.Argument(help="Network tab, 'Save all as HAR with content'.")],
    value: Values,
    output: Output = Path("scraper.py"),
    probing: Probing = True,
    allow_post: AllowPost = False,
) -> None:
    """The same, from requests you recorded yourself. Works behind a login."""
    exchanges = from_har(file)
    found = rank(exchanges, value)
    if not found:
        raise _nothing(exchanges, value)
    asyncio.run(
        _examine(Console(), Settings(), found, output, probing=probing, allow_post=allow_post)
    )


@app.command()
def demo(
    browser: Annotated[bool, typer.Option(help="Visit the shop with a real browser.")] = False,
    keep: Annotated[Path | None, typer.Option(help="Save the generated scraper here.")] = None,
) -> None:
    """Start a local shop, find its hidden catalogue request, collect all of it."""
    console = Console()
    settings = Settings(delay=0)
    first = PRODUCTS[0]
    euros = f"{first['price']['amount'] / 100:,.2f}".translate(str.maketrans(",.", ".,"))
    values = [first["title"], f"{euros} €"]
    with shop() as base, tempfile.TemporaryDirectory(prefix="apiscout-") as folder:
        output = keep or Path(folder) / "scraper.py"
        console.print(
            f"$ apiscout find {base} -v {values[0]!r} -v {values[1]!r}\n",
            style="bold",
            highlight=False,
        )
        exchanges = asyncio.run(from_browser(base, settings)) if browser else recorded_visit(base)
        asyncio.run(
            _examine(
                console,
                settings,
                rank(exchanges, values),
                output,
                probing=True,
                allow_post=False,
                label=output.name,
            )
        )
        console.print(f"\n$ python {output.name}", style="bold", highlight=False)
        done = subprocess.run(
            [sys.executable, str(output), "-o", str(Path(folder) / "shop.csv")],
            capture_output=True, text=True, check=False,
        )  # fmt: skip
        if done.returncode:
            raise ApiscoutError(f"the generated scraper failed:\n{done.stderr}")
        table = (Path(folder) / "shop.csv").read_text(encoding="utf-8-sig").splitlines()
        console.print(f"{len(table) - 1} records in shop.csv", highlight=False)
        for line in table[:4]:
            console.print(line, style="dim", highlight=False, no_wrap=True, overflow="ellipsis")


def _version(value: bool) -> None:
    if value:
        typer.echo(f"apiscout {__version__}")
        raise typer.Exit


@app.callback()
def _options(
    _: Annotated[bool, typer.Option("--version", callback=_version, is_eager=True)] = False,
) -> None:
    settings = Settings()
    logs.configure(settings.log_level, json_logs=settings.json_logs)


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        # A Windows console may still default to a legacy code page.
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    try:
        app()
    except ApiscoutError as error:
        Console(stderr=True).print(f"error: {error}", style="red", markup=False, highlight=False)
        sys.exit(2)
    except ValidationError as error:
        first = error.errors()[0]
        field = ".".join(str(part) for part in first["loc"])
        sys.stderr.write(f"error: APISCOUT_{field.upper()}: {first['msg']}\n")
        sys.exit(2)
    except KeyboardInterrupt:
        sys.exit(130)
