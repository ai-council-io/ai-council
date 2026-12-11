"""The knowledge-search leg builds the subject its browser spec examines, and its red names the cause.

2026-10-25: leg 16g failed with "1 failed … a query the old substring filter could not answer returns
rows · 6 did not run", and nothing else. The spec had DISCOVERED its subject in `beforeAll` by asking
every project on the stand a list of expanding queries, and the stand had grown: the gate's own two
projects, four `smoke-review-lines-*` projects earlier runs left behind, a dozen more. Discovery ran
from 12:00:34 to 12:01:04 — the 30 s the hook shares with the test — and was cut off one project before
the first that would have answered. Playwright then reports the hook's timeout under the FIRST test's
title, and the leg printed the reporter's last six lines, which are progress lines: the cause,
`"beforeAll" hook timeout of 30000ms exceeded`, was printed above them and never reached the record.

So the leg now plants four entries in the project the gate analysed — titles chosen so the server's
own title filter answers them in a known way — hands them to the spec, and removes them afterwards.
Its cost is four writes and four deletes whatever the stand holds, and its verdict is about data the
gate built rather than whatever happens to be lying around. And a red carries the reporter's error
block, read out of the reporter's own output.

The titles are judged here by `graph_service.domain.query_expansion.expand_positions` — the function
the listing's filter is built from — not by a belief about it.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import re
import subprocess
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import pytest
from ai_council_shared.branch_vocabulary import BRANCH_STATUS_ACTIVE
from graph_service.domain import branches
from graph_service.domain.query_expansion import expand_positions
from graph_service.servicer import GraphServiceImpl

from tests.free_port import free_port

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "browser-knowledge-search-leg.sh"
PROJECT = "11111111-2222-4333-8444-555555555555"
#: Where the stand-in gateway puts the four entries the leg plants, in the order it plants them.
_PLANTED = [f"/api/v1/projects/{PROJECT}/knowledge/{PROJECT}::knowledge/note/planted{n}" for n in (1, 2, 3, 4)]

# The smoke's own helpers, stood in for the minimum the leg calls: `c <colour> <text>`, `warn`, and
# `smoke_curl` — which in the smoke is `curl` plus the Authorization header and a re-login on 401.
_HARNESS = r"""
set -uo pipefail
c() { shift; printf '%s\n' "$*"; }
warn() { printf 'WARN %s — %s\n' "$1" "${2:-}"; }
smoke_curl() { curl -s -H "$AUTH" "$@"; }
smoke_note_reclaim() {
  case "$2" in 2??|404) return 0 ;; esac
  warn "could not reclaim $1 (HTTP $2)" "remove it by hand so the next run starts clean"
}
AUTH="Authorization: Bearer t"
source "$LEG"
"""


def _bash(script: str, **env: str) -> str:
    done = subprocess.run(  # noqa: S603 — our own shell running our own leg
        ["bash", "-c", _HARNESS + script],  # noqa: S607
        capture_output=True, text=True, check=False, timeout=60,
        env={"PATH": "/usr/bin:/bin:/usr/local/bin", "LEG": str(LEG), **env},
    )
    assert done.returncode == 0, done.stderr[-2000:]
    return done.stdout


def _plan() -> dict:
    return json.loads(_bash("_ks_plan 4242"))


def _answers(title: str, query: str) -> bool:
    """The listing's filter: every position of the query is found in the title (AF-30)."""
    return all(any(term in title.lower() for term in position) for position in expand_positions(query))


def _touches(title: str, query: str) -> bool:
    """`partial_total`'s looser reading: at least one position is found in the title."""
    return any(any(term in title.lower() for term in position) for position in expand_positions(query))


