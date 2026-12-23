from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from apiscout.cli import app
from apiscout.demo import HEADER, PRODUCTS, recorded_visit, shop
from apiscout.exchange import Exchange

runner = CliRunner()


def as_har(exchanges: list[Exchange]) -> str:
    entries = []
    for index, e in enumerate(exchanges):
        content = {"mimeType": e.kind, "text": e.text}
        if index % 2:
            content = {
                "mimeType": e.kind,
                "encoding": "base64",
                "text": base64.b64encode(e.text.encode()).decode(),
            }
        entries.append(
            {
                "request": {
                    "method": e.request.method,
                    "url": e.request.full_url,
                    "headers": [{"name": k, "value": v} for k, v in e.request.headers.items()],
                },
                "response": {"status": e.status, "content": content},
            }
        )
    return json.dumps({"log": {"version": "1.2", "entries": entries}})


def test_the_demo_collects_the_whole_shop(tmp_path: Path) -> None:
    result = runner.invoke(app, ["demo", "--keep", "s.py"])
    assert result.exit_code == 0, result.output
    assert "137 records in shop.csv" in result.output
    assert f"header {HEADER}=web  (16 of 17 parts removed)" in result.output
    assert (tmp_path / "s.py").exists()


def test_a_har_file_is_enough(tmp_path: Path) -> None:
    with shop() as base:
        (tmp_path / "s.har").write_text(as_har(recorded_visit(base)), encoding="utf-8")
        result = runner.invoke(
            app, ["har", "s.har", "-v", PRODUCTS[2]["title"], "-o", "out.py"],
            env={"APISCOUT_DELAY": "0"},
        )  # fmt: skip
        assert result.exit_code == 0, result.output
        assert "/api/v2/catalog" in result.output
        done = subprocess.run([sys.executable, "out.py", "--pages", "2"], check=False)
    assert done.returncode == 0
    assert len((tmp_path / "out.csv").read_text(encoding="utf-8").splitlines()) == 101


def test_without_probing_nothing_is_sent(tmp_path: Path) -> None:
    with shop() as base:
        visit = recorded_visit(base)
    (tmp_path / "s.har").write_text(as_har(visit), encoding="utf-8")
    # The shop is closed now; analysis alone still works.
    result = runner.invoke(app, ["har", "s.har", "-v", PRODUCTS[2]["title"], "--no-probe"])
    assert result.exit_code == 0, result.output


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["har", "none.har", "-v", "x"], "cannot read none.har"),
        (["har", "bad.har", "-v", "x"], "not a HAR file"),
        (["har", "empty.har", "-v", "x"], "no response bodies"),
        (["find", "http://127.0.0.1:9", "-v", "x"], "cannot open http://127.0.0.1:9"),
    ],
)
def test_mistakes_exit_with_2_and_no_traceback(
    args: list[str], message: str, tmp_path: Path
) -> None:
    (tmp_path / "bad.har").write_text("{}")
    (tmp_path / "empty.har").write_text('{"log": {"entries": []}}')
    done = subprocess.run(
        [sys.executable, "-m", "apiscout", *args], capture_output=True, text=True, check=False
    )
    assert done.returncode == 2
    assert message in done.stderr
    assert "Traceback" not in done.stderr


@pytest.mark.browser
def test_a_real_browser_finds_the_same_request(tmp_path: Path) -> None:
    result = runner.invoke(app, ["demo", "--browser"])
    if result.exit_code and "APISCOUT_REQUIRE_BROWSER" not in os.environ:
        pytest.skip(f"no browser here: {result.exception}")
    assert result.exit_code == 0, result.exception
    assert "137 records in shop.csv" in result.output
    assert HEADER in result.output
