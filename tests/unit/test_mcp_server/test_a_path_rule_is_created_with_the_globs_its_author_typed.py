"""The MCP door to a path-scoped rule: what it accepts, what it refuses, what it counts.

Three surfaces meet on one argument and each can lose it differently, so each is pinned here.

**The shape.** `path_globs` crosses a schema that renders arrays differently across clients —
a list, a JSON array in a string, and one glob typed bare all arrive. A rule refused for the
SHAPE of its argument teaches its author nothing about the rule, so the tool coerces; what it
must never do is coerce SILENTLY into something unreadable, hence the `None` (unreadable) case
and its message.

**The refusals.** A path rule with no globs reaches nobody and a non-path rule never consults
them. Both are stored-and-inert failures — the loudest kind of silence this project keeps
finding — so both are refused at the door with the example the author needs.

**The count.** `path_globs_count` in the telemetry fingerprint is derived by a SECOND reader of
the same argument. Two readers of one input drift, and the drift is invisible in a telemetry
field, so the last class pins the fingerprint against the coercion rather than against a list of
expected numbers. It is also the one place where being wrong is a leak rather than an
inaccuracy: `len()` over a bare-string glob reports a PATH's character count, and a path can
name a customer or a person's home directory.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from mcp_server.telemetry.fingerprints import REGISTRY
from mcp_server.tools.conventions_tool import (
    _coerce_globs,
    create_convention,
    update_convention,
)

_GLOBS = ["scripts/hooks/**", "scripts/install-hooks.sh"]


def _patched(captured: dict[str, object]):  # noqa: ANN202
    client = AsyncMock()

    async def _create(project_id: str, data: dict[str, object]) -> dict[str, object]:
        captured.update(data)
        return {"fqn": "convention/r", "bound_count": 0}

    client.create_convention = AsyncMock(side_effect=_create)
    client.get_conventions = AsyncMock(return_value={"conventions": []})
    return (
        patch(
            "mcp_server.tools.conventions_tool.resolve_project",
            new=AsyncMock(return_value="pid"),
        ),
        patch("mcp_server.tools.conventions_tool.get_client", return_value=client),
    )


def _globs(path_globs: object) -> list[str] | None:
    """The globs the tool would store, dropping the reason — for the shape assertions below."""
    globs, _reason = _coerce_globs(path_globs)  # type: ignore[arg-type]
    return globs


class TestWhatTheArgumentMayLookLike:
    def test_a_list_is_taken_as_it_is(self) -> None:
        assert _globs(_GLOBS) == _GLOBS

    def test_a_json_array_in_a_string_is_read(self) -> None:
        """How several MCP clients render a list argument."""
        assert _globs('["scripts/hooks/**", "scripts/install-hooks.sh"]') == _GLOBS

    def test_one_glob_typed_bare_is_a_list_of_one(self) -> None:
        assert _globs("scripts/hooks/**") == ["scripts/hooks/**"]

    def test_nothing_supplied_is_no_globs_not_an_error(self) -> None:
        """Every rule that is not path-scoped passes through here."""
        assert _globs(None) == []
        assert _globs("") == []
        assert _globs([]) == []

    def test_blanks_inside_a_list_are_dropped(self) -> None:
        """A trailing newline in the editor must not create a glob matching nothing."""
        assert _globs(["ui/**", "", "  "]) == ["ui/**"]

    @pytest.mark.parametrize("bad", ['["unclosed', '{"not": "a list"}'])
    def test_something_that_looks_like_a_list_and_is_not_is_unreadable(self, bad: str) -> None:
        """`None` means "say so"; the tool composes the message. A silent `[]` here would
        store a path rule that reaches nobody and report success."""
        assert _globs(bad) is None

    def test_a_comma_in_one_glob_is_a_list_typed_as_a_string_and_is_refused(self) -> None:
        """Measured on the author of this check, 2026-10-13.

        `path_globs="services/*/src/**, packages/shared/src/**"` was stored as ONE glob — the
        comma and the space are literal to `glob_to_regex` — and the rule matched none of the
        4 733 analysed files. `glob_preview` said so (`matched=0`), which is how it was caught;
        but a preview is a sentence a reader may skim, and a shape can simply be refused.
        """
        globs, reason = _coerce_globs("services/*/src/**, packages/shared/src/**")

        assert globs is None, "a list typed as one string was stored as a glob matching nothing"
        assert "comma" in reason
        assert "list" in reason, "the refusal does not say what to pass instead"

    def test_a_path_that_really_carries_a_comma_goes_through_as_a_list(self) -> None:
        """The control, and the escape the refusal names: inside a list a comma is unambiguous.

        Without this the refusal above is satisfied by an implementation that rejects every
        comma everywhere, which would make such a path unexpressible through this tool.
        """
        assert _globs(["docs/odd,name.md"]) == ["docs/odd,name.md"]
        assert _globs('["docs/odd,name.md"]') == ["docs/odd,name.md"]

    def test_one_glob_rendered_as_a_json_scalar_is_unquoted(self) -> None:
        """Found by the comma test's own population, 2026-10-13.

        A client that renders a list argument as a JSON string sends a scalar when the list
        holds one item. Kept verbatim the quotes became part of the glob, so the stored rule
        matched a path beginning with `"` — the same stored-and-inert failure as the comma,
        and it was passing through this function in silence.
        """
        assert _globs('"scripts/hooks/**"') == ["scripts/hooks/**"]
        assert _globs('"ui/**, api/**"') is None, "unquoting must not smuggle a list back in"

    def test_every_unreadable_shape_carries_a_reason_and_the_comma_has_its_own(self) -> None:
        """A refusal nobody can act on is the defect one layer along.

        Two shapes may share a sentence — `["unclosed` and `"unclosed` are both invalid JSON —
        so the property is not that every reason differs. It is that none is empty, and that the
        comma, whose remedy is a different one, does not borrow the JSON sentence.
        """
        reasons = {
            raw: _coerce_globs(raw)[1]
            for raw in ('["unclosed', '{"not": "a list"}', '"unclosed', "a,b")
        }

        assert all(reasons.values()), f"an unreadable argument with no reason: {reasons}"
        assert reasons["a,b"] not in {
            reasons['["unclosed'], reasons['{"not": "a list"}'], reasons['"unclosed'],
        }, f"the comma borrowed another cause's sentence: {reasons}"


@pytest.mark.asyncio
class TestWhatReachesTheGateway:
    async def test_the_globs_the_author_typed_travel_whole(self) -> None:
        captured: dict[str, object] = {}
        p1, p2 = _patched(captured)
        with p1, p2:
            out = await create_convention(
                name="r", description="d", project="p", scope="path", path_globs=_GLOBS,
            )

        assert captured["path_globs"] == _GLOBS
        assert captured["scope"] == "path"
        assert "<convention_created" in out

    async def test_a_rule_without_globs_sends_no_such_key(self) -> None:
        """The key is absent rather than `[]`: an empty list is a legible value downstream
        (`path_globs` participates in the content hash only when non-empty, ADR-111), and
        sending one from every entity rule would move every seeded default's hash."""
        captured: dict[str, object] = {}
        p1, p2 = _patched(captured)
        with p1, p2:
            # A project rule: an entity rule with no conditions is refused before it is sent, and
            # an empty `captured` would make the assertion below pass over nothing.
            await create_convention(name="r", description="d", project="p", scope="project")

        assert captured, "the rule must actually reach the gateway for this check to mean anything"
        assert "path_globs" not in captured


