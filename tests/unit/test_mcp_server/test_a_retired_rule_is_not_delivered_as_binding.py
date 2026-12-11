"""The reflection prompts must not present a rule out of force as binding (AF-352).

Measured 2026-08-25 by set difference across two sessions holding two halves of the same
question. The Stop checkpoint delivered 67 MUST conventions; a live count of
`enabled AND must` returned 66. The extra one:

    [must] enabled=False scope=entity bound=148
        Agent git clones are HTTPS-only and immune to insteadOf (ADR-025)
        deleted_at: 2026-08-21T11:00:40Z

Soft-deleted four days earlier, superseded by a live rule that says the same thing about a
wider population — and still arriving in every session's checkpoint under `[MUST]`.

## Why this is a delivery bug and not a listing bug

`GET_CONVENTIONS_CYPHER` returns retired rules deliberately, and says so at the projection:
an operator has to be able to find and restore what they deleted. Every DELIVERY query in
`graph_service/domain/conventions.py` filters `enabled: 'true'` — the hook's
`conventions/project-scope` among them, which is why the hook was correct throughout.

The checkpoint is a delivery that reads the operator's listing. So the defect is not that
the listing includes retirements; it is that one consumer of it forgot they were there.

## The direction of the error is what makes it a MUST

An omitted rule is a rule someone can still go and read. A RETIRED rule presented as
binding inverts a decision somebody made deliberately: it re-imposes, silently and on every
session, a rule its owner removed. Here the retired rule and its replacement disagree about
scope — the retired one governs clones, the live one governs every remote operation — so an
agent obeying the retired text believes it has covered a case it has not.
"""
from __future__ import annotations

from typing import Any

import pytest


def _convention(**over: Any) -> dict[str, Any]:  # noqa: ANN401 — arbitrary payload fields
    """A convention shaped the way the gateway's `ConventionResponse` declares it.

    `enabled` is a bool and `deleted_at` a string-or-null at THIS hop — graph-service
    stores both as strings, and the schema in between converts. A fixture that copied the
    storage shape would pass while production compared a bool against `"true"`.
    """
    base: dict[str, Any] = {
        "fqn": "p::convention/x", "name": "X", "description": "body",
        "severity": "must", "scope": "project", "enabled": True, "deleted_at": None,
    }
    base.update(over)
    return base


class _Response:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, Any]:
        return self._payload


@pytest.mark.asyncio
class TestOnlyRulesInForceReachTheChecklist:
    async def _context(self, conventions: list[dict[str, Any]]) -> dict[str, Any]:
        from mcp_server import gateway_client as gc

        class _Client(gc._ReflectionMixin):
            """Only the mixin under test — the real client needs auth and a pool."""

            async def _request(self, *_a: object, **_k: object) -> _Response:
                return _Response({"conventions": conventions})

        return await _Client().get_reflection_context(
            "proj", include_conventions=True, include_smells=False,
        )

    async def test_a_disabled_must_never_reaches_must_conventions(self) -> None:
        ctx = await self._context([
            _convention(name="live"),
            _convention(name="retired", enabled=False),
        ])

        assert [c["name"] for c in ctx["must_conventions"]] == ["live"]

    async def test_a_soft_deleted_must_never_reaches_must_conventions(self) -> None:
        """A delete stamps `deleted_at` AND switches the rule off (`SOFT_DELETE_CONVENTION_CYPHER`).

        This fixture used to carry the stamp with `enabled=True` — a shape no delete writes, and
        exactly the shape of a RESTORED rule. The predicate it certified dropped every restored
        MUST rule from the checkpoint.
        """
        ctx = await self._context([
            _convention(name="live"),
            _convention(name="deleted", enabled=False, deleted_at="2026-08-21T11:00:40Z"),
        ])

        assert [c["name"] for c in ctx["must_conventions"]] == ["live"]

    async def test_a_restored_must_arrives_although_it_keeps_its_deletion_stamp(self) -> None:
        """A restore switches the rule back on and keeps `deleted_at` as history."""
        ctx = await self._context([
            _convention(name="restored", enabled=True, deleted_at="2026-08-21T11:00:40Z"),
        ])

        assert [c["name"] for c in ctx["must_conventions"]] == ["restored"]

    async def test_a_live_must_still_arrives(self) -> None:
        """The control. A filter that delivers nothing would pass both tests above."""
        ctx = await self._context([_convention(name="live")])

        assert [c["name"] for c in ctx["must_conventions"]] == ["live"]

    async def test_the_rules_the_templates_render_are_only_those_in_force(self) -> None:
        """`conventions` is no operator's view: every template renders it as the project's rules.

        It was held unnarrowed on the belief that it was the listing a person restores from. That
        listing is the gateway route, and it keeps everything
        (`test_a_deleted_rule_is_neither_shown_nor_delivered_by_mcp.py` pins it); this list was read
        only by "Applicable Conventions" and its siblings, which delivered retired rules whole.
        """
        ctx = await self._context([
            _convention(name="live", severity="should"),
            _convention(name="retired", enabled=False),
        ])

        assert [c["name"] for c in ctx["conventions"]] == ["live"]
