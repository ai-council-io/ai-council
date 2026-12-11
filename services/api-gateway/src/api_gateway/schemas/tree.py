from __future__ import annotations

from pydantic import BaseModel, Field


class TreeFoldedDirectory(BaseModel):
    """A directory a folded row stands for above its own (it held nothing but the next one)."""

    fqn: str
    name: str


class TreeNode(BaseModel):
    """One node of a tree level; ``child_count`` says whether (and how far) it opens.

    ``folded`` lists, top first, the directories a folded row stands for above its own — a chain of
    directories that each hold one directory is one row (`src/main/java`); empty for every other row.
    """

    fqn: str
    name: str
    node_type: str
    child_count: int = 0
    folded: list[TreeFoldedDirectory] = Field(default_factory=list)


class TreeLevelResponse(BaseModel):
    """One page of one level of the Code tree (ADR-161) — never the whole tree.

    ``parent_fqn`` is empty for the roots. ``next_offset`` is where the next page of the same level
    starts, null on the last one; ``total`` is the level's size, so a page that stops short says so.
    """

    parent_fqn: str = ""
    nodes: list[TreeNode] = Field(default_factory=list)
    total: int = 0
    offset: int = 0
    next_offset: int | None = None


class TreePathStep(BaseModel):
    """One level a reader opens on the way to an entity, and where the next step stands in it."""

    parent_fqn: str
    fqn: str
    index: int


class TreePathResponse(BaseModel):
    """The levels to open to see ``fqn`` in the Code tree; no steps when the tree does not draw it."""

    fqn: str
    steps: list[TreePathStep] = Field(default_factory=list)


class EntityRelation(BaseModel):
    """A related entity (incoming or outgoing dependency)."""

    fqn: str
    name: str = ""
    node_type: str = ""
    rel_type: str = ""


class MethodInfo(BaseModel):
    """Method details for a class entity."""

    fqn: str
    name: str
    signature: str = ""
    cyclomatic_complexity: int | None = None
    cognitive_complexity: int | None = None
    loc: int | None = None
    params_count: int | None = None


class EntityDetailResponse(BaseModel):
    """Full details of a single entity."""

    fqn: str
    name: str
    node_type: str
    properties: dict[str, object] = Field(default_factory=dict)
    incoming: list[EntityRelation] = Field(default_factory=list)
    outgoing: list[EntityRelation] = Field(default_factory=list)
    methods: list[MethodInfo] = Field(default_factory=list)
