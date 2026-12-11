"""Whether git confirms that a raised code task is about code that moved — the rules (KR-17, ADR-195).

## What it does not do

- It reads no git and no graph. Which files changed between the commit a verdict was checked on (P)
  and the commit its line stands on (F) is git's answer, asked by the orchestrator (it holds the
  clone); where each moved symbol lives is the line's, read by `claims.symbols_on_line`. Both reach
  here as data (`claim_confirming.confirm_raises`).
- It answers by FILE, as git does (the same unit KR-14 completes a check by): a file that changed
  confirms every moved symbol in it, even one the change never touched — then the model is asked,
  as before KR-17. Only a raise all of whose moved code sits in files git says did not change is
  refuted.
- It does not refute what it cannot place. A symbol the line no longer holds names no file there (a
  file identity names its own path); a raise whose named files are all unchanged but which also moved
  such a symbol is `unreadable` — git was never asked about the file a deletion would show in, and the
  task stands for the model. The careful side, like a clone git cannot read.

## What it does

The sweep compares a position's check with the line's code as the GRAPH holds it, and the graph can
say «moved» for code no commit touched: read while a reanalysis or an overlay recompute writes it, or
holding a stub's mark on a real node (KR-17, the probe of 2026-10-23). Git is the arbiter: a raise is
`CONFIRMED` when at least one moved identity's file changed between P and F, `UNCONFIRMED` when every
moved identity's file is named and none changed — the shift is not real, the task is closed with
`CAUSE_NO_FILE_CHANGED` and the model is not asked — and `UNREADABLE` otherwise. With nothing moved any
more the verdict is `UNCONFIRMED` with nothing settled: the code is as checked, and the task closes with
KR-14's cause, not this one (`claim_confirming`). Every verdict carries
the moved identities git SETTLES (file named and unchanged): the carry takes them at their checked
fingerprint (`git_trusted_code`), because a file git says did not change holds the same symbols at P
and at F — KR-14's principle, applied to what the graph says moved rather than to what it never read.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from graph_service.domain.claim_carry import moved_identities

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping, Sequence

    from graph_service.domain.claims import CodeCheck, LineSymbol

#: What git said of a raise. Unreadable is not a verdict a request keeps: it is asked again next pass.
CONFIRMED: Final = "confirmed"
UNCONFIRMED: Final = "unconfirmed"
UNREADABLE: Final = "unreadable"

#: Why a raise git did not confirm was closed rather than reviewed — what a person reads on it. The
#: opening words are what the program's summary probe counts these closures by.
CAUSE_NO_FILE_CHANGED: Final = (
    "git shows no change to the files of the checked symbols between the commit the verdict was "
    "checked on and this line's commit; the graph was read while it was being written — the shift is "
    "not real, and the model is not asked"
)

#: How a file's identity begins (`file/<path from the project's root>`): a file names its own path.
FILE_IDENTITY: Final = "file/"


@dataclass(frozen=True)
class RaiseVerdict:
    """What git says of one raise: the verdict, the moved identities it settles, and — unreadable — why."""

    verdict: str
    settled: tuple[str, ...] = ()
    why: str = ""


def file_of(identity: str, symbols: Mapping[str, LineSymbol]) -> str:
    """Where ``identity``'s code lives on the line — its symbol's file, a file identity's own path, or
    "" for a symbol the line does not hold."""
    symbol = symbols.get(identity)
    if symbol is not None and symbol.file_path:
        return symbol.file_path
    return identity.removeprefix(FILE_IDENTITY) if identity.startswith(FILE_IDENTITY) else ""


def judge_raise(check: CodeCheck, symbols: Mapping[str, LineSymbol], changed: Collection[str]) -> RaiseVerdict:
    """Git's verdict on a raise about ``check`` — ``symbols``: the line's code for the check's identities
    (`claims.symbols_on_line`); ``changed``: every spelling the graph stores the paths git named under."""
    moved = moved_identities(check, {i: s.fingerprint for i, s in symbols.items()})
    files = {identity: file_of(identity, symbols) for identity in moved}
    settled = tuple(sorted(i for i, path in files.items() if path and path not in changed))
    if any(path and path in changed for path in files.values()):
        return RaiseVerdict(CONFIRMED, settled)
    unnamed = sorted(i for i, path in files.items() if not path)
    if unnamed:
        return RaiseVerdict(UNREADABLE, settled, why=_unnamed(unnamed))
    return RaiseVerdict(UNCONFIRMED, settled)


def _unnamed(identities: Sequence[str]) -> str:
    shown = ", ".join(identities[:3]) + (f" and {len(identities) - 3} more" if len(identities) > 3 else "")
    return f"the line holds no file for {shown}, so git cannot say whether it was removed"


def git_trusted_code(
    check: CodeCheck, now_code: Mapping[str, str | None], settled: Collection[str],
) -> dict[str, str | None]:
    """The line's code as the carry reads it: an identity git settled takes its checked fingerprint."""
    return {**now_code, **{identity: check.fingerprints.get(identity) for identity in settled}}
