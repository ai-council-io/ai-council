"""`explore_entity` says "no conventions" instead of saying nothing (audit AF-105).

The project's own rule: a signal a reader ACTS ON must render even when empty,
because "quiet" and "absent" must not look alike. `format_entity` rendered both
`conventions` and `knowledge` only when non-empty, and the `<entity>` header
carried no counts — so an entity with no conventions produced output that never
mentions conventions at all.

Why that particular ambiguity is not academic here: both axes ALSO reach an agent
through channels of their own (`check_conventions_before_editing`, `get_knowledge`).
Silence in `explore_entity` is therefore equally readable as *this tool does not
carry them* — and an agent that concludes that stops asking, which is the failure
mode the rule exists to prevent.

The other conditional axes are deliberately left alone, and the asymmetry is the
point: for `dependencies` or `children`, nothing shown reads correctly as "this
entity has none". There is no second channel to confuse it with.
"""

from __future__ import annotations

from typing import Any

import pytest
from mcp_server.tools.formatters import format_entity

_ENTITY = {"fqn": "proj::pkg.Thing", "name": "Thing", "node_type": "Class"}


def _rendered(**axes: Any) -> str:
    return format_entity({"entity": _ENTITY, **axes})


class TestAnEmptyAxisSaysItIsEmpty:
    @pytest.mark.parametrize("axis", ["conventions", "knowledge"])
    def test_the_axis_is_named_even_with_nothing_in_it(self, axis: str) -> None:
        rendered = _rendered(conventions=[], knowledge=[])
        assert f'<{axis} count="0" />' in rendered, rendered

    @pytest.mark.parametrize("axis", ["conventions", "knowledge"])
    def test_the_axis_is_absent_from_the_payload_entirely(self, axis: str) -> None:
        """A key upstream never sent is the same story as an empty one."""
        assert f'<{axis} count="0" />' in _rendered()

    def test_a_populated_axis_still_carries_its_real_count(self) -> None:
        """The control: the zero form must not replace the real one."""
        rendered = _rendered(
            conventions=[{"name": "n", "description": "d", "severity": "must",
                          "category": "architecture", "fqn": "proj::c"}],
        )
        assert '<conventions count="1">' in rendered
        assert '<conventions count="0" />' not in rendered

    def test_the_axes_without_a_second_channel_are_left_quiet(self) -> None:
        """Not an oversight — see the module docstring.

        `dependencies` and `children` have no rival delivery path, so nothing
        shown already reads as "there are none". Rendering them empty would add a
        line to every entity for an ambiguity that does not exist, and a reader
        who sees noise on every call stops reading the whole block.
        """
        rendered = _rendered(dependencies=[], children=[])
        assert "<dependencies" not in rendered
        assert "<children" not in rendered
