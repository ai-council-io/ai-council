"""The review-range leg goes red on a review of the wrong change, each marker on its own (ADR-169).

Production, 2026-09-25: big-crm's PROJ-10387 was reviewed from the tip of a develop that had moved
93 commits after the branch was cut — 270 files for a branch of 24 — and, merged since by a merge
commit, it would have been reviewed as the diff of the base AFTER its merge. The leg asserts
what a review of a line COVERS, reading the commits it must start from off the fixture's own git
history, and this module drives it the way `test_the_orphan_stand_sweep_leg_sees_its_own_defect`
drives its leg: a real bash ``source`` of the real function, the fixture's history built by the
real `build_review_lines_repo`, and only the product replaced — by a stand-in that answers from
that same history, correctly or the way the product did before ADR-169.

The offline smoke fixture decides the leg OFF (`SMOKE_REVIEW_RANGE_LEG=0`): its lines project is
a listing with no git history behind it, and a leg that reads git would be asserting on nothing.

## The mutations, each asserted to redden exactly its marker

    before ADR-169         both lines measured from main's tip, no range recorded   both red
    unmerged from the tip  only a line NOT merged is measured from the tip          own-change-only
    merged as unmerged     a merged line measured like an unmerged one, no merge     merged-branch-…

Each asserts BOTH that its marker fails and that the neighbour passes: red from an adjacent
guard reads identically to red from the one under test.

## The outlives step needs a reviewer, and says so

Only a JUDGED file stores a verdict, so the step has something to find only when the merged
line's first review judged its file. The stand, 2026-09-30: no agent-job-worker polled, the
first review judged nothing and stored nothing, and the step blamed the overlay's rebuild —
whose own log line said `pruned=0/0`. Two scenarios hold the repair, each red on the leg as it
was: without a host worker (section 15d's answer) the step is SKIPPED by name, and a first review
that judged nothing is "not evaluated" with its reason — neither moves main.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import pytest
from ai_council_proto.ai_council.review.v1 import ReviewNotStarted
from ai_council_shared.agent_job_contract import AGENT_JOB_QUEUE
from api_gateway.routes.review import CoverageSchema, ReviewRunHandleSchema
from api_gateway.routes.review import _not_started as wire_not_started
from orchestrator_service.workflows.out_of_band import (
    OUT_OF_BAND_PICKUP_BUDGET,
    UNREACHED_ERROR_TYPE,
    unreached_reason,
)
from orchestrator_service.workflows.review_groups import UNREACHED_CONSEQUENCE
from review_service.domain.reconcile import decide_reuse
from review_service.domain.unit_identity import Fingerprint

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "review-range-leg.sh"
LINES = REPO / "scripts" / "internal" / "review-lines-fixture.sh"
FIXTURE = REPO / "scripts" / "internal" / "smoke-fixture"

_PROJECT = "p-lines"
_REPO = "repo-lines"
_MERGED = "smoke/merged-line"

#: The planner's own words (`reconcile.decide_reuse`), so the stand-in answers as the product
#: does and the leg's literal is checked against the producer below.
_NOTHING_STORED = decide_reuse(
    stored="", current=Fingerprint(value="x"), allow_reuse=True, stored_awaits_second_pass=False,
).reason
_INPUTS_MOVED = decide_reuse(
    stored="y", current=Fingerprint(value="x"), allow_reuse=True, stored_awaits_second_pass=False,
).reason
#: The refusal of a review of a line no pass has built, as the gateway spells it on the wire —
#: the value the leg branches on, read off the gateway's own mapping of the proto enum.
_LINE_NOT_ANALYSED = wire_not_started(ReviewNotStarted.LINE_NOT_ANALYSED)
#: The sentence beside it, as the stand answered the merged line on 2026-10-31. The leg branches
#: on `not_started` only, never on these words; it quotes them when it fails.
_ORDERED = (
    "this line has not been analysed yet: it has no overlay base on record, so Council does not "
    "know which two commits a review would compare. Nothing was reviewed and no watermark was "
    "written. Its analysis has been ordered: the next branch-overlay pass takes it first, and "
    "this same request reviews it once that lands. To have it sooner, sync the branches of "
    "this project."
)
#: The reason review-service records for a group no worker took — the orchestrator's own
#: sentence (`review_groups.unreached_group_reason`; the activity is named by a literal there).
#: The stand stored exactly this on 2026-09-30, `:ReviewState.failure_reasons` of three lines.
_UNREACHED = (
    f"{UNREACHED_ERROR_TYPE}: "
    f"{unreached_reason(AGENT_JOB_QUEUE, 'run_review_group', OUT_OF_BAND_PICKUP_BUDGET)}, "
    f"{UNREACHED_CONSEQUENCE}"
)


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True,  # noqa: S607
    ).stdout.strip()


@pytest.fixture(scope="module")
def history(tmp_path_factory: pytest.TempPathFactory) -> Path:
    repo = tmp_path_factory.mktemp("lines") / "repo"
    shutil.copytree(FIXTURE, repo)
    subprocess.run(  # noqa: S603
        ["bash", "-c", f'set -e; source "{LINES}"; build_review_lines_repo "{repo}"'],  # noqa: S607
        check=True, capture_output=True, text=True,
    )
    return repo


class _Product:
    """The review road as the leg meets it, answering from the fixture's history."""

    def __init__(self, repo: Path, mode: str, run_state: str = "COMPLETED") -> None:
        self.repo = repo
        self.mode = mode
        self.run_state = run_state
        #: How many reviews of each line were started — the second of the merged line is the
        #: one the outlives step judges. A refused dispatch started none.
        self.reviews: dict[str, int] = {}
        #: The commit of main each line's overlay was last built against. Section 16h reads on
        #: the active line, so a pass has built it; the merged line was pushed once and read on
        #: by nobody, so no pass builds it until a review asks (KR-19, KR-20).
        self.overlay_base: dict[str, str] = {
            "smoke/active-line": _git(repo, "merge-base", "main", "smoke/active-line"),
        }
        #: Lines a refused review ordered the analysis of; the next pass takes them.
        self.ordered: set[str] = set()

    def review(self, line: str) -> None:
        self.reviews[line] = self.reviews.get(line, 0) + 1

    def dispatch(self, line: str) -> dict[str, str]:
        """`POST …/review-branch` as the gateway answers it: a run, or — for a line no pass has
        built — the refusal that orders its analysis (`ReviewNotStarted.LINE_NOT_ANALYSED`)."""
        if not self.overlay_base.get(line):
            self.ordered.add(line)
            return {"run_id": "", "state": "FAILED", "not_started": _LINE_NOT_ANALYSED,
                    "unavailable_reason": _ORDERED}
        self.review(line)
        return {"run_id": f"run-{line}", "state": "RUNNING", "not_started": "",
                "unavailable_reason": ""}

    def sweep(self) -> dict[str, Any]:
        """The branch pass: it builds the lines a review ordered, and rebuilds against main's
        tip the lines a review read on — unless this product is one whose pass does not."""
        main = _git(self.repo, "rev-parse", "main")
        if self.mode != "order-not-kept":
            self.overlay_base |= dict.fromkeys(self.ordered, main)
        self.ordered.clear()
        if self.mode != "no-rebuild":
            self.overlay_base |= {line: main for line in self.reviews if line in self.overlay_base}
        return {"failed": False, "still_running": False, "overlays_rebuilt": 1}

    def rechecked(self, line: str, selected: int) -> dict[str, int]:
        """Why the files of a review were judged again, the way the planner says it. A product
        whose reviewer took nothing never stored anything, so every review names that."""
        if self.mode == "no-reason-recorded":
            return {}
        if self.reviews.get(line, 0) <= 1 or self.mode in (
            "rebuild-takes-the-review", "reviewer-took-nothing",
        ):
            return {_NOTHING_STORED: selected}
        return {_INPUTS_MOVED: selected}

    def judged(self, selected: int) -> dict[str, Any]:
        """What the run did with the files it selected. The reviewer that took nothing answers
        as the stand did with no agent-job-worker polling: `selected 1 · reused 0 · checked 0 ·
        failed 1`, the unreached sentence as the reason."""
        if self.mode == "reviewer-took-nothing":
            return {"reused": 0, "checked": 0, "failed": selected,
                    "reasons": {_UNREACHED: selected}}
        return {"reused": 0, "checked": selected, "failed": 0, "reasons": {}}

    def _merge_of(self, line: str) -> str:
        if subprocess.run(  # noqa: S603
            ["git", "-C", str(self.repo), "merge-base", "--is-ancestor", line, "main"],  # noqa: S607
            check=False, capture_output=True,
        ).returncode != 0:
            return ""
        first = _git(self.repo, "rev-list", "--first-parent", "--ancestry-path", f"{line}..main")
        return first.splitlines()[-1] if first else ""

    def coverage(self, line: str) -> dict[str, Any]:
        coverage = self._range(line)
        selected = coverage["selected"]
        return coverage | self.judged(selected) | {
            "rechecked_because": self.rechecked(line, selected),
        }

    def _range(self, line: str) -> dict[str, Any]:
        tip = _git(self.repo, "rev-parse", line)
        merge = self._merge_of(line)
        from_tip = self.mode == "before-adr-169" or (
            self.mode == "unmerged-from-the-tip" and not merge
        )
        if from_tip:
            files = _git(self.repo, "diff", "--name-only", "main", line).split()
            coverage: dict[str, Any] = {"selected": len(files), "reviewed_sha": tip}
            if self.mode == "unmerged-from-the-tip":
                coverage |= {"reviewed_from_sha": _git(self.repo, "rev-parse", "main"),
                             "merged_in_sha": ""}
            return coverage
        if merge and self.mode == "merged-as-unmerged":
            merge = ""
            start = _git(self.repo, "merge-base", "main", line)
        elif merge:
            start = _git(self.repo, "merge-base", f"{merge}^1", line)
        else:
            start = _git(self.repo, "merge-base", "main", line)
        files = _git(self.repo, "diff", "--name-only", start, line).split()
        return {"selected": len(files), "reviewed_sha": tip, "reviewed_from_sha": start,
                "merged_in_sha": merge}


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

        def _line(self, suffix: str) -> str:
            return unquote(self.path.split("/branches/", 1)[1].rsplit(suffix, 1)[0])

        def do_GET(self) -> None:
            if self.path.endswith(f"/projects/{_PROJECT}/branches"):
                self._send({"branches": [
                    {"repo_id": _REPO, "name": name,
                     "overlay": {"base_computed_from": product.overlay_base.get(name, "")}}
                    for name in ("main", "smoke/active-line", _MERGED)
                ]})
            elif "/review-runs/" in self.path:
                self._send({"state": product.run_state, "failure_reason": "the host worker died"})
            elif self.path.endswith("/review-state"):
                self._send({"coverage": product.coverage(self._line("/review-state")),
                            "findings": []})
            else:
                self.send_error(404)

        def do_POST(self) -> None:
            self.rfile.read(int(self.headers.get("content-length") or 0))
            if self.path.endswith("/branches/sync"):
                self._send(product.sweep())
                return
            self._send(product.dispatch(self._line("/review-branch")))

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def _run_leg(history: Path, mode: str, *, run_state: str = "COMPLETED",
             lines_project: str = _PROJECT, host_path: str | None = None) -> str:
    # A COPY per run: the outlives step commits to main, and a module-wide history moved by
    # one test would hand every later one a fixture other than the one it asserts about.
    with tempfile.TemporaryDirectory() as scratch:
        repo = Path(scratch) / "repo"
        shutil.copytree(history, repo, symlinks=True)
        return _run_leg_on(repo, mode, run_state=run_state, lines_project=lines_project,
                           host_path=host_path)


