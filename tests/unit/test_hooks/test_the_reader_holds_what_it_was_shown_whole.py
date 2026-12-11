"""What the reader holds is said by the hook that showed it (KC-0.1, KC-0.4).

graph-service withholds an entry the reader holds and sends its address instead. Until KC-0.1 it
decided what the reader held by asking telemetry what the session had been RETURNED — and of
24 478 entries returned over seven days, 3 193 (13 %) had been shown whole; the rest were quoted,
named or cut by the budget, and were then withheld on the next file under "delivered to this
session earlier". Measured live in the session that fixed it: a read of a hook library answered "58
of them were delivered to this session earlier" with none of the 58 ever shown whole.

The hook is the only party that knows what reached the reader, so it keeps the evidence and sends
it: `knowledge-whole` in the reader's WINDOW (`council-hooks/src/window.rs` — a compaction opens a new,
empty one), one line per entry shown whole, keyed by `delivery_key(fqn, content_hash)` — the version
shown — and committed only when the text reaches the reader. Each request carries the entries
younger than the reader's window as `held=<key>.<age>_…`, newest first, at most `HELD_MAX_ITEMS`.

## What it does NOT do

It does not know whether the reader still remembers an entry inside a window no compaction
closed. It does not record what a reader read through MCP outside Claude Code's hooks.

WHAT TURNS THESE RED: commit `knowledge-whole` at render time instead of at hand-over; key it by
fqn alone; record a quote or a name as whole; keep it outside the reader's window; drop `held`
from the request; stop `council-hooks knowledge-read` recording a whole `get_knowledge` read.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import uuid
import weakref
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from ai_council_shared.knowledge_redelivery import (
    HELD_MAX_ITEMS,
    REDELIVERY_WINDOW_MAX_MINUTES,
    delivery_key,
)
from mcp_server.hook_delivery.file_context import PersonLimits

from tests.council_hooks_program import program_beside
from tests.hook_invocation_gate import hook_isolation_env
from tests.unit.test_hooks.context_program import FileContextServer
from tests.unit.test_hooks.file_context_route import HookRender
from tests.unit.test_hooks.program_place import place
from tests.unit.test_hooks.rules_route import CURL_ARGS, curl_arm

REPO = Path(__file__).resolve().parents[3]
HOOKS = REPO / "scripts" / "hooks" / "ai-council-conventions"

PID = "7a1c3e5b-2d4f-4a6b-8c0d-1e2f3a4b5c6d"
WIDE = "180000"
INLINE = 8000
_AGENT = "b2c3d4e5f60718a9b"


def _fqn(i: int, kind: str = "e") -> str:
    return f"{PID}::knowledge/note/{kind}{i:031d}"


def _version(i: int) -> str:
    return hashlib.sha256(f"v{i}".encode()).hexdigest()


def _entry(i: int, *, body: int = 300, kind: str = "e") -> dict[str, object]:
    return {
        "type": "note", "title": f"{kind} entry {i}", "fqn": _fqn(i, kind),
        "content": f"{kind.upper()}{i:03d} " + ("b" * body), "content_hash": _version(i),
        "matched_by": ["services/x.py"],
    }


def _key(i: int, kind: str = "e") -> str:
    return delivery_key(_fqn(i, kind), _version(i))


# --------------------------------------------------------------------------------------------
# The renderer, driven directly
# --------------------------------------------------------------------------------------------

def _load(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, shown: tuple[str, ...] = (),  # noqa: ARG001
          inline: int | None = None) -> tuple[HookRender, Path]:
    window = tmp_path / "window"
    window.mkdir(exist_ok=True)
    (window / "knowledge-shown").write_text("".join(f"{f}\n" for f in shown), encoding="utf-8")
    pending = tmp_path / "pending-ledger"
    return HookRender(window, pending, budget=int(WIDE), inline=inline), pending


def _render(module: HookRender, capsys: pytest.CaptureFixture[str], tmp_path: Path,  # noqa: ARG001
            payload: dict[str, object]) -> str:
    return module.text(payload)


def _pending(path: Path) -> dict[str, str]:
    """fqn -> key ("" for an entry shown in part), as the pending ledger names them."""
    out: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        fields = line.split()
        if fields:
            out[fields[0]] = fields[1] if len(fields) > 1 else ""
    return out


class TestTheRendererNamesWhatItShowedWhole:
    def test_a_body_shown_whole_is_named_with_the_version_shown(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
    ) -> None:
        module, pending = _load(monkeypatch, tmp_path)
        out = _render(module, capsys, tmp_path, {"knowledge": [_entry(0), _entry(1)]})
        assert "E000 " in out and "E001 " in out, f"control: the bodies were not shown:\n{out}"
        assert _pending(pending) == {_fqn(0): _key(0), _fqn(1): _key(1)}

    def test_a_quote_or_a_name_is_shown_but_not_held(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
    ) -> None:
        """The defect itself: an entry the reader saw 320 characters of is not one it holds."""
        module, pending = _load(monkeypatch, tmp_path, inline=INLINE)
        module.limits = PersonLimits(knowledge=3000)
        small, large = [_entry(i) for i in range(2)], [_entry(i, body=5000) for i in (2, 3)]
        out = _render(module, capsys, tmp_path, {
            "knowledge": [*small, *large], "knowledge_candidates": 4,
        })
        assert "E000 " + "b" * 300 in out and "E002 " + "b" * 5000 not in out, (
            f"control: the budget did not split the delivery into whole and part:\n{out}"
        )
        ledger = _pending(pending)
        assert {f: k for f, k in ledger.items() if k} == {_fqn(0): _key(0), _fqn(1): _key(1)}
        assert {_fqn(2), _fqn(3)} <= {f for f, k in ledger.items() if not k}, (
            "the entries shown in part must still be recorded as shown, without a key"
        )

    def test_the_key_is_the_row_s_version(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
    ) -> None:
        """An entry corrected since it was shown must not match what the reader holds."""
        module, pending = _load(monkeypatch, tmp_path)
        edited = dict(_entry(0), content_hash=_version(99))
        _render(module, capsys, tmp_path, {"knowledge": [edited]})
        assert _pending(pending) == {_fqn(0): delivery_key(_fqn(0), _version(99))}

    def test_the_renderer_never_writes_the_reader_s_ledger(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
    ) -> None:
        """Whether the text reaches the reader is decided after this process exits."""
        module, _ = _load(monkeypatch, tmp_path)
        _render(module, capsys, tmp_path, {"knowledge": [_entry(0)]})
        assert not (tmp_path / "window" / "knowledge-whole").exists()


class TestAStandInIsNotRepeated:
    """A quote or a name already shown in this window is not shown again.

    Before KC-0.1 the server withheld every entry it had returned, so a stand-in was printed once
    and then the address. Now the server withholds only what the reader holds whole — so without
    this the same 320-character quote would come back on every file of a directory.
    """

    def test_a_quote_already_shown_is_counted_not_repeated(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
    ) -> None:
        module, pending = _load(monkeypatch, tmp_path, shown=(_fqn(0), _fqn(1)))
        module.limits = PersonLimits(knowledge=1500)
        out = _render(module, capsys, tmp_path, {
            "knowledge": [_entry(i, body=9000) for i in range(3)], "knowledge_candidates": 3,
        })
        def addressed(i: int) -> bool:
            return f'get_knowledge("{_fqn(i).split("::", 1)[1]}")' in out

        assert addressed(2), f"control: the entry never shown lost its stand-in:\n{out}"
        assert not addressed(0) and not addressed(1), (
            f"a stand-in already shown in this window was printed again:\n{out}"
        )
        assert "2 more were shown to you earlier in this conversation only in part" in out, out
        assert set(_pending(pending)) == {_fqn(2)}, "a repeat is not a new showing"

    def test_an_entry_shown_in_part_comes_whole_when_it_fits(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
    ) -> None:
        """The reader never held it, so a delivery that can carry it whole does."""
        module, pending = _load(monkeypatch, tmp_path, shown=(_fqn(0),))
        out = _render(module, capsys, tmp_path, {"knowledge": [_entry(0)]})
        assert "E000 " in out, f"an entry shown only in part was not given whole:\n{out}"
        assert _pending(pending) == {_fqn(0): _key(0)}

    def test_the_header_still_adds_up(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
    ) -> None:
        module, _ = _load(monkeypatch, tmp_path, shown=(_fqn(0), _fqn(1)))
        module.limits = PersonLimits(knowledge=1500)
        out = _render(module, capsys, tmp_path, {
            "knowledge": [_entry(i, body=9000) for i in range(3)], "knowledge_candidates": 7,
        })
        header = next(ln for ln in out.splitlines() if ln.startswith("  Knowledge: "))
        numbers = [int(n) for n in re.findall(r"\d+", header)]
        total, parts = numbers[0], numbers[1:]
        assert sum(parts) == total, header


# --------------------------------------------------------------------------------------------
# The hooks, end to end: the context hook renders and asks, the delivery hook hands over,
# council-hooks knowledge-read records an MCP read — only the network is replaced
# --------------------------------------------------------------------------------------------

CONTEXT_HOOK = "council-hooks context"
DELIVERY_HOOK = "council-hooks deliver-to-agent"


class _Stand:
    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.hooks = tmp_path / "hooks"
        shutil.copytree(HOOKS, self.hooks)
        self.state_root = tmp_path / "state"
        self.state_root.mkdir()
        self.project_id = PID
        self.project_name = f"aicouncil-held-{uuid.uuid4().hex[:8]}"
        (self.hooks / "config.json").write_text(json.dumps({
            "api_url": "http://127.0.0.1:1", "api_token": "tok", "timeout": 10,
            "connect_timeout": 1, "retries": 1, "retry_delay": 1,
            "projects": {self.project_name: self.project_id},
        }), encoding="utf-8")
        self.context = tmp_path / "context.json"
        self.limits = tmp_path / "limits.json"
        self.urls = tmp_path / "urls.log"
        self.serve({})
        self.limit({})
        rulebook = tmp_path / "rulebook.json"
        rulebook.write_text("[]", encoding="utf-8")
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        (self.bin / "curl").write_text(
            "#!/bin/bash\n"
            + CURL_ARGS
            + 'case "$url" in\n'
            + curl_arm(rulebook, then=":", limits=self.limits)
            + '  *) src="" ;;\n'
            'esac\n'
            '[ -n "$out" ] && [ -n "$src" ] && cp "$src" "$out"\n'
            '[ -n "$src" ] && printf 200 || printf 404\n',
        )
        (self.bin / "curl").chmod(0o755)
        # The file-context road runs on the program (HK-3.2), which asks mcp-server over HTTP; each
        # request's URL goes to `urls`, as the stand-in `curl` arm wrote it.
        self.council = FileContextServer(self.context, asked=self.urls, limits=self.limits, rulebook=rulebook)
        weakref.finalize(self, self.council.close)
        (tmp_path / "home").mkdir()
        self.tree = tmp_path / "checkout"
        (self.tree / "services").mkdir(parents=True)
        (self.tree / "services" / "x.py").write_text("x = 1\n", encoding="utf-8")

    def serve(self, payload: dict[str, object]) -> None:
        self.context.write_text(json.dumps(payload), encoding="utf-8")

    def limit(self, limits: dict[str, object]) -> None:
        self.limits.write_text(json.dumps(limits), encoding="utf-8")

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
            "AI_COUNCIL_DELIVERY_LIMITS_TTL_S": "0",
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

    def transcript(self, agent: str = "") -> Path:
        main = self.tmp / "t.jsonl"
        return main if not agent else self.tmp / "t" / "subagents" / f"agent-{agent}.jsonl"

    def _payload(self, session: str, agent: str, **extra: object) -> dict[str, object]:
        body: dict[str, object] = {
            "hook_event_name": "PreToolUse", "session_id": session, "cwd": str(self.tree),
            "transcript_path": str(self.tmp / "t.jsonl"), "tool_name": "Read",
            "tool_input": {"file_path": str(self.tree / "services" / "x.py")},
        }
        if agent:
            body.update(agent_id=agent, agent_type="general-purpose")
        body.update(extra)
        return body

    def window_dir(self, session: str, agent: str = "") -> Path:
        """Where the reader's window state lives — named by the program, never rebuilt here (7a)."""
        return place("window", session, agent, str(self.tmp / "t.jsonl"), env=self._env())

    def touch(self, session: str, agent: str = "") -> str:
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
        return self._run(DELIVERY_HOOK, self._payload(session, agent))

    def mcp_read(self, session: str, tool: str, response: str, agent: str = "") -> None:
        """What Claude Code runs after an MCP tool returns: the tool's text in `tool_response`."""
        self._run("council-hooks knowledge-read", self._payload(
            session, agent, hook_event_name="PostToolUse", tool_name=f"mcp__ai-council__{tool}",
            tool_input={"fqn": "x"}, tool_response=json.dumps({"result": response}),
        ))

    def compact(self, session: str, agent: str = "") -> None:
        path = self.transcript(agent)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"type": "system", "subtype": "compact_boundary",
                                 "content": "Conversation compacted"}, separators=(",", ":")) + "\n")

    def last_held(self) -> list[tuple[str, int]]:
        """The `held` of the most recent file-context request — the query the route forwards to the
        gateway as written — as the gateway parses it."""
        urls = self.urls.read_text(encoding="utf-8").splitlines()
        assert urls, "control: no file-context request was made"
        value = parse_qs(urlsplit(urls[-1]).query).get("held", [""])[0]
        items = []
        for item in filter(None, value.split("_")):
            key, _, age = item.partition(".")
            items.append((key, int(age)))
        return items


