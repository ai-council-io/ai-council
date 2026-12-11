"""A host job's tool surface is CLOSED, and its allowlist is what closes it.

Until 2026-09-09 `build_agent_argv` passed `--permission-mode bypassPermissions`
and relied on `--allowedTools` to keep an unattended agent harmless. ADR-055's
"invariant 3", three comments in this service and a knowledge entry all said so.
None of them was ever checked, and the property was false: under that mode the
allowlist constrains nothing, because the mode's whole meaning is that no tool
call is checked against anything.

Measured with one probe in both modes — an MCP server with two tools, one named
in `--allowedTools` and one not:

    --permission-mode default            allowed: ran   not allowed: permission_denied
    --permission-mode bypassPermissions  allowed: ran   not allowed: RAN

The allowed tool ran in BOTH cells. That control is what makes "denied" a fact
about the allowlist rather than about a broken probe.

What it cost across 67 ticket-distill runs, counted from the transcripts: 120
Bash calls, 20 Edits, 11 Writes, 4 subagent spawns, 3 cross-session messages and
one `delete_knowledge` — none of them in any allowlist. One run wrote a scratch
file into an unrelated repository on the operator's disk.

## What these tests are, and are not

They cannot re-run the probe: it needs a live `claude` and costs a model call per
cell, so it is written down above rather than executed here. What they hold is
the half a unit test CAN hold — that the argv this project builds carries no mode
that would make the allowlist decorative again, and that no job's allowlist names
a tool the deny list removes.

The second half is derived from the JOBS rather than from a list of them: a new
job declaring `Bash` fails here without anyone remembering to extend a registry,
which is the shape this project requires of a gate.
"""

from __future__ import annotations

from types import ModuleType

import pytest
from agent_job_worker.agent_runner import DENIED_TOOLS, SUBAGENT_TOOLS, build_agent_argv

from tests.unit.test_agent_job_worker.build_population import worker_modules

_TOOLS = "Read,mcp__ai-council__store_knowledge"


def _argv(**overrides: str) -> list[str]:
    kwargs: dict[str, str] = {
        "claude_binary": "claude", "model": "m",
        "mcp_config_path": "", "allowed_tools": "",
    }
    kwargs.update(overrides)
    return build_agent_argv(**kwargs)  # type: ignore[arg-type]


def _flag_value(argv: list[str], flag: str) -> str | None:
    """The value following `flag`, or None when it is absent.

    Reads the PAIR, never mere presence: `"--disallowedTools" in argv` cannot tell
    a full deny list from an empty one, and an empty one is the failure.
    """
    if flag not in argv:
        return None
    index = argv.index(flag)
    return argv[index + 1] if index + 1 < len(argv) else None


_POSTURES = [
    ("one-shot text, no tools", {}),
    ("job with tools", {"allowed_tools": _TOOLS}),
    ("job with tools and MCP", {"allowed_tools": _TOOLS, "mcp_config_path": "/m.json"}),
]


@pytest.mark.parametrize(("posture", "overrides"), _POSTURES)
def test_no_posture_widens_the_permission_mode(
    posture: str, overrides: dict[str, str],
) -> None:
    """Every posture, because a mode restored on one of three restores the defect."""
    argv = _argv(**overrides)
    assert "bypassPermissions" not in argv, posture
    assert _flag_value(argv, "--permission-mode") is None, posture


@pytest.mark.parametrize(("posture", "overrides"), _POSTURES)
def test_the_destructive_tools_are_removed_in_every_posture(
    posture: str, overrides: dict[str, str],
) -> None:
    """The deny list rides both postures, whole.

    It is not the guarantee — the mode is — but a half-applied one would be worse
    than none: to the next reader it would look as though the surface were handled.
    """
    removed = set((_flag_value(_argv(**overrides), "--disallowedTools") or "").split(","))
    assert set(DENIED_TOOLS.split(",")) <= removed, posture


@pytest.mark.parametrize(("posture", "overrides"), _POSTURES)
def test_a_job_that_does_not_declare_subagents_cannot_spawn_one(
    posture: str, overrides: dict[str, str],
) -> None:
    """`--allowedTools` does NOT keep a parent from spawning a subagent — measured, not assumed.

    The knowledge reviewer never declared `Task` or `Agent`, and over the 14 days to 2026-10-23
    its runs called `Agent` 531 times; 530 ran, starting 397 subagents that made 12 392 tool calls
    of their own (claude 2.1.309, counted from the run transcripts). So the spawn is withheld where
    it binds the parent AND its children — the deny list — for every job that did not ask for it.
    """
    removed = set((_flag_value(_argv(**overrides), "--disallowedTools") or "").split(","))
    assert set(SUBAGENT_TOOLS) <= removed, posture


def test_a_job_that_declares_subagents_keeps_them() -> None:
    """The control: a job that asked for subagents is not refused them by the same rule."""
    argv = _argv(allowed_tools=f"Read,{','.join(SUBAGENT_TOOLS)}")
    removed = set((_flag_value(argv, "--disallowedTools") or "").split(","))
    assert not set(SUBAGENT_TOOLS) & removed, removed