def _run_leg_on(history: Path, mode: str, *, run_state: str = "COMPLETED",
                lines_project: str = _PROJECT, host_path: str | None = None,
                host_job_status: str = "200") -> str:
    server, base = _serve(_Product(history, mode, run_state))
    try:
        # HOST_JOB_STATUS is section 15d's answer, set by the gate before this leg runs:
        # "200" is a host worker that answered.
        script = f'''
            set -uo pipefail
            PASS=0; FAIL=0; ERRORS=""
            c() {{ shift; echo "$*"; }}
            smoke_curl() {{ curl "$@"; }}
            BASE="{base}"
            HOST_JOB_STATUS="{host_job_status}"
            REVIEW_LINES_PROJECT_ID="{lines_project}"
            RV_PROJECT="{_PROJECT}"
            SMOKE_REVIEW_LINES_HOST_PATH="{history if host_path is None else host_path}"
            SMOKE_REVIEW_RANGE_POLL=0
            source "{LINES}"
            source "{LEG}"
            review_range_leg
            echo "TOTALS pass=$PASS fail=$FAIL"
        '''
        done = subprocess.run(  # noqa: S603
            ["bash", "-c", script], capture_output=True, text=True, timeout=120,  # noqa: S607
            check=False,
        )
    finally:
        server.shutdown()
    assert done.returncode == 0, f"the leg returned non-zero: {done.stderr[-2000:]}"
    return done.stdout


