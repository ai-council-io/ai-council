"""An argument name this server does not know is refused, not dropped (AF-373).

## What was wrong

JSON Schema permits unknown properties unless a schema says otherwise, and pydantic — which
is what FastMCP validates arguments with — defaults to `extra='ignore'`. So a caller that
misspells a parameter got **the same answer as a caller that spelled it correctly**: the key
travelled to this server, pydantic silently dropped it, and the tool ran with a default.

Measured 2026-08-26 against the live server, by acting as its own MCP client rather than by
trying to observe Claude Code's requests (the observation route had already failed: tool
arguments are not logged, so a zero there meant nothing):

    52 tools served                          0 declared additionalProperties
    list_knowledge(..., zzz_probe_key=…)     ACCEPTED, 947 chars, isError=False
    get_knowledge without its required fqn   REFUSED, "fqn Field required"  <- CONTROL

The control is what makes the first row mean something: the validator is alive and enforces
`required`, so acceptance of the unknown key is a decision of the schema rather than an
absence of validation. And because the probe WAS the client, "does the key reach the server"
stopped being a question — this process sent it and this server answered.

The cost is the one the project's own rules keep naming: care and carelessness produce
identical results, and differ only in price. `update_knowledge(expected_content_hash=…)` was
written to make a compare-and-set impossible to get wrong; the parameter does not exist, the
call succeeded, and a whole body was replaced with no refusal from anything.

## Why strictness is cheap here, against the objection on record

The objection was forward compatibility: mcp-server is a container rebuilt on deploy while
the client updates itself on the host, so a newer client might send a field an older server
does not know and receive a refusal instead of silence.

That drift cannot happen for a tool this server owns. **The client obtains the schema FROM
this server** over `tools/list` — measured above, 52 of them — so it cannot name a parameter
the server never advertised. The one caller that can is an agent inventing a name, which is
exactly the case being caught. What remains is a client holding a CACHED schema across a
deploy that REMOVED a parameter; removing one is a breaking change either way, and a refusal
naming the field is a better answer to it than silence.

## Why this is installed rather than applied

A sweep over what happens to be registered is a hand-maintained registry with extra steps:
`switch_mode` is imported after the bootstrap on purpose, tool modules sit behind feature
flags, and any code reaching for one function out of a tools module re-runs its decorators.
So `add_tool` is wrapped, and a tool registered later is made strict on the way in —
the same shape `profile._seal_against_late_registration` already uses, and for the same
reason.

## What this deliberately does NOT touch

Nothing FastMCP injects. `Tool.from_function` puts the context parameter and every
`Resolve(...)` parameter in `skip_names`, so they are excluded from the argument model at
registration and arrive through `pass_directly` instead — they never pass through the
validation this tightens. Verified against the SDK's own `base.py`, and the reason it is
worth stating: "strictness broke the resolvers" is the failure a reader will expect here,
and it cannot happen by construction rather than by care.

Each generated model owns its `model_config` (measured: two servers' models do not share the
object), so tightening one tool cannot leak into another server in the same process.

## Glued parameters: the second thing a strict tool refuses

Production, 2026-09-22: a distilled knowledge body held `…</content><title>…<tags>…`, and four of
five impediment reports ended `could_not` with `</could_not> <parameter name="worked_around">…`
while the following fields arrived empty. The model had closed a parameter with its own name and
written the rest of the call INSIDE its value; every one of those strings is a valid `str`, so
validation passed and the corruption was stored — 27 live knowledge entries in five projects.

So the same sealed model also refuses a string argument `F` in which `</F>` is followed, after
whitespace only, by the opening of another parameter of the SAME tool (`<G>` or
`<parameter name="G"`). The sibling names are read off the model itself, so no list is kept.

What it does not catch, by construction: a glue that opens a name the tool does not have (that is
prose about markup, and it passes), a glue with words between the close and the next open, a glue
quoted as Markdown code (an inline span or a closed fenced block), and a value closed with a
DIFFERENT parameter's name. The first three are the controls that keep prose about this very
defect writable — the code case was found the hard way: the first version refused the knowledge
entry for ADR-135, which quotes the shape in backticks (2026-09-23). The fourth has not been
observed.

## The call's own close at the END of a value is cut, not refused

The same production read, entry by entry (2026-09-23, read-only Cypher over the 27): not one was a
quotation, 6 were glued as above, and 19 simply ENDED with `</content>` — twice followed by
`</invoke>` — with the body and the entry's tags and anchors intact (the other 2 carry the stray
close mid-body, because later appends landed after it). Nothing was displaced there, so a refusal
would make an agent resend a whole body to lose one tag. The guard cuts such a tail — `</F>` on a
value of `F`, then only whitespace and further closing tags — back to what the author wrote, and
logs the cut. It is ADR-054's split applied to call markup: the simple is repaired, the displaced
is refused.

What the cut does not do: it leaves a value that OPENS its own tag anywhere before the close (that
is quoted XML, and the close belongs to it), it leaves a close of any other name, and it never
touches a stray close in the middle of a value — the 2 mid-body entries above are data to repair,
not a shape to guess at. The agent is not told about the cut: the value stored is the value it
meant, and the log is where an operator counts how often the model slips.

Both readings — `glued_parameter` and `own_closing_tail` — live in `ai_council_shared.tool_arguments`,
because the rows this guard would have refused before it existed are repaired by graph-service and
state-service with the SAME reading (ADR-144). A second copy of the rule is how the two would drift.
"""
from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from ai_council_shared.tool_arguments import glued_parameter, own_closing_tail
from pydantic import BaseModel, model_validator