#: Every tool the 2026-09-08 transcripts show an unattended job reaching for.
#: The population is fixed — it is a record of what happened, not a policy — and
#: what may change is where each name ENDS UP.
_OBSERVED_IN_THE_INCIDENT = (
    "Bash", "Write", "Edit", "Task", "Agent", "WebFetch", "SendMessage",
)


def test_every_tool_the_incident_named_is_accounted_for() -> None:
    """The positive control for the two tests above.

    Both of them pass against a `DENIED_TOOLS` of `"Bash"` alone, and one passes
    against `""`. This row is what notices.

    It asks for ACCOUNTING rather than denial, and the difference is the point.
    `WebFetch` was denied until 2026-09-09 and is now granted to the ticket
    distiller by the tree owner's decision — a legitimate move, since the parent
    agent's calls are bound by `--allowedTools`. Demanding denial would have made
    that deliberate grant look like a gate to edit out of the way. Demanding that
    the name appear on ONE of the two sides keeps the thing this control is for:
    a tool observed doing damage cannot quietly leave both.
    """
    denied = set(DENIED_TOOLS.split(","))
    granted = {
        tool.strip()
        for allowlist in _declared_allowlists().values()
        for tool in allowlist.split(",")
    }
    for observed in _OBSERVED_IN_THE_INCIDENT:
        assert observed in denied or observed in granted, (
            f"{observed} was observed in the 2026-09-08 incident and is now neither "
            "denied nor declared by any job — it left the record silently"
        )


def test_a_grant_and_a_denial_are_both_reachable_states() -> None:
    """The control's own control: it must be able to see both answers.

    If every observed tool were denied, the accounting assertion above would be
    satisfied by the deny list alone and could not tell a grant from an omission.
    Today exactly one name sits on the granted side, and that is what proves the
    other half of the disjunction is live rather than decorative.
    """
    denied = set(DENIED_TOOLS.split(","))
    granted = {
        tool.strip()
        for allowlist in _declared_allowlists().values()
        for tool in allowlist.split(",")
    }
    observed = set(_OBSERVED_IN_THE_INCIDENT)

    assert observed & denied, "nothing observed is denied — the deny list is empty"
    assert observed & granted, (
        "nothing observed is granted, so the accounting test above cannot "
        "distinguish a deliberate grant from a name that fell out of both sides"
    )


def _job_modules() -> tuple[ModuleType, ...]:
    """Every module of the worker this build runs, imported — the population, not a list of it.

    Derived by walking the packages (`build_population`): the author who adds a job with `Bash` in
    its allowlist is the same author who would forget to add it to a hand-kept list, which is the
    failure this project has written down twice.
    """
    return worker_modules()


def _declared_allowlists() -> dict[str, str]:
    """`{module.CONSTANT: value}` for every `*_ALLOWED_TOOLS` a job declares."""
    out: dict[str, str] = {}
    for module in _job_modules():
        for name in dir(module):
            if name.endswith("_ALLOWED_TOOLS"):
                value = getattr(module, name)
                if isinstance(value, str):
                    out[f"{module.__name__}.{name}"] = value
    return out


def test_the_population_of_allowlists_is_not_empty() -> None:
    """Positive control: the walk finds jobs at all.

    Without this the test below is loudest exactly when the import walk breaks —
    zero allowlists inspected, zero violations found, green.
    """
    assert _declared_allowlists(), "no *_ALLOWED_TOOLS found — the walk is broken"


def test_no_job_asks_for_a_tool_the_deny_list_removes() -> None:
    """A declared allowlist and the deny list must not contradict each other.

    A job naming `Bash` today would not GET Bash — `--disallowedTools` wins — so
    the damage is not a hole but a lie: the allowlist would read as that job's
    surface while the surface was something else. Whichever way such a conflict is
    resolved, a person has to resolve it.
    """
    denied = set(DENIED_TOOLS.split(","))
    for where, allowlist in _declared_allowlists().items():
        overlap = {t.strip() for t in allowlist.split(",")} & denied
        assert not overlap, f"{where} declares {sorted(overlap)}, which is denied"


# ---------------------------------------------------------------------------
# Subagents, restored 2026-09-09 — and what that makes load-bearing
# ---------------------------------------------------------------------------

#: Built-ins whose effect OUTLIVES the run or leaves the host, read off the CLI's
#: own `system/init` enumeration on claude 2.1.266 (26 built-ins) rather than
#: recalled. They matter because of a measured asymmetry: `--allowedTools` binds a
#: subagent for MCP tools and does NOT bind it for at least some built-ins (a
#: subagent called `Glob`, absent from the list, and it ran), while
#: `--disallowedTools` binds both. So for a built-in the deny list is the ONLY
#: lever a job has over what its subagents can do.
_EFFECTS_THAT_OUTLIVE_THE_RUN = (
    "CronCreate", "CronDelete", "RemoteTrigger", "PushNotification",
    "ScheduleWakeup", "EnterWorktree", "ExitWorktree", "Workflow",
)