@pytest.fixture
def stand(tmp_path: Path) -> _Stand:
    return _Stand(tmp_path)


def _session() -> str:
    return "sess-" + uuid.uuid4().hex[:12]


def _held_keys(stand: _Stand) -> list[str]:
    return [k for k, _ in stand.last_held()]


class TestTheRequestCarriesWhatTheReaderHolds:
    def test_an_entry_shown_whole_is_held_on_the_next_touch(self, stand: _Stand) -> None:
        session = _session()
        stand.serve({"knowledge": [_entry(0), _entry(1)]})
        first = stand.touch(session)
        assert "E000 " in first, f"control: nothing was shown:\n{first}"
        assert stand.last_held() == [], "control: a fresh reader holds nothing"
        stand.touch(session)
        assert sorted(_held_keys(stand)) == sorted([_key(0), _key(1)])
        assert all(age == 0 for _, age in stand.last_held())

    def test_an_entry_shown_in_part_is_not_held(self, stand: _Stand) -> None:
        """The defect: a quote, a name, or an entry cut for space was being withheld."""
        session = _session()
        stand.limit({"file_knowledge": 3000})
        stand.serve({"knowledge": [_entry(0), _entry(1), _entry(2, body=5000), _entry(3, body=5000)],
                     "knowledge_candidates": 4})
        first = stand.touch(session)
        stand.touch(session)
        held = set(_held_keys(stand))
        shown_whole = {_key(i) for i, size in enumerate((300, 300, 5000, 5000))
                       if f"E{i:03d} " + "b" * size in first}
        assert shown_whole, f"control: nothing fitted whole:\n{first}"
        assert held == shown_whole, (
            f"held {len(held)} entries while {len(shown_whole)} were shown whole:\n{first}"
        )

    def test_a_parked_delivery_is_held_only_once_handed_over(self, stand: _Stand) -> None:
        session = _session()
        stand.serve({"knowledge": [_entry(i, body=3500) for i in range(3)]})
        stand.touch(session)
        stand.touch(session)
        assert stand.last_held() == [], "a parked delivery nobody read was counted as held"
        stand.drain(session)
        stand.touch(session)
        assert sorted(_held_keys(stand)) == sorted(_key(i) for i in range(3))

    def test_a_compaction_holds_nothing(self, stand: _Stand) -> None:
        session = _session()
        stand.serve({"knowledge": [_entry(0)]})
        stand.touch(session)
        stand.compact(session)
        stand.touch(session)
        assert stand.last_held() == [], "what the reader lost to a compaction is still held"

    def test_a_subagent_holds_only_what_it_was_shown(self, stand: _Stand) -> None:
        """Moved here from graph-service with KC-0.1: a subagent shares its parent's session id,
        and its window is its own."""
        session = _session()
        stand.serve({"knowledge": [_entry(0)]})
        stand.touch(session)
        stand.touch(session, agent=_AGENT)
        assert stand.last_held() == [], "the parent's showing was sent as the subagent's"
        stand.touch(session, agent=_AGENT)
        assert _held_keys(stand) == [_key(0)], "control: the subagent's own showing is held"

    def test_the_hook_sends_ages_and_the_server_applies_the_window(self, stand: _Stand) -> None:
        """One policy, one party: the hook ages its showings and bounds them only by the longest
        window anyone may set; the person's own window is graph-service's to apply. Applied here
        too, a hop that lost the person's window would be invisible to the smoke (leg 16za)."""
        session = _session()
        stand.serve({"knowledge": [_entry(0), _entry(1), _entry(2)]})
        stand.touch(session)
        whole = stand.window_dir(session) / "knowledge-whole"
        lines = whole.read_text(encoding="utf-8").splitlines()
        assert len(lines) == 3, f"control: three showings recorded, got {lines}"
        shift = {_key(0): 45 * 60, _key(2): REDELIVERY_WINDOW_MAX_MINUTES * 60 + 60}
        aged = [
            " ".join([str(int(t) - shift.get(k, 0)), k, *fqn])
            for t, k, *fqn in (line.split() for line in lines)
        ]
        whole.write_text("\n".join(aged) + "\n", encoding="utf-8")
        stand.limit({"knowledge_redelivery_minutes": 30})
        stand.touch(session)
        assert dict(stand.last_held()) == {_key(1): 0, _key(0): 45}, (
            "the reader's own window must not prune what the hook sends, and an entry past the "
            "longest window anyone may set must not be sent at all"
        )

    def test_the_newest_are_sent_first_and_the_list_is_capped(self, stand: _Stand) -> None:
        session = _session()
        stand.serve({"knowledge": [_entry(0)]})
        stand.touch(session)
        whole = stand.window_dir(session) / "knowledge-whole"
        now = int(whole.read_text(encoding="utf-8").split()[0])
        lines = [f"{now - (HELD_MAX_ITEMS + 10 - i) * 60 // 20} {i:016x}"
                 for i in range(HELD_MAX_ITEMS + 10)]
        whole.write_text("\n".join(lines) + "\n", encoding="utf-8")
        stand.touch(session)
        keys = _held_keys(stand)
        assert len(keys) == HELD_MAX_ITEMS
        assert keys[0] == f"{HELD_MAX_ITEMS + 9:016x}", "the newest must go first"
        assert f"{0:016x}" not in keys, "the oldest must be the ones the cap drops"


