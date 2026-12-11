"""What a reader of a knowledge entry is told about the text it got among the entry's revisions (ADR-233), said
where the entry is read.

What this module does NOT do: choose the text (graph-service's ``revision_select`` does), or decide anything about the
conflict it names.
"""

from __future__ import annotations

from typing import Any

from mcp_server.xml_text import xml_attr, xml_text


def conflict_sentence(entry: dict[str, Any]) -> str:
    """What the reader of an entry whose text, as its line sees it, conflicts with another line's is told beside it
    (ADR-233 BR-D5): two branches edited it from the same text and both reached this line — and, when knowledge review
    has answered about the two texts (graph-service's ``revision_conflict_review``, BR-4.6b-2b-2), what it found, in the
    reviewer's words: review rewrites no text, so the reader is the one who acts on it. "" for any other entry.

    Every surface that hands an entry over says it in these words (BR-4.6c): ``get_knowledge``, ``list_knowledge``,
    ``brief_me_on`` and the Read hook (`hook_delivery.file_context`).

    What it does NOT do: show the other text — both bodies are not sent, by BR-D5; it names the address that reads it
    (a revision's ``<entry>@<n>``, the head's ``<entry>@head``). Nor end the conflict on a verdict: only an edit does.
    """
    rival = str(entry.get("revision_conflict") or "").strip()
    if not rival:
        return ""
    said = (
        "Two branches edited this entry from the same text, and both reached your branch's line: you are reading the "
        f'one that arrived later. The other is not shown here; read it with get_knowledge("{rival}"). An edit you make '
        "to this entry now is recorded as made from both texts and ends the conflict — make one only if it reconciles "
        "both."
    )
    review = entry.get("revision_conflict_review")
    return said + (_review_found(review, rival) if isinstance(review, dict) else "")


def fmt_revision_conflict(entry: dict[str, Any], indent: str = "  ") -> list[str]:
    """A ``<revision_conflict>`` element above the body of an entry whose text conflicts with another line's — the
    words of :func:`conflict_sentence`; nothing for any other entry."""
    said = conflict_sentence(entry)
    if not said:
        return []
    rival = str(entry.get("revision_conflict") or "").strip()
    return [f'{indent}<revision_conflict with="{xml_attr(rival)}">{xml_text(said)}</revision_conflict>']


def conflict_badge(entry: dict[str, Any]) -> str:
    """A listing badge beside the title of an entry whose text conflicts with another line's (BR-4.6c) — a listing is
    scanned, and the element under it says the rest; nothing for any other entry."""
    return " [REVISION CONFLICT]" if str(entry.get("revision_conflict") or "").strip() else ""


#: What knowledge review found about the two texts, by the relation it gave them — the text the reader reads first.
_FOUND = {
    "replaces": "the text you are reading supersedes the other",
    "replaced_by": "the OTHER text supersedes the one you are reading — read it before relying on this one",
    "disputes": "the two texts contradict each other — neither is settled until an edit reconciles them",
    "alongside": "the two texts agree or complement each other — one text made from both would lose nothing",
}


def _review_found(review: dict[str, Any], rival: str) -> str:
    """The sentences a conflict's element adds for review's verdict on its two texts; "" for none it can name."""
    relation = str(review.get("relation") or "")
    if relation not in _FOUND:
        return ""
    when = str(review.get("answered_at") or "")[:10]
    what = str(review.get("what") or "").strip()
    found = f" Knowledge review{f' ({when})' if when else ''} found that {_FOUND[relation]}"
    found += f": {what}." if what else "."
    if relation == "replaced_by":
        found += f' The other text is get_knowledge("{rival}").'
    return found


#: What follows an entry's address in the address of its head's text — graph-service's
#: ``revisions.HEAD_TEXT_SUFFIX``, which answers a read by it with ``revision`` set to that address.
_HEAD_TEXT_SUFFIX = "@head"


def fmt_revision_text(asked: str, entry: dict[str, Any], indent: str = "  ") -> list[str]:
    """A ``<revision_text>`` element above the body of a text read by its OWN address — a revision's (``<entry>@<n>``,
    BR-4.6b) or the head's (``<entry>@head``, BR-4.6b-2b): it is one line's text of the entry, which may not be the one
    the reader's branch reads. Nothing for a read by the entry's own address, whatever text that chose.
    """
    revision = str(entry.get("revision") or "").strip()
    if not revision or not asked.strip().endswith(revision.rpartition("::")[2]):
        return []
    of = str(entry.get("fqn") or "")
    which = (
        f"This is the head of entry {of}: the text on the entry itself, as its own branch line last wrote it"
        if revision.endswith(_HEAD_TEXT_SUFFIX)
        else f"This is revision {revision}: the text one branch wrote of entry {of}"
    )
    said = (
        f'{which}, read by its own address. It is not necessarily the text your branch reads — get_knowledge("{of}") '
        "gives that one, and an edit is made to the entry, not to this text."
    )
    return [f'{indent}<revision_text of="{xml_attr(of)}">{xml_text(said)}</revision_text>']
