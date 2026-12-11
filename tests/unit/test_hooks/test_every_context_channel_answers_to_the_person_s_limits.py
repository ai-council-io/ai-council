"""Every hook that writes into an agent's context either honours the person's limits or says why not (ADR-149).

## What this does NOT check

It does not check the EFFECT — that a channel's output stays within a limit. That is pinned per
channel, end to end, by `test_hooks_honour_the_person_s_delivery_limits.py`,
`test_project_rules_respect_the_user_limit.py` and `test_file_context_respects_the_user_limits.py`.
It reads a delivering hook's own code for the two calls, so a hook that makes them and ignores the
answer passes here; only an effect test written for that hook would see it.

## What it does

It answers the question those tests cannot: when someone adds a hook that pushes text into the
context, does that hook have its text rendered within the person's limits and charge the session
total — or does the change say, with a reason a reviewer can disagree with, why the limits do not
govern it? Since HK-1.2 mcp-server applies the limits, so "takes its cap" means the hook renders
through one of its routes (`hook_render_project_rules`, `hook_render_file_context`), which send the
session's count and get back a render within the person's limits.
A new channel that does neither bypasses "Whole session" in Profile → Context delivery silently,
and every effect test stays green, because none of them knows the new hook exists.

The population is derived, never listed: `HOOK_DEFS` is EXECUTED by the loader of
`test_hook_discipline.py`, and every synchronous hook in it must be classified. An `async` hook
is out by construction — it hands its work to a detached job and returns nothing the agent sees.
"""

from __future__ import annotations

import re
from pathlib import Path

from tests.unit.test_hooks.test_hook_discipline import _read, _registrations

#: Hooks that push the project's rules or knowledge on their own. Each has it rendered within the
#: person's limits by an mcp-server route (`RENDERS`) and charges what it handed over against the
#: session total (`hook_delivery_charge`).
DELIVERS = frozenset({"council-hooks project-conventions", "council-hooks deliver-to-agent", "council-hooks context"})

#: The renders mcp-server holds to the person's limits (`mcp_server/hook_delivery/person_limits.py`).
RENDERS = ("hook_render_project_rules", "hook_render_file_context")
#: The same two renders and the charge, as a hook on the program reaches them: the routes it names
#: and the function that charges the session total (`council-hooks/src/delivery.rs`).
PROGRAM_RENDERS = ("/hooks/project-rules", "/hooks/file-context")
PROGRAM_CHARGE = ("delivery::charge(",)
PROGRAM_HOOKS = Path(__file__).resolve().parents[3] / "council-hooks" / "src" / "hooks"

#: Every other synchronous hook, and why the person's limits do not govern it.
NOT_A_DELIVERY: dict[str, str] = {
    "council-hooks cleanup-dedup": "housekeeping of the session's own state; hands the agent nothing",
    "council-hooks session-marker": "publishes the client's session id for the MCP bridge; hands the agent nothing",
    "council-hooks kb-marker": "records that the knowledge base was consulted; hands the agent nothing",
    "council-hooks knowledge-read": "records which entries an MCP read handed over whole, into the reader's "
                                    "own ledger; hands the agent nothing",
    "council-hooks kb-gate": (
        "a refusal until the knowledge base is consulted — a gate, not a delivery; a limit on it "
        "would switch the gate off"
    ),
    "council-hooks completion-check": (
        "blocks one Stop per session with the completion checklist — a checkpoint, not the "
        "project's rules or knowledge"
    ),
    "council-hooks task-note": (
        "the task's own working note on a task stand — the work the person asked for, not the "
        "project's rules or knowledge"
    ),
    "council-hooks doc-reminder": "one line asking to record what changed; carries no rule and no knowledge",
    "council-hooks workspace-env-urls": (
        "the URLs a task container's stack came up on, after a bring-up — the app the person is "
        "building, not the project's rules or knowledge"
    ),
    "council-hooks update-notice": "says once what a hooks update replaced; carries no rule and no knowledge",
    "council-hooks install-status": (
        "a line to the person (systemMessage, which the model does not get) when the last self-update "
        "did not take or the install could not write a level; carries no rule and no knowledge"
    ),
    "council-hooks recall-trigger": (
        "one line per term the agent itself keeps using, naming an entry and its address; the "
        "entry's body is not sent"
    ),
}