class TestThePlantedTitlesAreAnsweredTheWayTheSpecAsserts:
    def test_the_term_reaches_a_title_the_typed_string_is_absent_from(self) -> None:
        plan = _plan()
        beyond, term = plan["titles"]["beyond"], plan["term"]
        assert term.lower() not in beyond.lower(), "the row must be one a substring filter cannot produce"
        assert _answers(beyond, term), f"the server's filter does not answer {term!r} with {beyond!r}"

    def test_the_vanishing_title_is_not_in_the_term_s_answer(self) -> None:
        plan = _plan()
        assert not _answers(plan["titles"]["vanishes"], plan["term"]), (
            "a row the answer keeps cannot vanish, and the spec waits for it to"
        )

    def test_the_explained_phrase_empties_the_page_and_still_touches_entries(self) -> None:
        plan = _plan()
        phrase, titles = plan["explained"], plan["titles"]
        assert len(phrase.split()) > 1, "only a multi-word query has a looser reading to report"
        assert not any(_answers(t, phrase) for t in titles.values()), "no planted title may answer it whole"
        for word in phrase.split():
            touched = [k for k, t in titles.items() if _touches(t, word)]
            assert touched, f"no planted title carries {word!r}, so partial_total would read 0"

    def test_the_titles_stay_out_of_the_other_legs_queries(self) -> None:
        """The worktree leg asks `name_match=smoke` with `limit=1` on the same project."""
        for title in _plan()["titles"].values():
            assert "smoke" not in title.lower(), f"{title!r} would answer the worktree leg's query"

    def test_each_title_is_found_by_its_own_text_alone(self) -> None:
        """The spec finds rows with `getByText(title, { exact: false })` — a substring of the page."""
        titles = list(_plan()["titles"].values())
        for title in titles:
            assert [t for t in titles if title in t] == [title], f"{title!r} is inside another title"

    def test_two_runs_plant_different_titles(self) -> None:
        assert json.loads(_bash("_ks_plan 1"))["titles"] != json.loads(_bash("_ks_plan 2"))["titles"]


@dataclass
class _Api:
    """A stand-in for the gateway's knowledge write routes, recording what the leg asked."""

    refuse_post: int = 0
    seen: list[tuple[str, str, dict]] = field(default_factory=list)
    posts: int = 0


@pytest.fixture
def api() -> Iterator[tuple[_Api, int]]:
    state = _Api()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002 — BaseHTTPRequestHandler's contract
            return

        def _answer(self, code: int, body: dict) -> None:
            raw = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self) -> None:  # noqa: N802 — the stdlib's name
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            state.seen.append(("POST", unquote(urlparse(self.path).path), body))
            state.posts += 1
            if state.posts == state.refuse_post:
                self._answer(503, {"detail": "graph-service is unavailable"})
                return
            self._answer(201, {"fqn": f"{PROJECT}::knowledge/note/planted{state.posts}"})

        def do_DELETE(self) -> None:  # noqa: N802 — the stdlib's name
            state.seen.append(("DELETE", unquote(urlparse(self.path).path), {}))
            self._answer(200, {"deleted": True})

        def do_GET(self) -> None:  # noqa: N802 — the stdlib's name; the fake browser's knock
            state.seen.append(("GET", unquote(urlparse(self.path).path), {}))
            self._answer(200, {})

    port = free_port()
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield state, port
    finally:
        server.shutdown()
        server.server_close()


_PLANT_AND_REMOVE = """
_ks_plant_subject "$PROJECT"
printf 'SUBJECT=%s\\n' "$KS_SUBJECT"
printf 'WHY=%s\\n' "$KS_PLANT_WHY"
_ks_remove_subject "$PROJECT"
"""


def _lines(out: str, prefix: str) -> str:
    return next((line[len(prefix):] for line in out.splitlines() if line.startswith(prefix)), "")


