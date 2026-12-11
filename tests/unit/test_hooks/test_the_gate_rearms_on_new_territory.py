"""The KB gate re-arms when the session moves to a subsystem it has not asked about.

It used to open ONCE. One knowledge call at minute one cleared it for a three-hour session
across a dozen subsystems, which is the same as not having it after minute one.

Measured 2026-08-23 over 24 hours of this install:

    curation robot (named sessions)   870 knowledge-base reads
    agent sessions (three of us)       69 — and `search_code` once, all day

Those three sessions spent that day measuring how knowledge reaches an agent. The channel was
the thing being fixed; the habit of asking was not, and the gate that exists to create it fired
once per session.

`knowledge/note/d36ab9981ff54652bea3ed53b0f33e31` §5 calls re-arming on a change of territory the one
idea to take from that document, and gives the reason: a transition is exactly when different
facts are needed, and the agent names the place — the system never has to guess which facts.

Bounded by construction. `kb_gate_max_denials` (3) already caps a session's refusals in total,
so this can add nudges and can never build a wall. Verified the hard way while it was being
written: a half-shipped version refused this very session three times, the budget failed open,
and work continued.
"""
from __future__ import annotations

import re
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.council_hooks_program import hook_command, kb_gate
from tests.hook_invocation_gate import hook_isolation_env
from tests.unit.test_hooks.program_place import place

HOOKS = Path(__file__).resolve().parents[3] / "scripts/hooks/ai-council-conventions"


#: The gate, since HK-3.2: the hook program's `kb-gate` and the modules it is made of.
GATE_PROGRAM = sorted((Path(__file__).resolve().parents[3] / "council-hooks" / "src" / "hooks").glob("kb_gate*.rs"))


def _gate_source() -> str:
    assert GATE_PROGRAM, "the gate's modules are not where this test reads them"
    return "\n".join(path.read_text(encoding="utf-8") for path in GATE_PROGRAM)


def test_the_gate_hands_the_territory_to_the_marker() -> None:
    """Two hooks, one protocol, and nothing else makes them agree.

    `council-hooks kb-marker` fires after a knowledge call and cannot see where the agent was going. The
    gate leaves the territory it refused in a file; the marker opens exactly that one. If the
    two ever name that file differently the gate refuses forever and the marker opens nothing
    — which is precisely what a half-applied version of this change did. The behaviour is held
    by `test_refused_then_asked_then_open_and_a_new_territory_re_arms`; this names where.
    """
    gate = _gate_source()
    marker = (GATE_PROGRAM[0].parent / "kb_marker.rs").read_text(encoding="utf-8")

    assert 'format!("kb-pending-{}", project.id)' in gate, "the gate no longer says which territory it refused"
    assert 'format!("kb-pending-{id}")' in marker, "the marker no longer opens the territory the gate refused"
    assert re.search(r"touch\(&marker\(&?window, id, &?territory\)\);", marker), (
        "the marker opens another file than the gate reads")
    assert 'window.join(format!("kb-ok-{project_id}{suffix}"))' in gate, "the gate reads another marker"
    # And both must derive that directory the same way, or the two agree on the FILE NAME
    # while writing it in two different places — a rename of the helper (2026-09-17) is what
    # made this worth pinning: the marker path now depends on the caller, not just the session,
    # and since KC-0.2 on the caller's current WINDOW of context as well.
    assert "window::agent_dir(" in gate and "window::agent_dir(root, session, agent)" in marker, (
        "the gate's state is no longer keyed by the AGENT on both sides, so one agent's knowledge "
        "call opens the gate for every other agent in the conversation"
    )
    assert "window::window_dir(" in gate and "window::window_dir(root, session, agent, own)" in marker, (
        "the marker is no longer kept in the agent's window on both sides, so a consultation from "
        "before a compaction would open the gate after it (KC-0.2)"
    )


def test_the_refusal_text_no_longer_promises_the_whole_session() -> None:
    """The message is the only place an agent learns the rule, so it must not describe the
    old one. It said "opens for the rest of this session" — true until this change, and a
    direct lie after it."""
    gate = _gate_source()

    assert "for the rest of this session" not in gate
    assert "re-arms" in gate


