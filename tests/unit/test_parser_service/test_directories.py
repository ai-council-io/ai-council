"""Per-company ``root`` scoping for parser-service ``/directories`` (ADR-041 phase 8.2).

The listing is confined to ``PROJECTS_ROOT / root``; ``subpath`` (relative to
PROJECTS_ROOT, per the UI contract) is clamped so a caller can never escape the
company root, whatever path they craft.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from parser_service import directories


@pytest.fixture
def projects_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Build a fake /projects with two companies' subtrees and point the module at it."""
    (tmp_path / "acme" / "proj1" / ".git").mkdir(parents=True)
    (tmp_path / "acme" / "proj1" / "pkg").mkdir()
    (tmp_path / "acme" / "proj2").mkdir()
    (tmp_path / "other" / "secret").mkdir(parents=True)
    monkeypatch.setattr(directories, "PROJECTS_ROOT", tmp_path)
    return tmp_path


def _names(resp: dict[str, object]) -> list[str]:
    return [e["name"] for e in resp["directories"]]  # type: ignore[index, union-attr]


@pytest.mark.asyncio
class TestRootScoping:
    async def test_empty_root_lists_whole_volume(self, projects_tree: Path) -> None:
        resp = await directories.list_directories(subpath="", root="")
        assert _names(resp) == ["acme", "other"]

    async def test_company_root_lists_only_its_subtree(self, projects_tree: Path) -> None:
        resp = await directories.list_directories(subpath="", root="acme")
        # Only acme's projects, and entry paths stay absolute under /projects.
        assert _names(resp) == ["proj1", "proj2"]
        paths = {e["path"] for e in resp["directories"]}  # type: ignore[index, union-attr]
        assert paths == {"/projects/acme/proj1", "/projects/acme/proj2"}

    async def test_has_git_flag(self, projects_tree: Path) -> None:
        resp = await directories.list_directories(subpath="", root="acme")
        by_name = {e["name"]: e for e in resp["directories"]}  # type: ignore[index, union-attr]
        assert by_name["proj1"]["has_git"] is True
        assert by_name["proj2"]["has_git"] is False

    async def test_subpath_within_root_drills_down(self, projects_tree: Path) -> None:
        # subpath is PROJECTS_ROOT-relative (UI contract): "acme/proj1".
        resp = await directories.list_directories(subpath="acme/proj1", root="acme")
        assert _names(resp) == ["pkg"]

    async def test_subpath_escaping_root_is_clamped(self, projects_tree: Path) -> None:
        # A caller scoped to acme asks for another company's path → clamp to acme.
        resp = await directories.list_directories(subpath="other", root="acme")
        assert _names(resp) == ["proj1", "proj2"]
        assert "secret" not in _names(resp)

    async def test_dotdot_subpath_cannot_escape_root(self, projects_tree: Path) -> None:
        resp = await directories.list_directories(subpath="acme/../other", root="acme")
        assert "secret" not in _names(resp)
        assert _names(resp) == ["proj1", "proj2"]

    async def test_malformed_root_stays_within_volume(self, projects_tree: Path) -> None:
        # A root that would escape /projects collapses to the whole volume, never
        # to a sibling of the projects dir.
        resp = await directories.list_directories(subpath="", root="../etc")
        assert _names(resp) == ["acme", "other"]
