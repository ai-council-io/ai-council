"""The two git answers the vanished-branch rescue asks for, faked from the tables its tests speak in.

The tests describe a repository as "which vanished branches does each target already hold" —
``{target: [vanished names]}`` — because that is how a person states a merge. The rescue has asked
the ancestry half of that question once per vanished branch since ADR-168 (``tips_containing``:
which live tips hold this commit), so the tables are turned round here, in one place, instead of
in every file.

Both fakes rely on the fixtures' naming: a branch called ``x`` has the tip ``tip-x``.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path

from ai_council_shared.git_branches.content_merges import ContentMerges
from ai_council_shared.git_branches.refs import BranchRef


def holding(
    table: dict[str, list[str]] | None,
) -> Callable[[Path, str], Awaitable[set[str]]]:
    """A ``tips_containing`` that answers from ``{target: [vanished names it holds]}``."""

    async def _tips_containing(_repo: Path, commit: str) -> set[str]:
        source = commit.removeprefix("tip-")
        return {f"tip-{target}" for target, sources in (table or {}).items() if source in sources}

    return _tips_containing


def equivalent(
    table: dict[str, list[str]] | None,
    *,
    asked: list[str] | None = None,
) -> Callable[..., Awaitable[ContentMerges]]:
    """A ``content_merged_into`` that answers from ``{target: [branches squashed into it]}``.

    ``asked`` collects the targets it was asked about, for the tests that pin WHERE the content
    question is put — it stays on the parent and the default, being the expensive one.
    """

    async def _content_merged_into(
        _repo: Path, *, target: BranchRef, candidates: list[BranchRef], **_: object,
    ) -> ContentMerges:
        if asked is not None:
            asked.append(target.name)
        names = {c.name for c in candidates}
        return ContentMerges(
            merged=[n for n in (table or {}).get(target.name, []) if n in names],
        )

    return _content_merged_into