def test_a_review_of_the_lines_own_change_is_green(history: Path) -> None:
    out = _run_leg(history, "correct")

    assert "PASS  review-range[own-change-only]" in out, out
    assert "PASS  review-range[merged-branch-reviews-its-mr]" in out, out
    assert "PASS  review-range[merged-review-outlives-its-overlay]" in out, out
    assert "TOTALS pass=3 fail=0" in out


def test_the_product_before_adr_169_reddens_both(history: Path) -> None:
    out = _run_leg(history, "before-adr-169")

    assert "FAIL  review-range[own-change-only]" in out, out
    assert "FAIL  review-range[merged-branch-reviews-its-mr]" in out, out
    assert "selected 4 file(s)" in out, "the active line's red must name what it covered"


def test_a_line_measured_from_the_base_tip_reddens_only_its_own_marker(history: Path) -> None:
    out = _run_leg(history, "unmerged-from-the-tip")

    assert "FAIL  review-range[own-change-only]" in out, out
    assert "PASS  review-range[merged-branch-reviews-its-mr]" in out, out


def test_a_merged_line_reviewed_like_an_unmerged_one_reddens_only_its_marker(
    history: Path,
) -> None:
    out = _run_leg(history, "merged-as-unmerged")

    assert "PASS  review-range[own-change-only]" in out, out
    assert "FAIL  review-range[merged-branch-reviews-its-mr]" in out, out
    assert "as the merge that took it in" in out


