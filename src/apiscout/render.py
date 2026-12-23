"""Terminal output."""

from __future__ import annotations

from collections.abc import Sequence

from rich.console import Console
from rich.table import Table
from rich.text import Text

from apiscout.exchange import Candidate
from apiscout.probe import Report
from apiscout.records import describe, show
from apiscout.request import Part, is_secret


def _sample(value: object) -> str:
    text = str(value)
    return text if len(text) <= 40 else f"{text[:37]}..."


def print_candidate(console: Console, candidate: Candidate, others: Sequence[Candidate]) -> None:
    request = candidate.exchange.request
    finding = candidate.finding
    console.print(
        Text.assemble(
            ("Source   ", "dim"), (f"{request.method} ", "bold cyan"), (request.url, "bold")
        )
    )
    where = str(candidate.locator)
    if finding.list_path is not None:
        where += f", {finding.size} records in {show(finding.list_path)}[]"
    console.print(Text.assemble(("Where    ", "dim"), where))
    for text, (path, match) in finding.fields.items():
        note = f"  ({match.note})" if match.note else ""
        console.print(
            Text.assemble(
                ("Match    ", "dim"),
                (f"{text!r}", "green"),
                " is ",
                (show(path), "bold"),
                (note, "yellow"),
            )
        )
    addresses = {request.url}
    for other in others:
        # A longer tail of the same endpoint says nothing new.
        if other.exchange.request.url in addresses or len(addresses) > 3:
            continue
        addresses.add(other.exchange.request.url)
        console.print(
            Text(f"Also in  {other.exchange.request.method} {other.exchange.request.url}, "
                 f"{len(other.finding.fields)} of the values", style="dim")
        )  # fmt: skip


def print_fields(console: Console, candidate: Candidate, limit: int = 14) -> None:
    shape = describe(candidate.records)
    table = Table(box=None, pad_edge=False, header_style="dim")
    table.add_column("FIELD")
    table.add_column("TYPE")
    table.add_column("FILLED", justify="right")
    table.add_column("EXAMPLE", overflow="ellipsis", no_wrap=True)
    matched = {path for path, _ in candidate.finding.fields.values()}
    for item in shape.fields[:limit]:
        name = Text(show(item.path), style="bold green" if item.path in matched else "")
        if item.path == shape.id_field:
            name.append("  id", style="cyan")
        table.add_row(name, " or ".join(item.types), f"{item.present:.0%}", _sample(item.sample))
    console.print()
    console.print(table)
    if len(shape.fields) > limit:
        console.print(f"[dim]and {len(shape.fields) - limit} more[/]")


def _part(report: Report, part: Part) -> str:
    value = "(secret)" if is_secret(part) else _sample(report.request.get(part))
    return f"{part[0]} {part[1]}={value}"


def print_report(console: Console, report: Report) -> None:
    console.print()
    if report.requests:
        kept = [_part(report, part) for part in report.needed]
        everything = len(report.dropped) + len(kept)
        console.print(
            Text.assemble(
                ("Needs    ", "dim"),
                (", ".join(kept) or "nothing: the bare address is enough", "bold"),
                (f"  ({len(report.dropped)} of {everything} parts removed)", "dim"),
            )
        )  # fmt: skip
        paging = report.paging
        name = paging.part[1] if paging.part else ""
        words = {
            "page": f"by number, {name}={paging.start}, {paging.start + 1}, ...",
            "offset": f"by offset, {name}={paging.start}, {paging.start + paging.step}, ...",
            "cursor": f"by cursor from {show(paging.next_path or ())} into {name}",
            "link": f"by link in {show(paging.next_path or ())}",
            "markup": "by the Next link in the page",
            "none": "one page, or no pager found",
        }
        console.print(Text.assemble(("Pages    ", "dim"), words[paging.kind]))
        if report.size_part and report.largest_page:
            console.print(
                Text.assemble(
                    ("Size     ", "dim"),
                    f"{report.size_part[1]} goes up to {report.largest_page} "
                    f"(the page asks for {report.page_size})",
                )
            )  # fmt: skip
        if report.total:
            console.print(
                Text.assemble(("Total    ", "dim"), f"{report.total:,} records, says the server")
            )
        console.print(Text(f"Probed with {report.requests} requests", style="dim"))
    if report.note:
        console.print(Text(f"Note     {report.note}", style="yellow"))