@pytest.mark.asyncio
class TestWhatIsRefusedAtTheDoor:
    async def test_a_path_rule_with_no_globs(self) -> None:
        captured: dict[str, object] = {}
        p1, p2 = _patched(captured)
        with p1, p2:
            out = await create_convention(
                name="r", description="d", project="p", scope="path",
            )

        assert out.startswith("<error>")
        assert "reaches no file" in out
        assert captured == {}, "nothing may be stored"

    async def test_globs_on_a_rule_that_would_never_consult_them(self) -> None:
        captured: dict[str, object] = {}
        p1, p2 = _patched(captured)
        with p1, p2:
            out = await create_convention(
                name="r", description="d", project="p", scope="entity", path_globs=_GLOBS,
            )

        assert out.startswith("<error>")
        assert "scope='path'" in out
        assert captured == {}

    async def test_an_unreadable_argument_says_what_one_looks_like(self) -> None:
        captured: dict[str, object] = {}
        p1, p2 = _patched(captured)
        with p1, p2:
            out = await create_convention(
                name="r", description="d", project="p", scope="path", path_globs='["unclosed',
            )

        assert out.startswith("<error>")
        assert "scripts/hooks/**" in out, "a refusal carries the shape it wanted"
        assert captured == {}

    async def test_a_list_typed_as_one_string_is_refused_with_its_own_cause(self) -> None:
        captured: dict[str, object] = {}
        p1, p2 = _patched(captured)
        with p1, p2:
            out = await create_convention(
                name="r", description="d", project="p", scope="path",
                path_globs="services/*/src/**, packages/shared/src/**",
            )

        assert out.startswith("<error>")
        assert "comma" in out, "the refusal does not name what is wrong with the argument"
        assert "scripts/hooks/**" in out, "nor the shape it wanted"
        assert captured == {}, "a rule matching nothing was stored"

    async def test_the_edit_road_refuses_it_too(self) -> None:
        """The twin. A refusal given to one road and not its sibling is half a fix — the shape
        this project keeps finding, most recently in the delete/update pair of this same tool
        (`knowledge/decision/e621200cde6e499988718a49b3125162`)."""
        client = AsyncMock()
        client.update_convention = AsyncMock(return_value={"fqn": "convention/r"})
        patches = (
            patch("mcp_server.tools.conventions_tool.resolve_project",
                  new=AsyncMock(return_value="pid")),
            patch("mcp_server.tools.conventions_tool.get_client", return_value=client),
        )
        with patches[0], patches[1]:
            out = await update_convention(
                convention_fqn="convention/r", project="p",
                expected_content_hash="h0", scope="path",
                path_globs="services/*/src/**, packages/shared/src/**",
            )

        assert out.startswith("<error>")
        assert "comma" in out
        client.update_convention.assert_not_awaited()