def _entry_xml(i: int, *, window: bool = False, draft: bool = False) -> str:
    fqn, version = _fqn(i, "m"), _version(i)
    head = f'<knowledge_entry fqn="{fqn}" type="note" format="markdown" content_hash="{version}">'
    parts = [head, "  <title>t</title>"]
    if draft:
        parts.append("  <draft_texts>What follows is the UNREVIEWED machine draft this entry was "
                     "promoted out of, NOT the entry's own body.</draft_texts>")
    if window:
        parts.append('  <body_window from="0" to="100" of="900" next_offset="100">This entry is '
                     "900 characters and this call returns 100 of them.</body_window>")
    parts += ["  <content>body</content>", "</knowledge_entry>"]
    return "\n".join(parts)


class TestAnMcpReadIsWhatTheReaderHolds:
    """KC-0.4: an entry the agent read through `get_knowledge` or `brief_me_on` is held too — by
    the hook of the agent that called the tool, which is the attribution the server never had."""

    def test_a_whole_get_knowledge_read_is_held(self, stand: _Stand) -> None:
        session = _session()
        stand.mcp_read(session, "get_knowledge", _entry_xml(0))
        stand.serve({"knowledge": [_entry(0, kind="m")]})
        stand.touch(session)
        assert _held_keys(stand) == [delivery_key(_fqn(0, "m"), _version(0))]
        shown = (stand.window_dir(session) / "knowledge-shown").read_text(encoding="utf-8")
        assert _fqn(0, "m") in shown, "an entry read whole must not be addressed as unseen"

    @pytest.mark.parametrize("kind", ["window", "draft"])
    def test_a_partial_read_is_not_held(self, stand: _Stand, kind: str) -> None:
        session = _session()
        stand.mcp_read(session, "get_knowledge", _entry_xml(0, window=kind == "window",
                                                            draft=kind == "draft"))
        stand.touch(session)
        assert stand.last_held() == [], f"a {kind} read was recorded as the whole entry"

    def test_a_brief_holds_its_whole_entries_not_its_omitted_ones(self, stand: _Stand) -> None:
        session = _session()
        brief = (
            '<brief target="file/x" type="File">\n'
            f'  <knowledge type="note" title="t" fqn="{_fqn(1, "m")}" content_hash="{_version(1)}">\n'
            "    body\n  </knowledge>\n"
            f'  <knowledge_omitted type="note" title="o" size_kb="9" fqn="knowledge/note/{"m" + "2" * 31}" '
            'read_with="get_knowledge" />\n</brief>'
        )
        stand.mcp_read(session, "brief_me_on", brief)
        stand.touch(session)
        assert _held_keys(stand) == [delivery_key(_fqn(1, "m"), _version(1))]

    def test_a_subagent_s_read_is_its_own(self, stand: _Stand) -> None:
        session = _session()
        stand.mcp_read(session, "get_knowledge", _entry_xml(0), agent=_AGENT)
        stand.touch(session)
        assert stand.last_held() == [], "a subagent's read was counted as the main agent's"
        stand.touch(session, agent=_AGENT)
        assert _held_keys(stand) == [delivery_key(_fqn(0, "m"), _version(0))]
