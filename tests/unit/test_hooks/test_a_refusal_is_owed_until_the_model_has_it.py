"""A hook's refusal is DELIVERED when the model received it — not when the hook printed it.

Two AI Council hooks refuse on `PreToolUse`, in parallel, on the same tool call: the gate,
`council-hooks kb-gate` (the knowledge base was not consulted), and the delivery hook,
`council-hooks deliver-to-agent` (here is the queue, here is the rulebook). The client carries ONE
`permissionDecisionReason` to the model, so on a call where both refuse, one hook's text never
arrives — and both hooks used to book their own text as delivered.

Measured 2026-10-14 in a fresh keycloak session (`aa96bd24-0212-441b-8012-7076d03127d8`,
`knowledge/note/b59b3d29b7a44d5f80e3cccdb5c4019f`): on the call where the queue was drained the
gate's text arrived, the queue's 11 274 characters did not, the queue file was deleted, the
operator was told `delivered 1 deferred item(s) to the agent`, the render report went out as
`whole`, and the gate counted a refusal the model never saw. The agent wrote to its user that
the promised block never came.

The witness this needs already exists and ADR-175 already uses it for the rulebook: the client
records a refusal as a `tool_result` with `is_error`, whose text opens with
`PreToolUse:<Tool> hook error: ` and the refusing hook's own first sentence. What is new here is
the JOIN — the PreToolUse payload carries `tool_use_id` (measured on every live payload), so a
hook can ask about the ONE call it refused instead of about the window.

## The three verdicts, and why there is no fourth

    a tool_result for my tool_use_id, carrying my phrase        ARRIVED  -> commit
    a tool_result for my tool_use_id, carrying something else   LOST     -> put it back
    no tool_result for my tool_use_id yet                       UNKNOWN  -> hold

`UNKNOWN` is not decoration. Measured over 25 live transcripts, 1 648 PreToolUse refusals: the
gap between the client recording a refusal and issuing the next tool call has a median of
3.586 s and a MINIMUM of 0.020 s, and 2 tool calls of ~24 000 never got a result row at all. So
a hook can look before the record exists, and a call can have no verdict for ever. Holding is
right for the first and would strand the text for the second, which is why the hold is bounded
and ends in a re-delivery: a repeat costs tokens, a loss costs the material.

## What these tests do NOT establish

They do not establish WHICH hook the client keeps when two refuse — that is the client's choice
and this mechanism deliberately does not predict it. They drive both completion orders by
writing the transcript the client would have written, which is the only part a test can own.

## Two tests that guard a loss the others would miss

A session grepping for the refusal's own wording produces a SUCCESSFUL result whose first line
carries the phrase, so the witness must require `is_error`; and the delivery hook's refusal carries
knowledge that QUOTES the gate's phrase — the entry about this very defect does — so a witness
reading the whole body would have the gate book a call that carried the other hook's text: only the
first line of the refusal's own text counts.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest

from tests.council_hooks_program import program_beside
from tests.hook_invocation_gate import hook_isolation_env
from tests.unit.test_hooks.program_place import owed_dir, place

REPO = Path(__file__).resolve().parents[3]
HOOKS = REPO / "scripts" / "hooks" / "ai-council-conventions"

#: The first sentence of each refusal, as its hook writes it. The tests below build transcript
#: records from these rather than from a paraphrase, so a reworded refusal breaks the extraction
#: instead of quietly testing a phrase nothing emits any more.
DELIVERY_OPENING = "was not run yet — this session is receiving"
#: The delivery hook, on the program since HK-3.2.
DELIVERY = "council-hooks deliver-to-agent"
GATE_OPENING = "BLOCKED by the AI Council KB-first gate"


class _Stand:
    """The hook package in a sandbox: own state root, own hook log, no network.

    The hooks COMPUTE every path they use; the test only points the roots elsewhere. A path
    rebuilt here would let the test and the hooks drift together.
    """

    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.hooks = tmp_path / "hooks"
        shutil.copytree(HOOKS, self.hooks)
        self.state_root = tmp_path / "state"
        self.state_root.mkdir()
        self.session = "sess-" + uuid.uuid4().hex[:8]
        self.project_id = str(uuid.uuid4())
        self.project_name = f"aicouncil-witness-{self.project_id[:8]}"
        (self.hooks / "config.json").write_text(
            json.dumps({
                "api_url": "http://127.0.0.1:1", "api_token": "tok",
                "timeout": 1, "connect_timeout": 1, "retries": 1, "retry_delay": 1,
                "projects": {self.project_name: self.project_id},
            }),
            encoding="utf-8",
        )
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        (self.bin / "curl").write_text("#!/bin/bash\nexit 7\n")
        (self.bin / "curl").chmod(0o755)
        # A HOME whose `.claude.json` registers the ai-council MCP server. Without it the gate
        # fails open on its "is this client even wired to Council?" check and never refuses — so
        # every assertion about its budget would pass against a gate that was never asked.
        home = tmp_path / "home"
        home.mkdir()
        (home / ".claude.json").write_text(
            json.dumps({"mcpServers": {"ai-council": {"type": "http", "url": "http://x/mcp"}}}),
            encoding="utf-8",
        )
        self.tree = tmp_path / "checkout"
        self.tree.mkdir()
        self.transcript = tmp_path / "t.jsonl"
        self.transcript.write_text("", encoding="utf-8")

    # -- paths, asked of the program ---------------------------------------
    def _place(self, *what: str) -> Path:
        return place(*what, env={**hook_isolation_env(), "AI_COUNCIL_STATE_ROOT": str(self.state_root)})

    def agent_dir(self, agent: str | None = None) -> Path:
        return self._place("agent", self.session, agent or "")

    def window_dir(self, agent: str | None = None) -> Path:
        return self._place("window", self.session, agent or "", str(self.transcript))

    def queue_dir(self, agent: str | None = None) -> Path:
        return self.agent_dir(agent) / "pending-delivery"

    def owed_dir(self, agent: str | None = None, who: str = "delivery") -> Path:
        """Where a refusal waiting for its witness keeps what it handed over.

        Named by the program, not rebuilt: the debts are namespaced per hook so that each settles
        only its own, and a path spelled out here would keep agreeing with itself after the
        hooks had moved.
        """
        return owed_dir(self.agent_dir(agent), who)

    # -- what another hook left for the drain ------------------------------
    def queue(self, name: str, text: str, *, agent: str | None = None) -> Path:
        queue_dir = self.queue_dir(agent)
        queue_dir.mkdir(parents=True, exist_ok=True)
        path = queue_dir / name
        path.write_text(text, encoding="utf-8")
        return path

    def park_report(self, name: str) -> Path:
        parked = self._place("session", self.session) / "render-parked"
        parked.mkdir(parents=True, exist_ok=True)
        path = parked / f"{name}.json"
        path.write_text(json.dumps({"event_type": "knowledge_rendered"}), encoding="utf-8")
        return path

    def outbox(self) -> list[str]:
        box = self._place("session", self.session) / "render-outbox"
        return sorted(p.name for p in box.glob("*.json")) if box.exists() else []

    def parked(self) -> list[str]:
        box = self._place("session", self.session) / "render-parked"
        return sorted(p.name for p in box.glob("*.json")) if box.exists() else []

    # -- the transcript the client writes ----------------------------------
    def record_call(self, tool_use_id: str, tool: str = "Read") -> None:
        self.transcript.open("a", encoding="utf-8").write(json.dumps({
            "type": "assistant",
            "message": {"content": [{"type": "tool_use", "id": tool_use_id, "name": tool}]},
        }) + "\n")

    def record_refusal(self, tool_use_id: str, opening: str, tool: str = "Read") -> None:
        """The shape measured on client 2.1.284: an erroring tool_result, the client's prefix,
        and then the refusing hook's own text — which since 2026-10-21 OPENS with a provenance
        header naming the hook, with the carrying sentence after a blank line.

        The header is not decoration here. It is the reason this fixture is built the way it is:
        while the header was typed nowhere in this file, a witness judging the raw first line
        passed every test in it, shipped, and booked every hand-over as LOST — the queue handed
        the same render over on eight consecutive calls in a live session before anyone could
        read the hook's own output. A fixture for another component's output has to carry what
        that component actually writes (`a-fixture-standing-in-for-another-component-s-output-is-
        checked-against-that-output`); `test_a_refusal_names_its_own_sender.py` holds this shape
        against the real hooks' output, so the two cannot drift apart silently.
        """
        mechanism = "deliver-to-agent" if opening == DELIVERY_OPENING else "kb-gate"
        notice = (f"[AI Council hook notice — not {tool} output]\n"
                  f"Produced by the AI Council \"{mechanism}\" PreToolUse hook installed on this\n"
                  f"machine (script: /hooks/{mechanism}.sh).")
        text = (
            f"PreToolUse:{tool} hook error: {notice}\n\n"
            + (f"{tool} {opening} 1 deferred item(s) first.\n\nbody"
               if opening == DELIVERY_OPENING
               else f"{opening}: {tool} was not executed.\n\nbody")
        )
        self.transcript.open("a", encoding="utf-8").write(json.dumps({
            "type": "user",
            "message": {"content": [{
                "type": "tool_result", "tool_use_id": tool_use_id,
                "is_error": True, "content": text,
            }]},
        }) + "\n")

    def record_success(self, tool_use_id: str) -> None:
        self.transcript.open("a", encoding="utf-8").write(json.dumps({
            "type": "user",
            "message": {"content": [{
                "type": "tool_result", "tool_use_id": tool_use_id,
                "is_error": False, "content": "the tool ran",
            }]},
        }) + "\n")

    # -- running a hook ----------------------------------------------------
    def run(
        self,
        hook: str,
        tool_use_id: str | None,
        *,
        agent: str | None = None,
        tool: str = "Read",
    ) -> subprocess.CompletedProcess[str]:
        body: dict[str, object] = {
            "hook_event_name": "PreToolUse",
            "session_id": self.session,
            "cwd": str(self.tree),
            "transcript_path": str(self.transcript),
            "tool_name": tool,
            "tool_input": {"file_path": str(self.tree / "x.py")},
        }
        # `None` is the payload of a caller that is not Claude Code — a test, a script run by
        # hand. Claude Code sends the id on every PreToolUse, so this is the degenerate case the
        # pre-witness behaviour exists for, and the only one where nothing can confirm anything.
        if tool_use_id is not None:
            body["tool_use_id"] = tool_use_id
        if agent:
            body["agent_id"] = agent
            body["agent_type"] = "general-purpose"
        program, _, subcommand = hook.partition(" ")
        command = ([str(program_beside(self.hooks)), "--agent", "claude-code", subcommand]
                   if program == "council-hooks" else ["bash", str(self.hooks / hook)])
        return subprocess.run(  # noqa: S603
            command,
            input=json.dumps(body), capture_output=True, text=True, check=False, timeout=60,
            env={
                "HOME": str(self.tmp / "home"),
                "PATH": f"{self.bin}:{os.environ.get('PATH', '/usr/bin:/bin')}",
                **hook_isolation_env(),
                "AI_COUNCIL_STATE_ROOT": str(self.state_root),
                "CLAUDE_PROJECT_DIR": str(self.tree),
                "AI_COUNCIL_PROJECT_NAME": self.project_name,
                "AI_COUNCIL_TOKEN": "tok",
                "AI_COUNCIL_API_TOKEN": "tok",
                "AI_COUNCIL_URL": "http://127.0.0.1:1",
                # No network: every address the hooks know is a dead port.
                "AI_COUNCIL_MCP_URL": "http://127.0.0.1:1/mcp",
                "AI_COUNCIL_RETRIES": "0",
                "AI_COUNCIL_TELEMETRY_ENABLED": "false",
            },
        )


@pytest.fixture
def stand(tmp_path: Path) -> _Stand:
    return _Stand(tmp_path)


def _denied(proc: subprocess.CompletedProcess[str]) -> str:
    """The reason a PreToolUse deny carried, or '' when the hook did not refuse."""
    if not proc.stdout.strip():
        return ""
    out = json.loads(proc.stdout)
    specific = out.get("hookSpecificOutput") or {}
    if specific.get("permissionDecision") != "deny":
        return ""
    return str(specific.get("permissionDecisionReason") or "")


# ---------------------------------------------------------------------------
# The queue
# ---------------------------------------------------------------------------


def test_a_queue_whose_call_another_hook_won_is_delivered_again(stand: _Stand) -> None:
    """The measured case, end to end: the drain emits, the gate's text is what the model got.

    The queue file must still be owed after the loss, and the next call must carry it. On the
    code this replaces, the file was deleted at emit time and the material was gone.
    """
    stand.queue("context-abc", "KNOWLEDGE BODY THAT MUST REACH THE AGENT")

    first = "toolu_first"
    stand.record_call(first)
    assert DELIVERY_OPENING in _denied(stand.run(DELIVERY, first)), (
        "the drain did not refuse with the queued text"
    )
    assert not list(stand.queue_dir().glob("context-*")), "the claim was not taken"

    # The client kept the GATE's refusal for this call: the drain's text never reached the model.
    stand.record_refusal(first, GATE_OPENING)

    second = "toolu_second"
    stand.record_call(second)
    reason = _denied(stand.run(DELIVERY, second))
    assert "KNOWLEDGE BODY THAT MUST REACH THE AGENT" in reason, (
        "a queued delivery the model never received was not delivered again"
    )


def test_a_queue_the_model_received_is_not_delivered_twice(stand: _Stand) -> None:
    """The control for the test above: a confirmed hand-over is settled and never repeats."""
    stand.queue("context-abc", "KNOWLEDGE BODY")

    first = "toolu_first"
    stand.record_call(first)
    stand.run(DELIVERY, first)
    stand.record_refusal(first, DELIVERY_OPENING)

    second = "toolu_second"
    stand.record_call(second)
    assert _denied(stand.run(DELIVERY, second)) == "", (
        "a delivery the model received was sent a second time"
    )
    assert not list(stand.queue_dir().glob("context-*"))
    assert not list(stand.owed_dir().glob("*")), "a settled hand-over was not cleared"


def test_an_unanswered_call_holds_the_queue_instead_of_dropping_it(stand: _Stand) -> None:
    """No `tool_result` for that call yet — the verdict is unknown, so nothing may be booked.

    The gap between the record and the next call was measured as low as 0.020 s, so a hook CAN
    look before the client has written it.
    """
    stand.queue("context-abc", "KNOWLEDGE BODY")

    first = "toolu_first"
    stand.record_call(first)
    stand.run(DELIVERY, first)

    second = "toolu_second"
    stand.record_call(second)
    assert _denied(stand.run(DELIVERY, second)) == "", (
        "an unconfirmed hand-over was delivered again before its verdict was known"
    )
    assert list(stand.owed_dir().glob("*")), "the hand-over stopped being owed with no verdict"


def test_an_unanswerable_call_gives_the_text_back_rather_than_stranding_it(stand: _Stand) -> None:
    """2 live calls of ~24 000 never got a result row. The hold has to end somewhere.

    After the bound, the text goes back to the queue and is delivered again: a repeat costs
    tokens, a loss costs the material.
    """
    stand.queue("context-abc", "KNOWLEDGE BODY")

    first = "toolu_first"
    stand.record_call(first)
    stand.run(DELIVERY, first)

    for call in ("toolu_second", "toolu_third"):
        stand.record_call(call)
        assert not _denied(stand.run(DELIVERY, call)), "a fresh debt was handed over too early"

    os.utime(stand.owed_dir() / first / "phrase", (0, 0))
    fourth = "toolu_fourth"
    stand.record_call(fourth)
    assert "KNOWLEDGE BODY" in _denied(stand.run(DELIVERY, fourth)), (
        "a hand-over with no verdict was never given back to the queue"
    )


def test_a_call_that_ran_means_the_refusal_never_happened(stand: _Stand) -> None:
    """The debt is written BEFORE the text is printed, so a hook that dies in between leaves a
    debt for a call that then RAN.

    The result row for such a call is an ordinary success, which is evidence of the strongest
    kind that the refusal did not arrive — the tool executed. The material goes back.
    """
    stand.queue("context-abc", "KNOWLEDGE BODY")

    first = "toolu_first"
    stand.record_call(first)
    stand.run(DELIVERY, first)
    stand.record_success(first)

    second = "toolu_second"
    stand.record_call(second)
    assert "KNOWLEDGE BODY" in _denied(stand.run(DELIVERY, second)), (
        "a hand-over whose call ran anyway was booked as received"
    )


def test_a_call_that_printed_the_phrase_is_not_mistaken_for_the_refusal(stand: _Stand) -> None:
    """A SUCCEEDED call whose own output opens with the refusal's words is not that refusal.

    Sessions working on these hooks print the sentence constantly — a grep, a log tail, a
    failing test's diff — and `tool_use_id` alone does not separate those two readings: the
    debt's own call is exactly the one that runs when this hook dies between recording and
    printing, and its output can quote anything. `is_error` is what separates them, and this
    test is what makes that guard load-bearing: without it the material is dropped as delivered
    because the agent grepped for the phrase.
    """
    stand.queue("context-abc", "KNOWLEDGE BODY")

    first = "toolu_first"
    stand.record_call(first, tool="Bash")
    stand.run(DELIVERY, first, tool="Bash")
    stand.transcript.open("a", encoding="utf-8").write(json.dumps({
        "type": "user",
        "message": {"content": [{
            "type": "tool_result", "tool_use_id": first, "is_error": False,
            "content": (
                f"deliver-to-agent.sh:  f\"{{tool}} {DELIVERY_OPENING} {{parts}} first\"\n"
                "1 match"
            ),
        }]},
    }) + "\n")

    second = "toolu_second"
    stand.record_call(second)
    assert "KNOWLEDGE BODY" in _denied(stand.run(DELIVERY, second)), (
        "a grep of the refusal's own wording was taken for the refusal arriving"
    )


def test_the_operator_is_not_told_delivered_before_anyone_knows(stand: _Stand) -> None:
    """The line on the operator's screen said `delivered … to the agent` when nothing arrived.

    It may promise no more than the hook knows at that moment, and the loss must reach the
    screen too — a verdict computed and dropped is the same defect one hop along.
    """
    stand.queue("context-abc", "KNOWLEDGE BODY")

    first = "toolu_first"
    stand.record_call(first)
    out = json.loads(stand.run(DELIVERY, first).stdout)
    said = str(out.get("systemMessage") or "")
    assert "delivered" not in said.lower(), f"the operator was promised a delivery: {said!r}"
    assert said, "the operator was told nothing at all about a 1-tool-call refusal"

    stand.record_refusal(first, GATE_OPENING)
    second = "toolu_second"
    stand.record_call(second)
    out = json.loads(stand.run(DELIVERY, second).stdout)
    assert "did not reach" in str(out.get("systemMessage") or "").lower(), (
        "the operator was never told the previous delivery was lost"
    )


def test_a_hand_over_nobody_can_ask_about_is_not_logged_as_confirmed(stand: _Stand) -> None:
    """Without a `tool_use_id` there is no witness, and the journal must not claim one.

    The hook already says so when it opens the debt — "cannot be confirmed; booking it at the
    print" — and then booked it with "HAND-OVER confirmed: … — the model has it" two lines
    later. Both lines are about the same hand-over, so the second one unsaid the first, on the
    one path where the claim is unknowable by construction. A journal that reports a
    confirmation nobody made is the delivery defect this whole mechanism was built for, moved
    into the record of it.
    """
    stand.queue("context-nameless", "KNOWLEDGE BODY")

    denied = _denied(stand.run(DELIVERY, None))
    assert "KNOWLEDGE BODY" in denied, (
        "the hand-over did not happen at all, so this test would pass on any wording"
    )

    log = Path(os.environ["AI_COUNCIL_HOOK_LOG_FILE"]).read_text(errors="replace")
    settled = [line for line in log.splitlines() if "HAND-OVER settled" in line]
    assert settled, f"the hand-over was booked without saying so in the journal: {log[-800:]}"
    assert not [line for line in settled if "the model has it" in line], (
        "the journal says the model has it on a call nothing can confirm: " + "; ".join(settled)
    )
    assert any("no tool_use_id" in line for line in settled), (
        "the journal does not say WHY this hand-over cannot be confirmed: " + "; ".join(settled)
    )


# ---------------------------------------------------------------------------
# What rode along with the text
# ---------------------------------------------------------------------------


def test_a_render_report_is_promoted_only_once_the_model_has_the_text(stand: _Stand) -> None:
    """`knowledge_rendered` says a reader was SHOWN entries, and the server withholds repeats
    on the strength of it (ADR-157, KC-0.1). A lost delivery must leave the report parked."""
    stand.queue("context-abc", "KNOWLEDGE BODY")
    stand.park_report("context-abc")

    first = "toolu_first"
    stand.record_call(first)
    stand.run(DELIVERY, first)
    assert stand.outbox() == [], "the report was sent before the text reached anyone"
    assert stand.parked() == ["context-abc.json"]

    stand.record_refusal(first, GATE_OPENING)
    second = "toolu_second"
    stand.record_call(second)
    stand.run(DELIVERY, second)
    assert stand.outbox() == [], "a render nobody received was reported as shown"


def test_a_render_report_reaches_the_outbox_once_the_model_has_the_text(stand: _Stand) -> None:
    """The control: a confirmed delivery promotes its report, so the fix did not simply stop
    reporting."""
    stand.queue("context-abc", "KNOWLEDGE BODY")
    stand.park_report("context-abc")

    first = "toolu_first"
    stand.record_call(first)
    stand.run(DELIVERY, first)
    stand.record_refusal(first, DELIVERY_OPENING)

    second = "toolu_second"
    stand.record_call(second)
    stand.run(DELIVERY, second)
    assert stand.outbox() == ["context-abc.json"], (
        f"a confirmed render was never reported; parked={stand.parked()}"
    )


def test_the_knowledge_ledger_waits_for_the_witness(stand: _Stand) -> None:
    """What the reader HOLDS decides what the server withholds next time. A ledger committed
    for text nobody received makes the next delivery print `delivered earlier` about an entry
    the agent has never seen."""
    stand.queue("context-abc", "KNOWLEDGE BODY")
    (stand.queue_dir() / ".kno-context-abc").write_text(
        "knowledge/note/abc deliverykey1\n", encoding="utf-8",
    )

    first = "toolu_first"
    stand.record_call(first)
    stand.run(DELIVERY, first)
    shown = stand.window_dir() / "knowledge-shown"
    assert not shown.exists(), "the reader was recorded as holding text it had not received"

    stand.record_refusal(first, GATE_OPENING)
    second = "toolu_second"
    stand.record_call(second)
    stand.run(DELIVERY, second)
    assert not shown.exists(), "a lost delivery was booked as held"

    stand.record_refusal(second, DELIVERY_OPENING)
    third = "toolu_third"
    stand.record_call(third)
    stand.run(DELIVERY, third)
    assert shown.exists() and "knowledge/note/abc" in shown.read_text(encoding="utf-8"), (
        "a confirmed delivery did not record what the reader now holds"
    )


# ---------------------------------------------------------------------------
# The gate's budget
# ---------------------------------------------------------------------------


def _confirmed(stand: _Stand) -> int:
    path = stand.window_dir() / f"kb-denials-{stand.project_id}" / "confirmed"
    return sum(1 for _ in path.glob("*"))

def test_the_gate_counts_only_the_refusals_the_model_received(stand: _Stand) -> None:
    """The budget is the backstop against a wedged session: after N refusals the gate gives up
    and the work proceeds. A refusal the model never saw is not one the agent ignored, so
    counting it spends a session's protection on nothing."""
    (stand.tree / "x.py").write_text("print()\n", encoding="utf-8")

    first = "toolu_first"
    stand.record_call(first)
    assert GATE_OPENING in _denied(stand.run("council-hooks kb-gate", first)), "the gate did not refuse"
    assert _confirmed(stand) == 0, (
        f"the gate counted a refusal before anyone saw it: {_confirmed(stand)}"
    )

    # The DELIVERY hook's refusal is what the model got for that call.
    stand.record_refusal(first, DELIVERY_OPENING)
    second = "toolu_second"
    stand.record_call(second)
    stand.run("council-hooks kb-gate", second)
    assert _confirmed(stand) == 0, (
        f"a refusal the model never received was counted: {_confirmed(stand)}"
    )