class TestWhatTheFingerprintCounts:
    """Derived from the coercion, not from expected numbers — the two readers must agree.

    A control is included deliberately: without the bare-glob row every assertion here
    passes on `len(raw or [])`, which is the implementation that reports a path's LENGTH.
    """

    @pytest.mark.parametrize(
        "raw",
        [
            None,
            [],
            _GLOBS,
            ["ui/**"],
            "scripts/hooks/**",  # THE CONTROL: len() of this string is 16, not 1
            '["scripts/hooks/**", "scripts/install-hooks.sh"]',
            "",
            "ui/**, api/**",  # refused by the tool, so nothing is stored and nothing counted
        ],
    )
    def test_the_count_is_the_number_of_globs_the_tool_would_store(
        self, raw: object,
    ) -> None:
        expected = len(_globs(raw) or [])

        got = REGISTRY.get("create_convention").extract({"path_globs": raw})

        assert got["path_globs_count"] == str(expected)

    def test_no_glob_text_ever_reaches_the_fingerprint(self) -> None:
        """The reason this field is a count at all: a glob is a path the author typed."""
        got = REGISTRY.get("create_convention").extract({"path_globs": ["services/acme-corp/**"]})

        assert "acme-corp" not in "".join(got.values())

    def test_an_unreadable_argument_counts_as_none_stored(self) -> None:
        """The tool refuses it, so nothing is stored, and the fingerprint agrees."""
        got = REGISTRY.get("create_convention").extract({"path_globs": '["unclosed'})

        assert got["path_globs_count"] == "0"
