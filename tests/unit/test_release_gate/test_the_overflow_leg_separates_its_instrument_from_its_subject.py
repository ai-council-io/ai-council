"""The overflow leg's guard must not blame the fixture for its own failed request.

`browser_overflow_leg` asks the API for a package-level graph before paying for a
browser. The guard was written as::

    nodes=$(curl -sf … | python3 -c '…' || echo 0)
    if [ "$nodes" -lt 1 ]; then warn "the analysed project has no package graph…"

`curl -sf` exits non-zero on a refused connection AND on any 4xx/5xx, so a dead
gateway, an expired token, a wrong project id and a genuinely empty graph all
produced the same `0` — and the leg then printed a sentence about the PROJECT.
Measured 2026-08-27 while closing AF-302: the warning fired on a run whose analysis
had just reported `+1 appeared` architecture edges, so the sentence was not merely
unproven, it pointed away from the truth.

This is the HTTP shape of the rule the base already carries (`knowledge/note/ce6da51e`,
rule 1): **require a real status, never its negation** — "no answer" and "the product
answered no" leave the same trace unless the status is read on its own.

The leg is driven end to end here: a real bash `source`, the real function, and only
`curl` replaced. Assertions are on the WARNING TEXT, because that text is the entire
product of this guard — the leg returns 0 on every branch by design
(`knowledge/note/d86b84cb`, rule 1), so a return value could not tell the branches apart.
"""
from __future__ import annotations

import subprocess
import textwrap
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "browser-overflow-leg.sh"


def _run(tmp_path: Path, *, body: str, code: str) -> str:
    """Source the real leg with a scripted curl; return everything it printed."""
    driver = tmp_path / "driver.sh"
    driver.write_text(textwrap.dedent(f"""\
        set -uo pipefail
        BASE=http://stub
        TOKEN=stub
        # `warn` and `c` are supplied by e2e-smoke.sh; the leg only ever calls these.
        warn() {{ echo "WARN: $1"; echo "GLOSS: ${{2:-}}"; }}
        c() {{ shift; echo "$*"; }}
        # Answers the ONE request this guard makes. The status line is appended
        # ONLY when `-w` was asked for — real curl behaves that way, and a fake that
        # always appends it would make any mutation to a `-w`-less guard fail for the
        # wrong reason (measured: it did, on the populated-graph control).
        curl() {{
          local want_code=""
          for a in "$@"; do [ "$a" = "-w" ] && want_code=1; done
          printf '%s' '{body}'
          [ -n "$want_code" ] && printf '\\n%s' '{code}'
          return 0
        }}
        source {LEG}
        browser_overflow_leg "project-under-test"
    """))
    done = subprocess.run(  # noqa: S603
        ["bash", str(driver)], capture_output=True, text=True, timeout=60, check=False,
    )
    return done.stdout + done.stderr


def test_a_refused_request_blames_the_instrument(tmp_path: Path) -> None:
    """The case that motivated the file: nothing came back at all."""
    out = _run(tmp_path, body="", code="000")
    assert "could not READ the package graph" in out
    assert "never landed" in out
    # The load-bearing half: it must NOT say the project has no graph.
    assert "has no package graph" not in out


@pytest.mark.parametrize("code", ["401", "404", "500"])
def test_a_refusing_product_blames_the_instrument(tmp_path: Path, code: str) -> None:
    """A real HTTP refusal is still not evidence about the graph."""
    out = _run(tmp_path, body='{"detail":"nope"}', code=code)
    assert f"HTTP '{code}'" in out, out
    assert "has no package graph" not in out


def test_an_unreadable_body_blames_the_instrument(tmp_path: Path) -> None:
    """200 with a body this leg cannot parse says nothing about the subject either."""
    out = _run(tmp_path, body="<html>gateway</html>", code="200")
    assert "cannot read" in out
    assert "has no package graph" not in out


def test_an_empty_graph_blames_the_subject(tmp_path: Path) -> None:
    """The control, and the reason the guard exists at all.

    Without it every branch above could be satisfied by a guard that simply never
    accuses the project — which would be the same defect pointing the other way.
    """
    out = _run(tmp_path, body='{"nodes":[]}', code="200")
    assert "has no package graph" in out
    assert "zero package nodes" in out
    assert "could not READ" not in out


def test_a_populated_graph_passes_the_guard(tmp_path: Path) -> None:
    """Second control: with nodes present the guard must not warn at all.

    It goes on to the next gate (ui dependencies), which is where this run stops —
    what matters here is that NEITHER graph sentence was printed.
    """
    out = _run(tmp_path, body='{"nodes":[{"id":"a"},{"id":"b"}]}', code="200")
    assert "has no package graph" not in out
    assert "could not READ the package graph" not in out


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-v"]))
