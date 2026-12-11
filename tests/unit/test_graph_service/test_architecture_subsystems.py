"""get_architecture includes algorithmically-detected subsystems (ADR-008)."""

from __future__ import annotations

from typing import Any

from graph_service.domain.architecture import get_architecture


class _FakeRepo:
    """Returns subsystem rows for the SUBSYSTEMS cypher, [] for the rest."""

    def __init__(self, subsystem_rows: list[dict[str, Any]]) -> None:
        self._subsystems = subsystem_rows

    async def query(self, cypher: str, **_params: Any) -> list[dict[str, Any]]:
        if "detected_by = 'community_detection'" in cypher:
            return self._subsystems
        return []


async def test_subsystems_included_in_overview() -> None:
    repo = _FakeRepo([
        {"fqn": "p::bounded_context/auth", "name": "auth",
         "members": ["p::python_package/auth.api", "p::python_package/auth.core"]},
        {"fqn": "p::bounded_context/billing", "name": "billing",
         "members": ["p::python_package/billing.core"]},
    ])
    result = await get_architecture(repo, "p")
    assert "subsystems" in result
    assert [s["name"] for s in result["subsystems"]] == ["auth", "billing"]
    assert result["subsystems"][0]["members"] == [
        "p::python_package/auth.api", "p::python_package/auth.core",
    ]


async def test_no_subsystems_yields_empty_list() -> None:
    result = await get_architecture(_FakeRepo([]), "p")
    assert result["subsystems"] == []
