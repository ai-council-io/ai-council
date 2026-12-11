"""A listing of conventions says how each rule binds — a count only where the rule binds by conditions.

`bound_count` counts the entities a rule's CONDITIONS matched. A path rule is matched by its globs
and a project rule reaches every file, so for both the count is 0 by construction — and 0 is the
number an entity rule prints when its pattern matched nothing. A customer's agent read exactly that
as "dead" on 2026-09-23 and rewrote a working path rule into an entity rule, which cannot reach a
file that does not exist yet.

The created rule's own header stopped printing the count for those scopes (ADR-140). The listing of
the project's other rules one block below it still printed `bound="0"` beside every project and
path rule — measured on the live stand the same day, twelve default project rules in a row. This
pins one rule on both listings an agent reads: the create answer and `list_conventions`.

Rows are built with the gateway's own listing schema (`ConventionResponse`), so a field it does not
declare cannot be fed in.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from unittest.mock import AsyncMock, patch

import pytest
from api_gateway.schemas.conventions import ConventionResponse
from mcp_server.tools.conventions_tool import create_convention, list_conventions


def _row(**fields: object) -> dict[str, object]:
    return ConventionResponse(**fields).model_dump(mode="json")  # type: ignore[arg-type]


_ROWS = [
    _row(fqn="pid::convention/p", name="Project rule", scope="project", bound_count=0),
    _row(fqn="pid::convention/g", name="Path rule", scope="path", bound_count=0),
    _row(fqn="pid::convention/e", name="Entity rule", scope="entity", bound_count=5),
]


def _client(rows: list[dict[str, object]]) -> AsyncMock:
    client = AsyncMock()
    client.create_convention = AsyncMock(
        return_value={"fqn": "pid::convention/new", "bound_count": 0},
    )
    client.get_conventions = AsyncMock(
        return_value={"conventions": rows, "total": len(rows), "total_bindings": 5},
    )
    return client


def _patched(client: AsyncMock):  # noqa: ANN202
    return (
        patch("mcp_server.tools.conventions_tool.resolve_project",
              new=AsyncMock(return_value="pid")),
        patch("mcp_server.tools.conventions_tool.get_client", return_value=client),
    )


def _opening_tag(out: str, name: str) -> str:
    """The `<convention …>` tag of the rule called `name`, in either listing's layout."""
    lines = out.splitlines()
    for index, line in enumerate(lines):
        if name not in line:
            continue
        if "<convention " in line:
            return line  # the create answer: tag and name on one line
        return lines[index - 1]  # list_conventions: the name on the line after the tag
    msg = f"{name!r} is not in the listing"
    raise AssertionError(msg)


@pytest.mark.asyncio
async def test_the_create_answer_lists_other_rules_by_how_they_bind() -> None:
    p1, p2 = _patched(_client(_ROWS))
    with p1, p2:
        out = await create_convention(name="n", description="d", project="p", scope="project")
    listing = out[out.index("<existing_conventions"):]

    for name, scope in (("Project rule", "project"), ("Path rule", "path")):
        tag = _opening_tag(listing, name)
        assert f'scope="{scope}"' in tag
        assert "bound" not in tag, f"a count on a {scope} rule reads as a verdict: {tag}"
    entity = _opening_tag(listing, "Entity rule")
    assert 'scope="entity"' in entity
    assert 'bound="5"' in entity, "the control: the count still means something here"


@pytest.mark.asyncio
async def test_list_conventions_prints_a_count_only_for_an_entity_rule() -> None:
    p1, p2 = _patched(_client(_ROWS))
    with p1, p2:
        out = await list_conventions(project="p")

    for name, scope in (("Project rule", "project"), ("Path rule", "path")):
        tag = _opening_tag(out, name)
        assert f'scope="{scope}"' in tag
        assert "bound_count" not in tag, f"a count on a {scope} rule reads as a verdict: {tag}"
    assert 'bound_count="5"' in _opening_tag(out, "Entity rule")


@pytest.mark.asyncio
async def test_list_conventions_is_a_document_a_parser_accepts_and_gives_the_body_back() -> None:
    """Convention bodies carry markup as a matter of course — `<project_id>::`, `file/<repo>/…`,
    `a && b`. The listing interpolated name, FQN and body raw, so such a rule broke the whole
    response, while `check_conventions_before_editing` escaped the same fields (`xml_text`). The
    XML-emitter gate could not see it: the tool cannot be driven without a gateway client."""
    name = 'Name with "quotes" & <markup>'
    body = "FQNs look like file/<repo>/ui/src/x.tsx — match them & test with a && b."
    p1, p2 = _patched(_client([_row(fqn="pid::convention/x", name=name, description=body)]))
    with p1, p2:
        out = await list_conventions(project="p")

    root = ET.fromstring(out)  # raises on the unescaped listing
    rule = root.find("convention")
    assert rule is not None
    # The parser decodes what the renderer encoded: the round trip is lossless, the rule is
    # delivered whole (never-truncate-convention-text).
    assert rule.findtext("name") == name
    assert rule.findtext("description") == body
