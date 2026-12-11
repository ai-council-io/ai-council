"""Smoke legs 16zu (Council in pi), 16zv (Council in oh-my-pi), 16zw (Council in opencode) and 16zzi (Council
in Kilo Code), on a fake model (HK-6.6, HK-6.7, HK-7.35), go red on each promise they make.

The legs drive the real agents, which this gate cannot assume a machine has, so they are driven the way
``test_the_hermes_leg_sees_its_own_defect.py`` drives Hermes's: a real bash ``source``, the real
``pi_leg`` / ``omp_leg`` / ``opencode_leg``, the real judge (``scripts/internal/plugin_leg.py judge``) and
the real PASS/FAIL lines — and only ``_plugin_leg_drive``, the part that runs the agent, is replaced by evidence.

## The evidence is a real run's, trimmed

``plugin_leg_evidence/<agent>/`` holds what the drive left on 2026-11-23 against the dev stand with pi 1.6.0,
oh-my-pi 19.1.0 and opencode 2.3.2 (release builds in a sandbox, HK-D12): the installer's lines about the
agent, and the model request that carries the planted notice and Council's answer. Trimmed for the repository
and nothing else: the tool definitions keep only their names, the system prompt is gone, the stand's project
list is one project, and machine paths are neutral. pi lists Council's tools by name
(``mcp__ai_council__list_projects``), opencode too (``ai-council_list_projects``); oh-my-pi mounts them as
shell commands and the call is a ``bash``. opencode's plugin text lives in one model call only, so its notice
is in ``request-1.json`` and Council's answer in ``request-2.json``.

## The skill and the rules file (HK-7.13)

``plugin_leg_evidence/<agent>/model/request-90.json`` is from the runs of 2026-11-30 against the dev stand:
the text of the agent's system prompt that lists Council's skill (pi prints its ``<location>``; oh-my-pi
and opencode print no path) and holds Council's block from the agent's ``AGENTS.md``; the install lines
are that run's too, machine paths neutral.

## Kilo Code (HK-7.35 part 11)

``plugin_leg_evidence/kilo-code/`` is one run of 2026-12-02 against the dev stand with Kilo Code CLI 7.8.40
(the npm build in a sandbox, HK-D12), trimmed the same way: ``model/request-2.json`` holds the person's
message with the part Council's plugin added (the planted notice), Council's answer to ``list_projects``,
and of the system prompt only the instructions from ``~/.kilo/rules/ai-council.md`` and the skill list
entry of ``ai-council``.

## OpenClaw (HK-7.35 part 12)

``plugin_leg_evidence/openclaw/`` is one run of 2026-12-03 against the dev stand with OpenClaw 2026.12.1 (the
npm build in a sandbox, HK-D12), the plugin consented to as a person does after the install: ``model/request-2.json``
holds the person's message with the planted notice Council's plugin set before it, Council's answer to
``list_projects`` called through ``dispatch_action``, and of the system prompt only the lines around the skill
entry and the AGENTS.md block. OpenClaw's leg judges one promise more: ``openclaw[consent-named]``, that the
installer told the person OpenClaw's consent command.

## The mutations, each asserted to redden exactly its marker

    pi[installed] / omp[installed] / opencode[installed]   the installer did not name the agent with its levels
    pi[hook-text-reaches-the-model] / omp[…] / opencode[…] the planted notice is not in the request
    pi[call-reaches-council] / omp[…] / opencode[…]        list_projects was refused instead of answered
    pi[skill-reaches-the-model] / omp[…] / opencode[…]     the skill is not listed (pi: or not from its place)
    pi[rules-reach-the-model] / omp[…] / opencode[…]       no Council block naming the agent reached the model
    pi[self-update-runs] / omp[…] / opencode[…]            the start left no ``up-to-date`` verdict

## The working tree (HK-7.43)

pi, oh-my-pi, opencode, Kilo Code and OpenClaw reach Council through the hook program's MCP bridge, which each
starts in its working folder. ``mcp-seen.jsonl`` is what the recording proxy between the bridge and the stand wrote
on 2026-12-04 (pi 1.6.0, oh-my-pi 19.1.0, opencode 2.3.2, Kilo Code CLI 7.8.40, OpenClaw 2026.12.1; the stand's
archive with them on the bridge), the tree id neutral; ``evidence.json`` says the proxy recorded
(``mcp_recorded``). Two mutations each: a tool call that named no tree, and an entry left in the remote form an
earlier install wrote.

    pi[call-names-the-tree] / omp[…] / opencode[…] / kilo[…] / openclaw[…]
                                 no tool call through the bridge named a tree

## The session (HK-7.43)

The same runs' tool calls carry the agent's own session id from the marker the ``session-marker`` hook wrote
under the agent's process; ``evidence.json`` names the sessions the agent's own record holds (``sessions``:
pi's and oh-my-pi's session files, opencode's and Kilo's ``session`` tables, OpenClaw's ``session_nodes``),
from the runs of 2026-12-07 against the dev stand. An entry left in the remote form reddens the tree and the
session together: no bridge names either.

    pi[call-is-attributed] / omp[…] / opencode[…] / kilo[…] / openclaw[…]
                                 no tool call carried a session of the agent's own from the hook's marker

## The self-update (HK-7.34)

``evidence.json`` carries ``self_update``: the status line the start's self-update hook (pi's and
oh-my-pi's ``session_start``, opencode's ``plugin.setup``) left in the run's hooks root, from the runs of
2026-12-01 against the dev stand.
"""
from __future__ import annotations