# A call, not a mention: the function name at the start of a command or inside `$( … )` /
# `< <( … )`, on a line that is not a comment.
_CALL = r"(?:^|[\s;(&|])(?:{name})\s+\""


def _synchronous_hooks() -> dict[str, Path]:
    """Every awaited hook by the name the installer gives it — a bash script, or a hook on the
    program (`council-hooks update-notice`). A delivering hook is read for its calls in bash, or in
    its Rust module when it runs on the program (`_does`)."""
    return {reg.script: reg.path for reg in _registrations() if not reg.is_async}


def _program_source(script: str) -> str:
    """The code of a hook on the program: its module `src/hooks/<sub>.rs` and the siblings it is
    split into (`<sub>_*.rs`), comments left out."""
    sub = script.split()[-1].replace("-", "_")
    files = sorted(PROGRAM_HOOKS.glob(f"{sub}.rs")) + sorted(PROGRAM_HOOKS.glob(f"{sub}_*.rs"))
    assert files, f"{script}: no module {sub}.rs under {PROGRAM_HOOKS}"
    lines = (line for f in files for line in f.read_text(encoding="utf-8").splitlines())
    return "\n".join(line for line in lines if not line.lstrip().startswith("//"))


def _does(script: str, path: Path, calls: tuple[str, ...]) -> bool:
    """Whether the hook makes one of ``calls`` — a bash function, or, for a hook on the program, the
    route or the call its Rust code names."""
    if path.name == "council-hooks":
        source = _program_source(script)
        program_calls = PROGRAM_RENDERS if calls == RENDERS else PROGRAM_CHARGE
        return any(call in source for call in program_calls)
    return any(_calls(path, call) for call in calls)


def _calls(script: Path, name: str) -> bool:
    pattern = re.compile(_CALL.format(name=re.escape(name)))
    code = (line for line in _read(script).splitlines() if not line.lstrip().startswith("#"))
    return any(pattern.search(line) for line in code)


def test_the_population_is_the_installer_s_own() -> None:
    """A floor, so a loader that finds nothing cannot pass by having nothing to check."""
    assert len(_synchronous_hooks()) >= len(DELIVERS) + 5


def test_every_synchronous_hook_is_classified() -> None:
    hooks = set(_synchronous_hooks())
    classified = DELIVERS | set(NOT_A_DELIVERY)
    unclassified = sorted(hooks - classified)
    assert not unclassified, (
        f"{unclassified} write into the agent's context and nothing says whether a person's "
        "context-delivery limits (Profile → Context delivery, ADR-149) govern them. A hook that "
        "pushes rules or knowledge has it rendered by mcp-server (hook_render_project_rules or "
        "hook_render_file_context) and charges the session total with hook_delivery_charge (add it "
        "to DELIVERS); any other hook goes in NOT_A_DELIVERY with the reason the limits do not apply."
    )
    stale = sorted(classified - hooks)
    assert not stale, (
        f"{stale} are classified here but no longer registered as synchronous hooks in HOOK_DEFS "
        "— drop them, or the list will vouch for a hook that is gone"
    )


def test_a_hook_is_classified_once() -> None:
    assert not DELIVERS & set(NOT_A_DELIVERY)


def test_every_exemption_says_why() -> None:
    thin = sorted(name for name, why in NOT_A_DELIVERY.items() if len(why.split()) < 6)
    assert not thin, f"{thin}: an exemption is a decision, and it carries its reason"


def test_a_delivering_hook_renders_within_the_limits_and_charges_the_total() -> None:
    hooks = _synchronous_hooks()
    missing = [
        f"{script}: {' or '.join(calls)}"
        for script in sorted(DELIVERS)
        for calls in (RENDERS, ("hook_delivery_charge",))
        if not _does(script, hooks[script], calls)
    ]
    assert not missing, (
        f"{missing} — a delivering hook whose text is not rendered by mcp-server ignores the "
        "person's limit, and one that does not charge what it sent lets the session total overrun"
    )
