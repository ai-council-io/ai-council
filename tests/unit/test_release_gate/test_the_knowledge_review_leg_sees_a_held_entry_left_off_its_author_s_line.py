"""Smoke leg 16zg (knowledge-review-leg.sh) goes red when an entry held by HK-D25's table is not taken to the
line its author's checkouts reported on (HK-D25, second amendment; HK-7.43 part 4d-2b-3).

H is written held, keeping the other line as its author's line: what it says is false on main's
`total_on_hand` and true on the other line's. The product asks the default line first — «no», H stays held —
then the author's line (`claim_author_lines.raise_on_author_lines`), where «yes» moves H there and releases it
(`claim_hold.resolve_hold`), and a reader of reporting/service.py on that line is handed it.

The REAL leg runs against the scripted product of the neighbouring test, which knows H (`Product.held_entry`):
each case below breaks one hop, and exactly the one marker goes red, naming that hop.

    placed          control — PASS, every other marker as in the neighbour's control
    placed-early    the author's line answered before the step began — PASS, judged as it stands
    never-raised    no task on the author's line (a graph-service without the step): «never answered»,
                    with H's requests printed
    not-moved       «yes» there, released, but left on main
    still-held      «yes» there, moved, still held
    unread          placed and released, and the line's reader is not handed it
    base-holds      main answered «yes» — the hold went on the default line, the author's never asked
    base-releases   main said «no», and the hold went anyway
    not-held        the held write kept no hold although it binds code
    no worker       WARN «NOT checked», no red
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.unit.test_release_gate.test_the_knowledge_review_leg_sees_a_verdict_that_never_reached_the_reader import (
    _RED,
    LEG,
    MARKERS,
    Product,
    _run,
    _totals,
    lines_repo,  # noqa: F401 — a fixture, used by name
    serve,  # noqa: F401 — a fixture, used by name
)

MARKER = "knowledge-review[a-held-entry-goes-to-its-author-s-line]"
RED = _RED["a-held-entry-goes-to-its-author-s-line"]


def test_a_held_entry_the_product_places_on_its_author_s_line_passes(
    tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401, F811
) -> None:
    """The control: main said «no», the author's line «yes», H stands there released and is handed over."""
    product = Product()
    out = _run(tmp_path, serve(product), product, lines_repo)

    assert f"PASS  {MARKER}" in out and "said «yes" in out, out
    assert _totals(out) == (len(MARKERS), 0, 0), out
    held = product.fqn("H")
    # Asked by name on each line it waits on (R-KR-53), and written with the writer rule's fields.
    assert held in product.named_for_review, product.named_for_review
    assert product.h_entry()["held_reason"] is None and product.h_entry()["branches"] == [
        "smoke/knowledge-review-other-code"
    ], product.h_entry()


def test_a_held_entry_placed_before_the_step_began_is_judged_as_it_stands(
    tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401, F811
) -> None:
    """Live 2026-12-09: the sweeps and dispatches of the steps before it had already asked the author's line, and
    H stood released there when the step began. That is the product's answer, not «released on the default line»."""
    product = Product(held_entry="placed-early")
    out = _run(tmp_path, serve(product), product, lines_repo)

    assert f"PASS  {MARKER}" in out, out
    assert _totals(out) == (len(MARKERS), 0, 0), out


@pytest.mark.parametrize(("held_entry", "says"), [
    ("never-raised", "its author's line was never answered"),
    ("not-moved", "still on main"),
    ("still-held", "still held"),
    ("unread", "is not handed it"),
    ("base-holds", "the default line was answered «yes"),
    ("base-releases", "its author's line has not answered, and H is no longer held"),
    ("not-held", "written NOT held although it binds code"),
], ids=["never-raised", "not-moved", "still-held", "unread", "base-holds", "base-releases", "not-held"])
def test_a_held_entry_left_off_its_author_s_line_is_one_red(
    tmp_path: Path, serve: Any, lines_repo: Path, held_entry: str, says: str,  # noqa: ANN401, F811
) -> None:
    """One broken hop, one red — this marker, naming the hop; every other marker as in the control."""
    product = Product(held_entry=held_entry)
    out = _run(tmp_path, serve(product), product, lines_repo)

    assert RED in out and says in out, out
    assert _totals(out) == (len(MARKERS) - 1, 1, 0), out


def test_an_author_s_line_never_asked_prints_the_entry_s_requests(
    tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401, F811
) -> None:
    """The gate deletes the project when it ends: a red that names no request leaves nothing to measure."""
    product = Product(held_entry="never-raised")
    out = _run(tmp_path, serve(product), product, lines_repo)

    assert RED in out and "H's requests:" in out, out


def test_without_a_worker_it_is_declared_not_checked(
    tmp_path: Path, serve: Any, lines_repo: Path,  # noqa: ANN401, F811
) -> None:
    product = Product(worker=False)
    out = _run(tmp_path, serve(product), product, lines_repo, host_job="503")

    assert f"WARN  {MARKER} NOT checked: section 15d found no host worker" in out, out
    assert RED not in out, out


def test_the_red_handle_the_header_names_is_the_author_s_line() -> None:
    """The header's handle names the variable the plant reads for H's author's line."""
    text = LEG.read_text(encoding="utf-8")
    assert "SMOKE_KNOWLEDGE_REVIEW_HELD_LINE=" in text.split("# Offline, every marker", 1)[0], "named in the header"
    assert 'KR_H_LINE="${SMOKE_KNOWLEDGE_REVIEW_HELD_LINE:-$KR_OTHER_LINE}"' in text, "read by the plant"
