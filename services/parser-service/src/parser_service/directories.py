"""List available project directories from the mounted volume.

ADR-041 phase 8.2: browsing is scoped to a per-company filesystem ``root`` (a prefix
relative to ``/projects``). The gateway resolves the caller's company
``disk_root`` and passes it as the ``root`` query parameter; a platform admin
gets ``root=""`` (the whole volume). ``subpath`` stays relative to ``/projects``
(the UI strips the ``/projects/`` prefix off entry paths), so we resolve it
against ``PROJECTS_ROOT`` and then *clamp* it to stay within ``root`` — a caller
can never escape their company root, whatever ``subpath`` they craft.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Query
from pydantic import BaseModel

logger = logging.getLogger(__name__)

router = APIRouter(tags=["directories"])

PROJECTS_ROOT = Path("/projects")


class DirectoryEntry(BaseModel):
    """A directory entry available for analysis."""

    name: str
    path: str
    has_git: bool = False


class DirectoriesResponse(BaseModel):
    """Response with a list of available directories."""

    directories: list[DirectoryEntry]
    root: str


def _contain(parent: Path, child: str) -> Path | None:
    """Resolve ``parent / child`` and return it only if it stays within ``parent``.

    ``parent`` is assumed already resolved. Returns ``None`` when ``child`` (via
    ``..`` or an absolute component) would escape ``parent`` — the caller decides
    how to handle the breach (clamp or reject).
    """
    candidate = (parent / child).resolve() if child else parent
    if candidate == parent or candidate.is_relative_to(parent):
        return candidate
    return None


@router.get("/directories", response_model=DirectoriesResponse)
async def list_directories(
    subpath: str = Query("", description="Subdirectory to list (relative to projects root)"),
    root: str = Query("", description="Company root prefix (relative to projects root)"),
) -> dict[str, Any]:
    """List directories available for analysis, scoped to the company ``root``."""
    projects_root = PROJECTS_ROOT.resolve()

    # The company root confines everything below it. A malformed root (``..``
    # escape) collapses to the whole volume rather than leaking a sibling path.
    base = _contain(projects_root, root) or projects_root

    # ``subpath`` is relative to PROJECTS_ROOT (UI contract). Resolve it there,
    # then require it to stay within ``base``; otherwise clamp back to the root.
    if subpath:
        resolved = (projects_root / subpath).resolve()
        target = resolved if resolved.is_relative_to(base) else base
    else:
        target = base

    if not target.is_dir():
        return {"directories": [], "root": subpath}

    entries: list[dict[str, Any]] = []
    try:
        for item in sorted(target.iterdir()):
            if not item.is_dir():
                continue
            # Skip hidden directories
            if item.name.startswith("."):
                continue
            rel_path = str(item.relative_to(projects_root))
            entries.append(
                DirectoryEntry(
                    name=item.name,
                    path=f"/projects/{rel_path}",
                    has_git=(item / ".git").is_dir(),
                ).model_dump()
            )
    except PermissionError:
        logger.warning("Permission denied listing %s", target)

    return {"directories": entries, "root": subpath}
