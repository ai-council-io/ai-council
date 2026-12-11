"""The render report reaches the wire, and only for a render a reader actually received.

The file render (mcp-server's `hook_delivery.file_context` since HK-1.2; before it the hook's own
`format_context.py`) knows which entries it showed whole, quoted, named, or not at all, and brings
that account as a complete POST body. When this file was written, nothing asked for it: `context.sh`
never set the variable, so `_render_report` returned on its first
line on every invocation of the live hook, the four columns on `knowledge_access_daily` had no
producer at all, and every panel reading them showed four zeros — which is indistinguishable
from "every delivery was ignored" rather than "nobody reported".

That is the shape `a-capability-must-be-reachable-on-the-configuration-the-product-ships` calls
furniture: a counter whose only producer is unreachable reads zero forever, and zero looks like
health. This file wires the producer and pins the wiring.

## Why the report cannot simply be POSTed where it is written

`context.sh` is INJECTED — the agent waits for its output — and the two-mode rule
(`a-hook-is-either-injected-or-fire-and-forget-never-half-of-each`) forbids an awaited hook from
detaching work. So the renderer files the body and something else sends it.

## Why placement is not one line

The report is a claim about a READER, and where the rendered text went decides whether that
claim is true yet:

    printed inline           the reader has it now             -> outbox, send it
    queued whole             the reader gets it NEXT tool call -> park it, send on drain
    queued, drain never ran  the reader never got it           -> stays parked, unreported
    formatter failed         there was no render               -> no report at all
    render came out empty    there was nothing to show         -> no report at all

The third row is the point of the whole arrangement. `knowledge_delivered` is emitted by the
gateway as it BUILDS a response — of 1 429 delivery/render pairs measured 2026-09-08, 314 were
provably ghosts (21 %). A report promoted at render time would reproduce that defect one hop
further along, with better manners.

## What these tests do NOT establish

They stop at the outbox and the POST. Whether the client then EVICTED the text — it drops a hook
output near 10 000 characters, after the process has exited — is invisible from here and stated
in `_render_report`'s own docstring. `whole` and `quoted` remain an upper bound on what a reader
saw.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
import uuid
from pathlib import Path

import pytest

from tests.council_hooks_program import program
from tests.hook_invocation_gate import hook_isolation_env, hook_path
from tests.unit.test_hooks.context_program import run_context_hook
from tests.unit.test_hooks.render_sender import SENDER_SOURCE, sender_argv, sink_url
from tests.waiting import finished_lines, json_records, wait_for_value_blocking, wait_until_blocking

ROOT = Path(__file__).resolve().parents[3]
HOOKS = ROOT / "scripts/hooks/ai-council-conventions"

PROJECT = "a1000000-0000-4000-8000-000000000001"


@pytest.fixture
def session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A session directory under a PRIVATE state root the hooks compute for themselves.

    A random session id under the REAL root is not enough, and that was measured rather
    than argued: the render-report sender adopts every file in
    `<state root>/orphaned-render-outbox` with no age threshold and no ownership check,
    so a test session under the real root takes part in that adoption. The producer's own
    log caught it — `session=test-render-…` followed by `adopted 3 report(s)` — and the
    consequence is not noise: the stand-in `curl` exits 0, the sender deletes a report on
    `rc=0`, the finaliser removes the directory, and a delivery that really happened is
    gone.

    `AI_COUNCIL_STATE_ROOT` is the lever `_hook_state_root` already publishes, and its own
    comment gives this exact reason. Overriding it keeps the property the real root was
    chosen for — the hooks still COMPUTE the path themselves rather than being handed one
    — while removing the shared heap from their reach.
    """
    root = tmp_path / "state-root"
    monkeypatch.setenv("AI_COUNCIL_STATE_ROOT", str(root))
    directory = root / f"test-render-{uuid.uuid4()}"
    (directory / "seen").mkdir(parents=True, exist_ok=True)
    return directory


# ---------------------------------------------------------------------------
# The renderer's report, and where context.sh puts it
# ---------------------------------------------------------------------------


