"""Smoke leg 16b (transcript half) must read a turn only once the turn is whole.

The gate answers the question card the moment the fake agent says it dropped its runner, and
reads the transcript right after — while agent-gateway is still writing the turn through one
ordered RecordPromptEvents stream. Measured on the local stand, 2026-09-23: 607 rows take
3.7-4.2 s to write (three smoke tasks left behind, ``chat_messages.created_at`` spans), and the
e2e run of that morning read 467 of them. The leg then warned "raise SMOKE_FILLER_ROWS" about a
fixture that emits 600 rows every time, and pagination went unverified on a run where nothing
was wrong with it. The same warning, at 288 rows, is on record from 2026-09-09.

The leg runs only inside the smoke's WORKSPACE section, where a real agent and a real
state-service answer it, so the offline stub fixture in
``test_the_smoke_fails_when_the_product_is_broken.py`` never reaches it. It is driven here the
way ``test_the_orphan_stand_sweep_leg_sees_its_own_defect.py`` drives its own: a real bash
``source`` of the real file, under the smoke's ``set -euo pipefail``, with only the transport
replaced — by a stub of the three transcript reads the leg makes (the tail window, paging back
by ``before_seq``, and the ``change_seq`` delta).

## The shapes the stub serves are the route's, not this file's idea of them

Every key the stub puts on the wire is checked against ``ChatMessagesResponse`` /
``ChatMessageOut`` — the gateway's ``response_model`` for ``GET /tasks/{id}/messages``. A stub
that invented a field would pass here and fail live.

## The cases, and what each reddens when the leg is broken

    whole from the first read     control — every assertion passes
    still being written           the wait removed: the first read lands mid-write and the leg
                                  warns "did not outgrow the opening window" instead of paging
    terminal never lands          FAIL transcript[first-turn-landed]; paging is not run on a
                                  turn that is missing its tail, and says so
    fits the window               the recovery brief is still judged — it used to share the
                                  pagination's early return and went unjudged on such runs
    resumed turn still writing    the answer's own turn is waited for too: read while it writes,
                                  the idle poll met its rows — "an idle delta poll returned 2
                                  rows (cursor 606 → 609)", the e2e run of 2026-10-15
    resumed terminal never lands  FAIL transcript[resumed-turn-landed]; the idle poll is not
                                  judged on a transcript still being written, and says so
    no resuming turn named        the idle poll is judged, with a warning that it may meet a
                                  turn mid-write
"""
from __future__ import annotations

import json
import subprocess
import textwrap
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest
from api_gateway.schemas.tasks import ChatMessageOut, ChatMessagesResponse

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "transcript-leg.sh"

_FIRST, _RESUMED = "prid-first", "prid-resumed"
_TASK = "task-under-test"
#: The route's opening window (``list_task_messages`` default limit).
_WINDOW = 500
#: A reveal count past any transcript here: "everything written so far is readable".
_ALL = 10**6

_AGENT_LOG = f"""\
[fake-agent] connected
[fake-agent] run_prompt brief: chars=0 resume=(fresh) carries_first_ask=no
[fake-agent] emitted 300 filler tool pairs (600 rows)
[fake-agent] emitted a superseding terminal (error → turn_complete)
[fake-agent] raised smoke-q-1 on {_FIRST}, then dropped the runner
[fake-agent] run_prompt brief: chars=812 resume=fake-session carries_first_ask=yes
[fake-agent] emitted a superseding terminal (error → turn_complete)
[fake-agent] raised smoke-q-1 on {_RESUMED}, then dropped the runner
"""


def _transcript(fillers: int) -> list[dict[str, Any]]:
    """Rows in the order state-service writes them; ``change_seq`` follows that order.

    Each turn's terminal was first written as an ``error`` and then superseded by a
    completion: the row is REWRITTEN and moved to the end, so its old ``seq`` stays vacant and
    its ``change_seq`` is the newest at that moment — exactly what the leg's in-place-edit
    assertion reads. The resuming turn writes after the person's answer, so its rows come
    last: what the idle poll meets when the leg reads before that turn is whole.
    """
    rows: list[dict[str, Any]] = []
    seq = 0

    def add(kind: str, prid: str) -> None:
        nonlocal seq
        seq += 1
        rows.append({"id": seq, "seq": seq, "change_seq": seq, "kind": kind,
                     "prompt_request_id": prid, "role": "assistant"})

    add("user_message", _FIRST)
    add("question_raised", _FIRST)
    for _ in range(fillers):
        add("tool_start", _FIRST)
        add("tool_result", _FIRST)
    seq += 1  # the vacated seq of the superseded error row
    add("turn_complete", _FIRST)
    add("question_answered", _FIRST)
    add("question_raised", _RESUMED)
    seq += 1
    add("turn_complete", _RESUMED)
    return rows


