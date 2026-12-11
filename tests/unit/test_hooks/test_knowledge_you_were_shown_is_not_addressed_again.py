"""A reader is not handed the address of knowledge it was already shown in this conversation.

## What it does NOT do

It does not decide whether the SERVER re-sends a body: graph-service withholds an entry the
reader's hook says it holds whole (`held`, KC-0.1), keyed by fqn and version, and sends the rest
in full. Those bodies are rendered as before. What this pins is the address line the renderer
prints for an entry the server withheld.

It used not to see a SUBAGENT's context being compacted: no hook fires for it (measured — 19 of
258 subagent transcripts carry a `compact_boundary`, and no SessionStart follows any of them), so a
subagent's ledger was never reset. Since 7a the ledger lives in the reader's WINDOW
(`council-hooks/src/window.rs`), counted from the reader's own transcript, and a subagent's compaction empties
it like the main agent's — pinned below.

## What it does

Measured over 41 sessions of this project since 2026-09-09: 56 921 address lines, 17.7 million
characters, each address printed about seven times per session — and 91 % of them repeated
something the same reader had been shown in the same stretch between two compactions. 353
tool calls were refused to deliver nothing but such addresses. The address is still the road back
after a compaction (82 % of the addresses ever opened were opened after one), so the rule is:
an address is printed only when the reader was not shown that entry, in any form, since its
context was last compacted.

The ledger is per READER and per WINDOW, filled only when the text actually reaches the reader
(inline at once, a parked delivery when it is drained); a compaction opens a new, empty window.

Also pinned here, because the same measurement found them:

* the names and addresses in a delivery were bounded only by the 180 000-character channel — the
  knowledge section as a whole now stays within its own budget;
* a delivery that fits the inline channel is never pushed into the queue by its names alone —
  so a delivery of addresses and nothing else never costs a refused tool call;
* a compaction also forgets which FILE RULES this agent was shown: until now those stayed held
  back for up to twenty minutes after the window that held them was emptied.

WHAT TURNS THESE RED: read an empty set in `_shown_this_conversation`; commit the ledger at
render time instead of at hand-over; keep `knowledge-shown` or `conventions-delivered` outside the
reader's window (`council-hooks/src/window.rs`); price the pointer lines against `HOOK_TOTAL_BUDGET_CHARS` alone.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import uuid
import weakref
from pathlib import Path

import pytest

from tests.council_hooks_program import program_beside
from tests.hook_invocation_gate import hook_isolation_env
from tests.unit.test_hooks.context_program import FileContextServer
from tests.unit.test_hooks.file_context_route import HookRender
from tests.unit.test_hooks.program_place import place
from tests.unit.test_hooks.rules_route import CURL_ARGS, curl_arm

REPO = Path(__file__).resolve().parents[3]
HOOKS = REPO / "scripts" / "hooks" / "ai-council-conventions"

#: What the context hook sets the channel to — the state every delivery is rendered in.
WIDE = "180000"
INLINE = 8000
LEDGER = "knowledge-shown"
PID = "5d0c7a4e-2b9f-4c61-8e3a-91f0b6d2c4a7"


def _fqn(kind: str, i: int) -> str:
    return f"{PID}::knowledge/note/{kind}{i:031d}"


def _short(kind: str, i: int) -> str:
    return _fqn(kind, i).split("::", 1)[1]


def _entry(i: int, *, body: int = 300, kind: str = "e", candidates: int = 0) -> dict[str, object]:
    """An entry as graph-service's shaper hands it over — version included, as every delivery row
    carries it (`test_the_version_a_reader_holds_is_the_one_the_server_matches.py` holds the
    producer to that)."""
    return {
        "type": "note", "title": f"{kind} entry {i}", "fqn": _fqn(kind, i),
        "content": f"{kind.upper()}{i:03d} " + ("b" * body), "matched_by": ["services/x.py"],
        "candidates": candidates, "content_hash": f"{kind}{i:063d}",
    }


def _held(i: int) -> dict[str, str]:
    """An address row in the shape `redelivery.without_held` produces — no body."""
    return {"fqn": _fqn("h", i), "title": f"held entry {i} " + ("t" * 180), "type": "note"}


# --------------------------------------------------------------------------------------------
# The renderer, driven directly
# --------------------------------------------------------------------------------------------

def _load(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, shown: tuple[str, ...] = (),  # noqa: ARG001
    inline: int | None = None, budget: str = WIDE,
) -> tuple[HookRender, Path, Path]:
    agent = tmp_path / "agent"
    agent.mkdir(exist_ok=True)
    (agent / LEDGER).write_text("".join(f"{f}\n" for f in shown), encoding="utf-8")
    pending = tmp_path / "pending-ledger"
    return HookRender(agent, pending, budget=int(budget), inline=inline), agent, pending


def _render(module: HookRender, capsys: pytest.CaptureFixture[str], tmp_path: Path,  # noqa: ARG001
            payload: dict[str, object]) -> str:
    return module.text(payload)


def _header(out: str) -> str:
    return next((ln for ln in out.splitlines() if ln.startswith("  Knowledge: ")), "")


def _addressed(out: str) -> list[str]:
    return re.findall(r'get_knowledge\("(knowledge/note/h\d+)"\)', out)


class TestAnAddressIsGivenOncePerConversation:
    def test_control_an_address_not_yet_shown_is_printed(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
    ) -> None:
        module, _, _ = _load(monkeypatch, tmp_path)
        out = _render(module, capsys, tmp_path, {
            "knowledge": [_entry(0)], "withheld": [_held(0), _held(1)],
            "withheld_knowledge": 2, "knowledge_candidates": 3,
        })
        assert _addressed(out) == [_short("h", 0), _short("h", 1)], out

    def test_an_entry_already_shown_is_not_addressed_again(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
    ) -> None:
        module, _, _ = _load(monkeypatch, tmp_path, shown=(_fqn("h", 0),))
        out = _render(module, capsys, tmp_path, {
            "knowledge": [_entry(0)], "withheld": [_held(0), _held(1)],
            "withheld_knowledge": 2, "knowledge_candidates": 3,
        })
        assert _addressed(out) == [_short("h", 1)], out
        header = _header(out)
        assert "2 of them were delivered to this session earlier" in header, header
        assert "not already shown to you in this conversation are addressed below" in header, (
            f"the header promises every withheld entry below, over one line: {header}"
        )

    def test_when_every_withheld_entry_was_shown_none_is_addressed(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
    ) -> None:
        module, _, _ = _load(monkeypatch, tmp_path, shown=(_fqn("h", 0), _fqn("h", 1)))
        out = _render(module, capsys, tmp_path, {
            "knowledge": [], "withheld": [_held(0), _held(1)],
            "withheld_knowledge": 2, "knowledge_candidates": 2,
        })
        assert _addressed(out) == [], out
        header = _header(out)
        assert "2 of them were delivered to this session earlier and are not repeated here" in header
        assert out == header, f"a delivery of nothing new should be its one account line:\n{out}"

    def test_the_header_arithmetic_keeps_its_positions(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
    ) -> None:
        """Tiers + already-delivered + never-sent == the count, read off the line by POSITION —
        the sibling file's arithmetic, which a clause carrying a new number would break."""
        module, _, _ = _load(monkeypatch, tmp_path, shown=(_fqn("h", 0),))
        out = _render(module, capsys, tmp_path, {
            "knowledge": [_entry(i) for i in range(3)],
            "withheld": [_held(0), _held(1), _held(2)],
            "withheld_knowledge": 3, "knowledge_candidates": 20,
        })
        counts = [int(n) for n in re.findall(r"\d+", _header(out))]
        total, tiers, held, unsent = counts[0], counts[1:3], counts[3], counts[4]  # two forms since KC-1.1
        assert (total, held) == (20, 3), _header(out)
        assert sum(tiers) + held + unsent == total, _header(out)

    def test_the_pending_ledger_names_exactly_what_the_reader_was_shown(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
    ) -> None:
        module, _, pending = _load(monkeypatch, tmp_path, shown=(_fqn("h", 0),))
        out = _render(module, capsys, tmp_path, {
            "knowledge": [_entry(i) for i in range(3)], "withheld": [_held(0), _held(1)],
            "withheld_knowledge": 2, "knowledge_candidates": 5,
        })
        rows = [line.split() for line in pending.read_text(encoding="utf-8").splitlines() if line.strip()]
        written = {row[0] for row in rows}
        assert written == {_fqn("e", 0), _fqn("e", 1), _fqn("e", 2), _fqn("h", 1)}, (
            f"the ledger must name every entry this render showed, and nothing else: {written}\n{out}"
        )
        # An entry shown WHOLE carries the key the reader will hold it by (KC-0.1); an address does
        # not — the reader holds nothing of an entry it was only told about.
        keyed = {row[0] for row in rows if len(row) == 2}
        assert keyed == {_fqn("e", 0), _fqn("e", 1), _fqn("e", 2)}, rows

    def test_the_renderer_never_writes_the_ledger_itself(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
    ) -> None:
        """Whether the text reaches the reader is decided after this process exits — inline now or
        parked for the next call. Recording it here would claim a delivery that may never land."""
        module, agent, _ = _load(monkeypatch, tmp_path)
        _render(module, capsys, tmp_path, {
            "knowledge": [_entry(0)], "withheld": [_held(0)], "withheld_knowledge": 1,
        })
        assert (agent / LEDGER).read_text(encoding="utf-8") == ""

    def test_an_unreadable_ledger_suppresses_nothing(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
    ) -> None:
        """Absent evidence never suppresses: a ledger that cannot be read is an empty one."""
        module, agent, _ = _load(monkeypatch, tmp_path)
        (agent / LEDGER).unlink()
        (agent / LEDGER).mkdir()
        out = _render(module, capsys, tmp_path, {
            "knowledge": [], "withheld": [_held(0)], "withheld_knowledge": 1,
        })
        assert _addressed(out) == [_short("h", 0)], out