def _run_placement(session_dir: Path, *, message: str, failed: bool = False) -> str:
    """One Read through the context hook — on the program since HK-3.2 — in this session, against a
    render route that answers ``message`` with a report (or, ``failed``, an answer that is no
    render). The report the route hands back is filed by the hook, not written by this test.

    Whose session and which project the hook asked about are read off what the route RECEIVED: a
    hook that stops asking with its session or its project fails here, as it would on the real road.
    """
    report = {"session_id": session_dir.name, "event_type": "knowledge_rendered",
              "payload": {"project_id": PROJECT, "whole": "knowledge/note/a"}}
    answer = "{}" if failed else json.dumps({
        "text": message, "convention_keys": [], "knowledge_shown": [], "receipt": "", "report": report,
    })
    run = run_context_hook(session_dir.parents[1], answer, session_id=session_dir.name, project_id=PROJECT)
    asked = [a for a in run.asked if "hooks/file-context" in a]
    assert len(asked) == 1, f"the hook asked the render route {len(asked)} times"
    assert f"session_id={session_dir.name}" in asked[0], "the route was not told whose session this is"
    assert json.loads(run.bodies[-1])["project"] == PROJECT, "the route was not told which project"
    return run.said


def _queued(session_dir: Path) -> str:
    """The one item the hook parked for this reader."""
    [item] = [p.name for p in (session_dir / "pending-delivery").glob("context-*")]
    return item


def _outbox(session_dir: Path) -> list[Path]:
    return sorted((session_dir / "render-outbox").glob("*.json"))


def _parked(session_dir: Path) -> list[Path]:
    return sorted((session_dir / "render-parked").glob("*.json"))


def test_an_inline_render_files_its_report_for_sending(session: Path) -> None:
    """The common case: the text is on screen, so the account of it is true now.

    The session and project ids are read back out of the body because the stand-in copies
    whatever the hook exported. `_render_report` returns without writing when either is
    missing, so a hook that files the path and forgets the identity produces no report at all
    on the real path — a failure this assertion sees and a bare "a file exists" would not.
    """
    out = _run_placement(session, message="short context")

    assert out == "short context"
    filed = _outbox(session)
    assert len(filed) == 1, f"the inline render filed no report; parked={_parked(session)}"
    body = json.loads(filed[0].read_text(encoding="utf-8"))
    assert body["session_id"] == session.name and body["payload"]["project_id"] == PROJECT
    assert _parked(session) == [], "an inline render has nothing to wait for"


def test_a_queued_render_parks_its_report_until_the_delivery_drains(session: Path) -> None:
    """A render the reader has NOT received yet must not be reported as shown.

    This is the ghost defect the report exists to end, so reproducing it here would be the fix
    reproducing the bug. The parked name is keyed to the queue file it belongs to, which is
    what lets the drain promote exactly what it delivered.
    """
    _run_placement(session, message="X" * 20_000)

    assert _outbox(session) == [], "a queued render was reported before anyone read it"
    parked = _parked(session)
    assert len(parked) == 1, "the queued render filed no report at all"
    assert parked[0].name == f"{_queued(session)}.json", (
        f"the parked report is not named after its queue file: {parked[0].name}"
    )


def test_the_report_is_not_parked_where_it_would_be_delivered_as_text(session: Path) -> None:
    """The delivery hook hands every file in `pending-delivery/` over into the agent's prompt.

    A report parked there would be delivered as material — a JSON blob presented to the agent
    as project knowledge. The two directories are separate for that reason, and this asserts
    the separation rather than trusting the naming.
    """
    _run_placement(session, message="X" * 20_000)

    queued = sorted((session / "pending-delivery").iterdir())
    assert [p.name for p in queued if not p.name.startswith(".")] == [_queued(session)], (
        f"something other than the delivery is queued for the agent: {queued}"
    )
    assert "knowledge_rendered" not in queued[0].read_text(encoding="utf-8")