if TYPE_CHECKING:
    from mcp.server.mcpserver import MCPServer

logger = logging.getLogger(__name__)

_SEAL_FLAG = "_ai_council_strict_arguments_sealed"
#: Set on an argument model this module has already guarded, so a second pass is a no-op.
_GUARDED_FLAG = "_ai_council_glue_guarded"


def _string_fields(model: BaseModel) -> Iterable[tuple[str, str, str]]:
    """(attribute, parameter name, value) for every string argument that carries a close."""
    for name, info in type(model).model_fields.items():
        value = getattr(model, name, None)
        if isinstance(value, str) and "</" in value:
            yield name, info.alias or name, value


def _refuse_glued_parameters(model: BaseModel) -> BaseModel:
    """The validator the guarded model carries: refuse a glued call, cut a leaked tail.

    The refusal is decided over every argument before anything is cut, so a call that is refused
    is refused whole.
    """
    fields = type(model).model_fields
    names = [info.alias or name for name, info in fields.items()]
    for _, param, value in _string_fields(model):
        found = glued_parameter(param, value, names)
        if found is None:
            continue
        sibling, offset = found
        msg = (
            f"`{param}` is closed with `</{param}>` at character {offset} and goes on with the "
            f"`{sibling}` parameter written INSIDE it — the call's parameters were glued into one "
            f"string. Nothing was saved. Send `{param}` and `{sibling}` as separate arguments. If "
            f"this text quotes such markup on purpose, break the tag (for example `<\\/{param}>`)."
        )
        raise ValueError(msg)
    for name, param, value in list(_string_fields(model)):
        cut = own_closing_tail(param, value)
        if cut is None:
            continue
        setattr(model, name, value[:cut])
        logger.info(
            "cut the call's own closing markup off the end of `%s` in %s: %r",
            param, type(model).__name__, value[cut:].strip()[:120],
        )
    return model


def _with_glue_guard(arg_model: type[BaseModel]) -> type[BaseModel]:
    """A subclass of ``arg_model`` carrying the glued-parameters validator.

    A subclass rather than a mutation: pydantic takes validators at class creation, and the
    subclass inherits the fields, the aliases and the tightened config unchanged — so the schema
    a client sees is the same one, and only the refusal is new.
    """
    namespace: dict[str, Any] = {
        "__module__": arg_model.__module__,
        "_refuse_glued_parameters": model_validator(mode="after")(_refuse_glued_parameters),
        _GUARDED_FLAG: True,
    }
    return type(arg_model.__name__, (arg_model,), namespace)


def make_tool_strict(tool: object) -> bool:
    """Refuse unknown argument names on one tool, and say so in its published schema.

    Both halves matter and they are separate mechanisms: `extra='forbid'` makes the
    validator refuse — naming the offending key, which is what makes the refusal
    actionable — and re-deriving the schema is what tells a CLIENT the rule exists before
    it calls. Doing only the first would refuse without warning; only the second would
    advertise a rule nothing enforces.

    Returns False when the tool has no argument model to tighten, rather than raising: a
    tool that cannot be made strict must not stop the server from starting.
    """
    metadata = getattr(tool, "fn_metadata", None)
    arg_model = getattr(metadata, "arg_model", None)
    if arg_model is None:
        return False

    if getattr(arg_model, _GUARDED_FLAG, False):
        return True

    arg_model.model_config["extra"] = "forbid"
    arg_model.model_rebuild(force=True)
    guarded = _with_glue_guard(arg_model)
    metadata.arg_model = guarded  # type: ignore[union-attr]
    tool.parameters = guarded.model_json_schema(by_alias=True)  # type: ignore[attr-defined]
    return True


def forbid_unknown_arguments(mcp_instance: MCPServer) -> int:
    """Make every tool strict — the ones registered now, and the ones registered later.

    Returns how many tools were tightened by this sweep, so a caller can log a number
    rather than assert a success it did not measure.
    """
    tool_manager = mcp_instance._tool_manager  # noqa: SLF001
    tightened = sum(
        1 for tool in list(tool_manager._tools.values()) if make_tool_strict(tool)  # noqa: SLF001
    )

    _seal_against_late_registration(tool_manager)

    logger.info("strict arguments: %d tool(s) now refuse unknown argument names", tightened)
    return tightened


def _seal_against_late_registration(tool_manager: object) -> None:
    """A tool registered after the sweep is tightened on the way in.

    Idempotent: wrapping an already-wrapped `add_tool` would compound on every call, and
    this function is reachable more than once (tests, a re-applied profile).
    """
    original = getattr(tool_manager, "add_tool", None)
    if original is None or getattr(original, _SEAL_FLAG, False):
        return

    def add_tool(*args: object, **kwargs: object) -> object:
        result = original(*args, **kwargs)
        make_tool_strict(result)
        return result

    setattr(add_tool, _SEAL_FLAG, True)
    tool_manager.add_tool = add_tool  # type: ignore[attr-defined]


__all__ = ["forbid_unknown_arguments", "make_tool_strict"]
