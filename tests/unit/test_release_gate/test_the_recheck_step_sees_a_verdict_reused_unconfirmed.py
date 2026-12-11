"""Leg 16y's recheck step goes red on a product that reuses a verdict nobody confirmed (ADR-170).

The stand, PROJ-10387, 2026-09-27. The first review's second pass was refused by the model's weekly
limit, so its one finding was stored `not_performed`. The retry after the limit reset reused the
file, and the finding stayed unconfirmed (09:56). With the first half of ADR-170 in, the retry
judged the file again, the reviewer did not raise the finding — and it STILL stood (10:54), so
every later retry would have judged it again. The step asserts the promise those two answers
broke. This module drives the REAL step (`_review_reviewer_recheck`, sourced from the real leg)
against a stand-in product answering the way each of them did — the keys of every answer taken
from the live gateway — and a stand-in ``docker`` for the one write the step makes.

The offline smoke fixture decides the step OFF (`SMOKE_REVIEW_RECHECK=0`): there the leg runs
against a stand-in gateway on a host that HAS docker, and the step would write into the Neo4j of
whatever stack runs on this machine.

    the product after ADR-170        every marker PASS — both ways the model can go
    before ADR-170 (09:56)           names-the-reason and confirms-the-finding red
    no retirement (10:54)            confirms-the-finding and converges red
    the reason kept off the store    names-the-reason red
    a line that never settles        converges red
    the write stamped nothing        stamp-planted red, the rest not evaluated
    no docker / container / switch   declared SKIP — never PASS, never FAIL

Each red scenario asserts that its neighbours PASS: red from an adjacent guard reads the same as
red from the one under test.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from review_service.domain.reconcile import UNCONFIRMED_BY_SECOND_PASS

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "review-reviewer-leg.sh"

_PROJECT = "p-lines"
_REPO = "repo-lines"
_LINE = "smoke/active-line"
_FP = "a" * 64


def _coverage(*, reused: int = 0, rechecked: dict[str, int] | None = None) -> dict[str, Any]:
    """`CoverageSchema` as the live gateway answers it — one file, the line's one change."""
    return {
        "selected": 1, "reused": reused, "checked": 1 - reused, "failed": 0, "waived": 0,
        "verdict": "covered", "reasons": {}, "rate": 1.0, "rule_reach": None,
        "unmeasurable_reason": "", "reviewed_sha": "796ec23f", "reviewer_model": "claude-sonnet-5",
        "answered_by": {"claude-sonnet-5": 1}, "reviewed_from_sha": "b4d45975", "merged_in_sha": "",
        "rechecked_because": rechecked or {},
    }


def _finding(stamp: str) -> dict[str, Any]:
    return {
        "rule": "planted", "judgement": "The line carries the forbidden literal.",
        "places": [{"file_path": "inventory/pricing.py", "line": 4}],
        "not_on_a_line_because": "", "severity": "high", "category": "convention",
        "suggestion": "", "reasoning": "", "fingerprint": _FP, "second_pass": stamp,
        "title": "Planted literal", "excerpt": None, "dismissal": None, "comment_form": "",
    }


def _state(coverage: dict[str, Any], findings: list[dict[str, Any]]) -> dict[str, Any]:
    return {"coverage": coverage, "findings": findings, "unavailable_reason": "",
            "unmatched_dismissals": []}


_REASON = {UNCONFIRMED_BY_SECOND_PASS: 1}

#: (model calls the review made, the review state it left) — per review the step asks for.
_AFTER_ADR_170_RAISED = [
    (2, _state(_coverage(rechecked=_REASON), [_finding("performed")])),
    (0, _state(_coverage(reused=1), [_finding("performed")])),
]
_AFTER_ADR_170_RETIRED = [
    (1, _state(_coverage(rechecked=_REASON), [])),
    (0, _state(_coverage(reused=1), [])),
]
#: 09:56: the retry reused the file; the finding kept the stamp the refused pass left.
_BEFORE_ADR_170 = [(0, _state(_coverage(reused=1), [_finding("not_performed")]))] * 2
#: 10:54: judged again, not raised, and still standing — so the next retry judges it again.
_NO_RETIREMENT = [(1, _state(_coverage(rechecked=_REASON), [_finding("not_performed")]))] * 2
#: Before the reason reached the stored coverage: it crossed on the run's answer only.
_REASON_OFF_THE_STORE = [
    (2, _state(_coverage(), [_finding("performed")])),
    (0, _state(_coverage(reused=1), [_finding("performed")])),
]
_NEVER_SETTLES = [(2, _state(_coverage(rechecked=_REASON), [_finding("performed")]))] * 2


