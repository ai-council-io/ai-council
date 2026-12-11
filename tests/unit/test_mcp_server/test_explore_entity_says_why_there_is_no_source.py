"""`explore_entity` says why an entity's source is missing, as the Code screen does.

The gateway answers ``source_unavailable_reason`` when it could not read an entity's source; an agent
reading `explore_entity` would otherwise see an entity with no `<source>` and take it for one that has
none — the same silence the Code screen had until 2026-11-19
(`knowledge/note/5856b95a1f65499b983143f4b5a8c57d`).
"""

from __future__ import annotations

from mcp_server.tools.formatters import format_entity

_ENTITY = {"fqn": "p::file/ai-council/pkg/gone.py", "entity": {"name": "gone.py", "node_type": "File"}}


def test_a_reason_is_rendered_where_the_source_would_stand() -> None:
    out = format_entity({**_ENTITY, "source_snippet": None,
                         "source_unavailable_reason": "pkg/gone.py is not on disk & was moved"})

    assert "<source_unavailable>pkg/gone.py is not on disk &amp; was moved</source_unavailable>" in out
    assert "<source>" not in out


def test_a_source_that_arrived_carries_no_reason() -> None:
    # The control: the reason is not a decoration printed whatever happened.
    out = format_entity({**_ENTITY, "source_snippet": "x = 1", "source_unavailable_reason": None})

    assert "<source>x = 1</source>" in out
    assert "source_unavailable" not in out


def test_an_empty_file_says_it_is_empty() -> None:
    out = format_entity({**_ENTITY, "source_snippet": "", "source_unavailable_reason": None})

    assert '<source empty="true" />' in out