def test_a_job_that_spawns_subagents_declares_both_spellings() -> None:
    """`Task` and `Agent` are one capability the CLI names two ways.

    A job declaring one and not the other declares a surface it will not get, and
    the mismatch is invisible: the spawn either works or is denied depending on
    which name the model reaches for.
    """
    assert set(SUBAGENT_TOOLS) == {"Task", "Agent"}, SUBAGENT_TOOLS
    for where, allowlist in _declared_allowlists().items():
        names = {t.strip() for t in allowlist.split(",")}
        spelled = names & set(SUBAGENT_TOOLS)
        assert spelled in (set(), set(SUBAGENT_TOOLS)), (
            f"{where} declares {sorted(spelled)} — both spellings or neither"
        )


def test_the_deny_list_covers_what_a_subagent_could_otherwise_reach() -> None:
    """The price of having subagents, asserted rather than remembered.

    Every name here is a built-in the allowlist cannot withhold from a subagent.
    Dropping one does not fail anything else in this file: the parent still cannot
    call it, the job's allowlist still reads as narrow, and only a spawned
    subagent would ever find the hole.
    """
    denied = set(DENIED_TOOLS.split(","))
    missing = [t for t in _EFFECTS_THAT_OUTLIVE_THE_RUN if t not in denied]
    assert not missing, (
        f"{missing} can be reached by a subagent of any job that spawns one — "
        "the allowlist does not bind built-ins there, so the deny list must"
    )


def test_that_rule_is_not_vacuous_because_a_job_really_does_spawn() -> None:
    """The control. With no job spawning, the test above guards nothing.

    It is deliberately a separate row: were subagents withdrawn again, this fails
    and whoever withdraws them decides what to do with the deny-list entries,
    rather than leaving a rule that reads as protection over an empty case.
    """
    spawners = [
        where
        for where, allowlist in _declared_allowlists().items()
        if set(SUBAGENT_TOOLS) & {t.strip() for t in allowlist.split(",")}
    ]
    assert spawners, (
        "no job declares subagents, so the deny-list rule above is vacuous — "
        "decide deliberately whether those entries still earn their place"
    )


def test_a_spawning_job_leaves_no_lasting_built_in_to_its_subagents() -> None:
    """The PROPERTY, not the coincidence that one job happens to declare each name.

    An earlier version of this row asserted cardinality — "each restored name is
    declared by exactly one job" — and a peer session showed it was a proxy that
    fails in both directions:

        a job that spawns but does NOT declare a lasting built-in
            -> cardinality green, the hole open
        a SECOND job taking WebFetch while spawning nothing
            -> cardinality red, nothing actually wrong

    The second is the worse half: a false red gets "fixed" by editing the number,
    which turns a deliberate grant into a constant bump. So the assertion is keyed
    on the thing that makes the hole reachable at all.

    The property, straight from the measurement in `_EFFECTS_THAT_OUTLIVE_THE_RUN`:
    `--allowedTools` does not bind a subagent for built-ins, `--disallowedTools`
    does. So for EVERY job that can spawn, a built-in whose effect outlives the run
    must be denied outright — or declared by that job, which is a deliberate grant
    that reaches its subagents too and should read as one.

    A job that does not declare subagents is silent here, and NOT because its
    allowlist binds the spawn — it does not (531 undeclared `Agent` calls of the
    knowledge reviewer ran in 14 days, `test_a_job_that_does_not_declare_subagents_
    cannot_spawn_one`) — but because the runner's deny list removes the spawn from
    every such job (`agent_runner._denied_for`).
    """
    denied = set(DENIED_TOOLS.split(","))
    spawners = {
        where: {t.strip() for t in allowlist.split(",")}
        for where, allowlist in _declared_allowlists().items()
        if set(SUBAGENT_TOOLS) & {t.strip() for t in allowlist.split(",")}
    }
    assert spawners, (
        "no job spawns subagents, so this row guards nothing — if that is "
        "deliberate, decide what the lasting-effect denials are still for"
    )
    for where, declared in spawners.items():
        unaccounted = [
            tool
            for tool in _EFFECTS_THAT_OUTLIVE_THE_RUN
            if tool not in denied and tool not in declared
        ]
        assert not unaccounted, (
            f"{where} can spawn subagents, and {unaccounted} is neither denied nor "
            "declared by it. A subagent is not bound by the allowlist for built-ins, "
            "so an undeclared one is reachable there with an effect that outlives "
            "the run. Deny it, or declare it deliberately in this job."
        )


def test_the_restore_actually_landed_somewhere() -> None:
    """The control for the row above, and for the restore itself.

    Without it the property is satisfied by a tree where nobody spawns and nobody
    fetches — every assertion green because the feature quietly went away. This says
    the names the owner asked for on 2026-09-09 are declared by SOME job, without
    saying how many, which is the part that turned out to be nobody's business.
    """
    declared = {
        tool.strip()
        for allowlist in _declared_allowlists().values()
        for tool in allowlist.split(",")
    }
    for name in ("WebFetch", *SUBAGENT_TOOLS):
        assert name in declared, (
            f"{name} was restored to a job's allowlist by the tree owner's decision "
            "and is now declared nowhere — the restore did not hold"
        )
