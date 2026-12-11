"""create_convention answers with how the rule will reach agents — and refuses one that reaches nobody.

## The customer's session, replayed

1. The agent put the location of its rule in `path_globs`. The answer said `Bound to 0 entities`
   with `bound_count="0"` — the exact words an ENTITY rule prints when its pattern matched
   nothing — so it concluded the rule was dead and rewrote it as an entity rule, which cannot
   reach a file that does not exist yet: the one thing path scope exists for.
2. It then learned the `binding_conditions` format from three consecutive refusals, because the
   format sat in the part of the tool description Claude Code cuts off.
3. An `entity` rule with no conditions — `scope` defaults to entity — was accepted without a word.

Calls that need argument validation go through `validate_arguments` and then `call_fn`, the
path the server takes, so a JSON string from a client is parsed and validated exactly as it is live.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from ai_council_shared.convention_binding import BindingConditions
from grpclib.const import Status
from mcp.server.mcpserver.tools.base import Tool
from mcp_server.tool_contract import split_docstring
from mcp_server.tools.conventions_tool import create_convention
from pydantic import ValidationError

from tests.unit.test_mcp_server.gateway_refusal import gateway_refusal

_ENTITY = BindingConditions.model_validate(
    {"conditions": [{"type": "fqn_match", "pattern": "services/api-gateway/src/"}]},
)


def _client(result: dict[str, Any] | None = None, error: Exception | None = None) -> AsyncMock:
    client = AsyncMock()
    if error is not None:
        client.create_convention = AsyncMock(side_effect=error)
    else:
        client.create_convention = AsyncMock(
            return_value=result or {"fqn": "pid::convention/r", "bound_count": 0},
        )
    client.get_conventions = AsyncMock(return_value={"conventions": []})
    return client


def _patched(client: AsyncMock):  # noqa: ANN202
    resolve = AsyncMock(return_value="pid")
    return (
        resolve,
        patch("mcp_server.tools.conventions_tool.resolve_project", new=resolve),
        patch("mcp_server.tools.conventions_tool.get_client", return_value=client),
    )


async def _served(**arguments: Any) -> str:  # noqa: ANN401
    """Validate and call the way the server does, JSON pre-parsing included."""
    tool = Tool.from_function(create_convention)
    validated = tool.fn_metadata.validate_arguments(arguments)
    return await tool.fn_metadata.call_fn(tool.fn, True, validated)


@pytest.mark.asyncio
class TestTheAnswerSaysHowTheRuleReachesAgents:
    async def test_a_path_rule_is_reported_by_its_paths_never_by_a_count(self) -> None:
        client = _client()
        _, p1, p2 = _patched(client)
        with p1, p2:
            out = await create_convention(
                name="r", description="d", project="p",
                scope="path", path_globs=["scripts/hooks/**"],
            )
        assert "bound_count" not in out, "a count reads as a verdict on a rule that has none"
        assert "Bound to 0" not in out
        assert "scripts/hooks/**" in out
        assert "do not exist yet" in out

    async def test_a_project_rule_carries_no_count_either(self) -> None:
        _, p1, p2 = _patched(_client())
        with p1, p2:
            out = await create_convention(name="r", description="d", project="p", scope="project")
        assert "bound_count" not in out
        assert "every file" in out

    async def test_an_entity_rule_carries_its_count(self) -> None:
        """The control: the count still means something where the rule binds by conditions."""
        _, p1, p2 = _patched(_client({"fqn": "pid::convention/r", "bound_count": 12}))
        with p1, p2:
            out = await create_convention(
                name="r", description="d", project="p", binding_conditions=_ENTITY,
            )
        assert 'bound_count="12"' in out
        assert "Bound to 12 entities" in out


@pytest.mark.asyncio
class TestARuleThatReachesNobodyIsNotSent:
    async def test_an_entity_rule_without_conditions_is_refused_before_anything_is_sent(
        self,
    ) -> None:
        client = _client()
        resolve, p1, p2 = _patched(client)
        with p1, p2:
            out = await create_convention(name="r", description="d", project="p")
        assert out.startswith("<error>")
        assert "scope='path'" in out and "scope='project'" in out
        assert '"conditions"' in out, "the refusal carries the shape to write"
        client.create_convention.assert_not_awaited()
        resolve.assert_not_awaited()  # refused without a single network call

    async def test_conditions_on_a_path_rule_are_refused(self) -> None:
        """Only project + conditions used to be refused; path + conditions were stored inert."""
        client = _client()
        _, p1, p2 = _patched(client)
        with p1, p2:
            out = await create_convention(
                name="r", description="d", project="p", scope="path",
                path_globs=["docs/**"], binding_conditions=_ENTITY,
            )
        assert out.startswith("<error>")
        assert "scope='entity'" in out
        client.create_convention.assert_not_awaited()


@pytest.mark.asyncio
class TestWhatAClientSendsIsReadAsTheStructure:
    async def test_the_short_form_is_refused_with_the_rewrite_of_the_same_input(self) -> None:
        client = _client()
        _, p1, p2 = _patched(client)
        with p1, p2, pytest.raises(ValidationError) as exc:
            await _served(
                name="r", description="d", project="p",
                binding_conditions='{"fqn_match": "services/api-gateway/src/"}',
            )
        assert '{"type": "fqn_match", "pattern": "services/api-gateway/src/"}' in str(exc.value)
        client.create_convention.assert_not_awaited()

    async def test_a_json_string_arrives_as_the_canonical_structure(self) -> None:
        client = _client({"fqn": "pid::convention/r", "bound_count": 3})
        _, p1, p2 = _patched(client)
        with p1, p2:
            await _served(
                name="r", description="d", project="p",
                binding_conditions=json.dumps({"operator": "or", "conditions": [
                    {"type": "fqn_match", "pattern": "services/api-gateway/src/", "labels": None},
                ]}),
            )
        sent = client.create_convention.await_args.args[1]["binding_conditions"]
        assert sent == {
            "operator": "OR",
            "conditions": [{"type": "fqn_match", "pattern": "services/api-gateway/src/"}],
        }

    async def test_an_unknown_scope_is_refused_by_the_schema(self) -> None:
        with pytest.raises(ValidationError) as exc:
            await _served(name="r", description="d", project="p", scope="global")
        assert "entity" in str(exc.value) and "path" in str(exc.value)


@pytest.mark.asyncio
class TestATakenNameIsAnsweredForAnAgent:
    async def test_the_servers_reason_arrives_with_what_an_agent_can_do(self) -> None:
        """ADR-141: a name a visible rule already carries is refused with 409. The server's
        sentence says "edit that rule instead", and since ADR-148 an agent can: the remedy names
        the read that prints the rule's hash and the tool that edits it.

        The refusal is the gateway's own (`graph_json_write` → `grpc_error_to_http`), whose
        `detail` is `{"error", "message"}`. A hand-written sentence here let the tool print the
        Python repr of that envelope to agents; only the live stand showed it (2026-09-23)."""
        sentence = (
            "A convention named 'r' already exists in this project (pid::convention/r). "
            "Edit that rule instead of creating a second one, or choose a different name."
        )
        error = await gateway_refusal(Status.ALREADY_EXISTS, sentence)
        _, p1, p2 = _patched(_client(error=error))
        with p1, p2:
            out = await create_convention(
                name="r", description="d", project="p", binding_conditions=_ENTITY,
            )
        assert out.startswith("<error>")
        assert sentence in out
        assert "{'" not in out and "already_exists" not in out, out
        assert "list_conventions" in out and "update_convention" in out, out


def test_the_documented_example_is_one_the_contract_accepts() -> None:
    """The example in the parameter's documentation is validated by the model the gateway
    uses, so the documentation cannot drift from what is accepted."""
    _, params = split_docstring(create_convention.__doc__)
    text = params["binding_conditions"]
    start = text.index("{", text.index("Example:"))
    example, _ = json.JSONDecoder().raw_decode(text[start:])
    BindingConditions.model_validate(example)


@pytest.mark.asyncio
async def test_the_zero_binding_advice_does_not_promise_an_upsert() -> None:
    """Since ADR-141 creating a taken name is refused, so "re-create (same name upserts)" is a
    remedy that now fails; since ADR-148 the rule is fixed in place, not deleted and re-created —
    a new rule gets a new identity and everything that pointed at the old one is left behind."""
    result = {
        "fqn": "pid::convention/r",
        "bound_count": 0,
        "binding_diagnostics": {"per_condition": [], "bound_sample": [], "entity_fqn_examples": []},
    }
    _, p1, p2 = _patched(_client(result))
    with p1, p2:
        out = await create_convention(
            name="r", description="d", project="p", binding_conditions=_ENTITY,
        )
    assert "matched 0 entities" in out
    assert "upsert" not in out
    assert "update_convention" in out, out
