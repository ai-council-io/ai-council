"""The permission matrix is a MIRROR of the server catalog, and mirrors drift.

What this does NOT do: check that a rendered cell writes the grant the lattice
expects, or that a section's title makes sense. It compares the two catalogs'
`(resource_type, feature, action)` sets — every section of the matrix against
what `full_access_grants()` actually issues — nothing more.

Why it exists at all: the client catalog is a hand-maintained copy of a server
one, and the project's own rule for such a list is that it gets a divergence
gate rather than a comment asking people to remember. The cost of forgetting is
invisible in exactly the wrong direction — the server mints a grant nobody can
tick, so the capability silently cannot be delegated, and every test stays
green. The other direction is as quiet: a cell the server does not issue writes
a row that authorises nothing (and `set_permission` now refuses it, ADR-120).

The server side is read from the PRODUCER, `full_access_grants()`, not rebuilt
from `ACTIONS` × features here: the rebuilt copy is how this test once stayed
green while the catalog stopped issuing `compliance:edit` and the matrix still
drew it.

The TS side is parsed as text because there is no JS runtime here. That is a
text instrument over a language it does not understand, so it is written to
FAIL LOUDLY when it cannot resolve something rather than to quietly compare a
smaller set: an unresolved reference raises, it never shrinks the comparison.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
from authz_service.catalog import full_access_grants

_CATALOG_TS = (
    Path(__file__).resolve().parents[3]
    / "ui" / "src" / "features" / "admin" / "roles" / "catalog.ts"
)

_KEY = re.compile(r"key:\s*'([^']+)'")
_OBJECT = re.compile(r"\{([^{}]*)\}")

Cell = tuple[str, str, str]


def _bracketed(source: str, start: int) -> str:
    """The `[...]` beginning at ``start``, honouring nesting.

    A regex cannot do this: the arrays hold object literals with their own
    brackets, and a non-greedy match stops at the first `]` inside one.
    """
    depth = 0
    for i in range(start, len(source)):
        if source[i] == "[":
            depth += 1
        elif source[i] == "]":
            depth -= 1
            if depth == 0:
                return source[start:i + 1]
    raise AssertionError(f"unbalanced '[' at offset {start} in {_CATALOG_TS}")


def _entries(array: str, source: str = "") -> list[tuple[str, bool]]:
    """``(key, view_only)`` for every object literal in one array's text.

    `viewOnly` carries the reason the row has no other cell — a string literal,
    or a `const` of one declared in ``source``. An object with no `key:`, or a
    `viewOnly` this parser cannot resolve to a non-empty string, is something it
    does not understand, and it says so.
    """
    entries: list[tuple[str, bool]] = []
    for obj in _OBJECT.findall(array):
        key = _KEY.search(obj)
        if key is None:
            raise AssertionError(f"an entry without `key:` in {_CATALOG_TS.name}: {{{obj.strip()}}}")
        view_only = "viewOnly" in obj
        if view_only:
            reason = re.search(r"viewOnly:\s*(?:'([^']+)'|([A-Z_]+)\b)", obj)
            constant = reason and reason[2] and re.search(
                rf"const {reason[2]}\s*=\s*'([^']+)'", source,
            )
            if not reason or not (reason[1] or constant):
                raise AssertionError(
                    f"`viewOnly` must be a non-empty reason, as a string or a const of one: "
                    f"{{{obj.strip()}}}",
                )
        entries.append((key[1], view_only))
    return entries


def _named_array(source: str, name: str) -> list[tuple[str, bool]]:
    # An optional type annotation (`const X: MatrixFeature[] = [`) is part of the shape.
    m = re.search(rf"const {re.escape(name)}\s*(?::\s*[\w.<>\[\]]+\s*)?=\s*\[", source)
    if m is None:
        raise AssertionError(
            f"{_CATALOG_TS.name} has no `const {name} = [`. The mirror was "
            f"restructured; this gate must be taught the new shape rather than "
            f"deleted — deleting it is how the two catalogs drift.",
        )
    return _entries(_bracketed(source, m.end() - 1), source)


def _field(source: str, field: str, body: str) -> list[tuple[str, bool]]:
    """The entries of `field:` inside one section body, literal or by reference."""
    m = re.search(rf"{field}:\s*(\[|\w+)", body)
    if m is None:
        raise AssertionError(f"section without `{field}:` in {_CATALOG_TS.name}: {body[:120]}")
    if m.group(1) == "[":
        return _entries(_bracketed(body, m.end() - 1), source)
    return _named_array(source, m.group(1))


def _mirror_cells() -> set[Cell]:
    """Every (resource_type, feature, action) the matrix can render, in every section."""
    source = _CATALOG_TS.read_text(encoding="utf-8")
    cells: set[Cell] = set()
    # The trailing comma is load-bearing: `MatrixSection` declares the field as
    # a UNION (`'project_feature' | 'settings' | …`), and without it the first
    # match is the type declaration, whose "section body" has no features. The
    # positive control below caught exactly that.
    for m in re.finditer(r"resourceType:\s*'(\w+)',", source):
        # The section body runs to the next `resourceType:` or to the end; the
        # two field lookups below are anchored, so an over-long slice is safe.
        nxt = source.find("resourceType:", m.end())
        body = source[m.end():nxt if nxt != -1 else len(source)]
        actions = [key for key, _ in _field(source, "actions", body)]
        for feature, view_only in _field(source, "features", body):
            if view_only and "view" not in actions:
                raise AssertionError(f"`{feature}` is viewOnly in a section with no view column")
            for action in actions:
                if not view_only or action == "view":
                    cells.add((m.group(1), feature, action))
    return cells


def _server_cells() -> set[Cell]:
    return {(g.resource_type, g.feature, g.action) for g in full_access_grants()}


def test_the_ts_mirror_is_parseable_at_all() -> None:
    """A positive control. Without it, a parser that silently returns nothing
    would make every comparison below pass over two empty sets — and one row
    per resource type, so a section the parser stopped reading is noticed."""
    cells = _mirror_cells()
    assert len(cells) > 30, f"parsed only {len(cells)} cells — the parser, not the mirror, is wrong"
    assert ("project_feature", "code", "view") in cells
    assert ("settings", "vms", "edit") in cells
    assert ("project_create", "disk", "create") in cells
    # A view-only row keeps its view cell: the flag narrows a row, it does not drop it.
    assert ("settings", "license", "view") in cells


@pytest.mark.parametrize("cell", sorted(_server_cells()), ids=":".join)
def test_every_server_grant_has_a_cell_in_the_matrix(cell: Cell) -> None:
    """A grant the server mints and the matrix cannot show is a capability no
    admin can delegate — and nothing reports it."""
    assert cell in _mirror_cells(), (
        f"`{':'.join(cell)}` is in authz_service/catalog.py but no section of "
        f"{_CATALOG_TS.name} renders it. Add the row (or the section, for an action "
        f"that belongs to one feature) or the grant is unreachable."
    )


def test_the_matrix_offers_no_cell_the_server_cannot_mint() -> None:
    """The other direction: a cell whose grant the lattice never issues writes a
    permission row that authorises nothing, and reads as working to whoever
    ticks it."""
    stray = _mirror_cells() - _server_cells()
    assert not stray, (
        f"{_CATALOG_TS.name} renders {sorted(stray)}, which authz_service/catalog.py "
        f"does not mint. A feature with nothing to edit carries `viewOnly: '<why>'` there."
    )


def test_a_view_only_flag_the_parser_cannot_read_is_refused() -> None:
    """Control: the reason must resolve to a non-empty string, or the parser says it cannot tell."""
    consts = "const WHY = 'installation-wide'\n"
    assert _entries("[{ key: 'license', viewOnly: 'nothing to edit' }]") == [("license", True)]
    assert _entries("[{ key: 'license', viewOnly: WHY }]", consts) == [("license", True)]
    assert _entries("[{ key: 'vms', label: 'VMs' }]") == [("vms", False)]
    for unreadable in ("viewOnly: true", "viewOnly: ''", "viewOnly: UNDECLARED"):
        with pytest.raises(AssertionError, match="non-empty reason"):
            _entries(f"[{{ key: 'license', {unreadable} }}]", consts)
    with pytest.raises(AssertionError, match="without `key:`"):
        _entries("[{ label: 'nameless' }]")