def test_a_render_that_failed_files_no_report(session: Path) -> None:
    """No render happened, so there is nothing to account for.

    The control that separates "the report follows the text" from "the report follows the
    call". A version filing on every invocation passes every test above.
    """
    _run_placement(session, message="", failed=True)

    assert _outbox(session) == [] and _parked(session) == []


def test_a_render_that_produced_nothing_files_no_report(session: Path) -> None:
    """An empty render is a file with no context, not a delivery that showed nothing.

    `_render_report` already refuses four empty tiers for this reason; this is the same refusal
    at the placement layer, where the renderer may still have written a body before the hook
    discovered the output was empty.
    """
    _run_placement(session, message="")

    assert _outbox(session) == [] and _parked(session) == []


# ---------------------------------------------------------------------------
# The drain, which is what makes a queued render true
# ---------------------------------------------------------------------------


def _run_drain(session_dir: Path) -> str:
    """One tool call through the delivery hook — on the program since HK-3.2 — as this session's main
    agent, with no network: no project resolves, so the queue alone goes out, as in a window that
    already holds the rulebook. The state root is the session's own (`session`), so the hook computes
    every path itself."""
    env = {
        "HOME": str(session_dir.parents[1]), "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        **hook_isolation_env(),
        "AI_COUNCIL_STATE_ROOT": str(session_dir.parent),
        "AI_COUNCIL_TOKEN": "tok", "AI_COUNCIL_URL": "http://127.0.0.1:1",
        "AI_COUNCIL_MCP_URL": "http://127.0.0.1:1/mcp", "AI_COUNCIL_RETRIES": "0",
        "AI_COUNCIL_TELEMETRY_ENABLED": "false",
    }
    payload = {
        "hook_event_name": "PreToolUse", "session_id": session_dir.name, "tool_name": "Read",
        "tool_use_id": "toolu_drainharness", "tool_input": {"file_path": str(session_dir / "x.py")},
    }
    done = subprocess.run(  # noqa: S603 — the program built from this tree
        [str(program()), "--agent", "claude-code", "deliver-to-agent"],
        input=json.dumps(payload), capture_output=True, text=True, env=env, cwd=str(session_dir),
        check=False, timeout=60,
    )
    assert done.returncode == 0, done.stderr[:400]
    return done.stdout


def test_the_drain_promises_the_report_of_what_it_handed_over(session: Path) -> None:
    """The drain NAMES the report it owes, and promotes nothing.

    This file used to assert the promotion happened here, at the print. It does not any more,
    and that is the change rather than a regression: the client carries ONE
    `permissionDecisionReason`, so on a call where `kb-gate.sh` also refuses this text never
    reaches the model — measured 2026-10-14, and the report went out as `whole` anyway. So the
    drain records what it must promise, the next call reads the reader's own transcript, and the
    promotion happens there (`test_a_refusal_is_owed_until_the_model_has_it.py`).

    Driven through the real hook, so the promise is tied to the same loop that empties the
    queue — a promise written anywhere else would drift from what was handed over.
    """
    _run_placement(session, message="X" * 20_000)
    assert _parked(session), "nothing was parked — the setup, not the assertion, failed"
    item = _queued(session)

    out = _run_drain(session)

    assert "permissionDecisionReason" in out, "the drain did not hand anything over"
    assert _outbox(session) == [], "the report was sent before anyone could know the text arrived"
    assert [p.name for p in _parked(session)] == [f"{item}.json"], (
        "the report left the parking before its text was confirmed"
    )
    owed = session / "owed-delivery" / "toolu_drainharness"
    assert (owed / "reports").read_text(encoding="utf-8").split() == [item], (
        "the drain did not name the report it owes, so nothing will ever promote it"
    )
    assert (owed / "items" / item).exists(), (
        "the queued text was dropped instead of being owed"
    )


