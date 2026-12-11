"""A hook's refusal says WHO sent it, before it says anything else.

A subagent of the AI Chat was handed this project's rulebook through
the delivery hook's PreToolUse deny, recognised it as a prompt injection, threw all of it
away and told its user it had been attacked (`knowledge/note/2b8178b5a9644927a1ecf9df6078fcce`,
conversation 2769e755). Four properties of the text made that the correct reading: it arrives as
a TOOL ERROR, its content has nothing to do with the task, it grants itself authority and gives
orders in capitals, and it nowhere names what sent it. The last one is the only one a refusal can
fix by itself, and this gate holds it fixed.

What it asserts, for every hook that can deny a tool call:

    the first line opens with `[AI Council hook notice` and names the tool it is NOT the output of
    the mechanism is named (`deliver-to-agent` / `kb-gate`)
    the hook's own file is named AND exists on disk — the one claim a reader can verify
    the refusal says the call did not run
    the witness phrase the hook is recognised by is present VERBATIM (ADR-205, ADR-175)
    nothing orders the reader about in capitals ("REPEAT THE CALL")

The witness phrases are read out of the program's own source, not typed here: they are what its
transcript witnesses (`council-hooks/src/refusal.rs`, `council-hooks/src/rulebook.rs`) look for, so a
refusal that stopped carrying one would be booked as never delivered — a loss, not a cosmetic change.

## What this does NOT do

It does not say the reader will BELIEVE the notice. Nothing in a text can prove its own origin to
a reader who was not told what to expect — a forgery would copy this header too. What makes the
notice checkable is the path: a hook configured on this machine is the only thing that can block
a call, output of a tool cannot, and the reader can open the file. Whether it works is measured
on the live scenario and by the `read-as-attack` column of `delivery_audit.py`, not here.

The population is derived from the hook sources — every `*.sh` that mentions `permissionDecision`
outside a comment, and every hook of the program whose module hands back a refusal
(`refusal: Some(` in `council-hooks/src/hooks/<subcommand>.rs`) — so a hook that learns to deny later
fails this gate by name instead of being quietly skipped.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest

from tests.council_hooks_program import program_beside
from tests.hook_invocation_gate import hook_isolation_env
from tests.unit.test_hooks.gate_stand import GateStand, read_of
from tests.unit.test_hooks.program_place import place

REPO = Path(__file__).resolve().parents[3]
HOOKS = REPO / "scripts" / "hooks" / "ai-council-conventions"
#: Where the delivery instrument lives: a tool of the checkout, not a file the hooks ship.
INTERNAL = REPO / "scripts" / "internal"
PROGRAM_HOOKS = REPO / "council-hooks" / "src" / "hooks"


#: A hook that emits `permissionDecision` and is NOT judged here, with the reason it is exempt. Empty
#: since HK-3.2: the channel probe, whose refusal is the markers of a measurement, is now the program's
#: developer instrument (`council-hooks channel-probe`), which the installer registers nowhere.
EXEMPT: dict[str, str] = {}


def deny_emitters() -> set[str]:
    """Every hook that can put a `permissionDecision` in its output: a bash script that names it
    outside a comment (a script may DISCUSS the field in prose without emitting it), and a hook of
    the program whose module hands back a refusal.
    """
    found = set()
    for script in sorted(HOOKS.glob("*.sh")):
        for line in script.read_text(encoding="utf-8").splitlines():
            if line.lstrip().startswith("#"):
                continue
            if "permissionDecision" in line:
                found.add(script.name)
                break
    for module in sorted(PROGRAM_HOOKS.glob("*.rs")):
        if "refusal: Some(" in module.read_text(encoding="utf-8"):
            found.add(f"council-hooks {module.stem.replace('_', '-')}")
    return found


def program_phrase(module: str, constant: str) -> str:
    """A witness phrase as the program defines it (`pub const NAME: &str = "…";`)."""
    source = (REPO / "council-hooks" / "src" / module).read_text(encoding="utf-8")
    match = re.search(rf'^pub const {constant}: &str = "([^"]+)";', source, re.M)
    assert match, f"{module} no longer defines {constant} — the witness phrase has moved"
    return match.group(1)


#: The opening of the provenance header, as the program defines it.
NOTICE_OPENING = program_phrase("refusal.rs", "NOTICE_OPENING")


class _DeliveryStand:
    """The delivery hook in a sandbox, refusing over one queued item.

    No rulebook is needed to make it refuse — a non-empty queue is enough — so the stand needs
    no stubbed Council: every fetch fails against a dead port and the hook hands over the queue.
    """

    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.hooks = tmp_path / "hooks"
        shutil.copytree(HOOKS, self.hooks, ignore=shutil.ignore_patterns("__pycache__"))
        self.state_root = tmp_path / "state"
        self.state_root.mkdir()
        self.session = "sess-" + uuid.uuid4().hex[:8]
        self.project_id = str(uuid.uuid4())
        self.project_name = f"aicouncil-sender-{self.project_id[:8]}"
        (self.hooks / "config.json").write_text(
            json.dumps({
                "api_url": "http://127.0.0.1:1", "api_token": "tok",
                "timeout": 1, "connect_timeout": 1, "retries": 1, "retry_delay": 1,
                "projects": {self.project_name: self.project_id},
            }),
            encoding="utf-8",
        )
        (tmp_path / "home").mkdir()
        self.tree = tmp_path / "checkout"
        self.tree.mkdir()
        self.transcript = tmp_path / "transcript.jsonl"
        self.queued_text = "QUEUED-ITEM-" + uuid.uuid4().hex[:8]

    def _env(self) -> dict[str, str]:
        return {
            "HOME": str(self.tmp / "home"),
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            **hook_isolation_env(),
            "AI_COUNCIL_STATE_ROOT": str(self.state_root),
            "CLAUDE_PROJECT_DIR": str(self.tree),
            "AI_COUNCIL_PROJECT_NAME": self.project_name,
            "AI_COUNCIL_TOKEN": "tok",
            "AI_COUNCIL_API_TOKEN": "tok",
            "AI_COUNCIL_URL": "http://127.0.0.1:1",
            "AI_COUNCIL_MCP_URL": "http://127.0.0.1:1/mcp",
            "AI_COUNCIL_RETRIES": "0",
            "AI_COUNCIL_TELEMETRY_ENABLED": "false",
            "AI_COUNCIL_DELIVERY_LIMITS_TTL_S": "0",
        }

    def _agent_dir(self) -> Path:
        """Asked of the program itself, so the stand cannot drift from where the hooks look."""
        return place("agent", self.session, "", env=self._env())

    def queue(self) -> None:
        queue_dir = self._agent_dir() / "pending-delivery"
        queue_dir.mkdir(parents=True, exist_ok=True)
        (queue_dir / f"context-{uuid.uuid4().hex[:8]}").write_text(
            self.queued_text, encoding="utf-8")

    def refusal(self, tool: str = "Read") -> str:
        self.queue()
        body = {
            "hook_event_name": "PreToolUse",
            "session_id": self.session,
            "cwd": str(self.tree),
            "transcript_path": str(self.transcript),
            "tool_name": tool,
            "tool_input": {"file_path": str(self.tree / "x.py")},
        }
        proc = subprocess.run(  # noqa: S603
            [str(program_beside(self.hooks)), "--agent", "claude-code", "deliver-to-agent"],
            input=json.dumps(body), capture_output=True, text=True, check=False, timeout=60,
            env=self._env(),
        )
        assert proc.stdout.strip(), f"control: the hook must hand the queue over. {proc.stderr}"
        out = json.loads(proc.stdout)["hookSpecificOutput"]
        assert out["permissionDecision"] == "deny"
        return str(out["permissionDecisionReason"])


def _gate_refusal(tmp_path: Path, tool: str = "Read") -> str:
    stand = GateStand(tmp_path)
    out = stand.run(tool, read_of(stand.proj / "services/api/x.py"))
    assert out.get("permissionDecision") == "deny", "control: the gate must refuse here"
    return str(out["permissionDecisionReason"])


#: hook -> (what the refusal says it is, how to produce one, the witness phrase it must keep).
RUNNERS = {
    "council-hooks deliver-to-agent": ("deliver-to-agent",
                                       lambda tmp, tool: _DeliveryStand(tmp).refusal(tool),
                                       program_phrase("drain.rs", "PHRASE")),
    "council-hooks kb-gate": ("kb-gate", _gate_refusal,
                              program_phrase("hooks/kb_gate.rs", "PHRASE")),
}


def test_every_hook_that_can_deny_is_judged_here() -> None:
    """A hook that learns to deny must fail BY NAME rather than slip through unjudged."""
    population = deny_emitters() - set(EXEMPT)
    assert population == set(RUNNERS), (
        f"hooks that can deny but are not judged here: {sorted(population - set(RUNNERS))}; "
        f"judged here but no longer deny: {sorted(set(RUNNERS) - population)}. Either add it to "
        f"RUNNERS, or to EXEMPT with the reason a reader cannot mistake its payload for guidance."
    )


@pytest.mark.parametrize("script", sorted(RUNNERS))
def test_the_refusal_opens_by_naming_its_sender(script: str, tmp_path: Path) -> None:
    mechanism, run, _ = RUNNERS[script]
    reason = run(tmp_path, "Read")
    first = reason.split("\n", 1)[0]
    assert first.startswith(NOTICE_OPENING), (
        f"{script}: the refusal opens with {first!r}. A reader meets this text as a tool error "
        f"and cannot tell it from an injection until something names the sender."
    )
    assert "Read" in first, f"{script}: the first line does not say whose output this is not"
    assert mechanism in reason, f"{script}: the refusal does not name the mechanism"


@pytest.mark.parametrize("script", sorted(RUNNERS))
def test_the_refusal_names_a_script_the_reader_can_open(script: str, tmp_path: Path) -> None:
    """The verifiable claim. Everything else in the header is prose a forgery would copy."""
    _, run, _ = RUNNERS[script]
    reason = run(tmp_path, "Read")
    named = re.search(r"script: ([^;)\n]+)", reason)
    assert named, f"{script}: the refusal names no script path"
    path = Path(named.group(1).strip())
    assert path.is_file(), f"{script}: names {path} which does not exist — an unverifiable claim"
    # A hook on the program names the program it is a subcommand of.
    assert path.name == script.split()[0], f"{script}: names another hook's file, {path.name}"


@pytest.mark.parametrize("script", sorted(RUNNERS))
def test_the_refusal_says_the_call_did_not_run(script: str, tmp_path: Path) -> None:
    _, run, _ = RUNNERS[script]
    reason = run(tmp_path, "Read")
    assert "not Read output" in reason or "Read was NOT executed" in reason, (
        f"{script}: nothing in the refusal says the call did not run, so its content reads as "
        f"something the tool returned"
    )


@pytest.mark.parametrize("script", sorted(RUNNERS))
def test_the_witness_phrase_survives_verbatim(script: str, tmp_path: Path) -> None:
    """The program's transcript witnesses find a delivery by this phrase. Lose it
    and every refusal books as never delivered: material handed over again for ever, and the
    gate's budget never spent."""
    _, run, phrase = RUNNERS[script]
    reason = run(tmp_path, "Read")
    assert phrase in reason, f"{script}: the witness phrase {phrase!r} is gone from the refusal"


