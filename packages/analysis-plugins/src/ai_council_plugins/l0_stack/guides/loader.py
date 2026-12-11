"""Load framework knowledge guides by technology name."""

from __future__ import annotations

from pathlib import Path

_GUIDES_DIR = Path(__file__).parent

# Priority order for selecting which guide to return when multiple
# technologies are detected.  Platforms and frameworks shape the entire
# project, so their guides take precedence.
_CATEGORY_PRIORITY = [
    "platform",
    "backend_framework",
    "frontend_framework",
]


def get_guide(tech_name: str) -> str | None:
    """Load a framework guide by technology name.

    Returns the guide content as a string, or None if no guide exists.
    """
    path = _GUIDES_DIR / f"{tech_name}.md"
    if path.is_file():
        return path.read_text(encoding="utf-8")
    return None


def list_available_guides() -> list[str]:
    """List technology names that have guides available."""
    return sorted(p.stem for p in _GUIDES_DIR.glob("*.md"))


def select_guide_for_stack(
    technologies: list[dict[str, str]],
) -> tuple[str, str] | None:
    """Select the most relevant guide for a detected technology stack.

    Iterates technologies by category priority (platform first, then
    backend frameworks, then frontend frameworks).  Returns the first
    match that has a guide file.

    Returns:
        (tech_name, guide_content) tuple, or None if no guide matches.
    """
    by_category = _group_by_category(technologies)

    result = _find_guide_by_priority(by_category)
    if result is not None:
        return result

    return _find_guide_fallback(technologies, by_category)


def _group_by_category(
    technologies: list[dict[str, str]],
) -> dict[str, list[str]]:
    """Group technology names by their category."""
    by_category: dict[str, list[str]] = {}
    for tech in technologies:
        cat = tech.get("category", "")
        name = tech.get("name", "")
        if cat and name:
            by_category.setdefault(cat, []).append(name)
    return by_category


def _find_guide_by_priority(
    by_category: dict[str, list[str]],
) -> tuple[str, str] | None:
    """Check priority categories for a matching guide."""
    for category in _CATEGORY_PRIORITY:
        for tech_name in by_category.get(category, []):
            content = get_guide(tech_name)
            if content is not None:
                return (tech_name, content)
    return None


def _find_guide_fallback(
    technologies: list[dict[str, str]],
    by_category: dict[str, list[str]],
) -> tuple[str, str] | None:
    """Check remaining technologies not covered by priority categories."""
    checked: set[str] = set()
    for category in _CATEGORY_PRIORITY:
        checked.update(by_category.get(category, []))
    for tech in technologies:
        name = tech.get("name", "")
        if name and name not in checked:
            content = get_guide(name)
            if content is not None:
                return (name, content)
    return None
