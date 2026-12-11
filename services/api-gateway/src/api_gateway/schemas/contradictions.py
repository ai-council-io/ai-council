"""The delivered contradiction signal, as it crosses the REST boundary (AF-134, ADR-073).

One declaration for every surface that hands knowledge to a reader — the brief, the
per-file context the hooks fetch, the entity view and the knowledge listing. A response
model is a FILTER: a key graph-service returns and no model declares is dropped between the
two services and nobody is told. That has cost this seam four separate fields already
(`branches`, `has_more`, the provenance trio, `work_ref`), so the shape lives in one class
that all four responses embed rather than in four hand-copied field lists.
"""
from __future__ import annotations

from pydantic import BaseModel


class ContradictionItemSchema(BaseModel):
    """One declared supersession this entry takes part in, on either side."""

    #: The sibling. Always present — a warning that cannot name the other entry is not
    #: actionable, and graph-service drops rows without it before they reach here.
    fqn: str = ""
    title: str = ""
    #: Why they cannot both be true, in the declaring author's words.
    reason: str = ""
    #: ``"declared"``: an author said one entry replaces the other. ``"judge"`` marked a pair
    #: the contradiction judge read, until the judge was removed (KC-2.21); two opposite words
    #: in two titles were never delivered (KC-0.8).
    source: str = ""
    #: ISO-8601. When the declaration was made — not when it was last restated.
    since: str = ""
    #: ``"this_is_stale"`` | ``"sibling_is_stale"`` — which side the declaration retired. A
    #: declaration always names it, and graph-service drops a row that does not.
    direction: str = ""
    stale_reason: str = ""