class TestPlantingAndRemoving:
    def test_four_entries_are_written_and_handed_to_the_spec(self, api: tuple[_Api, int]) -> None:
        state, port = api
        out = _bash(_PLANT_AND_REMOVE, BASE=f"http://127.0.0.1:{port}", PROJECT=PROJECT, KS_RUN_TAG="7")
        posts = [(path, body) for method, path, body in state.seen if method == "POST"]
        assert [p for p, _ in posts] == [f"/api/v1/projects/{PROJECT}/knowledge"] * 4
        plan = json.loads(_bash("_ks_plan 7"))
        assert [b["title"] for _, b in posts] == list(plan["titles"].values())

        subject = json.loads(_lines(out, "SUBJECT="))
        beyond_fqn = f"{PROJECT}::knowledge/note/planted1"
        assert subject == {
            "projectId": PROJECT,
            "term": plan["term"],
            "beyondSubstring": plan["titles"]["beyond"],
            "entryFqn": beyond_fqn,
            "entryTitle": plan["titles"]["beyond"],
            "vanishes": plan["titles"]["vanishes"],
            "explained": plan["explained"],
        }

    def test_every_planted_entry_is_removed(self, api: tuple[_Api, int]) -> None:
        state, port = api
        _bash(_PLANT_AND_REMOVE, BASE=f"http://127.0.0.1:{port}", PROJECT=PROJECT)
        deleted = [path for method, path, _ in state.seen if method == "DELETE"]
        assert deleted == _PLANTED

    def test_a_refused_write_plants_nothing_names_why_and_leaves_nothing_behind(
        self, api: tuple[_Api, int],
    ) -> None:
        """Planting alone, no removal after it: on a refusal the leg returns, so the plant cleans up."""
        state, port = api
        state.refuse_post = 3
        out = _bash(
            '_ks_plant_subject "$PROJECT"\nprintf \'SUBJECT=%s\\nWHY=%s\\n\' "$KS_SUBJECT" "$KS_PLANT_WHY"\n',
            BASE=f"http://127.0.0.1:{port}", PROJECT=PROJECT,
        )
        assert _lines(out, "SUBJECT=") == "", "a half-planted subject must not reach the spec"
        assert "503" in _lines(out, "WHY=") and "graph-service is unavailable" in _lines(out, "WHY=")
        deleted = [path for method, path, _ in state.seen if method == "DELETE"]
        assert deleted == _PLANTED[:2]

    def test_a_delete_that_fails_is_named(self) -> None:
        """No server: every DELETE fails, and each planted address is named for removal by hand."""
        out = _bash(
            'KS_PLANTED=("$PROJECT::knowledge/note/a" "$PROJECT::knowledge/note/b")\n_ks_remove_subject "$PROJECT"\n',
            BASE=f"http://127.0.0.1:{free_port()}", PROJECT=PROJECT,
        )
        assert out.count("WARN could not reclaim") == 2, out
        assert f"{PROJECT}::knowledge/note/a" in out and f"{PROJECT}::knowledge/note/b" in out


# Line-reporter output recorded 2026-10-25 against the stand, with the cursor escapes and colours
# Playwright writes even into a file; only the checkout's path is replaced by `<repo>`.
# - hook_timeout.txt: the failure the gate saw, reproduced with `--timeout=5000`;
# - assertion_failed.txt: the leg with its term swapped for one no title answers;
# - all_passed.txt: the leg as it is, 7 passed.
_REPORTS = Path(__file__).resolve().parent / "playwright_line_reports"


def _cause(report: str) -> str:
    return _bash('_ks_failure_cause "$REPORT"', REPORT=str(_REPORTS / report)).strip()


