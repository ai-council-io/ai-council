"""Schemas of a dispatched knowledge import or copy and of what it did (ADR-215).

Every field rag-service sends is declared here: `tests/unit/api_gateway/routes/test_knowledge_import_runs.py`
derives the field list from the proto messages and follows each value to the JSON, so a field
added to the proto and not here fails there instead of being dropped by pydantic on its way to
the reader. The models stay tolerant of extra keys, as every response model is
(`test_response_models_are_tolerant.py`).
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class KnowledgeImportResultSchema(BaseModel):
    """What one import did — every field of `rag.v1.ImportProjectKnowledgeResult`."""

    imported_conventions: int
    imported_knowledge: int
    renamed_conventions: int
    renamed_knowledge: int
    placeholder_users_created: int
    missing_authors: int
    # Entries already present with the same body (nothing written), and existing same-body entries
    # adopted rather than duplicated — so a repeat reads as "nothing to do".
    unchanged_conventions: int
    unchanged_knowledge: int
    adopted_conventions: int
    adopted_knowledge: int
    indexed_knowledge: int
    index_failures: int
    # Entries bound to the target's code by this import, the edges that left, and entries whose
    # binding graph-service could not write. An unchanged entry that already carried its binding
    # is not counted: nothing was done to it.
    relinked_knowledge: int
    knowledge_links: int
    relinked_conventions: int
    convention_links: int
    link_failures: int
    # Edges from imported entries to the files their source said they rest on (TOUCHED), counted
    # the same way: an unchanged entry that already reaches its files is not counted.
    knowledge_cited_links: int
    # The repositories the bundle's references were read in. `repositories_named` is false for a
    # bundle written before format 1.3, which names none — then nothing was translated.
    repositories_named: bool
    repository_renames: dict[str, str] = Field(default_factory=dict)
    unmapped_repositories: list[str] = Field(default_factory=list)
    references_rewritten: int
    references_kept_both: int
    references_left_on_unmapped: int
    # The branch texts the bundle carried with its entries (ADR-233): written, not replayed because the entry already
    # stood here, and left unwritten because none of their branches is in this project.
    revisions_written: int
    revisions_not_replayed: int
    revisions_unplaced: int


class CopyOutcomeSchema(BaseModel):
    """What a copy did with each selected entry — every field of `rag.v1.CopyProjectSelectionResult`."""

    copied: int
    updated: int
    overwritten: int
    skipped: int
    adopted: int
    unchanged: int


class KnowledgeImportRunSchema(BaseModel):
    """A dispatched import or copy, as a poll reads it.

    ``state`` is the proto enum's NAME: ``RUNNING``, ``COMPLETED``, ``FAILED``, ``UNDETERMINED``,
    or ``UNKNOWN`` when this project has no run under the id — rag-service restarted, or the run
    finished more than an hour ago. ``result`` (and ``copy`` for a copy) is set exactly when
    COMPLETED; ``failure_reason`` names the cause when FAILED or UNDETERMINED.
    """

    run_id: str
    state: str
    kind: str
    phase: str
    entries_done: int
    entries_total: int
    result: KnowledgeImportResultSchema | None = None
    # `copy` on the wire, as the proto names it; not the attribute name, which would shadow
    # `BaseModel.copy`.
    copy_outcome: CopyOutcomeSchema | None = Field(default=None, serialization_alias="copy")
    failure_reason: str = ""