def test_a_report_whose_delivery_never_drained_stays_unreported(session: Path) -> None:
    """The residual, kept as a residual.

    A render queued under one key and a drain that carried a different one must leave the first
    unreported — not counted as shown, and not deleted either, because the delivery is still
    sitting in the queue. Reporting it here is exactly the 21 % of ghosts the gateway's own
    event already produces.
    """
    _run_placement(session, message="X" * 20_000)
    unread = _queued(session)
    (session / "pending-delivery" / unread).unlink()
    (session / "pending-delivery" / "context-other").write_text("other", encoding="utf-8")

    _run_drain(session)

    assert _outbox(session) == [], "a render nobody received was reported as delivered"
    assert [p.name for p in _parked(session)] == [f"{unread}.json"]
    owed = session / "owed-delivery" / "toolu_drainharness"
    assert unread not in (owed / "reports").read_text(encoding="utf-8"), (
        "the drain promised a report whose text it never carried"
    )


# ---------------------------------------------------------------------------
# The wire
# ---------------------------------------------------------------------------


def _fake_curl(
    session_dir: Path,
    sink: Path,
    *,
    record_body: bool,
    refuse: str | None = None,
) -> dict[str, str]:
    """Install a stand-in `curl` on PATH, optionally one that REFUSES some bodies.

    `refuse` is a substring: a body carrying it exits 22, which is what `curl -sf` returns for
    an HTTP 4xx/5xx. That is the input the broken version cannot answer differently on — a
    sender that ignores curl's status deletes a refused report exactly as it deletes an
    accepted one, and the two are indistinguishable from every surface afterwards.
    """
    bin_dir = session_dir / "bin"
    bin_dir.mkdir(exist_ok=True)
    # `@file` is resolved, because real curl resolves it. A stand-in that only understood a
    # literal body would force the hook into interpolating JSON through `bash -c "…"`, whose
    # escaping failures are silent — the fake would be dictating the production shape rather
    # than standing in for the tool.
    refusal = (
        f"case \"$body\" in\n  *{refuse}*) exit 22 ;;\nesac\n" if refuse else ""
    )
    body = (
        "#!/bin/bash\n"
        # The person's context-delivery limits (ADR-149): a different endpoint, answered with
        # "no limits" and not recorded — the record is of report bodies.
        "case \"$*\" in *profile/context-delivery*) printf 200; exit 0 ;; esac\n"
        "body=''\n"
        "while [ $# -gt 0 ]; do\n"
        "  if [ \"$1\" = '-d' ]; then\n"
        "    case \"$2\" in\n"
        "      @*) body=\"$(cat \"${2#@}\")\" ;;\n"
        "      *)  body=\"$2\" ;;\n"
        "    esac\n"
        "  fi\n"
        "  shift\n"
        "done\n"
        f"printf '%s\\n' \"$body\" >> {str(sink)!r}\n"
        f"{refusal}"
        "exit 0\n"
    ) if record_body else (
        "#!/bin/bash\n"
        "case \"$*\" in *profile/context-delivery*) printf 200; exit 0 ;; esac\n"
        f"printf 'called\\n' >> {str(sink)!r}\nexit 0\n"
    )
    (bin_dir / "curl").write_text(body, encoding="utf-8")
    (bin_dir / "curl").chmod(0o755)
    env = dict(os.environ)
    env["PATH"] = f"{bin_dir}:{env['PATH']}"
    env["AI_COUNCIL_TOKEN"] = "t"
    # The sender is the hook program, which posts with its own client: the stand-in it meets is
    # a server recording what the stand-in `curl` recorded, refusing what it refused.
    env["AI_COUNCIL_URL"] = sink_url(sink, record_body=record_body, refuse=refuse)
    home = session_dir / "home"
    home.mkdir(exist_ok=True)
    return {**env, **hook_isolation_env(), "HOME": str(home)}


def _file_report(session_dir: Path, where: str, name: str, delivery_id: str) -> Path:
    """A complete POST body, the shape `_render_report` writes."""
    directory = session_dir / where
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{name}.json"
    path.write_text(
        json.dumps(
            {
                "session_id": session_dir.name,
                "event_type": "knowledge_rendered",
                "occurred_at_ms": 1_788_900_000_000,
                "payload": {
                    "project_id": PROJECT,
                    "delivery_id": delivery_id,
                    "whole": "knowledge/note/a",
                },
            },
        ),
        encoding="utf-8",
    )
    return path