import importlib
import json
import shutil
import subprocess
import sys
import textwrap
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.unit.test_release_gate import attribution_evidence

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "plugin-leg.sh"
EVIDENCE = Path(__file__).with_name("plugin_leg_evidence")
_MARKERS = {
    "pi": ("pi[installed]", "pi[hook-text-reaches-the-model]", "pi[call-reaches-council]",
           "pi[skill-reaches-the-model]", "pi[rules-reach-the-model]", "pi[self-update-runs]",
           "pi[call-names-the-tree]", "pi[call-is-attributed]"),
    "oh-my-pi": ("omp[installed]", "omp[hook-text-reaches-the-model]", "omp[call-reaches-council]",
                 "omp[skill-reaches-the-model]", "omp[rules-reach-the-model]", "omp[self-update-runs]",
                 "omp[call-names-the-tree]", "omp[call-is-attributed]"),
    "opencode": ("opencode[installed]", "opencode[hook-text-reaches-the-model]", "opencode[call-reaches-council]",
                 "opencode[skill-reaches-the-model]", "opencode[rules-reach-the-model]",
                 "opencode[self-update-runs]", "opencode[call-names-the-tree]", "opencode[call-is-attributed]"),
    "kilo-code": ("kilo[installed]", "kilo[hook-text-reaches-the-model]", "kilo[call-reaches-council]",
                  "kilo[skill-reaches-the-model]", "kilo[rules-reach-the-model]", "kilo[self-update-runs]",
                  "kilo[call-names-the-tree]", "kilo[call-is-attributed]"),
    "openclaw": ("openclaw[installed]", "openclaw[consent-named]", "openclaw[hook-text-reaches-the-model]",
                 "openclaw[call-reaches-council]", "openclaw[skill-reaches-the-model]",
                 "openclaw[rules-reach-the-model]", "openclaw[self-update-runs]", "openclaw[call-names-the-tree]",
                 "openclaw[call-is-attributed]"),
}
_SHARED = 6  # the promises every plugin leg judges; an agent may judge more of its own
_LEG = {"pi": "pi_leg", "oh-my-pi": "omp_leg", "opencode": "opencode_leg", "kilo-code": "kilo_leg",
        "openclaw": "openclaw_leg"}
_KILO_REQUEST = ("model", "request-2.json")
_PROJECTS = '<projects count=\\"1\\">'
_SKILL = "AI Council MCP tools to explore"