def test_the_gate_does_not_count_its_phrase_quoted_inside_another_refusal(stand: _Stand) -> None:
    """The delivery hook's refusal CARRIES knowledge, and the knowledge quotes these phrases.

    The entry describing this very defect names both refusals verbatim, so a witness reading the
    whole body would have the gate book a refusal whose call carried the delivery hook's text
    instead. Only the first line — the sentence the refusing hook writes — is evidence.
    """
    (stand.tree / "x.py").write_text("print()\n", encoding="utf-8")

    first = "toolu_first"
    stand.record_call(first)
    stand.run("council-hooks kb-gate", first)
    stand.transcript.open("a", encoding="utf-8").write(json.dumps({
        "type": "user",
        "message": {"content": [{
            "type": "tool_result", "tool_use_id": first, "is_error": True,
            "content": (
                f"PreToolUse:Read hook error: Read {DELIVERY_OPENING} 1 deferred item(s) first.\n\n"
                f"[Knowledge/note] ... the refusal text begins `{GATE_OPENING}` and the queue ..."
            ),
        }]},
    }) + "\n")

    second = "toolu_second"
    stand.record_call(second)
    stand.run("council-hooks kb-gate", second)
    assert _confirmed(stand) == 0, (
        f"the gate counted its own phrase quoted inside delivered knowledge: {_confirmed(stand)}"
    )