class _Api:
    """The three reads ``transcript-leg.sh`` makes, over a transcript that may still grow.

    ``reveal`` is how many rows each successive TAIL read can see — the write in progress. The
    last value holds from then on, and paging and delta reads see what the last tail read saw.
    ``hide_first_terminal`` keeps the first turn's terminal out of every read: the tail of a
    burst turn that never reached history. ``resumed_after_tail_reads`` keeps the resuming
    turn's rows out of every read until the leg has read the tail that many times — the turn
    the answer started, still being written while the leg reads; ``None`` keeps them out for
    good.
    """

    def __init__(self, rows: list[dict[str, Any]], reveal: list[int],
                 *, hide_first_terminal: bool = False,
                 resumed_after_tail_reads: int | None = 0) -> None:
        self._rows = rows
        self._reveal = reveal
        self._hide = hide_first_terminal
        self._resumed_after = resumed_after_tail_reads
        self._tail_reads = 0
        self._lock = threading.Lock()
        self._count = reveal[0]

    def _readable(self) -> list[dict[str, Any]]:
        rows = self._rows[:self._count]
        if self._hide:
            rows = [r for r in rows
                    if not (r["kind"] == "turn_complete" and r["prompt_request_id"] == _FIRST)]
        if self._resumed_after is None or self._tail_reads < self._resumed_after:
            rows = [r for r in rows if r["prompt_request_id"] != _RESUMED]
        return sorted(rows, key=lambda r: r["seq"])

    def answer(self, query: dict[str, list[str]]) -> dict[str, Any]:
        with self._lock:
            if "before_seq" not in query and "since_change_seq" not in query:
                step = min(self._tail_reads, len(self._reveal) - 1)
                self._count = self._reveal[step]
                rows = self._readable()
                self._tail_reads += 1
            else:
                rows = self._readable()
        latest = max((r["change_seq"] for r in rows), default=0)
        if "since_change_seq" in query:
            since = int(query["since_change_seq"][0])
            page = [r for r in rows if r["change_seq"] > since]
            older: list[dict[str, Any]] = page
        elif "before_seq" in query:
            before = int(query["before_seq"][0])
            limit = int(query.get("limit", [str(_WINDOW)])[0])
            older = [r for r in rows if r["seq"] < before]
            page = older[-limit:]
        else:
            older = rows
            page = rows[-_WINDOW:]
        return {
            "messages": page,
            "total_count": len(rows),
            "has_more_before": len(older) > len(page),
            "oldest_seq": page[0]["seq"] if page else 0,
            "latest_change_seq": latest,
        }


@pytest.fixture
def serve() -> Iterator[Callable[[_Api], str]]:
    servers: list[ThreadingHTTPServer] = []

    def start(api: _Api) -> str:
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 — http.server's own name
                url = urlparse(self.path)
                if url.path != f"/api/v1/tasks/{_TASK}/messages":
                    self.send_error(404)
                    return
                body = json.dumps(api.answer(parse_qs(url.query))).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 — the base's name
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return f"http://127.0.0.1:{server.server_address[1]}"

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def _run(tmp_path: Path, base: str, *, settle_s: int = 20, resumed: str = _RESUMED) -> str:
    """Source the real leg under the smoke's own shell options; return what it printed."""
    agent_log = tmp_path / "agent.log"
    agent_log.write_text(_AGENT_LOG)
    driver = tmp_path / "driver.sh"
    driver.write_text(textwrap.dedent(f"""\
        set -euo pipefail
        PASS=0; FAIL=0; ERRORS=""
        BASE={base}
        c() {{ shift; echo "$*"; }}
        warn() {{ echo "WARN  $1 — $2"; }}
        smoke_curl() {{ curl "$@"; }}
        export SMOKE_TRANSCRIPT_SETTLE_S={settle_s}
        source {LEG}
        transcript_assertions {_TASK} {agent_log} "{resumed}"
        echo "TOTALS pass=$PASS fail=$FAIL"
    """))
    proc = subprocess.run(  # noqa: S603 — fixed argv, no shell
        ["bash", str(driver)], cwd=str(REPO), capture_output=True, text=True,
        timeout=120, check=False,
    )
    return proc.stdout + proc.stderr + f"\nexit={proc.returncode}"


_READ_BACK = (
    "PASS  a truncated transcript says so",
    "PASS  paging back reconstructs the whole transcript",
    "PASS  an idle poll returns nothing and keeps its cursor",
    "PASS  a row rewritten in place is carried by the delta read",
)
_BRIEF = "PASS  a resumed turn carries a recovery brief"


def test_the_stub_serves_only_what_the_route_declares() -> None:
    """The fixture is checked against the producer's schema, not against this file's belief."""
    envelope = set(ChatMessagesResponse.model_fields)
    row = set(ChatMessageOut.model_fields)
    api = _Api(_transcript(fillers=3), [_ALL])
    for query in ({}, {"before_seq": ["5"], "limit": ["2"]}, {"since_change_seq": ["0"]}):
        answer = api.answer(query)
        assert set(answer) <= envelope, set(answer) - envelope
        for message in answer["messages"]:
            assert set(message) <= row, set(message) - row