def test_every_leg_judges_the_shared_promises() -> None:
    shared = ("installed", "hook-text-reaches-the-model", "call-reaches-council", "skill-reaches-the-model",
              "rules-reach-the-model", "self-update-runs")
    assert len(shared) == _SHARED
    for markers in _MARKERS.values():
        assert {marker.split("[", 1)[1].rstrip("]") for marker in markers} >= set(shared), markers


def _run(tmp_path: Path, agent: str, mutate: Callable[[Path], None] | None = None) -> str:
    """Source the real leg with the drive replaced by the agent's evidence (after ``mutate``)."""
    recorded = tmp_path / "recorded"
    shutil.copytree(EVIDENCE / agent, recorded)
    if mutate is not None:
        mutate(recorded)
    driver = tmp_path / "driver.sh"
    driver.write_text(textwrap.dedent(f"""\
        set -uo pipefail
        PASS=0; FAIL=0; WARN=0; ERRORS=""; TOKEN=""
        SCRIPT_DIR={LEG.parent}
        c() {{ shift; echo "$*"; }}
        warn() {{ WARN=$((WARN + 1)); echo "WARN: $*"; }}
        source {LEG.parent / "agent-leg-lib.sh"}
        source {LEG}
        _plugin_leg_drive() {{ cp -r "{recorded}/." "$3/"; return 0; }}
        {_LEG[agent]} http://origin.invalid || true
        echo "TOTALS pass=$PASS fail=$FAIL warn=$WARN"
    """))
    proc = subprocess.run(  # noqa: S603 — fixed argv, no shell
        ["bash", str(driver)], cwd=str(REPO), capture_output=True, text=True, timeout=120, check=False,
        env={"PATH": "/usr/bin:/bin", "TMPDIR": str(tmp_path)},
    )
    return proc.stdout + proc.stderr


def _assert_only(out: str, agent: str, *reds: str) -> None:
    """``reds`` are the lines the leg prints on failure, spelled out at each call site: the marker gate
    reads its coverage from these literals."""
    reddened = set()
    for red in reds:
        assert red in out, out
        reddened.add(red.split("FAIL", 1)[1].strip())
    assert reddened <= set(_MARKERS[agent]), f"{reddened!r} are not all the leg's markers"
    for marker in _MARKERS[agent]:
        if marker not in reddened:
            assert f"PASS  {marker}" in out, f"{marker} did not pass:\n{out}"
    assert f"TOTALS pass={len(_MARKERS[agent]) - len(reds)} fail={len(reds)} warn=0" in out, out