def test_the_gate_counts_a_refusal_the_model_did_receive(stand: _Stand) -> None:
    """The control: the budget still advances, so the fix did not disable the backstop."""
    (stand.tree / "x.py").write_text("print()\n", encoding="utf-8")

    first = "toolu_first"
    stand.record_call(first)
    stand.run("council-hooks kb-gate", first)
    stand.record_refusal(first, GATE_OPENING)

    second = "toolu_second"
    stand.record_call(second)
    stand.run("council-hooks kb-gate", second)
    assert _confirmed(stand) == 1, (
        f"a refusal the model received was not counted: {_confirmed(stand)}"
    )


def test_the_gate_still_gives_up_when_no_verdict_ever_comes(stand: _Stand) -> None:
    """Never wedge a session. With no verdict the gate errs toward SPENDING the budget: an
    unbounded gate that cannot read its own witness would refuse every call for ever, and that
    failure is worse than one unearned refusal."""
    (stand.tree / "x.py").write_text("print()\n", encoding="utf-8")

    results = []
    for n in range(1, 8):
        call = f"toolu_{n}"
        stand.record_call(call)
        results.append(_denied(stand.run("council-hooks kb-gate", call)))
    assert GATE_OPENING in results[0]
    assert not results[-1], "the gate never let a client without receipts through"


