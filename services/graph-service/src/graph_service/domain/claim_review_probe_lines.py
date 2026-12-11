"""Whether a calibration probe's known answer stands on the line it is asked on (ADR-233 BR-D5; BR-4.4d-3).

The reviewer's calibration (`claim_review_calibration`) is drawn from answers the base already holds, each about
texts: a declaration or an acquittal about two heads, a position about the text it was written over, a finished
set's answer about the texts its reviewer read. Its statements read those by the heads, and mark each entry with a
revision. Here such a row is kept only where the line it would be asked on — or was answered on — still reads every
one of those texts (`claim_line_text.kept_on_their_lines`): with revisions a line can read another text of the same
entry, and there the answer is about a text nobody on that line reads.

What this does NOT do: ask about the line's own text instead. A probe whose line reads another text has no known
answer there and is left out — the set is one probe smaller, never scored against a guess. Nor does it read a row
of an entry with no revision again: the head is that entry's text on every line, so such a row costs no statement.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol, TypeVar

from graph_service.domain.claim_line_text import kept_on_their_lines, revised_texts

if TYPE_CHECKING:
    from collections.abc import Hashable, Mapping, Sequence

    from graph_service.repository import Neo4jRepository

_Pair = TypeVar("_Pair", bound="Hashable")


class PairProbe(Protocol):
    """A pair probe as drawn: the entry it asks about and the revised texts its answer is about."""

    @property
    def entry(self) -> str: ...

    @property
    def revised(self) -> tuple[tuple[str, str], ...]: ...


def _own(row: Mapping[str, Any]) -> tuple[tuple[str, str], ...]:
    """The row's entry's text, when the entry has a revision: ``entry``, ``entry_hash``, ``revised``."""
    return revised_texts((str(row["entry"]), str(row["entry_hash"]), row["revised"]))


async def placed(
    repo: Neo4jRepository, project_id: str, probes: Mapping[_Pair, PairProbe], lines: Mapping[str, tuple[str, str]],
) -> dict[_Pair, tuple[str, str]]:
    """Each pair probe with its entry's line and incarnation (``lines``), while that line reads every revised text
    the answer about the pair is about. A probe whose entry has no line is placed nowhere, as before."""
    kept = await kept_on_their_lines(repo, project_id, {
        pair: (lines.get(probe.entry, ("", "1"))[0], probe.revised) for pair, probe in probes.items()
    })
    return {pair: lines[probe.entry] for pair, probe in probes.items() if pair in kept and probe.entry in lines}


async def outdated_on_their_lines(
    repo: Neo4jRepository, project_id: str, rows: Sequence[Mapping[str, Any]], lines: Mapping[str, tuple[str, str]],
) -> dict[str, tuple[str, str]]:
    """The declared-replaced entries of ``rows`` with the line each would be asked on (``lines``), while that line
    reads the text the declaration was made over."""
    kept = await kept_on_their_lines(repo, project_id, {
        str(row["entry"]): (lines.get(str(row["entry"]), ("", "1"))[0], _own(row)) for row in rows
    })
    return {entry: line for entry, line in lines.items() if entry in kept}


async def held_on_their_lines(
    repo: Neo4jRepository, project_id: str, rows: Sequence[Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    """The rows of entries known to hold whose position's line (``line_fqn``) still reads the head's text: what the
    entry was written against is the head's. Read after the draw's own bound, so a row left out leaves the pool
    one shorter."""
    kept = await kept_on_their_lines(repo, project_id, {
        number: (str(row["line_fqn"]), _own(row)) for number, row in enumerate(rows)
    })
    return [row for number, row in enumerate(rows) if number in kept]


async def answers_still_read(
    repo: Neo4jRepository, project_id: str, rows: Sequence[Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    """A finished set's answers (``fqn``, ``line_fqn``, the entry's and the other entry's ``…_hash`` and
    ``…_revised``) whose line still reads both texts each was given about — the ones a new set may carry."""
    kept = await kept_on_their_lines(repo, project_id, {
        str(row["fqn"]): (str(row["line_fqn"]), revised_texts(
            (str(row["entry"]), str(row["entry_hash"]), row["entry_revised"]),
            (str(row["other"]), str(row["other_hash"]), row["other_revised"]),
        ))
        for row in rows
    })
    return [row for row in rows if str(row["fqn"]) in kept]