class _Product:
    """One line's reviews, answered run by run."""

    def __init__(self, after: list[tuple[int, dict[str, Any]]], run_state: str) -> None:
        self.after = after
        self.run_state = run_state
        self.runs = 0


def _serve(product: _Product) -> tuple[ThreadingHTTPServer, str]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - the base's name
            return

        def _send(self, body: object) -> None:
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            if "/review-runs/run-" in self.path:
                n = int(self.path.rsplit("run-", 1)[1])
                calls, _ = product.after[n - 1]
                self._send({"run_id": f"run-{n}", "state": product.run_state,
                            "failure_reason": "the host worker died" if product.run_state != "COMPLETED" else "",
                            "calls_done": calls, "calls_total": calls, "result": None})
            elif self.path.endswith("/review-state") and product.runs:
                self._send(product.after[product.runs - 1][1])
            else:
                self.send_error(404)

        def do_POST(self) -> None:
            self.rfile.read(int(self.headers.get("content-length") or 0))
            product.runs += 1
            self._send({"run_id": f"run-{product.runs}", "state": "RUNNING", "not_started": "",
                        "unavailable_reason": ""})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


_FAKE_DOCKER = """\
#!/usr/bin/env python3
import os, sys
args = sys.argv[1:]
if args[:1] == ["ps"]:
    print(os.environ.get("FAKE_NEO4J_CID", ""))
elif args[:1] == ["exec"]:
    with open(os.environ["FAKE_WRITES"], "a") as out:
        out.write(repr(args) + "\\n" + sys.stdin.read() + "\\n")
    if os.environ.get("FAKE_WRITE_REFUSED"):
        print("The client is unauthorized due to authentication failure.", file=sys.stderr)
        sys.exit(1)
    print("n")
    print(os.environ.get("FAKE_STAMPED", "1"))
else:
    sys.exit(2)
"""