def test_an_order_no_pass_takes_is_red_with_the_refusal(history: Path) -> None:
    """The merged line is no pass's until a review asks (KR-19, KR-20): the leg does what the
    refusal tells a person — runs the branch pass — and asks again. A pass that does not take
    the order leaves the second ask refused, and the red quotes that refusal."""
    out = _run_leg(history, "order-not-kept")

    assert "PASS  review-range[own-change-only]" in out, out
    assert (
        f"FAIL  review-range[merged-branch-reviews-its-mr] — no review started on {_MERGED} "
        "even after the branch pass its first ask ordered"
    ) in out, out
    assert _LINE_NOT_ANALYSED in out, "the red must name the refusal it read"


def test_a_run_that_did_not_complete_is_red_with_its_state(history: Path) -> None:
    out = _run_leg(history, "correct", run_state="FAILED")

    assert "FAIL  review-range[own-change-only]" in out, out
    assert "is FAILED, not COMPLETED" in out


@pytest.mark.parametrize(("lines_project", "host_path", "why"), [
    ("", None, "16h asked the smoke's own project"),
    (_PROJECT, "", "SMOKE_REVIEW_LINES_HOST_PATH is unset"),
])
def test_the_skips_are_declared_and_assert_nothing(
    history: Path, lines_project: str, host_path: str | None, why: str,
) -> None:
    out = _run_leg(history, "correct", lines_project=lines_project, host_path=host_path)

    skipped = (
        "SKIP  review-range[own-change-only], review-range[merged-branch-reviews-its-mr], "
        "review-range[merged-review-outlives-its-overlay]"
    )
    assert f"{skipped} — {why}" in out, out
    assert "TOTALS pass=0 fail=0" in out


# --- the outlives step (ADR-171) ------------------------------------------------------------


def test_a_rebuild_that_takes_the_review_reddens_only_its_marker(history: Path) -> None:
    """The product before ADR-171: the overlay's rebuild deletes the merged line's verdict, so
    the next review finds nothing stored — what the stand showed on PROJ-10387."""
    out = _run_leg(history, "rebuild-takes-the-review")

    assert "PASS  review-range[own-change-only]" in out, out
    assert "PASS  review-range[merged-branch-reviews-its-mr]" in out, out
    assert "FAIL  review-range[merged-review-outlives-its-overlay]" in out, out
    assert "the overlay's rebuild took it" in out


def test_a_pass_that_did_not_rebuild_the_overlay_evaluates_nothing(history: Path) -> None:
    """Without the rebuild a product that loses the review answers like one that keeps it —
    the step must say it judged nothing, never pass."""
    out = _run_leg(history, "no-rebuild")

    assert (
        "FAIL  review-range[merged-review-outlives-its-overlay] — not evaluated: "
        "the pass did not rebuild"
    ) in out, out


