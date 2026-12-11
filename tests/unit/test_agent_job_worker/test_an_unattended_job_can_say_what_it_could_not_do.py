"""Every host job that is allowed tools can also say when a tool was not enough.

## What this gate is for

A host job runs with nobody watching. The runner records `refused_tools` — WHICH tool
the agent reached for and did not get — and that is the whole of the passive signal.
It cannot say why the agent wanted it, and it cannot say what the agent built instead;
neither is observable from outside the model. The measured incident: a job could not
write knowledge on the branch it was told to use, so it wrote a scratch file into an
unrelated repository. The workaround left a trace. The reason for it left none.

So the property is: **a job that is trusted with tools is also given the one tool that
lets it complain, and its prompt tells it to.** Both halves are needed and they fail
differently — a tool nobody mentions in a one-shot headless prompt is very rarely
called, and an instruction to call a tool the allowlist denies produces a refusal the
model then has to work around, which is the same defect one turn later.

## Why the population is derived

A list of "jobs that must grant it" is the registry this project's rules forbid: job
N+1 arrives, nobody opens this file, the gate stays green and the new job is mute. So
the allowlists are discovered by walking the worker package, and a job that does not
grant the tool must name itself in `_JOBS_THAT_SAY_IT_ANOTHER_WAY` with a reason —
red here reads as "decide and say why", never as "add a line".
"""
from __future__ import annotations

import ast
import inspect
from types import ModuleType

from agent_job_worker.agent_runner import report_impediment_paragraph

from tests.unit.test_agent_job_worker.build_population import worker_modules

_COMPLAINT_TOOL = "mcp__ai-council__report_impediment"

#: Jobs that legitimately do not carry the complaint tool, each with the reason.
#: Named rather than derived: the reason is specific to the job, and a rule by shape
#: ("jobs whose output is a verdict") would exempt the next job that merely looks
#: similar. See the project rule on when an exemption is named and when it is inferred.
_JOBS_THAT_SAY_IT_ANOTHER_WAY = {
    "REVIEW_ALLOWED_TOOLS": (
        "the review job already has a designed way to say it could not do the work: "
        "a missing material root is a REFUSAL with a named cause rather than a blind "
        "review, and the reply itself is judged for refusal at the site's choke point "
        "(claude_bridge.llm_output). Its instruction text also folds into the stored "
        "unit fingerprint by value, so adding a sentence to it would expire every "
        "saved review — a cost worth paying only if the job were actually mute, and "
        "it is not."
    ),
    "KNOWLEDGE_REVIEW_ALLOWED_TOOLS": (
        "the knowledge reviewer reads only — its token is refused every write by the gateway "
        "(R-KR-40), report_impediment included, so the tool would be one it is shown and always "
        "refused. It says what it could not do in its answer instead: an entry it could not "
        "review is `could_not_review` with the reason, a search that failed it is in "
        "`search_failures`, and a tool that errored is read off the stream by the runner; the "
        "orchestrator files all of them in the impediments journal (ADR-195, KC-2.4)."
    ),
}


def _worker_modules() -> tuple[ModuleType, ...]:
    """Every module of the host worker this build runs, discovered rather than listed (`build_population`)."""
    return worker_modules()


def _allowlists() -> dict[str, tuple[ModuleType, str]]:
    """Name → (module, value) for every ``*_ALLOWED_TOOLS`` the worker can reach.

    Imported constants count: `REVIEW_ALLOWED_TOOLS` lives in the shared contract and
    is used here, and a gate that only saw locally-defined names would miss it.
    """
    out: dict[str, tuple[ModuleType, str]] = {}
    for module in _worker_modules():
        for name, value in vars(module).items():
            if name.endswith("_ALLOWED_TOOLS") and isinstance(value, str):
                out.setdefault(name, (module, value))
    return out