class TestTheFailureRecordCarriesTheCause:
    def test_a_hook_timeout_is_named(self) -> None:
        assert _cause("hook_timeout.txt") == '"beforeAll" hook timeout of 5000ms exceeded.'

    def test_a_failed_assertion_is_named_with_what_it_looked_for(self) -> None:
        assert _cause("assertion_failed.txt") == (
            "Error: expect(locator).toBeVisible() failed | "
            "Locator: getByText('Knowledge search probe 2871690-1792933221: the config loader reads the "
            "environment first') | Expected: visible | Timeout: 5000ms"
        )

    def test_a_clean_run_has_no_cause(self) -> None:
        assert "7 passed" in (_REPORTS / "all_passed.txt").read_text(encoding="utf-8")
        assert _cause("all_passed.txt") == ""

    def test_a_failed_control_is_named_in_its_own_words(self) -> None:
        """picker_unbounded.txt: the branch control against a picker with its width bound removed."""
        assert _cause("picker_unbounded.txt") == (
            "Error: the picker must not take its width from a branch name: unbounded the same options "
            "render 2604px wide in a 1600px window | expect(received).toBeLessThan(expected) | "
            "Expected: < 800 | Received:   2604"
        )

    def test_a_long_report_does_not_end_the_smoke(self, tmp_path: Path) -> None:
        """Under `pipefail`, a reader that stops early breaks `sed`'s pipe and fails the assignment."""
        report = tmp_path / "long.txt"
        failure = (_REPORTS / "assertion_failed.txt").read_text(encoding="utf-8")
        report.write_text(failure + "    noise after the error block\n" * 100_000, encoding="utf-8")
        out = _bash('set -e\ncause="$(_ks_failure_cause "$REPORT")"\necho "REACHED $cause"\n', REPORT=str(report))
        assert out.startswith("REACHED Error: expect(locator).toBeVisible() failed"), out[:300]


# The leg as the smoke runs it: `set -euo pipefail`, the real leg file, a stand-in for the gateway
# (the `api` fixture) and one for Playwright, which records the subject it was handed, knocks on
# the API so its turn shows in the order of requests, and prints a recorded report.
_FAKE_PLAYWRIGHT = """#!/usr/bin/env bash
printf '%s' "${KNOWLEDGE_SEARCH_SUBJECT:-}" > "$FAKE_PW_SUBJECT"
curl -s -o /dev/null "$SMOKE_API_BASE/playwright-ran"
cat "$FAKE_PW_REPORT"
exit "$FAKE_PW_EXIT"
"""

_RUN_THE_LEG = """
set -e
PASS=0; FAIL=0; WARN=0; ERRORS=""
SMOKE_ADMIN_EMAIL=admin; SMOKE_ADMIN_PASSWORD=pw
playwright_has_browser() { return 0; }
browser_knowledge_search_leg "$LEG_PROJECT"
printf 'COUNTS=%s/%s\\n' "$PASS" "$FAIL"
printf 'RECORD=%b\\n' "$ERRORS"
"""


@pytest.fixture
def leg_tree(tmp_path: Path) -> Path:
    """A checkout the leg finds its `ui/` in: the real leg files, and a Playwright that is ours."""
    internal = tmp_path / "scripts" / "internal"
    internal.mkdir(parents=True)
    for name in ("browser-knowledge-search-leg.sh", "playwright-browser.sh"):
        (internal / name).write_bytes((LEG.parent / name).read_bytes())
    fake = tmp_path / "ui" / "node_modules" / ".bin" / "playwright"
    fake.parent.mkdir(parents=True)
    fake.write_text(_FAKE_PLAYWRIGHT, encoding="utf-8")
    fake.chmod(0o755)
    return tmp_path


def _run_leg(tree: Path, port: int, report: str, exit_code: int, project: str = PROJECT) -> str:
    return _bash(
        _RUN_THE_LEG,
        LEG=str(tree / "scripts" / "internal" / "browser-knowledge-search-leg.sh"),
        BASE=f"http://127.0.0.1:{port}", LEG_PROJECT=project, KS_RUN_TAG="9",
        FAKE_PW_SUBJECT=str(tree / "subject.json"), FAKE_PW_REPORT=str(_REPORTS / report),
        FAKE_PW_EXIT=str(exit_code),
    )