# ---------------------------------------------------------------------------
# The cycle, driven through the real hooks. Each piece looked right alone; the first
# half-applied version of this change refused this very session three times because the
# marker still wrote the old session-wide key and the gate had started reading a new one.
# ---------------------------------------------------------------------------

PROJECT = "a1000000-0000-4000-8000-000000000001"
REPO = Path(__file__).resolve().parents[3]


@pytest.fixture
def hooks(tmp_path: Path) -> Path:
    """A copy of the hook package whose config maps this project WITHOUT the network.

    The project is resolved through config → a cache with a TTL → the network, and a preset
    `AI_COUNCIL_PROJECT_ID` is not taken on trust: a test that leaned on a warm cache would
    measure the cache, and turn red when it went cold. The `projects` override is the
    documented no-network path, so the copy makes the run deterministic.
    """
    import json
    import shutil

    copy = tmp_path / "ai-council-conventions"
    shutil.copytree(HOOKS, copy)
    config = json.loads((copy / "config.json").read_text())
    config["projects"] = {REPO.name: PROJECT}
    (copy / "config.json").write_text(json.dumps(config))
    return copy


def _gate(hooks: Path, session: str, command: str) -> None:
    payload = (
        f'{{"session_id":"{session}","tool_name":"Bash",'
        f'"tool_input":{{"command":"{command}"}}}}'
    )
    subprocess.run(  # noqa: S603
        kb_gate(hooks),
        input=payload, capture_output=True, text=True, check=False,
        cwd=str(REPO), env={"PATH": "/usr/bin:/bin", "HOME": str(Path.home()),
                            "CLAUDE_PROJECT_DIR": str(REPO),
                            # The program reads its key beside the hooks root: a private one.
                            "AI_COUNCIL_HOOKS_ROOT": str(hooks.parent / "hooks-root"),
                            "AI_COUNCIL_PROJECT_ID": PROJECT,
                            **hook_isolation_env()},
    )


def _asked(hooks: Path, session: str) -> None:
    subprocess.run(  # noqa: S603
        hook_command(hooks, "kb-marker"),
        input=f'{{"session_id":"{session}","tool_name":"mcp__ai-council__brief_me_on"}}',
        capture_output=True, text=True, check=False,
        cwd=str(REPO), env={"PATH": "/usr/bin:/bin", "HOME": str(Path.home()),
                            "CLAUDE_PROJECT_DIR": str(REPO),
                            # The program reads its key beside the hooks root: a private one.
                            "AI_COUNCIL_HOOKS_ROOT": str(hooks.parent / "hooks-root"),
                            "AI_COUNCIL_PROJECT_ID": PROJECT,
                            **hook_isolation_env()},
    )


@pytest.fixture
def session() -> Iterator[str]:
    """A session id nothing has used, with its state directory swept before and after.

    Hook state lives under THIS test's private root (`hook_state_root`, ADR-123), which sits
    in a basetemp numbered per run — until 2026-09-22 it lived in the root live sessions use,
    `/tmp/.ai-council-state-<uid>/`. The unique name stays anyway: a first version keyed the
    session on `tmp_path.name`, which pytest REUSES across runs, and the second run inherited
    an open marker from the first — the gate allowed instead of denying, and the tests passed
    alone and failed in the suite. Measuring a leftover file and calling it behaviour is the
    same mistake as measuring a warm cache.
    """
    import shutil
    import uuid

    name = f"pytest-territory-{uuid.uuid4().hex[:12]}"
    directory = place("session", name)
    shutil.rmtree(directory, ignore_errors=True)
    yield name
    shutil.rmtree(directory, ignore_errors=True)


def _markers(session: str) -> set[str]:
    """Every state file of the session's main agent, its windows included: the pending territory
    and the denial budget are the agent's, the markers its current window's (KC-0.2)."""
    directory = place("session", session)
    return {p.name for p in directory.rglob("*") if p.is_file()} if directory.is_dir() else set()


