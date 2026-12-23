# apiscout

**Give it a page and a value you can see on it. Get the hidden request behind the value, and a scraper that uses it.**

[![CI](https://github.com/seeravstm-dot/apiscout/actions/workflows/ci.yml/badge.svg)](https://github.com/seeravstm-dot/apiscout/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776ab)](pyproject.toml)
[![Ruff](https://img.shields.io/badge/lint-ruff-d7ff64)](https://github.com/astral-sh/ruff)
[![Typed: mypy strict](https://img.shields.io/badge/typed-mypy%20strict-2a6db2)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

![From a product name and a price to 137 collected records in ten requests](docs/demo.svg)

## Why this exists

Most pages worth scraping are empty shells that load their data from a JSON endpoint.
The endpoint is faster, cleaner and more stable than the markup, and everyone who does
this for a living finds it the same way: open the Network tab, search for a price, copy
the request, delete headers one at a time until it breaks, change `page=1` to `page=2`,
write the same forty lines around it again.

apiscout does the same, and in the demo it takes ten requests:

1. **Finds the source.** It searches every response, and every JSON document inside the
   HTML, for the values you see. `91,50 €` on the page matches `9150` in the response.
2. **Strips the request.** Of seventeen headers, cookies and parameters in the demo, the
   server checks one.
3. **Works out the paging** by trying it: page number, offset, cursor, next link.
4. **Writes the scraper.** One file, depends on `httpx` only, collects everything into CSV.

## Quick start

```bash
uv tool install "apiscout[browser] @ git+https://github.com/seeravstm-dot/apiscout"
apiscout demo
apiscout find https://quotes.toscrape.com/scroll -v "The world as we have created it" -v "Albert Einstein"
```

The last line is a real site, a public sandbox for scrapers. Three requests to its hidden
API later there is a `scraper.py`, and running it collects all 100 quotes.

Give two or three values **from the same item**. One word finds a mention; a name together
with a price finds the record.

## Demo

`apiscout demo` starts a small shop on your machine. Its HTML contains no products, its API
rejects requests without a custom header, prices are in cents, the page size is capped, and
another response holds a decoy with the same product name. The picture above is the whole
run, ending with the generated scraper collecting 137 records of 137.

`--browser` visits the shop with a real browser. Without it the demo replays the four
requests its script makes, so it works anywhere.

## Commands

| Command | When |
|---|---|
| `apiscout find URL -v TEXT ...` | A public page. A browser opens only if the plain HTML is not enough |
| `apiscout har session.har -v TEXT ...` | You recorded the visit yourself: behind a login, after a search, on a phone |
| `--no-probe` | Analyse only, send nothing |
| `--allow-post` | Also replay POST requests, for GraphQL and search endpoints that only read |

To record a HAR file: DevTools, Network, reload the page, "Save all as HAR with content".

## How it works

```mermaid
flowchart LR
    U[URL] --> C{"capture.py"}
    H[HAR file] --> C
    C -->|requests| X["values.py + records.py<br/>which record holds<br/>all the values?"]
    C -->|JSON in HTML| X
    X --> P["probe.py<br/>what is needed?<br/>how does it page?"]
    P --> G["codegen.py"]
    G --> S[scraper.py]
```

- **`embedded.py`** reads JSON out of pages: `__NEXT_DATA__`, `application/ld+json`,
  `window.__STATE__ = {...}`, `JSON.parse("...")` and the Next.js app router stream.
- **`records.py`** picks the smallest record that explains all the values, so a price inside
  a product variant still leads to the list of products.
- **`probe.py`** removes parts by delta debugging: halves first, then smaller groups. Thirty
  useless headers cost a few requests, not thirty. Paging is accepted only if the next page
  brings records that were not on the first one.
- **`codegen.py`** writes code meant to be read and kept: retries with `Retry-After`, no
  duplicates, a stop when a server repeats its last page.

## Tested end to end

Nine kinds of paginated site run on local servers in the test suite. For each one the
scraper is generated, linted, executed, and its CSV compared with all 57 records:

page number · page number that ends in 404 · last page repeated forever · offset ·
cursor in the query · link in the response · JSON inside HTML · "Next" link in HTML ·
GraphQL cursor in a POST body

A separate CI job does the demo with a real Chromium.

## Manners

- Probing waits between requests (`APISCOUT_DELAY`), has a hard limit
  (`APISCOUT_MAX_REQUESTS`) and stops at the first `429`.
- Requests that may change something are never replayed without `--allow-post`.
- Tokens and cookies never reach the generated file. It reads them from environment
  variables.
- It does not get around captchas or logins. Check the terms of a site before collecting
  from it.

## Limits

- Signed requests (a hash over the parameters) are found, but cannot be replayed with
  another page number.
- WebSocket and protobuf traffic is not read.
- If the data is plain HTML, it says so: there is no request to find.

## Configuration

`APISCOUT_*` variables or a `.env` file, listed with defaults in [`.env.example`](.env.example).
`APISCOUT_BROWSER=chrome` uses the Chrome you already have.

## Development

```bash
uv sync
uv run ruff check . && uv run mypy && uv run pytest -n auto
```

## Roadmap

- [x] JSON endpoints, GraphQL, JSON embedded in HTML
- [x] Five ways of paging, verified end to end
- [x] HAR files, for pages behind a login
- [ ] WebSocket messages
- [ ] Filters: list the values a parameter accepts

## License

[MIT](LICENSE)