def _run_sender(session_dir: Path, env: dict[str, str]) -> None:
    done = subprocess.run(  # noqa: S603
        sender_argv(),
        input=json.dumps({"session_id": session_dir.name, "hook_event_name": "Stop"}),
        capture_output=True, text=True, check=False, env=env,
    )
    assert done.returncode == 0, done.stderr[:400]


def _batches(session_dir: Path) -> list[Path]:
    return sorted(session_dir.glob("render-sending-*"))


def test_the_outbox_reaches_the_wire_and_is_emptied(session: Path) -> None:
    """End to end through the real hook, with `curl` replaced on PATH.

    The POST is detached (`setsid nohup … & disown`), which is what the two-mode rule requires
    of a hook nothing waits for — so the assertion polls rather than reading a return value.
    Without the poll this test would be asserting the hook's speed, not its behaviour.
    """
    outbox = session / "render-outbox"
    outbox.mkdir(parents=True, exist_ok=True)
    body = {"session_id": session.name, "event_type": "knowledge_rendered",
            "payload": {"project_id": PROJECT, "whole": "knowledge/note/a"}}
    (outbox / "context-abc123.json").write_text(json.dumps(body), encoding="utf-8")

    sent = session / "sent.txt"
    env = _fake_curl(session, sent, record_body=True)
    done = subprocess.run(  # noqa: S603
        sender_argv(),
        input=json.dumps({"session_id": session.name, "hook_event_name": "Stop"}),
        capture_output=True, text=True, check=False, env=env,
    )
    assert done.returncode == 0, done.stderr[:400]

    # A finished record, not the file: the stand-in's `>>` creates the file before it writes the
    # line, so a file that exists may still be empty.
    recorded = wait_for_value_blocking(
        lambda: finished_lines(sent), bool,
        "the detached POST to run — without it the outbox was left for a hook that does not send it",
    )
    # The recorded bodies are read as a COUNT first, and the raw text travels in the
    # message. This assertion used to be a bare `json.loads`, which fails as
    # `JSONDecodeError: Extra data` when the stand-in curl recorded more than one
    # call — a message that names the parser and says nothing about the subject.
    # Observed intermittently 2026-09-09/10 (roughly one full `tests/unit/test_hooks`
    # run in three) with a FIRST document of 3357 characters where the report this
    # test writes is ~150, and the cause could not be settled because the evidence
    # is a temp file the fixture removes. So the evidence now travels with the red.
    assert len(recorded) == 1, (
        f"the stand-in curl recorded {len(recorded)} calls with a body, not one — "
        "this test asserts about a single POST, so more than one means the hook made "
        f"a call this test does not know about. Recorded: {recorded!r}"
    )
    posted = json.loads(recorded[0])
    assert posted["event_type"] == "knowledge_rendered"
    assert posted["payload"]["whole"] == "knowledge/note/a", "the body was rebuilt, not forwarded"
    assert _outbox(session) == [], "the outbox was not emptied — the next Stop re-sends it"


