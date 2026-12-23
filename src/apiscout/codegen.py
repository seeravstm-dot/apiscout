"""Write the scraper. It depends on httpx only and does not need apiscout."""

from __future__ import annotations

import inspect
import json
import re
from collections.abc import Sequence
from typing import Any
from urllib.parse import urlsplit

from apiscout.embedded import READERS, next_link
from apiscout.exchange import Candidate
from apiscout.probe import Report
from apiscout.records import Path, describe
from apiscout.request import Part, is_secret

_HEAD = '''# /// script
# requires-python = ">=3.11"
# dependencies = ["httpx>=0.27"]
# ///
"""Collect records from {host}.

    uv run {name}                    # everything, into {stem}.csv
    uv run {name} --pages 2 -o two.csv
"""

{imports}

import httpx

URL = {url}
METHOD = {method}
{constants}
'''

_FETCH = '''

async def fetch(client, url=URL, changes=()):
    """One response as a document. Waits and tries again when the server is busy."""
{prepare}    for attempt in range(5):
        response = await client.request(METHOD, url, {arguments})
        if response.status_code == 429 or response.status_code >= 500:
            asked = response.headers.get("retry-after", "")
            await asyncio.sleep(float(asked) if asked.isdigit() else 2**attempt)
            continue
        if response.status_code == 404:
            return None  # Some servers answer this past the last page.
        response.raise_for_status()
        return {read}
    raise SystemExit(f"{{url}} kept failing with {{response.status_code}}")


def dig(value, path):
    for step in path:
        if isinstance(value, dict):
            value = value.get(step)
        elif isinstance(value, list) and isinstance(step, int) and step < len(value):
            value = value[step]
        else:
            return None
    return value
'''

_MAIN = '''

async def collect(table, limit):
    """Write every record once. Returns how many there were."""
    seen = set()
    number = 0
    async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
        async for records in pages(client):
            number += 1
            before = len(seen)
            for record in records:
                row = [dig(record, path) for path in FIELDS.values()]
                key = {key}
                if key not in seen:
                    seen.add(key)
                    table.writerow(row)
            # Some servers repeat the last page forever.
            if len(seen) == before or number == limit:
                break
            await asyncio.sleep(DELAY)
    return len(seen)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("-o", "--output", default={output})
    parser.add_argument("--pages", type=int, help="stop after this many pages")
    options = parser.parse_args()
    with open(options.output, "w", newline="", encoding="utf-8-sig") as file:
        table = csv.writer(file)
        table.writerow(FIELDS)
        count = asyncio.run(collect(table, options.pages))
    print(f"{{count}} records in {{options.output}}")
    if not count:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
'''


def _literal(value: Any) -> str:
    """A Python literal in double quotes, the way formatters write it."""
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, dict):
        return "{" + ", ".join(f"{_literal(k)}: {_literal(v)}" for k, v in value.items()) + "}"
    if isinstance(value, list | tuple):
        return "[" + ", ".join(_literal(v) for v in value) + "]"
    return repr(value)


def _table(name: str, value: dict[str, str]) -> str:
    rows = "".join(f"    {_literal(key)}: {text},\n" for key, text in value.items())
    return f"{name} = {{\n{rows}}}"


def _variable(host: str, name: str) -> str:
    return re.sub(r"\W+", "_", f"{host.split('.')[-2] if '.' in host else host}_{name}").upper()


def field_names(paths: Sequence[Path]) -> dict[str, Path]:
    """Short column names: the last step, longer only where two would collide."""
    names: dict[str, Path] = {}
    for path in paths:
        steps = [str(step) for step in path]
        for size in range(1, len(steps) + 1):
            name = "_".join(steps[-size:])
            if name not in names:
                break
        while name in names:
            name += "_"
        names[name] = path
    return names


