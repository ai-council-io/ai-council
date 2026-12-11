"""Which gateway-client calls start a model the project pays for.

A call so marked sends material to a model run the company is billed for — today the project's
reviewer, reached by `run_review` and `review_supplied_diff`. A tool that makes such a call is
marked `ModelRun` in `mcp_tool_profiles.yml`, and `tool_contract` then publishes no
`readOnlyHint` for it, even when it writes nothing into Council: a client that runs read-only
tools without asking (Codex) would otherwise spend the money and send the code unasked (HK-7.28).

The mark is the claim, made at the method that calls the paid route. Nothing here checks that an
unmarked method reaches no model; the gate
`tests/unit/test_mcp_server/test_a_tool_that_only_reads_says_so_to_the_client.py` only carries the
claim from the method to every tool that calls it.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TypeVar

_MARK = "__starts_a_model_run__"

F = TypeVar("F", bound=Callable[..., object])


def starts_a_model_run(method: F) -> F:
    """Mark a client method whose route starts a model run the project pays for."""
    setattr(method, _MARK, True)
    return method


def marked_as_starting_a_model_run(method: object) -> bool:
    """Whether ``method`` carries the mark of `starts_a_model_run`."""
    return getattr(method, _MARK, False) is True


__all__ = ["marked_as_starting_a_model_run", "starts_a_model_run"]