def test_a_test_run_does_not_eat_a_live_session_report(session: Path, tmp_path: Path) -> None:
    """The suite must not consume reports that belong to another state root — the live one least of all.

    The render-report sender adopts EVERY file in the shared orphan heap
    (`<state root>/orphaned-render-outbox`) before reading its own outbox — no age
    threshold, no ownership check, unlike the two neighbouring paths which carry
    `RENDER_BATCH_STALE_MIN=10` and `RENDER_STRANDED_STALE_MIN=60`. A test session
    living under the real root therefore takes part in that adoption.

    What that costs is not a noisy test. The stand-in `curl` exits 0, the sender
    deletes a report on `rc=0`, and the fixture removes the directory: a delivery
    that really happened is gone, and it lands in the `unreported` bucket the panel
    labels "the only evidence of loss".

    Until 2026-09-22 this test proved it by planting a report in the REAL heap
    (`/tmp/.ai-council-state-<uid>/orphaned-render-outbox`) on every run and leaving it there
    for up to five seconds: a fake delivery of the REAL project, which any live session's Stop
    hook in that window would have adopted and posted to live telemetry as genuine. The heap it
    plants in now belongs to another PRIVATE root. That the hook computes its heap from its own
    root and names no default of its own is held by
    `test_every_hook_keeps_its_state_under_one_root.py`.

    The control plants the same report in the hook's OWN heap, where adoption must take it:
    without it, "the report survived" is also what a hook that adopts nothing would answer.
    """
    def heap_of(root: Path) -> Path:
        heap = hook_path("_hook_orphaned_render_outbox", env={"AI_COUNCIL_STATE_ROOT": str(root)})
        heap.mkdir(parents=True, exist_ok=True)
        return heap

    def report(whole: str) -> str:
        return json.dumps({"session_id": "some-other-session", "event_type": "knowledge_rendered",
                           "payload": {"project_id": PROJECT, "whole": whole}})

    theirs = heap_of(tmp_path / "another-sessions-root") / "context-a-session-owns-this.json"
    theirs.write_text(report("knowledge/note/theirs"), encoding="utf-8")
    ours = heap_of(session.parent) / "context-orphaned-under-our-root.json"
    ours.write_text(report("knowledge/note/ours"), encoding="utf-8")

    (session / "render-outbox").mkdir(parents=True, exist_ok=True)
    env = _fake_curl(session, session / "sent.txt", record_body=True)
    subprocess.run(  # noqa: S603
        sender_argv(),
        input=json.dumps({"session_id": session.name, "hook_event_name": "Stop"}),
        capture_output=True, text=True, check=False, env=env,
    )
    wait_until_blocking(
        lambda: not ours.exists(),
        "the control: the hook adopting the orphan in its OWN heap — without it this run never "
        "reached the adoption it is meant to bound",
    )
    assert theirs.exists(), (
        "a report under ANOTHER state root was consumed by this test run — the suite would be "
        "destroying the product's measurements, not merely reading them"
    )


def test_a_stop_with_an_empty_outbox_sends_nothing(session: Path) -> None:
    """The negative control: every turn ends, and most end with nothing to report.

    A hook that POSTs unconditionally would pass the test above and cost a request per turn for
    the rest of every session.
    """
    sent = session / "sent.txt"
    env = _fake_curl(session, sent, record_body=False)

    done = subprocess.run(  # noqa: S603
        sender_argv(),
        input=json.dumps({"session_id": session.name, "hook_event_name": "Stop"}),
        capture_output=True, text=True, check=False, env=env,
    )
    time.sleep(0.5)

    # Without this the test passes on an ABSENT hook: bash exits 127, nothing is posted, and
    # "nothing was sent" reads as restraint. The subject has to have run for its silence to
    # mean anything — `a-check-runs-on-an-input-where-the-broken-version-can-answer-wrongly`.
    assert done.returncode == 0, done.stderr[:400]
    assert not sent.exists(), "an empty outbox still cost a request"


def test_the_sender_is_registered_as_a_hook_that_nothing_waits_for() -> None:
    """A sender nobody installs is the same defect as a producer nobody calls.

    `test_hook_discipline.py` polices the SHAPE of every registered hook in the table of
    registrations; it says nothing about a hook that was never added to it. This is the
    registration itself, read from the table the installer writes (`hook-registrations.json`).
    """
    rows = json.loads((ROOT / "council-hooks/hook-registrations.json").read_text(encoding="utf-8"))["claude-code"]

    events = [row["event"] for row in rows if row["hook"] == "knowledge-render-report"]
    assert events, "the sender is not installed by anything"
    assert events == ["Stop"], f"the sender does not run at the end of a turn: {events}"