class TestTheLegAsTheSmokeRunsIt:
    def test_a_green_run_hands_the_spec_its_subject_and_removes_it_after(
        self, api: tuple[_Api, int], leg_tree: Path,
    ) -> None:
        state, port = api
        out = _run_leg(leg_tree, port, "all_passed.txt", 0)
        assert _lines(out, "COUNTS=") == "1/0", out
        assert [(m, p) for m, p, _ in state.seen] == (
            [("POST", f"/api/v1/projects/{PROJECT}/knowledge")] * 4
            + [("GET", "/api/v1/playwright-ran")]
            + [("DELETE", path) for path in _PLANTED]
        ), "the entries must exist while the browser runs, and only then"
        handed = json.loads((leg_tree / "subject.json").read_text(encoding="utf-8"))
        plan = json.loads(_bash("_ks_plan 9"))
        assert handed["projectId"] == PROJECT and handed["term"] == plan["term"]
        assert handed["entryFqn"] == f"{PROJECT}::knowledge/note/planted1"

    def test_a_red_run_carries_its_cause_into_the_record_and_still_removes_the_subject(
        self, api: tuple[_Api, int], leg_tree: Path,
    ) -> None:
        state, port = api
        out = _run_leg(leg_tree, port, "assertion_failed.txt", 1)
        assert _lines(out, "COUNTS=") == "0/1", out
        cause = "Error: expect(locator).toBeVisible() failed | Locator: getByText("
        assert f"cause: {cause}" in out
        record = out[out.index("RECORD="):]
        assert f"a query the old substring filter could not answer returns rows — {cause}" in record, record
        assert [p for m, p, _ in state.seen if m == "DELETE"] == _PLANTED

    def test_a_subject_that_could_not_be_planted_opens_no_browser(
        self, api: tuple[_Api, int], leg_tree: Path,
    ) -> None:
        state, port = api
        state.refuse_post = 3
        out = _run_leg(leg_tree, port, "all_passed.txt", 0)
        assert _lines(out, "COUNTS=") == "0/0", out
        assert "WARN could not plant the knowledge-search subject" in out and "UNVERIFIED" in out
        assert "graph-service is unavailable" in out
        assert [(m, p) for m, p, _ in state.seen] == (
            [("POST", f"/api/v1/projects/{PROJECT}/knowledge")] * 3 + [("DELETE", path) for path in _PLANTED[:2]]
        ), "the two entries written before the refusal are removed, and no browser is opened"
        assert not (leg_tree / "subject.json").exists()

    def test_no_analysed_project_is_a_declared_skip(self, api: tuple[_Api, int], leg_tree: Path) -> None:
        state, port = api
        out = _run_leg(leg_tree, port, "all_passed.txt", 0, project="")
        assert "SKIP  browser knowledge-search leg (no analysed project" in out
        assert state.seen == []


class TestTheBranchListTheControlHandsThePageIsTheServers:
    """The picker control fulfils `/branches` itself; what it hands over is what the server emits."""

    SPEC = REPO / "ui" / "e2e" / "knowledge-search.spec.ts"

    def test_the_rows_carry_the_server_s_keys_and_its_word_for_a_live_branch(self) -> None:
        handed = re.search(r"map\(\(name\) => \(\{ name, status: '(\w+)' \}\)\)", self.SPEC.read_text(encoding="utf-8"))
        assert handed, "the control no longer builds its rows as `{ name, status }` — re-derive this test"

        class OneBranch:
            async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401, ARG002
                return [{"name": "main", "status": None}]

        listed = asyncio.run(branches.list_project_branches(OneBranch(), PROJECT))
        assert {"name", "status"} <= listed[0].keys()
        assert handed.group(1) == listed[0]["status"] == BRANCH_STATUS_ACTIVE

    def test_the_listing_asks_the_graph_for_both(self) -> None:
        """What a fake store cannot show: the projection the listing is read through."""
        assert "b.name AS name" in branches.LIST_BRANCHES and "b.status AS status" in branches.LIST_BRANCHES

    def test_the_page_reads_the_rows_under_branches(self) -> None:
        servicer = inspect.getsource(GraphServiceImpl.get_branches)
        assert '"branches": await branches.list_project_branches(' in servicer