class TestNamesStayInsideTheKnowledgeBudget:
    def test_the_knowledge_section_stays_within_its_budget_names_included(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
    ) -> None:
        """Bodies were bounded at 12 000; the names and addresses beside them were bounded only by
        the 180 000-character channel. Measured: 17.7 million characters of addresses in 41
        sessions, 353 tool calls refused to deliver nothing else."""
        module, _, _ = _load(monkeypatch, tmp_path)
        out = _render(module, capsys, tmp_path, {
            "knowledge": [_entry(i, body=900, candidates=140) for i in range(80)],
            "withheld": [_held(i) for i in range(60)], "withheld_knowledge": 60,
            "knowledge_candidates": 140,
        })
        assert len(out) <= module.HOOK_KNOWLEDGE_BUDGET_CHARS, (
            f"a knowledge-only delivery of {len(out):,} characters over a "
            f"{module.HOOK_KNOWLEDGE_BUDGET_CHARS:,} budget"
        )
        assert "further entries apply here and are not named" in out, (
            "the names that did not fit are not counted where they were dropped"
        )

    def test_names_never_push_a_fitting_delivery_past_the_inline_channel(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
    ) -> None:
        """Parking costs the reader a refused tool call; a name is almost never followed (1-3 %
        in this project's corpus). A delivery whose material fits the inline channel keeps
        fitting it, and the names that did not are counted instead."""
        module, _, _ = _load(monkeypatch, tmp_path, inline=INLINE)
        out = _render(module, capsys, tmp_path, {
            "knowledge": [_entry(i, body=2000) for i in range(2)],
            "withheld": [_held(i) for i in range(40)], "withheld_knowledge": 40,
            "knowledge_candidates": 42,
        })
        assert len(out) <= INLINE, f"{len(out):,} characters: the names alone parked a fitting delivery"
        assert "further entries apply here and are not named" in out
        assert "E000 " in out and "E001 " in out, "the bodies themselves were cut to make room"

    def test_control_material_that_does_not_fit_inline_is_still_delivered_whole(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
    ) -> None:
        """The inline rule governs names only: bodies over the inline channel still go to the
        queue whole, exactly as before."""
        module, _, _ = _load(monkeypatch, tmp_path, inline=INLINE)
        out = _render(module, capsys, tmp_path, {
            "knowledge": [_entry(i, body=3000) for i in range(3)], "knowledge_candidates": 3,
        })
        assert len(out) > INLINE, "bodies that do not fit inline were cut to fit it"
        for i in range(3):
            assert f"E{i:03d} " in out

    def test_a_delivery_of_addresses_alone_is_never_parked(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
    ) -> None:
        module, _, _ = _load(monkeypatch, tmp_path, inline=INLINE)
        out = _render(module, capsys, tmp_path, {
            "knowledge": [], "withheld": [_held(i) for i in range(60)], "withheld_knowledge": 60,
        })
        assert len(out) <= INLINE, f"{len(out):,} characters of addresses would refuse a tool call"
        assert _addressed(out), "control: some addresses must still be given"


