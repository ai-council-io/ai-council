"""Format XML values and decode an explicitly XML-encoded value.

JSON arguments carrying literal knowledge titles and body text bypass the
decoder. Callers reusing text from an XML response extract it with an XML
parser before sending it as a JSON string.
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