def test_a_report_the_server_refused_returns_to_the_outbox(session: Path) -> None:
    """A transport failure is not a render that did not happen.

    The sender's whole job is to move a report the renderer already established as true. When
    the server refuses it — a dead token, a restarting gateway, a refused connection — the
    report is still true, and the only honest outcome is to try again at the next Stop.

    Deleting it instead does not merely lose a telemetry row: those deliveries then land in the
    panel's `unreported` bucket, which is the bucket that means "a client was asked and said
    nothing". A lost POST and a silent client become the same number, and nothing anywhere
    counts the difference.

    Re-posting is safe without any new key, and that is not an assumption: the report carries
    `delivery_id`, and `rollup.fold_day` deduplicates on `(company_id, delivery_id)` when it
    recomputes the day — the earliest row wins. `occurred_at_ms` is stamped when the render
    happened, not when the POST is made, so a retry days later still folds into the day it
    belongs to.
    """
    _file_report(session, "render-outbox", "context-refused", "d-refused")
    sent = session / "sent.txt"
    env = _fake_curl(session, sent, record_body=True, refuse="d-refused")

    _run_sender(session, env)

    wait_until_blocking(
        lambda: bool(finished_lines(sent)),
        "the detached POST to run — without it this test cannot say anything about a refusal",
    )
    wait_until_blocking(lambda: _batches(session) == [], "the sender to release its claim")
    assert [p.name for p in _outbox(session)] == ["context-refused.json"], (
        "a report the server refused was destroyed — it is now indistinguishable from a "
        "client that never reported"
    )


def test_only_the_report_the_server_took_is_dropped(session: Path) -> None:
    """The batch is not all-or-nothing: each report is answered for on its own.

    The control that separates "delete only on success" from "keep everything whenever
    anything failed". A version that returns the whole batch on any failure passes the test
    above and re-posts an accepted report on every Stop for the rest of the session.
    """
    _file_report(session, "render-outbox", "context-taken", "d-taken")
    _file_report(session, "render-outbox", "context-refused", "d-refused")
    sent = session / "sent.txt"
    env = _fake_curl(session, sent, record_body=True, refuse="d-refused")

    _run_sender(session, env)

    wait_until_blocking(lambda: _batches(session) == [], "the sender to release its claim")
    assert [p.name for p in _outbox(session)] == ["context-refused.json"], (
        f"the wrong reports came back: {[p.name for p in _outbox(session)]}"
    )
    posted = [json.loads(line) for line in sent.read_text(encoding="utf-8").splitlines() if line]
    assert {b["payload"]["delivery_id"] for b in posted} == {"d-taken", "d-refused"}, (
        "the sender stopped at the first refusal instead of answering for every report"
    )


def test_a_batch_abandoned_by_its_sender_is_sent_on_a_later_stop(session: Path) -> None:
    """A claim nobody released is a report nobody will ever send.

    The outbox is claimed by an atomic rename, so a sender killed between the rename and the
    POST — the executor's process-group kill, a reboot, an `rm` of the token — takes its whole
    batch out of every future run's sight. Reclaiming it is what makes the claim a lease rather
    than a grave.
    """
    stale = session / "render-sending-999-1"
    stale.mkdir(parents=True)
    _file_report(session, stale.name, "context-stranded", "d-stranded")
    old = time.time() - 3600
    os.utime(stale, (old, old))

    sent = session / "sent.txt"
    env = _fake_curl(session, sent, record_body=True)
    _run_sender(session, env)

    body = wait_for_value_blocking(
        lambda: json_records(sent), bool, "the stranded report to be sent",
    )[0]
    assert body["payload"]["delivery_id"] == "d-stranded"
    wait_until_blocking(
        lambda: _batches(session) == [], "the reclaimed batch directory to be removed",
    )