# --------------------------------------------------------------------------------------------
# The hooks, end to end: the context hook renders, the delivery hook drains, `council-hooks
# cleanup-dedup` answers a compaction — only the network is replaced
# --------------------------------------------------------------------------------------------

_AGENT = "a1b2c3d4e5f60718a"
CONTEXT_HOOK = "council-hooks context"
DELIVERY_HOOK = "council-hooks deliver-to-agent"


class _Stand:
    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.hooks = tmp_path / "hooks"
        shutil.copytree(HOOKS, self.hooks)
        self.state_root = tmp_path / "state"
        self.state_root.mkdir()
        self.project_id = str(uuid.uuid4())
        self.project_name = f"aicouncil-shown-{self.project_id[:8]}"
        (self.hooks / "config.json").write_text(json.dumps({
            "api_url": "http://127.0.0.1:1", "api_token": "tok", "timeout": 10,
            "connect_timeout": 1, "retries": 1, "retry_delay": 1,
            "projects": {self.project_name: self.project_id},
        }), encoding="utf-8")
        self.context = tmp_path / "context.json"
        self.serve({})
        empty = tmp_path / "empty.json"
        empty.write_text("{}", encoding="utf-8")
        rulebook = tmp_path / "rulebook.json"
        rulebook.write_text("[]", encoding="utf-8")
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        (self.bin / "curl").write_text(
            "#!/bin/bash\n"
            + CURL_ARGS
            + 'case "$url" in\n'
            f'  *profile/context-delivery*) src="{empty}" ;;\n'
            + curl_arm(rulebook, then=":")
            + '  *) src="" ;;\n'
            'esac\n'
            '[ -n "$out" ] && [ -n "$src" ] && cp "$src" "$out"\n'
            '[ -n "$src" ] && printf 200 || printf 404\n',
        )
        (self.bin / "curl").chmod(0o755)
        # The file-context road runs on the program (HK-3.2), which asks mcp-server over HTTP.
        self.council = FileContextServer(self.context, rulebook=rulebook)
        weakref.finalize(self, self.council.close)
        (tmp_path / "home").mkdir()
        self.tree = tmp_path / "checkout"
        (self.tree / "services").mkdir(parents=True)
        (self.tree / "services" / "x.py").write_text("x = 1\n", encoding="utf-8")

    def serve(self, payload: dict[str, object]) -> None:
        self.context.write_text(json.dumps(payload), encoding="utf-8")

    def _env(self) -> dict[str, str]:
        return {
            "HOME": str(self.tmp / "home"),
            "PATH": f"{self.bin}:{os.environ.get('PATH', '/usr/bin:/bin')}",
            **hook_isolation_env(),
            "AI_COUNCIL_STATE_ROOT": str(self.state_root),
            "CLAUDE_PROJECT_DIR": str(self.tree),
            "AI_COUNCIL_PROJECT_NAME": self.project_name,
            "AI_COUNCIL_TOKEN": "tok",
            "AI_COUNCIL_API_TOKEN": "tok",
            "AI_COUNCIL_URL": "http://127.0.0.1:1",
            "AI_COUNCIL_MCP_URL": self.council.mcp_url,
            "AI_COUNCIL_RETRIES": "0",
            "AI_COUNCIL_TELEMETRY_ENABLED": "false",
        }

    def _run(self, script: str, body: dict[str, object]) -> str:
        program, _, subcommand = script.partition(" ")
        command = ([str(program_beside(self.hooks)), "--agent", "claude-code", subcommand]
                   if program == "council-hooks" else ["bash", str(self.hooks / script)])
        proc = subprocess.run(  # noqa: S603
            command,
            input=json.dumps(body), capture_output=True, text=True, check=False, timeout=60,
            env=self._env(),
        )
        return proc.stdout

    def _payload(self, session: str, agent: str) -> dict[str, object]:
        body: dict[str, object] = {
            "hook_event_name": "PreToolUse", "session_id": session, "cwd": str(self.tree),
            "transcript_path": str(self.tmp / "t.jsonl"), "tool_name": "Read",
            "tool_input": {"file_path": str(self.tree / "services" / "x.py")},
        }
        if agent:
            body.update(agent_id=agent, agent_type="general-purpose")
        return body

    def agent_dir(self, session: str, agent: str = "") -> Path:
        """Where the reader's state lives — named by the program, never rebuilt here."""
        return place("agent", session, agent, env=self._env())

    def transcript(self, agent: str = "") -> Path:
        """The reader's own transcript, where the client records its compactions."""
        main = self.tmp / "t.jsonl"
        return main if not agent else self.tmp / "t" / "subagents" / f"agent-{agent}.jsonl"

    def window_dir(self, session: str, agent: str = "") -> Path:
        """Where the reader's window state lives — named by the program, never rebuilt here (7a)."""
        return place("window", session, agent, str(self.tmp / "t.jsonl"), env=self._env())

    def touch(self, session: str, agent: str = "") -> str:
        """One Read of the file, as a later touch: the 60-second file skip is cleared first."""
        for marker in (self.window_dir(session, agent) / "seen").glob("*"):
            marker.unlink()
        out = self._run(CONTEXT_HOOK, self._payload(session, agent))
        if not out.strip():
            return ""
        try:
            return str(json.loads(out)["hookSpecificOutput"]["additionalContext"])
        except (ValueError, KeyError):
            return out

    def drain(self, session: str, agent: str = "") -> str:
        """The next tool call: the delivery hook hands the parked text over."""
        return self._run(DELIVERY_HOOK, self._payload(session, agent))

    def compact(self, session: str, agent: str = "") -> None:
        """What the client does: a boundary in the reader's own transcript — and for the main agent
        a SessionStart(compact) too, which no longer has anything to do."""
        path = self.transcript(agent)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"type": "system", "subtype": "compact_boundary",
                                 "content": "Conversation compacted"}, separators=(",", ":")) + "\n")
        if not agent:
            self._run("council-hooks cleanup-dedup", {
                "hook_event_name": "SessionStart", "session_id": session, "source": "compact",
                "transcript_path": str(path),
            })

    def queued(self, session: str, agent: str = "") -> list[Path]:
        return sorted((self.agent_dir(session, agent) / "pending-delivery").glob("context-*"))