def test_refused_then_asked_then_open_and_a_new_territory_re_arms(
    hooks: Path, session: str,
) -> None:
    _gate(hooks, session, "cat services/graph-service/x.py")
    after_refusal = _markers(session)
    _asked(hooks, session)
    after_asking = _markers(session)

    assert any(m.startswith("kb-pending-") for m in after_refusal), (
        "the gate refused without saying which territory, so nothing can open it"
    )
    assert not any(m.startswith("kb-pending-") for m in after_asking), (
        "the pending territory was not consumed, so the next refusal cannot be told apart"
    )
    assert f"kb-ok-{PROJECT}-services_graph-service" in after_asking, (
        "asking opened the session, not the territory that was refused"
    )

    _gate(hooks, session, "cat ui/x.tsx")
    assert any(m.startswith("kb-pending-") for m in _markers(session)), (
        "a territory this session never asked about did not re-arm the gate"
    )


@pytest.mark.parametrize(("path", "territory"), [
    ("services/graph-service/src/graph_service/domain/knowledge.py", "services/graph-service"),
    ("packages/shared/src/ai_council_shared/pattern_matching.py", "packages/shared"),
    ("ui/src/features/auth/LoginPage.tsx", "ui"),
    ("scripts/install-hooks.sh", "scripts"),
    ("tests/unit/test_hooks/gate_stand.py", "tests"),
])
def test_a_territory_is_the_unit_people_reason_in(hooks: Path, session: str, path: str, territory: str) -> None:
    """Coarse on purpose: a directory-level territory re-arms on every folder and teaches
    the agent the gate is noise. `services/<name>` keeps its second segment because that IS
    the subsystem; `ui` and `scripts` do not, because their second segment is a folder.

    Read off what the gate hands the marker when it refuses: the territory it will open."""
    _gate(hooks, session, f"cat {path}")
    pending = [p for p in place("session", session).rglob("kb-pending-*") if p.is_file()]
    assert [p.read_text(encoding="utf-8").strip() for p in pending] == [territory]


def test_complying_clears_the_denial_budget(hooks: Path, session: str) -> None:
    """Otherwise the gate switches itself off after the third territory of a long session.

    The budget exists for a session that CANNOT reach the knowledge tools. An agent that
    answers every refusal is the opposite case, and counting its compliance against it was
    measured here: three territories, three denials, gate off — every refusal answered.
    """
    budget = place("session", session) / f"kb-denials-{PROJECT}"

    _gate(hooks, session, "cat services/graph-service/x.py")
    assert budget.exists() and budget.read_text().strip() == "1"

    _asked(hooks, session)
    assert not budget.exists(), "compliance did not clear the consecutive-refusal count"


def test_the_refusal_names_the_territory_to_the_agent(hooks: Path, session: str) -> None:
    """Read as the AGENT receives it, not as an exit code or a log line.

    The first version wrote `${TERRITORY:-this project}` into the message. The heredoc that
    builds it is quoted, so the shell expands nothing and Python does not expand shell syntax
    either — the agent got those characters verbatim, in the one sentence whose job is to
    name the subsystem it is being asked about.

    Everything else about the change had been checked: exit codes, hook logs, marker files,
    the refuse-ask-open cycle. None of that reads the text. Session 0d found it by being the
    reader, which is the only way this class is ever found.
    """
    payload = (
        f'{{"session_id":"{session}","tool_name":"Bash",'
        f'"tool_input":{{"command":"cat services/graph-service/x.py"}}}}'
    )
    result = subprocess.run(  # noqa: S603
        kb_gate(hooks),
        input=payload, capture_output=True, text=True, check=False,
        cwd=str(REPO), env={"PATH": "/usr/bin:/bin", "HOME": str(Path.home()),
                            "CLAUDE_PROJECT_DIR": str(REPO),
                            # The program reads its key beside the hooks root: a private one.
                            "AI_COUNCIL_HOOKS_ROOT": str(hooks.parent / "hooks-root"),
                            **hook_isolation_env()},
    )
    seen = result.stdout + result.stderr

    assert "services/graph-service" in seen, "the refusal does not say which subsystem"
    assert "${" not in seen, f"unexpanded shell syntax reached the agent: {seen[:200]}"
