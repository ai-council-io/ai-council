"""A rule this reader already has is not repeated for a while — and it is never abbreviated.

The owner's decision (2026-09-17): conventions are always delivered WHOLE. A rule this agent has
already been given is not repeated more often than once every
`AI_COUNCIL_CONVENTION_REDELIVERY_MINUTES` (20 by default); one it has never been given arrives
at once. There are no stand-in lines and no counters — an omitted rule leaves NOTHING behind.

That last part is not a style choice. `a-convention-arrives-whole-or-is-not-made-to-look-like-one`
measures what a stand-in costs: four sessions cited rules they had never read, because a name
rendered beside a body is indistinguishable from one, and the names alone ate 5 345 characters of
an 8 000 budget. So the tests below assert the omission is SILENT, not merely short.

The ledger is per AGENT, like every other "has this reader seen X?" answer: a subagent shares its
parent's session id, so a session-keyed ledger would tell a fresh reader it already holds rules
that were never in its context window.

The write happens at DELIVERY, not at render. The render (mcp-server's) cannot know whether its
output will be printed inline or parked for the delivery queue — the context hook decides that
afterwards, by size — so the render NAMES what it delivered in a ledger, and whoever hands the text
to the agent commits it. Recording a delivery the reader never got is the same defect as the
`knowledge_delivered` ghosts: 21 % of those claims were false because the producer wrote them
while BUILDING the answer.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
import uuid
from pathlib import Path

import pytest
from mcp_server.hook_delivery.file_context import FileContextRequest

from tests.council_hooks_program import program
from tests.unit.test_hooks.file_context_route import rendered, window_of
from tests.unit.test_hooks.program_place import place

#: The subagent whose window the tests deliver into.
AGENT = "ad4cfebcf6309a7d0"

RULE_FQN = "convention/a-rule-with-a-body"
RULE_BODY = "A body no other rule carries: never do the thing nobody wants done."
OTHER_FQN = "convention/a-second-rule"
OTHER_BODY = "A different body, so the two can be told apart in one output."


def _ctx(*rules: tuple[str, str]) -> dict[str, object]:
    return {
        "conventions": [
            {"name": fqn.rsplit("/", 1)[-1], "fqn": fqn, "severity": "must", "description": body}
            for fqn, body in rules
        ],
        "knowledge": [],
    }


def _render(
    tmp_path: Path, ctx: dict[str, object], *, window_dir: Path, minutes: str = "20",
) -> tuple[str, Path]:
    """The server's render (HK-1.2) for the window the hook sends from ``window_dir``; return its
    text and the ledger the hook writes from the answer."""
    request = FileContextRequest(window=window_of(window_dir), convention_window_minutes=int(minutes))
    render = rendered(dict(ctx), request)
    ledger = tmp_path / f"ledger-{time.time_ns()}"
    if render.conventions:
        ledger.write_text(render.conventions, encoding="utf-8")
    return render.text, ledger


class _Reader:
    """One reader — a session and an agent — whose window the program names (`window`)."""

    def __init__(self, tmp_path: Path, session: str, agent: str) -> None:
        self.tmp, self.session, self.agent = tmp_path, session, agent
        self.window = place("window", session, agent)


def _commit(reader: _Reader, ledger: Path, *, age_s: float = 0.0) -> None:
    """What the delivering hook does once the text is in the prompt — the REAL delivery.

    Not a re-implementation. The reader and the writer have to agree on WHERE the ledger lives,
    and a hand-written commit here would move with the test rather than with the product: a
    mutation pointing the reader at the session's directory left this file green, because the
    test was still writing to the agent's. So the text is parked in the reader's queue with its
    ledger beside it, as the context hook parks it, and the delivery hook
    (`council-hooks deliver-to-agent`) hands it over and commits the ledger where it keeps it.
    """
    queue = place("agent", reader.session, reader.agent) / "pending-delivery"
    queue.mkdir(parents=True, exist_ok=True)
    item = f"context-{uuid.uuid4().hex[:8]}"
    (queue / item).write_text("THE-PARKED-RENDER\n", encoding="utf-8")
    (queue / f".reg-{item}").write_text(ledger.read_text(encoding="utf-8"), encoding="utf-8")
    tree = reader.tmp / "checkout"
    tree.mkdir(exist_ok=True)
    place("project-resolution", str(tree), tree.name).write_text("p", encoding="utf-8")
    done = subprocess.run(  # noqa: S603 — the program built from this tree
        [str(program()), "--agent", "claude-code", "deliver-to-agent"],
        input=json.dumps({
            "hook_event_name": "PreToolUse", "session_id": reader.session, "cwd": str(tree),
            "agent_id": reader.agent, "agent_type": "general-purpose",
            "tool_name": "Read", "tool_input": {"file_path": str(tree / "x.py")},
        }),
        capture_output=True, text=True, check=False, timeout=60,
        env={
            **os.environ, "HOME": str(reader.tmp / "home"),
            "AI_COUNCIL_HOOKS_ROOT": str(reader.tmp / "hooks-root"),
            "CLAUDE_PROJECT_DIR": str(tree), "AI_COUNCIL_PROJECT_NAME": tree.name, "AI_COUNCIL_TOKEN": "tok",
            # No network: every address the hook knows is a dead port.
            "AI_COUNCIL_URL": "http://127.0.0.1:1", "AI_COUNCIL_MCP_URL": "http://127.0.0.1:1/mcp",
            "AI_COUNCIL_RETRIES": "0", "AI_COUNCIL_TELEMETRY_ENABLED": "false",
        },
    )
    assert "THE-PARKED-RENDER" in done.stdout, f"control: the delivery hook hands the text over. {done.stderr}"
    window_dir = reader.window
    if not age_s:
        return
    # Only the CLOCK is moved by hand, and only after the hook has decided the path: a window
    # test has to reach back in time, and nothing in the product can be asked to do that.
    registry = window_dir / "conventions-delivered"
    aged = [
        f"{line.split(' ', 1)[0]} {int(time.time() - age_s)}"
        for line in registry.read_text(encoding="utf-8").splitlines() if line
    ]
    registry.write_text("\n".join(aged) + "\n", encoding="utf-8")


@pytest.fixture
def reader(tmp_path: Path) -> _Reader:
    return _Reader(tmp_path, f"sess-{uuid.uuid4().hex[:8]}", AGENT)


class TestTheFirstDelivery:
    def test_a_rule_this_reader_has_never_had_arrives_whole(
        self, tmp_path: Path, reader: _Reader,
    ) -> None:
        out, ledger = _render(tmp_path, _ctx((RULE_FQN, RULE_BODY)), window_dir=reader.window)
        assert RULE_BODY in out, "the control: a fresh rule must arrive, and arrive whole"
        assert ledger.exists() and ledger.read_text(encoding="utf-8").strip(), (
            "the formatter must name what it delivered, or the hook that hands the text over "
            "has nothing to commit and every rule is delivered for ever"
        )

    def test_the_ledger_names_the_rule_by_content(
        self, tmp_path: Path, reader: _Reader,
    ) -> None:
        """Keyed by fqn AND body: a rule whose text changed is a different obligation, and a
        reader holding the old wording holds the wrong rule."""
        _, ledger = _render(tmp_path, _ctx((RULE_FQN, RULE_BODY)), window_dir=reader.window)
        expected = hashlib.sha256(f"{RULE_FQN}\n{RULE_BODY}".encode()).hexdigest()[:32]
        assert expected in ledger.read_text(encoding="utf-8")


class TestInsideTheWindow:
    def test_the_same_rule_is_not_repeated(self, tmp_path: Path, reader: _Reader) -> None:
        _, ledger = _render(tmp_path, _ctx((RULE_FQN, RULE_BODY)), window_dir=reader.window)
        _commit(reader, ledger)

        out, _ = _render(tmp_path, _ctx((RULE_FQN, RULE_BODY)), window_dir=reader.window)
        assert RULE_BODY not in out

    def test_the_omission_is_silent(self, tmp_path: Path, reader: _Reader) -> None:
        """No stand-in, no counter, nothing shaped like a rule.

        A name printed where a body belongs is what made four sessions cite rules they had never
        read. The owner's decision removes the stand-in entirely, so what must be asserted is
        ABSENCE — of the body, of the fqn, of the name, and of any severity token that could be
        read as one.
        """
        _, ledger = _render(tmp_path, _ctx((RULE_FQN, RULE_BODY)), window_dir=reader.window)
        _commit(reader, ledger)

        out, _ = _render(tmp_path, _ctx((RULE_FQN, RULE_BODY)), window_dir=reader.window)
        assert RULE_FQN not in out, "the rule's address must not be printed in its place"
        assert "a-rule-with-a-body" not in out, "nor its name"
        assert "[MUST]" not in out, "nor a severity token with no body behind it"

    def test_a_rule_not_yet_given_to_this_reader_still_arrives(
        self, tmp_path: Path, reader: _Reader,
    ) -> None:
        """The window suppresses repetition, never first delivery — and the two travel together
        in one response, so a filter that dropped the whole section would pass a test that only
        checked the suppressed one."""
        _, ledger = _render(tmp_path, _ctx((RULE_FQN, RULE_BODY)), window_dir=reader.window)
        _commit(reader, ledger)

        out, _ = _render(
            tmp_path, _ctx((RULE_FQN, RULE_BODY), (OTHER_FQN, OTHER_BODY)), window_dir=reader.window,
        )
        assert OTHER_BODY in out
        assert RULE_BODY not in out

    def test_a_rule_whose_text_changed_arrives_at_once(
        self, tmp_path: Path, reader: _Reader,
    ) -> None:
        _, ledger = _render(tmp_path, _ctx((RULE_FQN, RULE_BODY)), window_dir=reader.window)
        _commit(reader, ledger)

        rewritten = RULE_BODY + " And now it also forbids the other thing."
        out, _ = _render(tmp_path, _ctx((RULE_FQN, rewritten)), window_dir=reader.window)
        assert rewritten in out


class TestAfterTheWindow:
    def test_the_rule_comes_back_whole(self, tmp_path: Path, reader: _Reader) -> None:
        _, ledger = _render(tmp_path, _ctx((RULE_FQN, RULE_BODY)), window_dir=reader.window)
        _commit(reader, ledger, age_s=21 * 60)

        out, _ = _render(tmp_path, _ctx((RULE_FQN, RULE_BODY)), window_dir=reader.window)
        assert RULE_BODY in out, "past the window a rule is delivered again, and in full"

    def test_the_window_is_configurable(self, tmp_path: Path, reader: _Reader) -> None:
        """A window nobody can move is a window nobody can test at a different size."""
        _, ledger = _render(tmp_path, _ctx((RULE_FQN, RULE_BODY)), window_dir=reader.window)
        _commit(reader, ledger, age_s=120)

        held, _ = _render(tmp_path, _ctx((RULE_FQN, RULE_BODY)), window_dir=reader.window, minutes="20")
        freed, _ = _render(tmp_path, _ctx((RULE_FQN, RULE_BODY)), window_dir=reader.window, minutes="1")
        assert RULE_BODY not in held
        assert RULE_BODY in freed


class TestTheLedgerBelongsToOneReader:
    def test_another_agent_s_ledger_does_not_suppress(self, tmp_path: Path) -> None:
        session = f"sess-{uuid.uuid4().hex[:8]}"
        first = _Reader(tmp_path, session, "aaaaaaaaaaaaaaaaa")
        second = _Reader(tmp_path, session, "bbbbbbbbbbbbbbbbb")

        _, ledger = _render(tmp_path, _ctx((RULE_FQN, RULE_BODY)), window_dir=first.window)
        _commit(first, ledger)

        out, _ = _render(tmp_path, _ctx((RULE_FQN, RULE_BODY)), window_dir=second.window)
        assert RULE_BODY in out, (
            "a rule delivered to one agent was withheld from another that never saw it — they "
            "share session_id, so the ledger must be keyed one level down"
        )


# Who commits the ledger, and where — the reader's own window on an inline delivery, nothing until the
# drain on a parked one, the ledger beside the parked text — is the context hook's, which runs on the
# program now (HK-3.2): `council-hooks/tests/context_hook.rs` (`a_small_render_goes_beside_the_call…`,
# `a_large_render_is_parked_whole…`, `a_subagent_s_delivery_is_committed_to_its_own_window`).


class TestWithoutALedgerNothingIsWithheld:
    def test_an_unnamed_caller_gets_everything(self, tmp_path: Path) -> None:
        """Fail OPEN. If the hook could not say whose ledger this is, the honest answer is to
        deliver: withholding on an unknown reader hides rules from an agent that may hold none.
        """
        render = rendered(dict(_ctx((RULE_FQN, RULE_BODY))), FileContextRequest(window=None))
        assert RULE_BODY in render.text
        assert render.conventions == "", "a reader nobody could name has nothing recorded for it"