def _run(
    tmp_path: Path, after: list[tuple[int, dict[str, Any]]], *, docker: bool = True,
    cid: str = "neo4j-cid", stamped: str = "1", refused: bool = False, switch: str | None = None,
    run_state: str = "COMPLETED",
) -> tuple[str, str]:
    """Source the real leg and run its recheck step; return what it printed and what it wrote."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    # The stand-in directory ALONE on PATH: this host has a real docker, and it must not answer.
    for tool in ("python3", "curl", "sleep", "dirname"):
        found = shutil.which(tool)
        assert found, tool
        (bin_dir / tool).symlink_to(found)
    if docker:
        fake = bin_dir / "docker"
        fake.write_text(_FAKE_DOCKER)
        fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    writes = tmp_path / "writes.log"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("FAKE_", "SMOKE_"))}
    env |= {"PATH": str(bin_dir), "FAKE_NEO4J_CID": cid, "FAKE_STAMPED": stamped,
            "FAKE_WRITES": str(writes), "SMOKE_REVIEWER_POLL": "0", "SMOKE_REVIEWER_BUDGET": "5"}
    if refused:
        env["FAKE_WRITE_REFUSED"] = "1"
    if switch is not None:
        env["SMOKE_REVIEW_RECHECK"] = switch
    server, base = _serve(_Product(after, run_state))
    try:
        script = f'''
            set -euo pipefail
            PASS=0; FAIL=0; ERRORS=""
            c() {{ shift; echo "$*"; }}
            smoke_curl() {{ curl "$@"; }}
            BASE="{base}"
            source "{LEG}"
            LINE_URL="$BASE/api/v1/projects/{_PROJECT}/repos/{_REPO}/branches/{_LINE}"
            _review_reviewer_recheck "{_PROJECT}" "$LINE_URL" "{_FP}"
            echo "TOTALS pass=$PASS fail=$FAIL"
        '''
        bash = shutil.which("bash")
        assert bash
        done = subprocess.run(  # noqa: S603
            [bash, "-c", script], env=env, capture_output=True, text=True, timeout=120, check=False,
        )
    finally:
        server.shutdown()
    assert done.returncode == 0, f"the step returned non-zero: {done.stderr[-2000:]}"
    return done.stdout, writes.read_text() if writes.exists() else ""


@pytest.mark.parametrize("after", [_AFTER_ADR_170_RAISED, _AFTER_ADR_170_RETIRED],
                         ids=["raised again", "taken off the line"])
def test_the_product_after_adr_170_is_green_whichever_way_the_model_goes(
    tmp_path: Path, after: list[tuple[int, dict[str, Any]]],
) -> None:
    out, _ = _run(tmp_path, after)

    for marker in ("recheck-stamp-planted", "recheck-names-the-reason",
                   "recheck-confirms-the-finding", "recheck-converges"):
        assert f"PASS  review-reviewer[{marker}]" in out, out
    assert "TOTALS pass=4 fail=0" in out
    assert "NOTE  the reviewer" in out, "which way it went is said, not left to be guessed"


def test_the_write_is_the_stamp_a_refused_pass_leaves_and_nothing_else(tmp_path: Path) -> None:
    _, writes = _run(tmp_path, _AFTER_ADR_170_RAISED)

    assert _FP in writes and f"{_PROJECT}::overlay/" in writes, "scoped by parameters, both passed"
    assert "SET f.second_pass = 'not_performed'" in writes
    assert "$fp" in writes and "$prefix" in writes, "the values travel as parameters, not as text"
    assert "DELETE" not in writes.upper()


def test_the_retry_before_adr_170_reddens_the_reason_and_the_confirmation(tmp_path: Path) -> None:
    out, _ = _run(tmp_path, _BEFORE_ADR_170)

    assert "FAIL  review-reviewer[recheck-names-the-reason]" in out, out
    assert "FAIL  review-reviewer[recheck-confirms-the-finding]" in out, out
    assert "1 finding(s) still not_performed" in out
    assert "PASS  review-reviewer[recheck-converges]" in out, "a product that never judges converges"


def test_a_retry_that_leaves_the_finding_standing_reddens_confirmation_and_convergence(
    tmp_path: Path,
) -> None:
    out, _ = _run(tmp_path, _NO_RETIREMENT)

    assert "PASS  review-reviewer[recheck-names-the-reason]" in out, out
    assert "FAIL  review-reviewer[recheck-confirms-the-finding]" in out, out
    assert "FAIL  review-reviewer[recheck-converges]" in out, out
    assert "made 1 model call(s)" in out


def test_a_reason_kept_off_the_stored_review_reddens_only_its_marker(tmp_path: Path) -> None:
    out, _ = _run(tmp_path, _REASON_OFF_THE_STORE)

    assert "FAIL  review-reviewer[recheck-names-the-reason]" in out, out
    assert "PASS  review-reviewer[recheck-confirms-the-finding]" in out, out
    assert "PASS  review-reviewer[recheck-converges]" in out, out


def test_a_line_that_never_settles_reddens_only_convergence(tmp_path: Path) -> None:
    out, _ = _run(tmp_path, _NEVER_SETTLES)

    assert "PASS  review-reviewer[recheck-names-the-reason]" in out, out
    assert "PASS  review-reviewer[recheck-confirms-the-finding]" in out, out
    assert "FAIL  review-reviewer[recheck-converges]" in out, out


def test_a_write_that_stamped_nothing_is_red_and_asserts_nothing_more(tmp_path: Path) -> None:
    out, _ = _run(tmp_path, _AFTER_ADR_170_RAISED, stamped="0")

    assert "FAIL  review-reviewer[recheck-stamp-planted]" in out, out
    assert "recheck-names-the-reason" not in out, "nothing was waiting, so nothing is asserted"
    assert "TOTALS pass=0 fail=1" in out


def test_a_refused_write_is_red_with_its_cause(tmp_path: Path) -> None:
    out, _ = _run(tmp_path, _AFTER_ADR_170_RAISED, refused=True)

    assert "FAIL  review-reviewer[recheck-stamp-planted]" in out, out
    assert "unauthorized" in out


def test_a_retry_that_did_not_complete_is_red_with_its_state(tmp_path: Path) -> None:
    out, _ = _run(tmp_path, _AFTER_ADR_170_RAISED, run_state="FAILED")

    assert "FAIL  review-reviewer[recheck-names-the-reason]" in out, out
    assert "is FAILED" in out and "the host worker died" in out


@pytest.mark.parametrize(("kwargs", "why"), [
    ({"docker": False}, "no docker on this host"),
    ({"cid": ""}, "no neo4j container of this stack"),
    ({"switch": "0"}, "(SMOKE_REVIEW_RECHECK=0)"),
], ids=["no docker", "no container", "switched off"])
def test_the_skips_are_declared_and_assert_nothing(
    tmp_path: Path, kwargs: dict[str, Any], why: str,
) -> None:
    out, writes = _run(tmp_path, _AFTER_ADR_170_RAISED, **kwargs)

    assert "SKIP  review-reviewer[recheck-…]" in out and why in out, out
    assert "TOTALS pass=0 fail=0" in out
    assert writes == ""


def test_the_leg_names_the_reason_the_product_stores() -> None:
    """One sentence, two places: the planner's constant and the leg's literal. Held equal here."""
    assert f'REVIEWER_UNCONFIRMED_REASON="{UNCONFIRMED_BY_SECOND_PASS}"' in LEG.read_text()