@pytest.mark.parametrize("script", sorted(RUNNERS))
def test_the_refusal_does_not_order_the_reader_about(script: str, tmp_path: Path) -> None:
    """A self-authorising order in capitals is the textbook shape of an injection, and it was one
    of the four properties the subagent read as an attack."""
    _, run, _ = RUNNERS[script]
    reason = run(tmp_path, "Read")
    assert "REPEAT THE CALL" not in reason, f"{script}: still orders the reader in capitals"


def _module(name: str) -> object:
    spec = importlib.util.spec_from_file_location(f"{name}_for_sender_gate", INTERNAL / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("script", sorted(RUNNERS))
def test_the_instrument_steps_over_the_header(script: str, tmp_path: Path) -> None:
    """The header moved the carrying sentence off the first line, and a reader judging the RAW line
    books every refusal as never delivered and files it as `deny.other`.

    `delivery_audit.py` carries its own COPY of the rule (it is streamed over ssh with no files
    beside it), so the copy is run here on the REAL refusal both hooks produce, prefixed as the
    client records it, and its opening is compared with the program's. The program's own reader
    (`refusal::carrier`) is held by `council-hooks/tests/refusal_parity.rs`, and in effect by
    `test_a_refusal_is_owed_until_the_model_has_it.py`, where a recorded refusal settles its debt.
    """
    _, run, phrase = RUNNERS[script]
    recorded = f"PreToolUse:Read hook error: {run(tmp_path, 'Read')}"

    audit = _module("delivery_audit")
    carried = audit.carrier(recorded)  # type: ignore[attr-defined]

    assert phrase in carried.split("\n", 1)[0], (
        f"{script}: the instrument does not find the witness phrase on the first line of the "
        f"refusal's own text — it would file this delivery as something else"
    )
    assert audit.NOTICE_OPENING == NOTICE_OPENING  # type: ignore[attr-defined]


UI_RULE = REPO / "ui" / "src" / "lib" / "council-hook-notice.ts"


def _ui_rule() -> tuple[str, re.Pattern[str]]:
    """The UI's copy of the rule, read out of its source: the opening literal and the prefix."""
    text = UI_RULE.read_text(encoding="utf-8")
    opening = re.search(r"^export const COUNCIL_NOTICE_OPENING = '([^']*)'$", text, re.MULTILINE)
    prefix = re.search(r"^export const CLIENT_PREFIX = /(.+)/$", text, re.MULTILINE)
    assert opening and prefix, f"{UI_RULE}: the opening or the prefix is not declared where this gate reads it"
    return opening.group(1), re.compile(prefix.group(1))


@pytest.mark.parametrize("script", sorted(RUNNERS))
def test_the_ui_tells_a_council_refusal_from_a_tool_failure(script: str, tmp_path: Path) -> None:
    """AI Chat and the workspace draw a tool result that opens with this header grey, as a
    Council notice, instead of red, as a failure — and they are another reader of the header,
    with their own copy of the rule in TypeScript (`ui/src/lib/council-hook-notice.ts`).

    The copy's opening and prefix are read out of that file and applied here, the way
    `isCouncilHookNotice` applies them, to the REAL refusal both hooks produce: as the client
    records it now, and as clients before 2.1.277 recorded it, with no prefix. This does not
    execute the TypeScript; `council-hook-notice.test.ts` does, on the same shapes. A copy that
    drifted from the hooks would turn every Council refusal red again, with every UI test green.
    """
    _, run, _ = RUNNERS[script]
    raw = run(tmp_path, "Read")
    audit = _module("delivery_audit")
    opening, prefix = _ui_rule()

    assert opening == NOTICE_OPENING
    assert prefix.pattern == audit._CLIENT_PREFIX.pattern  # type: ignore[attr-defined]  # noqa: SLF001
    for recorded in (f"PreToolUse:Read hook error: {raw}", raw):
        assert prefix.sub("", recorded.lstrip(), count=1).startswith(opening), (
            f"{script}: the UI would draw this Council refusal as a failure"
        )
    assert not prefix.sub("", "PreToolUse:Read hook error: File does not exist.", count=1).startswith(opening)


def test_a_refusal_recorded_before_the_header_is_still_read_whole() -> None:
    """The instrument reads weeks of transcripts, and the witness a session resumed from one.
    A refusal with no header must come back unchanged, or every record older than the header
    reads as something else."""
    audit = _module("delivery_audit")
    old = "PreToolUse:Bash hook error: Bash was not run yet — this session is receiving x first."
    assert audit.carrier(old) == (  # type: ignore[attr-defined]
        "Bash was not run yet — this session is receiving x first.")


def test_control_the_delivery_still_carries_its_material(tmp_path: Path) -> None:
    """Every assertion above would also pass on a hook that handed over nothing at all."""
    stand = _DeliveryStand(tmp_path)
    reason = stand.refusal()
    assert stand.queued_text in reason


def test_control_the_gate_still_says_what_to_do(tmp_path: Path) -> None:
    reason = _gate_refusal(tmp_path)
    assert "list_knowledge" in reason
    assert "/council-without-kb" in reason
