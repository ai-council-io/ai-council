"""One builder for the ``Content-Disposition`` header (RFC 6266, RFC 5987).

Every route that serves a file used to build this header with an f-string of its own. HTTP
header values are latin-1, so a filename in any other alphabet raises ``UnicodeEncodeError``
inside the ASGI server — AFTER the route returned, which hands the caller a dead connection
instead of an error with a cause.

Measured in production: the ticket attachment proxy served a PDF named ``спека.pdf``. The
download failed, the distillation worker skipped the attachment, and the prompt it built said
nothing about the omission — so a model answered about a ticket whose specification it had
never seen.
"""

from __future__ import annotations

import unicodedata
from urllib.parse import quote

#: What survives into the ASCII fallback. Deliberately narrow: this name arrives from a ticket
#: in somebody else's tracker, and the two characters that matter are `"` (ends the parameter
#: early) and CR/LF (ends the HEADER, letting the rest become a field of the sender's choosing).
#: A whitelist cannot be out-argued by a character nobody thought of, which a blacklist can.
_SAFE = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._- ()[]+,")

#: Used when the name has no usable ASCII left — `filename=""` makes a browser fall back to the
#: URL's last segment, which for the attachment proxy is a numeric id.
_FALLBACK = "download"


def ascii_fallback(filename: str) -> str:
    """The ``filename="..."`` half: a latin-1-safe approximation of ``filename``.

    Transliterates first (``NFKD`` drops accents, so ``Übersicht`` stays readable as
    ``Ubersicht``) and only then filters, so a Latin-alphabet name degrades rather than
    vanishing. A name with nothing transliterable left — Cyrillic, CJK, punctuation — falls
    back to a constant, because the extended form below is what carries it there.
    """
    folded = unicodedata.normalize("NFKD", filename)
    kept = "".join(c for c in folded if c in _SAFE).strip()
    # `..` and separators are dropped by the whitelist, so what is left cannot traverse.
    return kept or _FALLBACK


def content_disposition(filename: str, *, disposition: str = "attachment") -> str:
    """The whole header value, with BOTH forms.

    The extended form (``filename*=UTF-8''…``, RFC 5987) is what modern clients read and what
    makes the original name reach the disk; the plain form is the fallback for clients that do
    not. One without the other either breaks old clients or loses the name — so this builds
    both, always, and the caller never chooses.
    """
    encoded = quote(filename, safe="")
    return (
        f'{disposition}; filename="{ascii_fallback(filename)}"; '
        f"filename*=UTF-8''{encoded}"
    )
