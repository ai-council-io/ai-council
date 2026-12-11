"""Two agents inside ONE conversation must not share the state that answers "has X been seen?".

`session_id` is the parent's for a subagent — measured, not assumed, on 87 live payloads out of
6184 parsed from the hook log (`knowledge/note/727c3d5539134da08e0dfa745250470c`):

    keys present ONLY in a subagent payload:  agent_id, agent_type   (exactly two)
    agent_id shape:                           17 characters, always [0-9a-f]
    subagent session_id:                      also seen on main-agent payloads
    hook_event_name for a subagent:           PreToolUse, PostToolUse — and nothing else

So the per-session rule (`per-session-hook-state-must-be-keyed-by-session-id-never-a-global-file`)
is satisfied and the collision happens one level down: context delivered to one agent closes the
dedup for another, a rulebook marker set by one silences it for the rest, and the KB gate opened
by one opens it for all. This file pins the split; reading `agent_id` off a payload is the
adapters' (`council-hooks/tests/dialects.rs`, `kb_marker.rs`).

The main agent keeps the session's own paths — no migration, and nothing to re-key on upgrade.
Only a subagent gets a directory of its own, under the session's, so one purge still drops
everything and needs no second sweep. The program names the directories (`council-hooks place
session S`, `place agent S A`; `window::agent_dir`), and the tests ask it.

`agent_id` is a PATH INPUT exactly like `session_id`, which once reached `rm -rf` unchecked
(`knowledge/decision/8687a2d41b4b4223bfee5b79deb261a9`). It gets the same one-segment guard — and
refuses into a NAMED bucket rather than into the session's own directory, so a malformed id can
never be mistaken for the main agent.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tests import council_hooks_program
from tests.hook_invocation_gate import hook_isolation_env


def _place(root: Path, *what: str) -> str:
    """What the program names (and creates) under the state root `root`."""
    proc = subprocess.run(  # noqa: S603 — the program built from this tree
        [str(council_hooks_program.program()), "place", *what],
        env={"PATH": "/usr/bin:/bin", **hook_isolation_env(), "AI_COUNCIL_STATE_ROOT": str(root),
             "AI_COUNCIL_HOOKS_ROOT": f"{root}.hooks-root"},
        capture_output=True, text=True, check=False, timeout=30,
    )
    assert proc.returncode == 0, f"place {what}\nstderr: {proc.stderr}"
    return proc.stdout.strip()


def _session(root: Path, session: str) -> str:
    return _place(root, "session", session)


def _agent(root: Path, session: str, agent: str) -> str:
    return _place(root, "agent", session, agent)


class TestTheMainAgentIsUnchanged:
    def test_no_agent_id_means_the_session_s_own_directory(self, tmp_path: Path) -> None:
        """No migration: every marker the main agent already wrote stays where it is."""
        agent_dir = _agent(tmp_path, "sess-1", "")
        session_dir = _session(tmp_path, "sess-1")
        assert agent_dir == session_dir


class TestASubagentGetsItsOwn:
    def test_the_directory_sits_under_the_session_s(self, tmp_path: Path) -> None:
        """Under, not beside: one purge of the session still drops every agent's state, so the
        sweep needs no second rule."""
        session_dir = _session(tmp_path, "sess-1")
        agent_dir = _agent(tmp_path, "sess-1", "ad4cfebcf6309a7d0")
        assert agent_dir == f"{session_dir}/agents/ad4cfebcf6309a7d0"
        assert Path(agent_dir).is_dir(), "created on demand, like the session's own"

    def test_two_agents_do_not_share(self, tmp_path: Path) -> None:
        first = _agent(tmp_path, "sess-1", "aaaaaaaaaaaaaaaaa")
        second = _agent(tmp_path, "sess-1", "bbbbbbbbbbbbbbbbb")
        session_dir = _session(tmp_path, "sess-1")
        assert first != second
        assert session_dir not in (first, second), (
            "an agent must not be handed the main agent's directory"
        )

    def test_the_same_agent_in_two_sessions_does_not_share(self, tmp_path: Path) -> None:
        """`agent_id` is unique per subagent RUN, but nothing says it is unique across
        conversations — and the session is the outer key either way."""
        here = _agent(tmp_path, "sess-1", "ad4cfebcf6309a7d0")
        there = _agent(tmp_path, "sess-2", "ad4cfebcf6309a7d0")
        assert here != there


class TestAMalformedIdReachesNothing:
    @pytest.mark.parametrize(
        "agent_id",
        [
            "../victim", "a/../../victim", "sub/dir", "..", ".", "/abs",
            # The four below are refused by the PLAIN-NAME rule and not by a
            # one-segment rule, so they are what separates the two. Without them the
            # stricter guard could be weakened back to "no slash" and every assertion
            # here would stay green — the gap is only visible by naming an input on
            # which the weaker version answers differently.
            "a b", "a*b", "a$b", "a\nb",
        ],
        ids=[
            "climbs", "climbs-deeper", "nested", "dotdot", "dot", "absolute",
            "space", "glob", "dollar", "newline",
        ],
    )
    def test_it_lands_in_a_named_bucket_inside_the_session(
        self, tmp_path: Path, agent_id: str,
    ) -> None:
        """The discriminating input is `../victim`: a guard refusing only the literal `..`
        passes it, and that is the form that actually deleted something last time.

        It refuses into `_unnamed` rather than into the session's own directory, because
        "this id is unusable" and "this is the main agent" must not become the same answer —
        a subagent would otherwise write into the main agent's state on a malformed payload.
        """
        session_dir = _session(tmp_path, "sess-1")
        got = _agent(tmp_path, "sess-1", agent_id)
        assert got == f"{session_dir}/agents/_unnamed"
        assert not (tmp_path.parent / "victim").exists()

    def test_two_different_malformed_ids_share_the_refusal_bucket(self, tmp_path: Path) -> None:
        """Deliberate, and the same choice the session's directory already makes for a malformed
        session id: two ids we cannot use must not quietly get separate directories that LOOK
        like their own."""
        first = _agent(tmp_path, "sess-1", "'../a'")
        second = _agent(tmp_path, "sess-1", "'b/c'")
        assert first == second


class TestOnePurgeStillClearsEverything:
    def test_dropping_the_session_drops_its_agents(self, tmp_path: Path) -> None:
        agent_dir = _agent(tmp_path, "sess-1", "ad4cfebcf6309a7d0")
        Path(agent_dir, "kb-ok-proj").write_text("x", encoding="utf-8")
        env = {"PATH": "/usr/bin:/bin", **hook_isolation_env(), "AI_COUNCIL_STATE_ROOT": str(tmp_path)}
        assert council_hooks_program.purge(env, "sess-1").returncode == 0
        assert not Path(agent_dir).exists()
