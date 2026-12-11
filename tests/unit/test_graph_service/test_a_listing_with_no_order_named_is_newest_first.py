"""A caller that names no order gets the newest entries first, whatever `sort_desc` says.

`_list_order`'s docstring calls this the listing's contract, and the tests beside it
(`test_list_knowledge_cypher.py`, `test_a_knowledge_page_is_ordered_and_cut_on_the_server.py`) build
their pages with `sort_by` named, so the empty-name branch was held by nothing. A caller that sends
no `sort_by` would otherwise see its oldest entries on the first page.
"""

from __future__ import annotations

import pytest
from graph_service.domain.knowledge.listing import _list_order


@pytest.mark.parametrize("sort_desc", [True, False])
def test_no_order_named_is_newest_first(sort_desc: bool) -> None:  # noqa: FBT001
    order = _list_order("", sort_desc)
    assert order.startswith("k.updated_at DESC"), order
    assert "k.fqn" in order, "the fqn is the last key, so a page boundary between equal timestamps holds"


def test_a_named_order_keeps_its_direction() -> None:
    """The control: the default must not override an order the caller asked for."""
    order = _list_order("title", False)
    assert "DESC" not in order, order
    assert "updated_at" not in order, order
