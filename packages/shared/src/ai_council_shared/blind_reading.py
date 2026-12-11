"""A reader who is not shown what the knowledge base already says about supersession.

WHAT THIS DOES NOT DO:

* Hide what an AUTHOR wrote. A title or a body that says "superseded by X" is the entry's own
  content and reaches every reader, blind or not. What a blind reader is not shown is what the
  PRODUCT derives and renders: the ``:CONTRADICTS`` links — declared, judged or detected — and
  everything computed from them (the labels of a listing, the warnings of a brief, the ranking
  penalty of a superseded entry).
* Reach a reader through anything but the two helpers every service goes through:
  ``grpc_client.create_channel`` carries the posture out of a process, ``grpc_server.serve_grpc``
  restores it for the handler on the far side. A channel built another way, or a hop that is not
  gRPC (NATS, Temporal), drops it — and the reader on the far side reads as usual.
* Restrain anyone. It narrows what a reader is shown; it authorises nothing and refuses nothing.

## Why it exists (ADR-195, KC-2.6, R-KR-20)

The known-answer set of the knowledge review is built from supersessions the base already declares.
A reviewer shown the declaration — ``get_knowledge`` renders the link, ``list_knowledge`` labels the
title, ``brief_me_on`` warns "prefer the other entry" — answers right whether or not it can judge,
and a run with the answer before its eyes measures nothing: a broken reviewer would score the same.

## How it travels

A signed token claim (``blind_reading``, minted only for a known-answer run) is read by the
api-gateway, which enters :func:`reading_blind` for the request. Every gRPC call the request makes
through ``create_channel`` carries :data:`BLIND_READING_METADATA`; ``serve_grpc`` restores the
posture for the handler, so the next hop carries it again. graph-service passes it to Cypher as
``$blind_reading``, and its contradictions projection returns nothing to such a reader.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Final

#: The token claim, written only by ``auth.mint_session_token``.
BLIND_READING_CLAIM: Final = "blind_reading"
#: The gRPC metadata key a blind request carries from hop to hop.
BLIND_READING_METADATA: Final = "x-ai-council-blind-reading"
#: The Cypher parameter graph-service's reads see the posture under.
BLIND_READING_PARAM: Final = "blind_reading"
#: The one spelling the sender writes and the reader accepts.
_BLIND: Final = "true"

_posture: ContextVar[bool] = ContextVar("ai_council_blind_reading", default=False)


def is_blind_reading() -> bool:
    """Whether the request being served reads blind."""
    return _posture.get()


@contextmanager
def reading_blind(blind: bool = True) -> Iterator[None]:  # noqa: FBT001, FBT002 — the posture itself
    """Serve what runs inside with the reading posture ``blind``, and restore the one before after."""
    token = _posture.set(blind)
    try:
        yield
    finally:
        _posture.reset(token)


def outgoing_metadata() -> list[tuple[str, str]]:
    """The metadata a call made now carries: the posture when blind, nothing otherwise."""
    return [(BLIND_READING_METADATA, _BLIND)] if is_blind_reading() else []


def blind_in_metadata(metadata: Mapping[str, object] | None) -> bool:
    """Whether received metadata says blind — the spelling the sender writes, and nothing else."""
    if not metadata:
        return False
    return metadata.get(BLIND_READING_METADATA) == _BLIND