@pytest.fixture
def stand(tmp_path: Path) -> _Stand:
    return _Stand(tmp_path)


def _session() -> str:
    return "sess-" + uuid.uuid4().hex[:12]


def _shown_then_withheld(stand: _Stand, n: int = 3, body: int = 300) -> None:
    stand.serve({"knowledge": [_entry(i, body=body, kind="h") for i in range(n)],
                 "knowledge_candidates": n})


def _withheld_now(stand: _Stand, n: int = 3) -> None:
    stand.serve({"knowledge": [], "withheld": [_held(i) for i in range(n)],
                 "withheld_knowledge": n, "knowledge_candidates": n})


class TestTheLedgerFollowsWhatReachedTheReader:
    def test_a_reader_is_not_readdressed_on_its_next_touch(self, stand: _Stand) -> None:
        session = _session()
        _shown_then_withheld(stand)
        first = stand.touch(session)
        assert "H000 " in first, f"control: the entries were not delivered at all:\n{first}"
        _withheld_now(stand)
        second = stand.touch(session)
        assert _addressed(second) == [], (
            f"the reader was handed addresses of entries it was shown one touch ago:\n{second}"
        )
        assert "3 of them were delivered to this session earlier" in second, second

    def test_control_a_fresh_reader_is_addressed(self, stand: _Stand) -> None:
        _withheld_now(stand)
        out = stand.touch(_session())
        assert _addressed(out) == [_short("h", i) for i in range(3)], out

    def test_a_parked_delivery_is_counted_as_shown_only_once_it_is_handed_over(
        self, stand: _Stand,
    ) -> None:
        """The hand-over is the only thing that separates these two readers.

        Both are sent the same delivery, too big for the inline channel, so both have it parked.
        One is handed it (the delivery hook runs, as on its next tool call); the other never
        is. Then both touch the file again with the entries withheld. One reader cannot carry
        this check: its own second touch prints the addresses inline and records them, which
        silences a third touch whether or not the hand-over counted — the first cut of this test
        stayed green with the drain's commit deleted.
        """
        handed, never = _session(), _session()
        _shown_then_withheld(stand, n=3, body=3500)
        stand.touch(handed)
        stand.touch(never)
        assert stand.queued(handed) and stand.queued(never), (
            "control: a delivery over the inline channel was not parked"
        )
        stand.drain(handed)
        assert not stand.queued(handed), "control: the drain did not hand the parked text over"

        _withheld_now(stand)
        # While its copy is parked this reader gets nothing more: the copy is on its way
        # (`test_a_file_s_context_is_not_sent_while_a_copy_is_on_its_way.py`). So the copy goes,
        # unread, and what the file says next must not take it for shown.
        assert stand.touch(never) == ""
        for parked in stand.queued(never):
            parked.unlink()
        unread = stand.touch(never)
        assert _addressed(unread) == [_short("h", i) for i in range(3)], (
            f"a parked delivery nobody has read yet was counted as shown:\n{unread}"
        )
        after = stand.touch(handed)
        assert _addressed(after) == [], (
            f"what was handed over at the drain is addressed again:\n{after}"
        )

    def test_compaction_brings_each_address_back_once(self, stand: _Stand) -> None:
        session = _session()
        _shown_then_withheld(stand)
        stand.touch(session)
        stand.compact(session)
        _withheld_now(stand)
        back = stand.touch(session)
        assert _addressed(back) == [_short("h", i) for i in range(3)], (
            f"after a compaction the reader was not given the road back:\n{back}"
        )
        again = stand.touch(session)
        assert _addressed(again) == [], f"the road back was given twice:\n{again}"

    def test_a_subagent_s_compaction_brings_its_addresses_back(self, stand: _Stand) -> None:
        """Once a declared blind spot (module docstring): no hook fires on a subagent's compaction.
        The subagent's own transcript records it, and its window is emptied all the same."""
        session = _session()
        _shown_then_withheld(stand)
        stand.touch(session, agent=_AGENT)
        stand.compact(session, agent=_AGENT)
        _withheld_now(stand)
        back = stand.touch(session, agent=_AGENT)
        assert _addressed(back) == [_short("h", i) for i in range(3)], (
            f"after its own compaction the subagent was not given the road back:\n{back}"
        )

    def test_a_subagent_keeps_its_own_ledger(self, stand: _Stand) -> None:
        session = _session()
        _shown_then_withheld(stand)
        stand.touch(session)
        _withheld_now(stand)
        out = stand.touch(session, agent=_AGENT)
        assert _addressed(out) == [_short("h", i) for i in range(3)], (
            f"the parent's deliveries silenced a subagent that was never shown them:\n{out}"
        )


class TestACompactionForgetsTheFileRulesToo:
    def test_a_file_rule_returns_after_a_compaction(self, stand: _Stand) -> None:
        rule = {"name": "file-rule", "severity": "must", "fqn": "convention/file-rule",
                "description": "FILE RULE body that must reach the reader whole."}
        stand.serve({"conventions": [rule]})
        session = _session()
        assert "FILE RULE" in stand.touch(session), "control: the rule was never delivered"
        assert "FILE RULE" not in stand.touch(session), (
            "control: the redelivery registry did not hold the rule back inside its window"
        )
        stand.compact(session)
        assert "FILE RULE" in stand.touch(session), (
            "after a compaction the rule stayed held back although the window holding it is gone"
        )
