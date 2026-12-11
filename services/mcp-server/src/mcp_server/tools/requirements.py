"""get_requirement_coverage — which requirements no test covers (KC-2.13, R-KR-45).

Renders the gateway's report as graph-service decided it: every list, an empty one included, says
what it holds. Nothing here re-derives a break — and an untested list graph-service could not decide
(`untested_unknown`) renders as not measurable with its cause, never as "none".
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from mcp_server.client import get_client, resolve_project
from mcp_server.server import mcp
from mcp_server.tools.response_budget import (
    REQUIREMENT_COVERAGE_RESPONSE_BUDGET_CHARS,
    share_budget,
    take_within_share,
)
from mcp_server.xml_text import xml_attr, xml_text

#: Each break list, in the order a reader fixes them, with what an entry in it asks for.
_BREAKS: tuple[tuple[str, str], ...] = (
    ("duplicates", "one number, several entries — keep one, renumber or withdraw the others"),
    ("unknown_references", "a test names a number no requirement carries — fix the mark or write the requirement"),
    ("untested", "a requirement whose status asks for a test has none — mark the test that checks it"),
    ("unnamed", "no tracker item closes the requirement on its «Requirements:» / «Требования:» line"),
    ("no_open_item",
     "not built whole, and only done or withdrawn items name it — open an item or correct the status"),
)


@mcp.tool()
async def get_requirement_coverage(project: str | None = None) -> str:
    """Call to see which specification requirements no test covers and where the tracing «test → requirement»
    breaks. A requirement is a knowledge entry tagged `requirement` whose title starts with its number
    (`R-KR-45 · …`); a test names it with `@pytest.mark.requirement("R-KR-45")` or a comment line
    `requirement: R-KR-45` above it; a tracker item closes it on a «Требования:» / «Requirements:» line.

    Returns the requirements with their tests and items, and five breaks: a number two entries carry, a
    test naming a number no requirement carries, a requirement with no test whose status asks for one,
    a requirement no item closes, and a requirement not built whole that only done or withdrawn items
    name. An item's status is its `status-*` tag; items with none are listed apart. A requirement
    marked not-implemented that already has tests is listed apart: its status probably lags. Read
    from the analysed default line — a test added only on a branch shows after that line is
    analysed. "Untested" is decided only when every file a mark can live in was read; until a full
    analysis reads them it says "not measurable" and why.

    Args:
        project: Project UUID or name (e.g. directory name). Omit to see available projects.
    """
    project_id = await resolve_project(project)
    report = await get_client().get_requirement_coverage(project_id)
    return format_requirement_coverage(report)


def format_requirement_coverage(report: dict[str, Any]) -> str:
    """The report as XML, inside `REQUIREMENT_COVERAGE_RESPONSE_BUDGET_CHARS`.

    What it does NOT do: show every row of a large spec. The page's size is set by the project —
    its requirements, its test marks, its files — and no argument bounds it, so every list SHARES
    the budget (`share_budget`): a list that needs less than its share is shown whole and the rest
    rolls to the lists still short. A list cut short says so with `budget_omitted` on its own
    element; its `count`, and the page's, are what the project HAS.
    """
    requirements = report.get("requirements") or []
    unknown = str(report.get("untested_unknown") or "")
    parts: list[str | _Section] = [
        f'<requirement_coverage requirements="{len(requirements)}">',
        f"  <reason>{xml_text(report.get('reason') or '')}</reason>",
        # The tracker items read — entries whose «Requirements:» / «Требования:» line names a number;
        # 0: no item closes anything.
        f"  <items_read>{xml_text(report.get('items_read', 0))}</items_read>",
    ]
    for key, ask in _BREAKS:
        found = report.get(key) or []
        if key == "untested" and unknown:
            parts.append('  <untested count="unknown">not measurable</untested>')
            continue
        means = f' means="{xml_attr(ask)}"' if found else ""
        parts.append(_Section(key, f' count="{len(found)}"{means}', tuple(f"    {_row(key, e)}" for e in found)))
    parts.append(
        f"  <untested_unknown>{xml_text(unknown or 'no — every file that can carry a mark was read')}"
        "</untested_unknown>",
    )
    lagging = report.get("tested_but_not_implemented") or []
    parts.append(_Section(
        "tested_but_not_implemented", f' count="{len(lagging)}"',
        tuple(f"    <number>{xml_text(number)}</number>" for number in lagging),
    ))
    unstated = report.get("items_without_status") or []
    parts.append(_Section(
        "items_without_status", f' count="{len(unstated)}"',
        tuple(f'    <item fqn="{xml_attr(i.get("fqn"))}">{xml_text(i.get("title"))}</item>' for i in unstated),
    ))
    unreadable = report.get("unreadable_files") or []
    parts.append(_Section(
        "unreadable_files", f' count="{len(unreadable)}"',
        tuple(f"    <file>{xml_text(path)}</file>" for path in unreadable),
    ))
    parts.append(_Section(
        "requirements", f' count="{len(requirements)}"',
        tuple(_requirement_row(requirement, unknown) for requirement in requirements),
    ))
    parts.append("</requirement_coverage>")

    sections = [part for part in parts if isinstance(part, _Section)]
    fixed = sum(len(part) + 1 for part in parts if isinstance(part, str)) + sum(s.wrapper() for s in sections)
    shares = dict(zip(
        (id(s) for s in sections),
        share_budget([s.cost() for s in sections], REQUIREMENT_COVERAGE_RESPONSE_BUDGET_CHARS - fixed),
        strict=True,
    ))
    lines: list[str] = []
    for part in parts:
        lines.extend([part] if isinstance(part, str) else part.render(shares[id(part)]))
    return "\n".join(lines)


#: Room reserved in every list's tag for a ` budget_omitted="…"` it may yet need, so the share
#: computed before the cut still holds after it.
_OMITTED_RESERVE = len(' budget_omitted="000000"')


@dataclass(frozen=True)
class _Section:
    """One list of the page: its element, its attributes, and its rows — each a whole line."""

    key: str
    attrs: str
    rows: tuple[str, ...]

    def wrapper(self) -> int:
        """What the list costs besides its rows: its tags, the cut marker it may need, newlines."""
        return len(f"  <{self.key}{self.attrs}>none</{self.key}>") + 2 + _OMITTED_RESERVE

    def cost(self) -> int:
        return sum(len(row) + 1 for row in self.rows)

    def render(self, share: int) -> list[str]:
        if not self.rows:
            return [f"  <{self.key}{self.attrs}>none</{self.key}>"]
        kept, omitted = take_within_share(self.rows, share)
        cut = f' budget_omitted="{omitted}"' if omitted else ""
        return [f"  <{self.key}{self.attrs}{cut}>", *kept, f"  </{self.key}>"]


def _requirement_row(requirement: dict[str, Any], unknown: str) -> str:
    tests = requirement.get("tests") or []
    items = requirement.get("items") or []
    first = f'{tests[0]["path"]}::{tests[0]["test"]}' if tests else ""
    # A test found is a fact; "no test found" is not one while files are unread.
    found = "unknown" if unknown and not tests else str(len(tests))
    open_items = sum(1 for item in items if item.get("status") == "open")
    return (
        f'    <requirement id="{xml_attr(requirement.get("id"))}" status="{xml_attr(requirement.get("status"))}" '
        f'tests="{found}" items="{len(items)}" open_items="{open_items}" first_test="{xml_attr(first)}">'
        f'{xml_text(requirement.get("title"))}</requirement>'
    )


def _row(key: str, entry: object) -> str:
    if key == "duplicates" and isinstance(entry, dict):
        held = "; ".join(f'{e.get("title")} ({e.get("fqn")})' for e in entry.get("entries") or [])
        return f'<duplicate id="{xml_attr(entry.get("id"))}">{xml_text(held)}</duplicate>'
    if key == "unknown_references" and isinstance(entry, dict):
        return (
            f'<reference id="{xml_attr(entry.get("id"))}" path="{xml_attr(entry.get("path"))}" '
            f'test="{xml_attr(entry.get("test"))}" line="{xml_attr(entry.get("line"))}"/>'
        )
    return f"<number>{xml_text(entry)}</number>"
