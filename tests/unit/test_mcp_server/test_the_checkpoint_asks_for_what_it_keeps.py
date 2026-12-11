"""The completion checkpoint asks the gateway for what it KEEPS, and says what it is a page of.

WHAT THIS DOES NOT DO, first. It drives the real `_ReflectionMixin.get_reflection_context` and the
real `reflection_core` against a double of ONE hop — the gateway's HTTP call — and asserts on the
request that hop receives and the context the renderer gets. It says nothing about what the
gateway then does with `limit` and `paths`: that is
`tests/unit/api_gateway/test_a_problem_page_says_what_it_is_a_page_of.py` for the route and
`tests/integration/test_a_checkpoint_reads_only_the_problems_of_its_files_neo4j.py` for the read.

## Why

Measured 2026-10-16, keycloak, one edited Java file — the request the Stop hook sends:

    GET /reflection/completion-check                       4.9-6.3 s, answer 6 198 bytes
      /projects/{id}/conventions                           0.10 s,      42 342 bytes
      /projects/{id}/smells                                7.3 s,    4 348 087 bytes  (7 125 rows)
      /projects/{id}/knowledge                              4.5 s,    3 373 566 bytes  (3 265 entries)
      /projects/{id}/knowledge?limit=20&sort_by=created_at  0.71 s,      24 315 bytes

The three calls run in parallel, so the answer costs the slowest of them, and the checkpoint keeps
20 knowledge entries (`MAX_KNOWLEDGE`) and 15 problems (`MAX_SMELLS`) out of all that. The hook
waits 5 s, so the checklist arrived 3 times and was skipped on timeout 9 times
(`knowledge/note/3b8dc1d91d754483bac08858ad31e47c`).

Asking for a page makes the TOTAL a separate claim, and that is the second half of this gate: a
page counted by its own length reports "15 of 15" — a project with 7 125 problems rendered as one
with 15. The total must come from the envelope the producer sends, which is why both halves are
asserted here in one place.

Since 2026-11-17 the checklist is the only template, and it renders no knowledge entries, so the
cheapest page of them is none: the knowledge listing is not asked for at all.
"""
from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest
from mcp_server.gateway_client import AsyncHTTPClient
from mcp_server.reflection_core import MAX_SMELLS, fetch_context

#: What the dev stand holds for keycloak, 2026-10-16 — the numbers the renderer must print rather
#: than the length of the page it was handed.
_KNOWLEDGE_TOTAL = 3_265
_SMELLS_TOTAL = 7_125
_BY_SEVERITY = {"critical": 2, "high": 561, "medium": 6_000, "low": 562}


class _RecordingGateway:
    """The gateway hop, recording what it was asked for and answering like the live one."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, dict[str, Any]]] = []

    async def __call__(self, method: str, path: str, **kwargs: Any) -> MagicMock:  # noqa: ANN401
        params = dict(kwargs.get("params") or {})
        self.asked.append((path, params))
        body: dict[str, Any]
        if "conventions" in path:
            body = {"conventions": [
                {"severity": "must", "name": "a-rule", "description": "body", "enabled": True},
            ]}
        elif "smells" in path:
            # The live envelope: the page, and the PROJECT's own counts beside it.
            body = {
                "smells": [{"type": "long_method", "severity": "high", "file_path": "a.java"}],
                "total": _SMELLS_TOTAL,
                "by_severity": _BY_SEVERITY,
                "filtered_to_paths": "paths" in params,
            }
        elif "knowledge" in path:
            body = {
                "entries": [{"type": "note", "title": "t", "fqn": "k/1", "created_at": "2026-10-16"}],
                "total": _KNOWLEDGE_TOTAL,
                "has_more": True,
            }
        else:
            body = {}
        response = MagicMock(status_code=200, json=lambda body=body: body)
        response.raise_for_status = MagicMock()
        return response


def _params_for(asked: list[tuple[str, dict[str, Any]]], fragment: str) -> dict[str, Any]:
    for path, params in asked:
        if fragment in path:
            return params
    raise AssertionError(f"nothing was asked of {fragment}: {asked}")


async def _context(edited: list[str] | None = None) -> tuple[dict[str, Any], _RecordingGateway]:
    gateway = _RecordingGateway()
    client = AsyncHTTPClient.__new__(AsyncHTTPClient)
    client._request = gateway  # noqa: SLF001 — the one hop this gate doubles
    extra = {"edited_files": edited} if edited else None
    import mcp_server.reflection_core as core

    original = core.get_client
    core.get_client = lambda: client  # type: ignore[assignment]
    try:
        return await fetch_context("p1", extra=extra), gateway
    finally:
        core.get_client = original  # type: ignore[assignment]


@pytest.mark.asyncio
class TestItAsksForThePageItKeeps:
    async def test_the_knowledge_listing_is_not_asked_for_since_nothing_renders_it(self) -> None:
        _, gateway = await _context()

        asked = [path for path, _ in gateway.asked]
        assert not [path for path in asked if "/knowledge" in path], asked
        assert any("/smells" in path for path in asked), "the control: the gateway WAS asked"

    async def test_the_problem_listing_is_asked_for_the_rows_the_checkpoint_renders(self) -> None:
        _, gateway = await _context()

        params = _params_for(gateway.asked, "/smells")
        assert params.get("limit") == str(MAX_SMELLS), params

    async def test_the_edited_files_narrow_the_problem_listing_at_the_server(self) -> None:
        """The paths travel, so 4.3 MB of other files' problems never cross three processes."""
        _, gateway = await _context(["services/A.java", "services/B.java"])

        params = _params_for(gateway.asked, "/smells")
        assert params.get("paths") == "services/A.java,services/B.java", params


@pytest.mark.asyncio
class TestItSaysWhatThePageIsAPageOf:
    async def test_the_problem_total_and_severities_are_the_project_s(self) -> None:
        ctx, _ = await _context()

        assert ctx["smells_total"] == _SMELLS_TOTAL
        # The rendered summary names every severity the project carries, not the page's one row.
        for severity, count in _BY_SEVERITY.items():
            assert f"{severity}={count}" in ctx["smells_by_severity"], ctx["smells_by_severity"]

    async def test_a_page_narrowed_to_the_edited_files_says_so(self) -> None:
        ctx, _ = await _context(["services/A.java"])

        assert ctx["smells_filtered_to_edits"] is True
        assert ctx["smells_total"] == _SMELLS_TOTAL, "still the project's"

    async def test_an_answer_with_no_totals_is_counted_rather_than_invented(self) -> None:
        """An older gateway sends no `total`; the page's own length is then all there is.

        The control that keeps the two halves apart: this must stay a COUNT of what arrived, never
        a zero — a checkpoint that printed "0 problems" for a project it could not count would
        read as a clean bill (`A metric that cannot be computed says so`).
        """
        gateway = _RecordingGateway()

        async def without_totals(method: str, path: str, **kwargs: Any) -> MagicMock:  # noqa: ANN401
            response = await gateway(method, path, **kwargs)
            body = {k: v for k, v in response.json().items() if k not in {"total", "by_severity"}}
            stripped = MagicMock(status_code=200, json=lambda body=body: body)
            stripped.raise_for_status = MagicMock()
            return stripped

        client = AsyncHTTPClient.__new__(AsyncHTTPClient)
        client._request = without_totals  # noqa: SLF001
        import mcp_server.reflection_core as core

        original = core.get_client
        core.get_client = lambda: client  # type: ignore[assignment]
        try:
            ctx = await fetch_context("p1")
        finally:
            core.get_client = original  # type: ignore[assignment]

        assert ctx["smells_total"] == 1