def generate(candidate: Candidate, report: Report, *, name: str, delay: float) -> str:
    request = report.request
    # The pager and the page size may not matter on page one. They do here.
    original = candidate.exchange.request
    paging = report.paging
    for part in (paging.part, report.size_part):
        if part is not None and part not in request.parts():
            value = original.get(part)
            if value is not None:
                request = request.with_part(part, value)
    if report.size_part is not None and report.largest_page is not None:
        request = request.with_part(report.size_part, report.largest_page)
    step = paging.step
    if paging.kind == "offset" and report.largest_page is not None:
        step = report.largest_page

    host = urlsplit(request.url).hostname or "site"
    imports = {"import argparse", "import asyncio", "import csv"}

    def values(place: str, table: dict[str, Any]) -> dict[str, str]:
        found = {}
        for key, value in table.items():
            part: Part = (place, key)  # type: ignore[assignment]
            if is_secret(part):
                imports.add("import os")
                found[key] = f'os.environ["{_variable(host, key)}"]'
            else:
                found[key] = _literal(value)
        return found

    skip = paging.part
    query = {k: v for k, v in request.query.items() if skip != ("query", k)}
    constants = [_table("PARAMS", values("query", query))]
    if request.headers:
        constants.append(_table("HEADERS", values("header", request.headers)))
    if request.cookies:
        constants.append(_table("COOKIES", values("cookie", request.cookies)))
    if request.body is not None:
        constants.append(f"BODY = {_literal(request.body)}")

    shape = describe(candidate.records)
    matched = [path for path, _ in candidate.finding.fields.values()]
    useful = [f.path for f in shape.fields if f.path not in matched]
    first = [report.id_field] if report.id_field and report.id_field not in matched else []
    paths = list(dict.fromkeys([*first, *matched, *useful]))
    fields = field_names(paths)
    constants.append(_table("FIELDS", {key: _literal(path) for key, path in fields.items()}))
    constants.append(f"DELAY = {delay}")

    arguments = ["params=params"]
    prepare = ["    params = dict(PARAMS)\n"]
    if request.headers:
        arguments.append("headers=HEADERS")
    if request.cookies:
        arguments.append("cookies=COOKIES")
    if isinstance(request.body, dict):
        imports.add("import copy")
        prepare.append("    body = copy.deepcopy(BODY)\n")
        arguments.append("data=body" if request.form else "json=body")
    elif request.body is not None:
        arguments.append("content=BODY")
    if skip is not None:
        place, part_name = skip
        prepare.append("    for value in changes:\n")
        if place == "query":
            prepare.append(f"        params[{_literal(part_name)}] = value\n")
        else:
            steps = part_name.split(".") if place == "json" else [part_name]
            target = "".join(f"[{_literal(step_)}]" for step_ in steps)
            prepare.append(f"        body{target} = value\n")
    if paging.kind in ("link", "markup"):
        # The link carries its own query.
        prepare = ["    params = dict(PARAMS) if url == URL else None\n", *prepare[1:]]

    helpers = ""
    read = "response.json()"
    if report.locator.reader is not None:
        reader = READERS[report.locator.reader]
        helpers = "\n\n" + inspect.getsource(reader).rstrip() + "\n"
        helpers = re.sub(r" -> Iterator\[.*\]:", ":", helpers).replace("page: str", "page")
        helpers = helpers.replace("counts: dict[str, int] = {}", "counts = {}")
        imports |= {"import json", "import re"}
        if "html." in helpers:
            imports.add("import html")
        read = f"dict({reader.__name__}(response.text))[{_literal(report.locator.name)}]"
        if paging.kind == "markup":
            source = inspect.getsource(next_link).replace("page: str) -> str | None", "page)")
            helpers += "\n\n" + source.rstrip() + "\n"
            imports.add("import html")
            read += ", next_link(response.text)"

    listing = (
        f"dig(document, {_literal(report.list_path)}) or []"
        if report.list_path is not None
        else "[document]"
    )
    key = "str(row)" if report.id_field is None else f"row[{paths.index(report.id_field)}]"
    text = _HEAD.format(
        host=host, name=name, stem=name.removesuffix(".py"), url=_literal(request.url),
        method=_literal(request.method), constants="\n".join(constants),
        imports="\n".join(sorted(imports)),
    )  # fmt: skip
    text += _FETCH.format(prepare="".join(prepare), arguments=", ".join(arguments), read=read)
    text += helpers
    text += _pages(paging.kind, listing, paging.start, step, paging.next_path)
    text += _MAIN.format(output=_literal(f"{name.removesuffix('.py')}.csv"), key=key)
    if paging.kind == "markup":
        text = text.replace("return None  # Some", "return None, None  # Some")
    if "changes" not in "".join(prepare):
        text = text.replace("url=URL, changes=()", "url=URL")
    return text


def _pages(kind: str, listing: str, start: int, step: int, next_path: Path | None) -> str:
    if kind in ("page", "offset"):
        return f"""

async def pages(client):
    position = {start}
    while True:
        document = await fetch(client, changes=[position])
        yield {listing}
        position += {step}
"""
    if kind == "cursor":
        return f"""

async def pages(client):
    document = await fetch(client)
    while True:
        yield {listing}
        cursor = dig(document, {_literal(next_path)})
        if not cursor:
            return
        document = await fetch(client, changes=[cursor])
"""
    if kind == "markup":
        return f"""

async def pages(client):
    url = URL
    while url:
        document, following = await fetch(client, url)
        yield {listing}
        url = str(httpx.URL(url).join(following)) if following else None
"""
    if kind == "link":
        return f"""

async def pages(client):
    url = URL
    while url:
        document = await fetch(client, url)
        yield {listing}
        following = dig(document, {_literal(next_path)})
        url = str(httpx.URL(url).join(following)) if following else None
"""
    return f"""

async def pages(client):
    document = await fetch(client)
    yield {listing}
"""
