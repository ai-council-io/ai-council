"""The XML seam of this server, as a pair of inverses.

Every tool here answers in XML, and every tool builds that XML by hand out of
f-strings. That is fine as long as the *encoding* is one decision made in one
place — and until AF-229 it was not. Six modules imported
``xml.sax.saxutils.escape`` independently, so ``brief_me_on`` escaped a knowledge
title while ``get_knowledge`` printed it raw, and **nothing anywhere decoded**:
``saxutils.unescape`` was not imported once in the whole repository.

That asymmetry is not cosmetic, because the agent's normal loop is *read → edit →
store*. A title read through the escaping half came back through the write path
carrying its own serialisation, and the store accepted it:

    …FQNs carry the REPOSITORY segment (file/&lt;repo&gt;/…)

which then went into the entry's embedding text (``title | type``, ADR-077), into
the ``upsert_by_title`` key, and onto the human's screen. Each edit cycle added
another layer, so the damage grew on its own from ordinary use.

The fix is not "escape more carefully". It is that **rendering and writing are one
decision with two directions**:

* :func:`xml_text` — a value inside an element (``&``, ``<``, ``>``);
* :func:`xml_attr` — a value inside a double-quoted attribute (the same plus
  ``"``; ``saxutils.escape`` leaves the quote alone, which is why a knowledge
  title containing one — and many do — produced malformed XML);
* :func:`from_xml` — the inverse of BOTH, applied exactly once on the way in.

``from_xml(xml_text(x)) == x`` and ``from_xml(xml_attr(x)) == x`` hold for every
string, including strings that legitimately contain ``&lt;``: rendering turns that
into ``&amp;lt;`` and one decode step gives it back. That is what makes the round
trip lossless rather than merely quieter — and it is checked by executing both
sides against each other in
``tests/unit/test_mcp_server/test_knowledge_xml_roundtrip.py`` rather than by
asserting a list of fields somebody remembered to write down.

Deliberately narrow: exactly the four XML predefined entities. A title carrying
``&copy;`` or a mermaid body carrying ``#quot;`` (the spelling ADR-054 requires)
passes through untouched, because neither is something this layer produced.
"""

from __future__ import annotations

from xml.sax.saxutils import escape as _escape
from xml.sax.saxutils import unescape as _unescape

__all__ = ["from_xml", "xml_attr", "xml_text"]

#: The one entity `escape`/`unescape` do not handle for us. Attributes here are
#: always double-quoted, so `'` needs no treatment and is left readable.
_QUOTE_OUT = {'"': "&quot;"}
_QUOTE_IN = {"&quot;": '"'}


def xml_text(value: object) -> str:
    """Render ``value`` as the text content of an element."""
    return _escape(str(value))


def xml_attr(value: object) -> str:
    """Render ``value`` as a double-quoted attribute value.

    The quote matters: ``saxutils.escape`` does not touch it, so
    ``title="{escape(title)}"`` breaks on any title containing ``"`` — and
    knowledge titles quote things constantly (a merge's own
    ``*Merged from "…"*`` chapters, for one).
    """
    return _escape(str(value), _QUOTE_OUT)


def from_xml(value: object) -> str:
    """Undo ONE layer of :func:`xml_text` / :func:`xml_attr`.

    One layer, not "until it stops changing". Fixpoint decoding would repair
    today's accumulated damage and then keep eating text that was always meant
    to read ``&amp;lt;``; one layer makes the round trip an identity, which is
    the property that stops the accumulation at its source.
    """
    return _unescape(str(value), _QUOTE_IN)