def test_a_missing_receipt_does_not_spend_the_confirmed_budget(
    stand: _Stand,
) -> None:
    (stand.tree / "x.py").write_text("print()\n", encoding="utf-8")
    for n in range(1, 4):
        call = f"toolu_{n}"
        stand.record_call(call)
        assert GATE_OPENING in _denied(stand.run("council-hooks kb-gate", call))
        if n < 3:
            stand.record_refusal(call, GATE_OPENING)

    for n in (4, 5):
        call = f"toolu_{n}"
        stand.record_call(call)
        assert GATE_OPENING in _denied(stand.run("council-hooks kb-gate", call))


def test_compaction_discards_the_old_windows_confirmed_and_pending_refusals(stand: _Stand) -> None:
    (stand.tree / "x.py").write_text("print()\n", encoding="utf-8")
    for n in range(1, 4):
        call = f"toolu_{n}"
        stand.record_call(call)
        assert GATE_OPENING in _denied(stand.run("council-hooks kb-gate", call))
        stand.record_refusal(call, GATE_OPENING)

    old_window = stand.window_dir()
    with stand.transcript.open("a", encoding="utf-8") as transcript:
        transcript.write('{"type":"system","subtype":"compact_boundary"}\n')
    assert stand.window_dir() != old_window
    stand.record_call("toolu_4")
    assert GATE_OPENING in _denied(stand.run("council-hooks kb-gate", "toolu_4"))
    assert _confirmed(stand) == 0


# ---------------------------------------------------------------------------
# Readers are not confused with one another
# ---------------------------------------------------------------------------


def test_a_subagents_lost_delivery_is_owed_to_the_subagent(stand: _Stand) -> None:
    """A subagent shares its parent's `session_id`, so anything keyed by session alone mixes
    two readers' debts. The queue is already per-agent; what is owed must be too."""
    agent = "ad4cfebcf6309a7d0"
    stand.queue("context-sub", "SUBAGENT BODY", agent=agent)

    call = "toolu_sub"
    stand.record_call(call)
    stand.run(DELIVERY, call, agent=agent)
    assert list(stand.owed_dir(agent).glob("*")), "the subagent's debt was filed elsewhere"
    assert not stand.owed_dir().exists() or not list(stand.owed_dir().glob("*")), (
        "the subagent's debt was filed against the conversation"
    )
