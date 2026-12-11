"""Request/response schemas for cross-project selective copy (ADR-044; preview and dispatched copy since ADR-215)."""

from __future__ import annotations

from pydantic import BaseModel, Field


class CopySelectionPreviewRequest(BaseModel):
    """Which entries of the source project (the ``{project_id}`` in the path) to copy where."""

    target_project_id: str
    convention_fqns: list[str] = Field(default_factory=list)
    knowledge_fqns: list[str] = Field(default_factory=list)


class CopySelectionRequest(CopySelectionPreviewRequest):
    """Copy a selected subset of conventions/knowledge into another project.

    ``overwrite_source_fqns`` lists the foreign same-name conflicts the user approved for
    overwrite in the preview — the rest are skipped.
    """

    overwrite_source_fqns: list[str] = Field(default_factory=list)


class CopyConflictItemModel(BaseModel):
    """A selected entry whose rekeyed target FQN holds a FOREIGN node."""

    source_fqn: str
    kind: str
    source_label: str
    target_fqn: str
    existing_label: str


class CopySelectionPreviewResponse(BaseModel):
    """Where each selected entry would land — every field of `rag.v1.CopyProjectSelectionPreview`."""

    conflicts: list[CopyConflictItemModel] = Field(default_factory=list)
    own_copy_source_fqns: list[str] = Field(default_factory=list)
    clean_source_fqns: list[str] = Field(default_factory=list)
    # Same-name target entries whose body is identical — NOT conflicts, so the dialog must not ask
    # the user to resolve them. Compared in the target's repository names.
    identical_source_fqns: list[str] = Field(default_factory=list)
    # The source repositories the selection's references were renamed from → to, and those the
    # target has no repository to read them in (their references are left as they are).
    repository_renames: dict[str, str] = Field(default_factory=dict)
    unmapped_repositories: list[str] = Field(default_factory=list)
