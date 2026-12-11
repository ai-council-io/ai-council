"""A pair task about two texts of ONE entry — a revision conflict (ADR-233 BR-D5; BR-4.6b-2b) — as the knowledge
reviewer is told it.

Two branches edited one entry from the same text, both edits reached a line, and neither was made from the other: the
line reads one text (the winner) and its readers are told the other conflicts (`revision_select` in graph-service). The
review asks about the two by identity (`claim_revision_conflicts`). The instruction speaks of a pair as two entries,
so the task's block says what the two are and how the pair relations read for them.

What a verdict on the two texts means is graph-service's (`claim_revision_conflicts`, BR-4.6b-2b-2): nothing is written
between positions — review rewrites no text — and the conflict's reader is told what was found, beside the conflict.

What this does NOT do: enter the prompt's fingerprint — its probe pair is `similar_entry`
(`knowledge_review._identity_probe`), so the reviewer's calibration does not measure conflict tasks.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Callable

    from ai_council_shared.agent_job_contract import KnowledgeReviewItem

#: The reason a conflict task carries — `claim_revision_conflicts` raises it; ``entry_fqn`` is the entry and the text
#: the line reads, ``other_entry_fqn`` the rival text's own address (``<entry>@<n>`` or ``<entry>@head``).
REASON_REVISION_CONFLICT: Final = "revision_conflict"

#: Why the task was set, in the reviewer's words (`knowledge_review._REASON_WORDS`, also the request's journal).
CONFLICT_WORDS: Final = (
    "two branches edited this one entry from the same text, both edits reached this line, and neither was made "
    "from the other — this line reads the first text, and its readers are told the two conflict"
)

#: How the task is answered: the pair relations, read for two texts of one entry.
CONFLICT_RELATIONS: Final = (
    "Answer as for any pair task, with the text this line reads as the newer entry and the other text as the other "
    'entry: "replaces" — the text this line reads supersedes the other; "replaced_by" — the other text supersedes '
    'it; "disputes" — they contradict each other; "alongside" — they agree or complement each other, so one text '
    'made from both would lose nothing either says. Ground on source "entry" and "other_entry" as usual.'
)


def conflict_head(
    number: int, item: KnowledgeReviewItem, entry_line: Callable[..., str],
) -> list[str] | None:
    """The head of a conflict task's block — its title, its two texts, why it was asked and how to answer — or None
    for any other pair task. ``entry_line`` renders one side as the reviewer's entry lines are rendered
    (`knowledge_review._entry_line`)."""
    if REASON_REVISION_CONFLICT not in item.reasons:
        return None
    return [
        f"## Task {number} — pair task: two texts of ONE entry",
        entry_line("Text this line reads", item),
        entry_line("Other text of the same entry", item, other=True),
        f"Asked because: {CONFLICT_WORDS}.",
        CONFLICT_RELATIONS,
    ]