def test_the_scan_found_the_jobs_at_all() -> None:
    """Floor: a collapsed scan passes every other assertion in this file in silence.

    Measured 2026-09-09: three allowlists — ingest, ticket distillation, review. The
    floor is deliberately BELOW that, so retiring a job is a red line about the job
    rather than a red line here claiming the scan is broken. It answers one narrow
    question — did the walk return almost nothing — and nothing else; whether the
    population is the RIGHT one is what the derived assertions below decide.
    """
    found = _allowlists()

    assert len(found) >= 2, (
        f"the scan found {sorted(found)} — the walk over agent_job_worker returned "
        "almost nothing, so every assertion built on it passes over an empty set"
    )


def test_every_tool_bearing_job_can_report_what_it_could_not_do() -> None:
    mute = sorted(
        name
        for name, (_module, value) in _allowlists().items()
        if _COMPLAINT_TOOL not in value.split(",")
        and name not in _JOBS_THAT_SAY_IT_ANOTHER_WAY
    )

    assert not mute, (
        f"{mute} grant tools but no way to say a tool was not enough. Either add "
        f"{_COMPLAINT_TOOL} to the list, or record in "
        "_JOBS_THAT_SAY_IT_ANOTHER_WAY how this job's inability reaches a human "
        "instead. A job with neither leaves its workaround as the only trace."
    )


def test_the_exemptions_still_name_jobs_that_exist() -> None:
    """An exemption for a job nobody runs any more is a hole nobody can see."""
    stale = sorted(set(_JOBS_THAT_SAY_IT_ANOTHER_WAY) - set(_allowlists()))

    assert not stale, (
        f"_JOBS_THAT_SAY_IT_ANOTHER_WAY exempts {stale}, which no longer exists; "
        "drop the entry so the exemption list keeps meaning something"
    )


def _prompt_builders(module: ModuleType) -> dict[str, ast.FunctionDef]:
    """Every ``build_*_prompt`` function in the module, as its own syntax tree.

    The function's OWN body, not the module's: the tool name appears in the
    allowlist too, so a module-wide search would pass on a prompt that never mentions
    it — the exact half of this property that fails silently.
    """
    try:
        tree = ast.parse(inspect.getsource(module))
    except (OSError, TypeError, SyntaxError):
        return {}
    return {
        node.name: node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef)
        and node.name.startswith("build_")
        and node.name.endswith("_prompt")
    }


def _calls(node: ast.AST, function: str) -> bool:
    """Whether *node* calls *function*, by bare name or as an attribute."""
    return any(
        isinstance(call, ast.Call)
        and (
            (isinstance(call.func, ast.Name) and call.func.id == function)
            or (isinstance(call.func, ast.Attribute) and call.func.attr == function)
        )
        for call in ast.walk(node)
    )


def test_a_job_that_carries_the_tool_also_tells_its_agent_to_use_it() -> None:
    """A tool the prompt never names is very rarely called in a one-shot run.

    And it is named with the ONE paragraph every job shares. Two jobs once wrote their
    own, and they drifted: one never named the project, the other told the agent both
    to report workarounds that worked and not to call when nothing stopped it — and
    20 of 21 reports that followed were not walls (ADR-182, amended 2026-09-29).
    """
    shared = report_impediment_paragraph.__name__
    silent: list[str] = []
    checked = 0

    for name, (module, value) in sorted(_allowlists().items()):
        if _COMPLAINT_TOOL not in value.split(","):
            continue
        prompts = _prompt_builders(module)
        if not prompts:
            continue
        checked += 1
        if not any(_calls(node, shared) for node in prompts.values()):
            silent.append(f"{name} ({module.__name__}: {sorted(prompts)})")

    assert checked, (
        "no job was checked — either no allowlist grants the complaint tool, or "
        "no prompt builder was found; both make this assertion vacuous"
    )
    assert not silent, (
        f"{silent} may call {_COMPLAINT_TOOL} but their prompt does not build its "
        f"paragraph with {shared}(). A headless one-shot run does not browse its "
        "tool list looking for permission to complain; it has to be told, at the "
        "point where it decides to improvise — and told the same thing every other "
        "job tells its agent about what a wall is."
    )