def _replace(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text, f"control: {old!r} is in {path.name}"
    path.write_text(text.replace(old, new), encoding="utf-8")


def test_the_recorded_runs_pass_every_marker(tmp_path: Path) -> None:
    for agent in _MARKERS:
        out = _run(tmp_path / agent, agent)
        for marker in _MARKERS[agent]:
            assert f"PASS  {marker}" in out, out
        assert f"TOTALS pass={len(_MARKERS[agent])} fail=0 warn=0" in out, out


def test_an_installer_that_left_pi_s_extension_out_reddens_only_the_install(tmp_path: Path) -> None:
    out = _run(tmp_path, "pi", lambda d: _replace(d / "install.log", "Council installed hooks, mcp, skill, rules",
                                                  "Council installed mcp, skill, rules"))
    _assert_only(out, "pi", "FAIL  pi[installed]")


def test_an_installer_that_left_oh_my_pi_s_extension_out_reddens_only_the_install(tmp_path: Path) -> None:
    out = _run(tmp_path, "oh-my-pi", lambda d: _replace(d / "install.log", "Council installed hooks, mcp, skill, rules",
                                                        "Council installed mcp, skill, rules"))
    _assert_only(out, "oh-my-pi", "FAIL  omp[installed]")


def test_a_pi_extension_that_did_not_run_reddens_only_the_hook_text(tmp_path: Path) -> None:
    out = _run(tmp_path, "pi", lambda d: _replace(d / "model" / "request-1.json", "HK66-NOTICE-PROBE", "nothing"))
    _assert_only(out, "pi", "FAIL  pi[hook-text-reaches-the-model]")


def test_an_oh_my_pi_extension_that_did_not_run_reddens_only_the_hook_text(tmp_path: Path) -> None:
    out = _run(tmp_path, "oh-my-pi", lambda d: _replace(d / "model" / "request-1.json", "HK66-NOTICE-PROBE", "nothing"))
    _assert_only(out, "oh-my-pi", "FAIL  omp[hook-text-reaches-the-model]")


def test_a_refused_call_in_pi_reddens_only_the_call(tmp_path: Path) -> None:
    out = _run(tmp_path, "pi", lambda d: _replace(d / "model" / "request-1.json", _PROJECTS, "not connected"))
    _assert_only(out, "pi", "FAIL  pi[call-reaches-council]")


def test_a_refused_call_in_oh_my_pi_reddens_only_the_call(tmp_path: Path) -> None:
    out = _run(tmp_path, "oh-my-pi", lambda d: _replace(d / "model" / "request-1.json", _PROJECTS, "not connected"))
    _assert_only(out, "oh-my-pi", "FAIL  omp[call-reaches-council]")


def test_an_installer_that_left_opencode_s_plugin_out_reddens_only_the_install(tmp_path: Path) -> None:
    out = _run(tmp_path, "opencode", lambda d: _replace(d / "install.log", "Council installed hooks, mcp, skill, rules",
                                                        "Council installed mcp, skill, rules"))
    _assert_only(out, "opencode", "FAIL  opencode[installed]")


def test_an_opencode_plugin_that_did_not_run_reddens_only_the_hook_text(tmp_path: Path) -> None:
    out = _run(tmp_path, "opencode", lambda d: _replace(d / "model" / "request-1.json", "HK66-NOTICE-PROBE", "nothing"))
    _assert_only(out, "opencode", "FAIL  opencode[hook-text-reaches-the-model]")


def test_a_refused_call_in_opencode_reddens_only_the_call(tmp_path: Path) -> None:
    out = _run(tmp_path, "opencode", lambda d: _replace(d / "model" / "request-2.json", _PROJECTS, "not connected"))
    _assert_only(out, "opencode", "FAIL  opencode[call-reaches-council]")

def test_a_skill_pi_lists_from_another_place_reddens_only_its_skill(tmp_path: Path) -> None:
    out = _run(tmp_path, "pi", lambda d: _replace(d / "model" / "request-90.json",
                                                  "/.pi/agent/skills/ai-council/SKILL.md",
                                                  "/.agents/skills/ai-council/SKILL.md"))
    _assert_only(out, "pi", "FAIL  pi[skill-reaches-the-model]")


def test_a_skill_pi_does_not_list_reddens_only_its_skill(tmp_path: Path) -> None:
    out = _run(tmp_path, "pi", lambda d: _replace(d / "model" / "request-90.json", _SKILL, "a skill of theirs"))
    _assert_only(out, "pi", "FAIL  pi[skill-reaches-the-model]")


def test_a_skill_oh_my_pi_does_not_list_reddens_only_its_skill(tmp_path: Path) -> None:
    out = _run(tmp_path, "oh-my-pi", lambda d: _replace(d / "model" / "request-90.json", _SKILL, "a skill of theirs"))
    _assert_only(out, "oh-my-pi", "FAIL  omp[skill-reaches-the-model]")


def test_a_skill_quoted_only_in_a_request_without_tools_is_not_counted() -> None:
    """oh-my-pi 19.1.0 asks the model to compress each skill's description in a housekeeping request of
    its own — no tools, and no list of the turn's skills. The skill's text standing there is not the
    skill reaching the model, and the judge reads the turn's requests only (HK-7.13)."""
    sys.path.insert(0, str(REPO / "scripts" / "internal"))
    leg_context = importlib.import_module("leg_context")  # the leg's own module, from its own directory

    housekeeping = {"messages": [{"role": "user", "content": f"Compress into one routing hint. Skill: ai-council\n"
                                                             f"Description: Use the {_SKILL}, understand."}]}
    assert leg_context.skill([housekeeping], None) != "ok"
    assert leg_context.skill([{**housekeeping, "tools": [{"type": "function"}]}], None) == "ok", "control"


def test_a_skill_opencode_does_not_list_reddens_only_its_skill(tmp_path: Path) -> None:
    out = _run(tmp_path, "opencode", lambda d: _replace(d / "model" / "request-90.json", _SKILL, "a skill of theirs"))
    _assert_only(out, "opencode", "FAIL  opencode[skill-reaches-the-model]")


def test_rules_without_council_s_block_for_pi_redden_only_its_rules(tmp_path: Path) -> None:
    out = _run(tmp_path, "pi", lambda d: _replace(d / "model" / "request-90.json", "AI Council is connected to pi ",
                                                  "AI Council is connected to Codex "))
    _assert_only(out, "pi", "FAIL  pi[rules-reach-the-model]")


def test_rules_without_council_s_block_for_oh_my_pi_redden_only_its_rules(tmp_path: Path) -> None:
    """The shape oh-my-pi would show if Council's block reached it from another agent's file — the
    block names that agent, not oh-my-pi."""
    out = _run(tmp_path, "oh-my-pi", lambda d: _replace(d / "model" / "request-90.json",
                                                        "AI Council is connected to oh-my-pi",
                                                        "AI Council is connected to Codex"))
    _assert_only(out, "oh-my-pi", "FAIL  omp[rules-reach-the-model]")


def test_rules_without_council_s_block_for_opencode_redden_only_its_rules(tmp_path: Path) -> None:
    out = _run(tmp_path, "opencode", lambda d: _replace(d / "model" / "request-90.json",
                                                        "AI Council is connected to opencode",
                                                        "AI Council is connected to Codex"))
    _assert_only(out, "opencode", "FAIL  opencode[rules-reach-the-model]")


def _unchecked(d: Path) -> None:
    _replace(d / "evidence.json", "verdict=up-to-date", "verdict=unreachable")


def test_a_pi_start_that_checked_nothing_reddens_only_the_self_update(tmp_path: Path) -> None:
    _assert_only(_run(tmp_path, "pi", _unchecked), "pi", "FAIL  pi[self-update-runs]")


def test_an_oh_my_pi_start_that_checked_nothing_reddens_only_the_self_update(tmp_path: Path) -> None:
    _assert_only(_run(tmp_path, "oh-my-pi", _unchecked), "oh-my-pi", "FAIL  omp[self-update-runs]")


def test_an_opencode_start_that_checked_nothing_reddens_only_the_self_update(tmp_path: Path) -> None:
    """opencode has no session start: the check is its plugin's load, ``plugin.setup``."""
    _assert_only(_run(tmp_path, "opencode", _unchecked), "opencode", "FAIL  opencode[self-update-runs]")


def test_an_installer_that_left_kilo_s_plugin_out_reddens_only_the_install(tmp_path: Path) -> None:
    out = _run(tmp_path, "kilo-code", lambda d: _replace(d / "install.log",
                                                         "Council installed hooks, mcp, skill, rules",
                                                         "Council installed mcp, skill, rules"))
    _assert_only(out, "kilo-code", "FAIL  kilo[installed]")


def test_a_kilo_plugin_that_did_not_run_reddens_only_the_hook_text(tmp_path: Path) -> None:
    out = _run(tmp_path, "kilo-code", lambda d: _replace(d.joinpath(*_KILO_REQUEST),
                                                         "smoke-plugin-notice-14875e7b1d07", "nothing"))
    _assert_only(out, "kilo-code", "FAIL  kilo[hook-text-reaches-the-model]")


def test_a_refused_call_in_kilo_reddens_only_the_call(tmp_path: Path) -> None:
    out = _run(tmp_path, "kilo-code", lambda d: _replace(d.joinpath(*_KILO_REQUEST), _PROJECTS, "not connected"))
    _assert_only(out, "kilo-code", "FAIL  kilo[call-reaches-council]")


def test_a_skill_kilo_does_not_list_reddens_only_its_skill(tmp_path: Path) -> None:
    out = _run(tmp_path, "kilo-code", lambda d: _replace(d.joinpath(*_KILO_REQUEST), _SKILL, "a skill of theirs"))
    _assert_only(out, "kilo-code", "FAIL  kilo[skill-reaches-the-model]")


def test_rules_without_council_s_block_for_kilo_redden_only_its_rules(tmp_path: Path) -> None:
    out = _run(tmp_path, "kilo-code", lambda d: _replace(d.joinpath(*_KILO_REQUEST),
                                                         "AI Council is connected to Kilo Code",
                                                         "AI Council is connected to Codex"))
    _assert_only(out, "kilo-code", "FAIL  kilo[rules-reach-the-model]")


def test_a_kilo_plugin_load_that_checked_nothing_reddens_only_the_self_update(tmp_path: Path) -> None:
    """Kilo, like opencode, checks at its plugin's load, ``plugin.setup``."""
    _assert_only(_run(tmp_path, "kilo-code", _unchecked), "kilo-code", "FAIL  kilo[self-update-runs]")


def _treeless(d: Path) -> None:
    seen = d / "mcp-seen.jsonl"
    rows = [json.loads(line) for line in seen.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert any(row.get("method") == "tools/call" and row.get("tree") for row in rows), "control: a call named one"
    seen.write_text("".join(json.dumps({**row, "tree": ""}) + "\n" for row in rows), encoding="utf-8")


def _remote(d: Path) -> None:
    _replace(d / "evidence.json", '"mcp_recorded": true', '"mcp_recorded": false')


_TREE = [("pi", "FAIL  pi[call-names-the-tree]"), ("oh-my-pi", "FAIL  omp[call-names-the-tree]"),
         ("opencode", "FAIL  opencode[call-names-the-tree]"), ("kilo-code", "FAIL  kilo[call-names-the-tree]"),
         ("openclaw", "FAIL  openclaw[call-names-the-tree]")]


@pytest.mark.parametrize(("agent", "red"), _TREE, ids=[agent for agent, _ in _TREE])
def test_a_tool_call_that_named_no_working_tree_reddens_only_the_tree(tmp_path: Path, agent: str, red: str) -> None:
    """The bridge ran, but where it was started is not a tree it measured: Council's write lands on no branch."""
    _assert_only(_run(tmp_path, agent, _treeless), agent, red)


_ATTRIBUTED = {"pi": "FAIL  pi[call-is-attributed]", "oh-my-pi": "FAIL  omp[call-is-attributed]",
               "opencode": "FAIL  opencode[call-is-attributed]", "kilo-code": "FAIL  kilo[call-is-attributed]",
               "openclaw": "FAIL  openclaw[call-is-attributed]"}


@pytest.mark.parametrize(("agent", "red"), _TREE, ids=[agent for agent, _ in _TREE])
def test_a_server_entry_left_in_the_remote_form_reddens_the_tree_and_the_session(
    tmp_path: Path, agent: str, red: str,
) -> None:
    """An install before HK-7.43 wrote Council's server as a remote one: calls reach Council, naming neither
    the tree nor the session."""
    _assert_only(_run(tmp_path, agent, _remote), agent, red, _ATTRIBUTED[agent])


_SESSION_BREAKS = {"no-session": attribution_evidence.no_session, "unverified": attribution_evidence.unverified,
                   "another-agent-s": attribution_evidence.another_agent_s("sessions")}


@pytest.mark.parametrize("broken", sorted(_SESSION_BREAKS))
@pytest.mark.parametrize("agent", sorted(_ATTRIBUTED))
def test_a_tool_call_without_the_agent_s_session_from_the_marker_reddens_only_the_session(
    tmp_path: Path, agent: str, broken: str,
) -> None:
    """No marker under the agent's process, a session the bridge could not check, or a session the agent's own
    record does not name: the call is not the agent's session's."""
    _assert_only(_run(tmp_path, agent, _SESSION_BREAKS[broken]), agent, _ATTRIBUTED[agent])


def test_a_drive_that_failed_reddens_every_marker_with_its_cause(tmp_path: Path) -> None:
    def failed(d: Path) -> None:
        (d / "evidence.json").write_text(json.dumps({"error": "the drive failed: HTTP Error 401"}))

    for agent in _MARKERS:
        out = _run(tmp_path / agent, agent, failed)
        assert f"TOTALS pass=0 fail={len(_MARKERS[agent])} warn=0" in out, out
        assert out.count("HTTP Error 401") == len(_MARKERS[agent]), out


def test_a_machine_without_the_agent_is_told_and_judges_nothing(tmp_path: Path) -> None:
    def skipped(d: Path) -> None:
        (d / "evidence.json").write_text(json.dumps({"skipped": "pi is not on this machine"}))

    for agent in _MARKERS:
        out = _run(tmp_path / agent, agent, skipped)
        assert "TOTALS pass=0 fail=0 warn=1" in out, out
        assert "is not on this machine" in out and "NOT verified" in out, out


def test_an_installer_that_left_openclaw_s_plugin_out_reddens_only_the_install(tmp_path: Path) -> None:
    out = _run(tmp_path, "openclaw", lambda d: _replace(d / "install.log",
                                                        "Council installed hooks, mcp, skill, rules",
                                                        "Council installed mcp, skill, rules"))
    _assert_only(out, "openclaw", "FAIL  openclaw[installed]")


def test_an_installer_that_kept_the_consent_command_to_itself_reddens_only_the_consent(tmp_path: Path) -> None:
    out = _run(tmp_path, "openclaw", lambda d: _replace(d / "install.log", "--accept-capabilities", "--yes"))
    _assert_only(out, "openclaw", "FAIL  openclaw[consent-named]")


def test_an_openclaw_plugin_that_did_not_run_reddens_only_the_hook_text(tmp_path: Path) -> None:
    out = _run(tmp_path, "openclaw", lambda d: _replace(d.joinpath(*_KILO_REQUEST),
                                                        "smoke-plugin-notice-6f1c670991b7", "nothing"))
    _assert_only(out, "openclaw", "FAIL  openclaw[hook-text-reaches-the-model]")


def test_a_refused_call_in_openclaw_reddens_only_the_call(tmp_path: Path) -> None:
    # OpenClaw hands an MCP answer on inside a JSON result of its own, one more layer of escaping.
    out = _run(tmp_path, "openclaw", lambda d: _replace(d.joinpath(*_KILO_REQUEST), "<projects", "not connected"))
    _assert_only(out, "openclaw", "FAIL  openclaw[call-reaches-council]")


def test_a_skill_openclaw_does_not_list_reddens_only_its_skill(tmp_path: Path) -> None:
    out = _run(tmp_path, "openclaw", lambda d: _replace(d.joinpath(*_KILO_REQUEST), _SKILL, "a skill of theirs"))
    _assert_only(out, "openclaw", "FAIL  openclaw[skill-reaches-the-model]")


def test_rules_without_council_s_block_for_openclaw_redden_only_its_rules(tmp_path: Path) -> None:
    out = _run(tmp_path, "openclaw", lambda d: _replace(d.joinpath(*_KILO_REQUEST),
                                                        "AI Council is connected to OpenClaw",
                                                        "AI Council is connected to Codex"))
    _assert_only(out, "openclaw", "FAIL  openclaw[rules-reach-the-model]")


def test_an_openclaw_plugin_load_that_checked_nothing_reddens_only_the_self_update(tmp_path: Path) -> None:
    """OpenClaw, like Kilo, checks at its plugin's load, ``plugin.setup``."""
    _assert_only(_run(tmp_path, "openclaw", _unchecked), "openclaw", "FAIL  openclaw[self-update-runs]")