def test_a_first_review_that_records_no_reason_evaluates_nothing(history: Path) -> None:
    """The instrument's control: a product that stores no reasons would pass the step by
    naming none after the rebuild either."""
    out = _run_leg(history, "no-reason-recorded")

    assert (
        "FAIL  review-range[merged-review-outlives-its-overlay] — not evaluated: "
        "the first review"
    ) in out, out


def test_without_a_host_worker_the_step_is_skipped_by_name(
    history: Path, tmp_path: Path,
) -> None:
    """The stand, 2026-09-30: nobody took the merged line's review, so nothing was stored and
    the next review found nothing — which the step read as the rebuild taking the verdict. The
    condition is section 15d's answer, not this step's outcome; the range steps still run,
    because a run whose every unit failed records the range it measured."""
    repo = tmp_path / "repo"
    shutil.copytree(history, repo, symlinks=True)
    before = _git(repo, "rev-parse", "main")

    out = _run_leg_on(repo, "reviewer-took-nothing", host_job_status="503")

    assert "PASS  review-range[own-change-only]" in out, out
    assert "PASS  review-range[merged-branch-reviews-its-mr]" in out, out
    assert (
        "SKIP  review-range[merged-review-outlives-its-overlay] — section 15d found no host "
        "worker answering (HTTP 503)"
    ) in out, out
    assert "the overlay's rebuild took it" not in out, out
    assert "TOTALS pass=2 fail=0" in out, out
    assert _git(repo, "rev-parse", "main") == before, "a skipped step moved main"


def test_a_first_review_that_judged_nothing_evaluates_nothing(
    history: Path, tmp_path: Path,
) -> None:
    """15d found a worker and the merged line's review still judged nothing — a worker that
    stopped between the two sections, or a model that failed the unit. Nothing was stored, so
    there was nothing for the rebuild to take: the red names the first review and its reason,
    never the rebuild."""
    repo = tmp_path / "repo"
    shutil.copytree(history, repo, symlinks=True)
    before = _git(repo, "rev-parse", "main")

    out = _run_leg_on(repo, "reviewer-took-nothing", host_job_status="200")

    assert "PASS  review-range[merged-branch-reviews-its-mr]" in out, out
    assert (
        "FAIL  review-range[merged-review-outlives-its-overlay] — not evaluated: the first "
        f"review of {_MERGED} judged 0 of its 1 file(s)"
    ) in out, out
    assert _UNREACHED in out, "the red must say why nothing was judged"
    assert "the overlay's rebuild took it" not in out, out
    assert _git(repo, "rev-parse", "main") == before, "a step that evaluated nothing moved main"


def test_the_stand_in_answers_in_the_gateway_s_own_fields(history: Path) -> None:
    """Every key the stand-in's coverage carries is one the gateway's schema declares: a
    stand-in answering in keys the wire never carries would hold every scenario here green
    against a product that does not send them."""
    keys = {
        key
        for mode in ("correct", "reviewer-took-nothing")
        for key in _Product(history, mode).coverage(_MERGED)
    }

    assert keys <= set(CoverageSchema.model_fields), keys - set(CoverageSchema.model_fields)


def test_the_stand_in_refuses_in_the_gateway_s_own_fields(history: Path) -> None:
    """The refusal the leg branches on is the gateway's field with the gateway's value, and a
    refusal carries no run — the shape `ReviewRunHandleSchema` promises."""
    product = _Product(history, "correct")
    refused = product.dispatch(_MERGED)
    product.sweep()
    started = product.dispatch(_MERGED)

    assert set(refused) | set(started) <= set(ReviewRunHandleSchema.model_fields)
    assert refused["not_started"] == _LINE_NOT_ANALYSED != ""
    assert refused["run_id"] == "" and started["run_id"] != ""
    assert started["not_started"] == ""


def test_the_step_moves_the_main_it_was_given_and_no_other(history: Path) -> None:
    before = _git(history, "rev-parse", "main")

    out = _run_leg(history, "correct")

    assert "PASS  review-range[merged-review-outlives-its-overlay]" in out, out
    assert _git(history, "rev-parse", "main") == before, (
        "the module's history moved: the step must commit to the copy it was handed"
    )


def test_the_reason_the_step_reads_is_the_planner_s_own() -> None:
    """The leg's literal against the producer: a reworded reason would turn the step into a
    check that never finds the reason and so always passes."""
    literal = re.search(r'^RANGE_NOTHING_STORED="([^"]*)"$', LEG.read_text(), re.M)

    assert literal is not None
    assert literal.group(1) == _NOTHING_STORED
