"""Pydantic schemas for enforcement tool endpoints."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from api_gateway.schemas.contradictions import ContradictionItemSchema

# --- Shared items ---

class KnowledgeItemSchema(BaseModel):
    fqn: str = ""
    type: str = ""
    title: str = ""
    content: str = ""
    created_at: str = ""
    #: Branches the entry is anchored on (ADR-061). Declared here or pydantic
    #: drops it: graph-service collects it, rag-service passes it through, and
    #: this schema is the last hop before the agent — so an undeclared field
    #: makes the whole chain silently pointless. Found end-to-end on 2026-08-05,
    #: with every unit and integration test green, because none of them crosses
    #: this boundary.
    branches: list[str] = []
    #: AF-134. Declared for exactly the reason `branches` above is: this schema is the last
    #: hop before the agent, and a signal the whole stack computes dies here undeclared.
    contradictions: list[ContradictionItemSchema] = []
    #: The anchors that put this entry in front of this reader — the third field to be
    #: declared here for the same reason as the two above, and the one whose whole purpose
    #: is to survive the last hop. It carries no fact of its own: it says what the entry has
    #: to do with the file the reader is in, which is the difference measured 2026-08-23
    #: between content that arrives and content that is recognised. Dropped here, the entry
    #: still arrives and still reads as background.
    matched_by: list[str] = []
    #: The version of the body handed over (KC-0.1). The agent's hook records an entry `brief_me_on`
    #: gave it whole by `delivery_key(fqn, content_hash)`, so the next file it touches does not
    #: send that body again — and a later edit of the entry does. Declared for the reason the
    #: three fields above are: this schema is the last hop, and an undeclared key dies here.
    content_hash: str = ""
    #: What knowledge review marked on the entry for the reader's line (KC-2.8, KC-2.19) — printed
    #: beside the body. Carried whole, as `KnowledgeItem.claim` is.
    claim: dict[str, Any] | None = None
    #: The ticket an entry distilled from a ticket records (R-KR-47) — printed above the body.
    history: dict[str, Any] | None = None
    #: Work the entry was written over that its writer had not committed (R-KR-55) — printed above
    #: the body, as graph-service shapes it (`claim_delivery.uncommitted_payload`).
    uncommitted: dict[str, Any] | None = None
    #: The entries this one replaces on the reader's line (R-KR-25), [{fqn, title}] — why it is in
    #: the brief when the target names nothing of it. None for an entry found by its own anchors.
    inherited_from: list[dict[str, Any]] | None = None
    #: Why the entry's writer's branch was not measured (HK-D25 rule 8) — printed above the body. None for an entry
    #: its writer measured.
    line_unmeasured: str | None = None
    #: The address of another branch's text the delivered one conflicts with on the reader's line (ADR-233 BR-D5,
    #: BR-4.6c) — printed above the body. None for none.
    revision_conflict: str | None = None
    #: What knowledge review found about those two texts, as graph-service shapes it
    #: (`claim_revision_conflicts.conflict_review`) — printed inside the conflict's mark. None while review has not
    #: answered.
    revision_conflict_review: dict[str, Any] | None = None


class ConventionItemSchema(BaseModel):
    fqn: str = ""
    name: str = ""
    description: str = ""
    severity: str = ""
    category: str = ""


class DependencyItemSchema(BaseModel):
    fqn: str = ""
    name: str = ""
    node_type: str = ""
    relationship: str = ""


class SmellItemSchema(BaseModel):
    type: str = ""
    severity: str = ""
    description: str = ""
    entity_fqn: str = ""


class FindingItemSchema(BaseModel):
    """External finding (source-first, ADR-040) — SonarQube etc."""

    source: str = ""
    kind: str = ""
    severity: str = ""
    message: str = ""
    line: int = 0


class ArchContextSchema(BaseModel):
    arch_group: str = ""
    layer: str = ""
    bounded_context: str = ""


class SimilarItemSchema(BaseModel):
    fqn: str = ""
    name: str = ""
    node_type: str = ""
    file_path: str = ""
    start_line: int = 0
    snippet: str = ""
    score: float = 0.0
    patterns: list[str] = []
    knowledge: list[KnowledgeItemSchema] = []


# --- BriefMeOn ---

class BriefMeOnRequest(BaseModel):
    project_id: str = Field(..., description="Project UUID")
    target: str = Field(
        ...,
        min_length=1,
        max_length=500,
        description="File path, FQN, or package name",
    )
    scope: str = Field("edit", description="Scope: edit, review, or explore")
    branch: str = Field(
        "",
        description=(
            "Branch being read (ADR-061). Knowledge from other people's "
            "branches is left out; knowledge about code that exists only on "
            "this one is included. Empty = the base, the pre-branch behaviour."
        ),
    )
    repo: str = Field(
        "", description="Repository id, when the branch belongs to exactly one",
    )
    base: str = Field(
        "",
        description=(
            "The reader's base: `git merge-base HEAD <default branch>` measured in its tree beside "
            "`branch` (ADR-233). Forwarded as sent; empty = the reader measured none."
        ),
    )
    entity_conventions_only: bool = Field(
        False,
        description=(
            "Omit project-scope conventions (the caller receives them via a "
            "separate always-on channel, e.g. the Claude Code UserPromptSubmit "
            "hook). Entity-bound conventions are always returned."
        ),
    )


class DegradedSourceSchema(BaseModel):
    """A part of the answer that could not be read (AM-1.6.b-1).

    Declared here, not merely forwarded: these routes use `response_model`, and
    pydantic drops undeclared fields. Leaving it out would delete the warning one
    hop before the reader — which is precisely the failure the field exists to
    prevent, and a mistake this project has already made twice with other fields.
    """

    kind: str = ""
    target: str = ""
    detail: str = ""


class BriefMeOnResponse(BaseModel):
    target_fqn: str = ""
    target_type: str = ""
    # The file the target lives in, by the path the project stores; empty when it lives in none.
    # mcp-server prints it, and the KB-first gate's marker opens that place (council-hooks kb-marker).
    target_file: str = ""
    arch_context: ArchContextSchema = ArchContextSchema()
    knowledge: list[KnowledgeItemSchema] = []
    conventions: list[ConventionItemSchema] = []
    dependencies: list[DependencyItemSchema] = []
    smells: list[SmellItemSchema] = []
    findings: list[FindingItemSchema] = []
    similar: list[SimilarItemSchema] = []
    summary: str = ""
    # Non-empty = this briefing is incomplete; an empty section named here could
    # not be read.
    degraded: list[DegradedSourceSchema] = []
    # KC-2.8, R-KR-32: every knowledge entry about the target was replaced — what replaced it, each
    # {fqn, title, type, since}. Empty when any entry still stands.
    replaced_approach: list[dict[str, Any]] = []


# --- CheckConventionsBeforeEditing ---

class CheckConventionsRequest(BaseModel):
    project_id: str = Field(..., description="Project UUID")
    paths: list[str] = Field(
        ...,
        min_length=1,
        description="File paths to check",
    )
    intent: str = Field("", description="Free-text description of planned changes")
    branch: str = Field(
        "",
        description=(
            "Branch being edited (ADR-061). A file created on this branch lives "
            "in its overlay, so without it a rule bound to that file never "
            "arrives. Empty = the base graph, the pre-branch behaviour."
        ),
    )
    repo: str = Field(
        "", description="Repository id, when the branch belongs to exactly one",
    )
    base: str = Field(
        "",
        description=(
            "The reader's base: `git merge-base HEAD <default branch>` measured in its tree beside "
            "`branch` (ADR-233). Forwarded as sent; empty = the reader measured none."
        ),
    )


class ConventionCheckResultSchema(BaseModel):
    path: str = ""
    resolved_fqn: str = ""
    conventions: list[ConventionItemSchema] = []
    recent_violations: list[SmellItemSchema] = []
    findings: list[FindingItemSchema] = []
    positive_examples: list[SimilarItemSchema] = []
    #: The knowledge bound to this path, by address. Declared here or pydantic drops it — and then
    #: mcp-server's `not_bound_here` has nothing to exclude by and calls a bound entry unbound, which
    #: is what it did until 2026-09-30. No bodies: this check is not a knowledge channel.
    bound_knowledge_fqns: list[str] = []
    #: Every bound entry; more than the addresses when the path context's delivery cap cut the list.
    bound_knowledge_count: int = 0


class IntentWarningSchema(BaseModel):
    convention_name: str = ""
    severity: str = ""
    reason: str = ""


class ProcedureItemSchema(BaseModel):
    """One procedure delivered by intent match (AM-11.4)."""

    fqn: str = ""
    title: str = ""
    content: str = ""
    applies_when: str = ""


class CheckConventionsResponse(BaseModel):
    results: list[ConventionCheckResultSchema] = []
    warnings: list[IntentWarningSchema] = []
    project_conventions: list[ConventionItemSchema] = []
    # Non-empty = this check is incomplete, so an empty rule list for a path
    # named here means "could not read", NOT "no rules apply".
    degraded: list[DegradedSourceSchema] = []
    # AM-11.4: instructions matched against the caller's `intent`, kept in their own list.
    # DECLARED here deliberately: this response model drops undeclared fields, and a value
    # computed on the server and silently dropped at the gateway has already happened three
    # times in this programme.
    procedures: list[ProcedureItemSchema] = []


# --- The asker's line on a vector question ---

class AskerLine(BaseModel):
    """Where the caller of a vector question stands (ADR-233, BR-4.5b), forwarded to rag-service as sent.

    The knowledge rows of the answer are the ones this line sees, each in the text it gets. All empty = no
    line stated; graph-service decides what that reads.
    """

    branch: str = Field("", description="The branch the caller's tree is on (ADR-061); empty = none measured")
    repo: str = Field("", description="Repository id, when the branch belongs to exactly one")
    base: str = Field(
        "",
        description=(
            "The caller's base: `git merge-base HEAD <default branch>` measured in its tree beside "
            "`branch` (ADR-233). Forwarded as sent; empty = the caller measured none."
        ),
    )
    task_id: str = Field("", description="The task stand the caller works in (ADR-061 §4); empty outside one")


# --- FindSimilarImplementations ---

class FindSimilarRequest(AskerLine):
    project_id: str = Field(..., description="Project UUID")
    description: str = Field(
        ...,
        min_length=3,
        max_length=2000,
        description="Natural language description of what to find",
    )
    entity_type: str = Field("", description="Optional filter: Class, Function, Module, etc.")
    limit: int = Field(10, ge=1, le=50, description="Max results")


class FindSimilarResponse(BaseModel):
    results: list[SimilarItemSchema] = []
    total_searched: int = 0
    # Written entries matching the DESCRIPTION, beside the ones attached to the code rows.
    # Declared for the reason the comment on `DegradedSourceSchema` gives: this route uses a
    # `response_model`, and an undeclared field is deleted here rather than reaching anyone.
    matched_knowledge: list[KnowledgeItemSchema] = []
    # Non-empty = the search is incomplete. Empty `results` beside a marker means
    # "could not look", and the tool exists to stop an agent inventing a pattern the
    # project already has — so the difference decides what gets written next.
    degraded: list[DegradedSourceSchema] = []