class TestTheTranscriptIsReadWhole:
    def test_a_whole_transcript_passes_every_assertion(
        self, tmp_path: Path, serve: Callable[[_Api], str],
    ) -> None:
        """Control: red below means nothing unless green is reachable."""
        out = _run(tmp_path, serve(_Api(_transcript(fillers=300), [_ALL])))

        assert "PASS  transcript[first-turn-landed]" in out, out
        assert "PASS  transcript[resumed-turn-landed]" in out, out
        for line in (*_READ_BACK, _BRIEF):
            assert line in out, out
        assert "TOTALS pass=7 fail=0" in out, out
        assert "exit=0" in out, out

    def test_a_turn_still_being_written_is_waited_for(
        self, tmp_path: Path, serve: Callable[[_Api], str],
    ) -> None:
        """THE defect: the first reads land mid-write, as on 2026-09-23 (467 rows readable)."""
        out = _run(tmp_path, serve(_Api(_transcript(fillers=300), [467, 467, _ALL])))

        assert "PASS  transcript[first-turn-landed]" in out, out
        assert "did not outgrow the opening window" not in out, out
        for line in (*_READ_BACK, _BRIEF):
            assert line in out, out
        assert "TOTALS pass=7 fail=0" in out, out

    def test_a_terminal_that_never_lands_is_a_failure(
        self, tmp_path: Path, serve: Callable[[_Api], str],
    ) -> None:
        """The tail of a burst turn never reached history — ADR-043 promises it always does."""
        api = _Api(_transcript(fillers=300), [_ALL], hide_first_terminal=True)
        out = _run(tmp_path, serve(api), settle_s=2)

        assert "FAIL  transcript[first-turn-landed]" in out, out
        assert _FIRST in out, out  # the failure names the turn
        # Paging a turn that is missing its tail proves nothing, and the leg says so…
        assert "WARN  the transcript was not paged" in out, out
        assert "PASS  paging back" not in out, out
        # …while what does not depend on the transcript is still judged.
        assert _BRIEF in out, out
        assert "TOTALS pass=1 fail=1" in out, out
        assert "exit=0" in out, out  # a leg reports; it never ends the gate

    def test_the_brief_is_judged_when_the_window_is_not_outgrown(
        self, tmp_path: Path, serve: Callable[[_Api], str],
    ) -> None:
        """A fixture too small to page is a warning about pagination and about nothing else."""
        out = _run(tmp_path, serve(_Api(_transcript(fillers=20), [_ALL])))

        assert "PASS  transcript[first-turn-landed]" in out, out
        assert "did not outgrow the opening window" in out, out
        assert _BRIEF in out, out
        assert "TOTALS pass=3 fail=0" in out, out

    def test_the_turn_the_answer_started_is_waited_for_before_the_idle_poll(
        self, tmp_path: Path, serve: Callable[[_Api], str],
    ) -> None:
        """THE second defect: the first turn is whole, the turn the answer started is still being
        written, and an idle poll read now meets its rows — on 2026-10-15 "an idle delta poll
        returned 2 rows (cursor 606 → 609)", a red that said nothing about the product."""
        api = _Api(_transcript(fillers=300), [_ALL], resumed_after_tail_reads=2)
        out = _run(tmp_path, serve(api))

        assert "PASS  transcript[first-turn-landed]" in out, out
        assert "PASS  transcript[resumed-turn-landed]" in out, out
        assert "an idle delta poll returned" not in out, out
        for line in (*_READ_BACK, _BRIEF):
            assert line in out, out
        assert "TOTALS pass=7 fail=0" in out, out

    def test_a_resumed_turn_whose_terminal_never_lands_is_a_failure(
        self, tmp_path: Path, serve: Callable[[_Api], str],
    ) -> None:
        """ADR-043 promises the answer's turn a terminal row as much as the first; and an idle poll
        over a transcript still being written proves nothing, so it is not judged."""
        api = _Api(_transcript(fillers=300), [_ALL], resumed_after_tail_reads=None)
        out = _run(tmp_path, serve(api), settle_s=2)

        assert "FAIL  transcript[resumed-turn-landed]" in out, out
        assert _RESUMED in out, out  # the failure names the turn
        assert "WARN  the idle poll was not judged" in out, out
        assert "an idle poll returns nothing" not in out, out
        # The first turn is whole, so its pagination and its in-place edit are still judged.
        for line in (_READ_BACK[0], _READ_BACK[1], _READ_BACK[3], _BRIEF):
            assert line in out, out
        assert "TOTALS pass=5 fail=1" in out, out
        assert "exit=0" in out, out

    def test_with_no_resuming_turn_named_the_idle_poll_says_what_it_cannot_rule_out(
        self, tmp_path: Path, serve: Callable[[_Api], str],
    ) -> None:
        """The answer named no turn (that is its own FAIL upstream): nothing to wait for, so the
        idle poll is judged and the warning names what it may meet."""
        out = _run(tmp_path, serve(_Api(_transcript(fillers=300), [_ALL])), resumed="")

        assert "WARN  no resuming turn to wait for" in out, out
        assert "transcript[resumed-turn-landed]" not in out, out
        for line in (*_READ_BACK, _BRIEF):
            assert line in out, out
        assert "TOTALS pass=6 fail=0" in out, out