def test_a_batch_a_live_sender_still_holds_is_left_alone(session: Path) -> None:
    """The negative control for the reclaim, and the reason it is keyed on age.

    Two Stops can overlap, and a reclaim that took every batch it found would post from under a
    running sender. The duplicate would be harmless — the reconcile deduplicates on
    `delivery_id` — but the sender would then delete a report the reclaimer had already moved,
    and the file it deletes is the outbox copy of a report nobody has answered for yet.

    A batch's mtime moves as its sender removes each answered report, so this is liveness, not
    a stopwatch on the claim.
    """
    fresh = session / "render-sending-111-2"
    fresh.mkdir(parents=True)
    _file_report(session, fresh.name, "context-inflight", "d-inflight")

    sent = session / "sent.txt"
    env = _fake_curl(session, sent, record_body=True)
    _run_sender(session, env)
    time.sleep(0.7)

    assert not sent.exists(), "a batch another sender is still working was posted from under it"
    assert (fresh / "context-inflight.json").exists(), "a live sender's batch was emptied"


def test_a_log_that_cannot_be_opened_does_not_stop_the_post(session: Path) -> None:
    """The sender's own diagnostic channel must not decide whether the work happens.

    A redirect that cannot be opened makes bash skip the command entirely and report status 1,
    so a `curl` whose stdout is appended to an unopenable path never runs — and the status the
    deletion is gated on becomes a statement about the LOG, not about the server. Reproduced
    directly, with a control:

        mkdir d; bash -c 'printf RAN >>d 2>&1'   -> rc=1, "Is a directory", nothing ran
        bash -c 'printf RAN >>d/ok 2>&1'         -> rc=0, file contains RAN

    A path can fail to open for reasons that have nothing to do with this session: another uid
    owning it, `/tmp` remounted read-only, a directory sitting where the file goes. The symptom
    would be the exact one this hook exists to end — deliveries filed as `unreported` while the
    reports sit on disk and no request was ever made.
    """
    _file_report(session, "render-outbox", "context-logged", "d-logged")
    (session / "render-report.log").mkdir(parents=True)

    sent = session / "sent.txt"
    env = _fake_curl(session, sent, record_body=True)
    _run_sender(session, env)

    wait_until_blocking(
        lambda: bool(finished_lines(sent)),
        "the POST despite an unopenable log — without it the report's fate depends on the log path",
    )
    wait_until_blocking(
        lambda: _outbox(session) == [] and _batches(session) == [],
        "the report to be sent and released — otherwise it recycles on every Stop",
    )


def test_the_senders_log_is_private_to_the_session(session: Path) -> None:
    """A fixed global path in `/tmp` is writable by whoever creates it first.

    Rule 4 of `per-session-hook-state-must-be-keyed-by-session-id-never-a-global-file` exists
    for this: on a shared machine another user's file is unwritable and breaks every hook
    silently. Under the session directory the log also dies with the session rather than
    growing for the life of the host — the class `knowledge/decision/81158f5474…` measured at
    122 MB.
    """
    body = SENDER_SOURCE.read_text(encoding="utf-8")

    assert "/tmp/ai-council-render-report-hook.log" not in body, (
        "the sender still logs to a fixed global path any uid can claim"
    )
    assert 'dir.join("render-report.log")' in body, (
        "the sender's log is not under the session's own directory"
    )


def test_a_report_whose_text_was_delivered_survives_a_failed_promotion(session: Path) -> None:
    """The drain must never destroy a report that has just become TRUE.

    The delivery hook promotes a parked report the moment its queued text reaches the agent.
    If that move fails — the outbox path taken by something else, a full disk — the report is
    the most valuable thing in the session: its render definitely happened and definitely
    reached a reader. Deleting it files that delivery under `unreported`, which asserts the
    opposite of what was observed.

    The input is an outbox path occupied by a FILE, so `mkdir -p` and `mv` both fail — the one
    state in which the two versions answer differently.
    """
    _run_placement(session, message="X" * 20_000)
    assert _parked(session), "nothing was parked — the setup, not the assertion, failed"
    item = _queued(session)
    (session / "render-outbox").write_text("not a directory", encoding="utf-8")

    _run_drain(session)

    assert (session / "render-parked" / f"{item}.json").exists(), (
        "a report whose text the reader already has was deleted because the move failed"
    )
