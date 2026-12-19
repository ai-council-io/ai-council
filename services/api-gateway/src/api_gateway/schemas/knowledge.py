"""Pydantic schemas for knowledge entry endpoints."""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import Annotated, Any

from pydantic import BaseModel, Field, field_validator

from api_gateway.schemas.contradictions import ContradictionItemSchema
from api_gateway.schemas.conventions import AuthorInfo
from api_gateway.schemas.stored import StoredView


class KnowledgeAnchorIn(BaseModel):
    """One (repository, branch) pair a knowledge entry belongs to (ADR-061 §1)."""

    repo_id: str = Field(..., min_length=1)
    branch: str = Field(..., min_length=1)
    commit_sha: str = Field(
        "",
        description=(
            "Usually empty. The commit is filled in later, when the work is "
            "first committed and Council can see it in the repository."
        ),
    )


class KnowledgeMove(BaseModel):
    """Request body for moving an entry to other branches (ADR-116)."""

    anchors: list[KnowledgeAnchorIn] = Field(
        ...,
        min_length=1,
        description=(
            "Where the entry goes — MEASURED from the caller's working tree, the same "
            "resolution store_knowledge uses. It replaces every branch the entry is on now; "
            "an empty list would anchor it nowhere, so it is refused."
        ),
    )
    chosen_line: str = Field(
        default="",
        description=(
            "HK-D25: the line chosen for an entry held between lines. Graph-service refuses it unless the entry "
            "offers this line and every anchor is on it; a move that lands lifts the hold. Empty: an ordinary move."
        ),
    )


class KnowledgeCreateAnchorIn(KnowledgeAnchorIn):
    path: Annotated[str | None, Field(description="Exact file path relative to the analyzed project root.")] = None

    @field_validator("path")
    @classmethod
    def project_relative_path(cls, value: str | None) -> str | None:
        if value is None:
            return None
        path = PurePosixPath(value)
        if not path.parts or path.is_absolute() or ".." in path.parts or "\0" in value:
            raise ValueError("Knowledge anchor path must name a project-relative file")
        return path.as_posix()


class KnowledgeCreate(BaseModel):
    """Request body for creating a knowledge entry."""

    type: str = Field("note", pattern="^(decision|diagram|note|changelog)$")
    title: str = Field(..., min_length=1, max_length=500)
    content: str = Field(..., min_length=1)
    format: str = Field("markdown", pattern="^(markdown|mermaid|plantuml)$")
    tags: list[str] = Field(default_factory=list)
    affected_patterns: list[str] | None = Field(
        default=None,
        description=(
            "FQN regex patterns for linking to entities. Three states, not two: OMITTED means "
            "'guess them from the title and body', an EMPTY LIST means 'bind this entry to "
            "nothing, deliberately', and a non-empty list is used as given. The default is "
            "None rather than [] because a default of [] makes the first two indistinguishable "
            "on the wire, and the guess then runs for an author who asked for no anchors."
        ),
    )
    cited_files: list[str] = Field(
        default_factory=list,
        description=(
            "Repo-relative files this claim rests on (AM-10.1 provenance). Each becomes a "
            ":TOUCHED link, so the entry reaches whoever reads or edits that file. Empty means "
            "'not stated', which stays distinguishable from 'stated as nothing'."
        ),
    )
    upsert_by_title: bool = Field(
        False,
        description=(
            "When true, update/restore an existing entry with the same "
            "(title, type) instead of creating a duplicate. The UI 'Create' "
            "leaves this false (always a new entry); MCP store_knowledge sets "
            "it true for idempotent re-stores."
        ),
    )
    #: AF-82 compare-and-set for the ``upsert_by_title`` branch (HK-7.31): the ``content_hash`` the
    #: caller read of the same-titled entry. Empty means "do not guard me"; a title that matches
    #: nothing creates as before, because the expectation is about an entry that exists.
    expected_content_hash: str = Field(
        default="",
        description=(
            "With upsert_by_title: the version of the same-titled entry you read. A body that "
            "moved since is refused (409) instead of silently overwritten."
        ),
    )
    anchors: list[KnowledgeCreateAnchorIn] = Field(
        default_factory=list,
        description=(
            "Branches this entry belongs to. Left empty the server binds it to "
            "the project's default branches — where an entry is visible today — "
            "so a caller that knows nothing about branches keeps behaving as it "
            "always has. An optional path adds an exact file binding to affected_patterns."
        ),
    )
    # HK-D25's writer rule, set by mcp-server from what it measured of the writing session. A REST caller that sets
    # them only marks or holds its OWN new entry, which is why the route passes them on rather than refusing them.
    line_unmeasured: str = Field(
        default="",
        description=(
            "Why the writer's branch was not measured, in words a person reads. Stamped on the new entry as a "
            "mark its readers show. Empty: measured, or not asked."
        ),
    )
    held_reason: str = Field(
        default="",
        description=(
            "Write the new entry HELD for this reason: kept, never deleted, but not delivered and not listed as "
            "knowledge until its branch is established. Empty: not held."
        ),
    )
    hold_only_if_bound: bool = Field(
        default=False,
        description=(
            "Keep the hold only if the entry turns out tied to code (a pattern bound an entity, or it names "
            "files). The answer carries held_reason only when the hold stayed."
        ),
    )
    held_lines: list[str] = Field(
        default_factory=list,
        description=(
            "With held_reason: the lines this hold offers to choose from (the move's chosen_line). Ignored without "
            "a hold."
        ),
    )
    held_author_lines: list[str] = Field(
        default_factory=list,
        description=(
            "With held_reason: the lines the writer's working trees reported on — where the knowledge review checks "
            "the entry after the default line. Not lines to choose from. Ignored without a hold."
        ),
    )


class KnowledgeUpdate(BaseModel):
    """Request body for updating a knowledge entry. All fields optional."""

    title: str | None = Field(None, min_length=1, max_length=500)
    content: str | None = Field(None, min_length=1)
    format: str | None = Field(None, pattern="^(markdown|mermaid|plantuml)$")
    tags: list[str] | None = None
    affected_patterns: list[str] | None = None
    #: AF-82 compare-and-set: the ``content_hash`` the caller read on this entry.
    #: Empty means "do not guard me" — every pre-existing caller sends nothing, and a
    #: body that moved since that read is refused with 409 rather than overwritten.
    expected_content_hash: str = ""
    #: HK-7.31: the version THIS CALL'S OWN read composed the body over (``append_content`` /
    #: ``old_text``). It holds the compare-and-set and nothing else — it is never proof that the
    #: CALLER read the entry, so a provisional draft is promoted by ``expected_content_hash`` alone.
    composed_over_hash: str = ""


class KnowledgeItem(StoredView):
    """Knowledge entry in list response.

    A :class:`StoredView` for the same reason ``ConventionResponse`` is: these
    fields are Neo4j properties, an entry may predate any of them, and a row
    this model cannot represent would fail the whole list rather than itself.
    """

    fqn: str = ""
    type: str = ""
    title: str = ""
    format: str = "markdown"
    tags: list[str] = Field(default_factory=list)
    authors: list[AuthorInfo] = Field(default_factory=list)
    linked_count: int = 0
    created_at: str | None = None
    updated_at: str | None = None
    deleted_at: str | None = None
    #: The entry that absorbed this one, when a merge recorded it (2026-08-23 onwards).
    #: Declared here for the reason `deleted_at` above had to be: pydantic drops what a
    #: response model does not name, and this hop has eaten four fields already.
    merged_into: str | None = None
    is_draft: bool | None = None
    draft_owner_id: str | None = None
    #: Branches the entry is anchored on (ADR-061). Empty on an entry not bound
    #: to any — which, while reads are unfiltered, means everyone sees it.
    branches: list[str] = Field(default_factory=list)
    #: AF-134 — entries this one is delivered as contradicting. Drives the badge on the
    #: Knowledge page and the block `get_knowledge` prints above the body.
    contradictions: list[ContradictionItemSchema] = Field(default_factory=list)

    # --- Provenance (AM-10.1) and the provisional layer (AM-6.1) ---
    #
    # Declared because ``StoredView`` is ``extra="ignore"``: graph-service has been
    # returning these and this model was silently dropping them, so a caller of the REST
    # listing — including every MCP tool, which reaches the graph only through here — saw an
    # entry with no origin at all. That is the fourth hop AM-11.4 was caught by, in AM-10.1's
    # own fields.
    #
    # It becomes load-bearing with ``include_drafts``: a reviewer looking at a queue of
    # machine-written drafts needs to know which came from a watched merge and which from the
    # history seed, and which merge request to go and read.
    source: str = "unknown"
    work_ref: str = ""
    cited_files: list[str] = Field(default_factory=list)
    #: False means the entry never recorded provenance — different from "recorded that it
    #: cited nothing", which is an empty ``cited_files`` with this true.
    recorded: bool = False
    #: Present only on a machine-written draft; its presence IS what makes one provisional.
    provisional_until: str | None = None
    #: Decided by graph-service, which owns the expiry rule — a second implementation would
    #: drift towards hiding lapsed drafts, and hiding one from a reader who explicitly asked
    #: for drafts would be a soft delete under another name.
    provisional_expired: bool = False

    # --- Assembled by a merge (AF-232) ---
    #
    # Declared for the reason the provenance block above is: ``StoredView`` is
    # ``extra="ignore"``, so a field graph-service returns and this model does not name is
    # dropped silently, and every REST and MCP reader sees an entry that looks hand-written.
    # An entry a merge built out of nine others keeps its own title and gains chapters
    # under ``*Merged from …*`` — 37 of 44 applied merges destroyed the distinction that way.
    #: When the entry was last assembled out of other entries. Empty on one that never was.
    assembled_at: str | None = None
    #: How many entries went into it, cumulative over every merge it survived.
    assembled_from_count: int = 0
    #: What knowledge review marked on the entry for the reader's line (KC-2.8, KC-2.19): its label,
    #: what it replaces, is replaced by or disputes — beside the entry, never in its place. Carried whole as
    #: graph-service shapes it (`claim_delivery.claim_payload`): a model of its own here would be one
    #: more filter on the hop that has eaten four fields already, for a payload no route reads.
    claim: dict[str, Any] | None = None
    #: The ticket an entry distilled from a ticket records — its number and date (R-KR-47), so the
    #: reader takes it for what was done then. Carried whole as graph-service shapes it
    #: (`claim_delivery.ticket_history`); absent for every other entry.
    history: dict[str, Any] | None = None
    #: Work the entry was written over that its writer had not committed — the commit it stood on
    #: and the files not on its line yet, or that its tree could not be read (R-KR-55). Carried whole
    #: as graph-service shapes it (`claim_delivery.uncommitted_payload`); absent otherwise.
    uncommitted: dict[str, Any] | None = None

    # --- HK-D25 rule 8: the writer's branch, and the hold ---
    #
    # Declared for the reason every block above is: a field this model does not name is dropped between graph-service
    # and every REST and MCP reader, and the listing's own filter would then find entries that read as unmarked.
    #: Why the entry's writer's branch was not measured; absent on an entry its writer measured.
    line_unmeasured: str | None = None
    #: Why the entry is held — saved, not delivered, not counted as knowledge until its branch is established.
    held_reason: str | None = None
    held_at: str | None = None
    #: The branches a hold between lines offers its agent to choose from (`update_knowledge(choose_line=...)`).
    held_lines: list[str] = Field(default_factory=list)
    #: The branches the writer's working trees reported on — where the review checks a held entry next.
    held_author_lines: list[str] = Field(default_factory=list)

    # --- ADR-233 BR-D5: which of the entry's texts the reader's line reads (BR-4.6c) ---
    #
    # Declared for the reason every block above is: undeclared, the listing would show a conflicted entry as settled.
    #: The address of the text listed — a revision's ``<entry>@<n>``, empty for the head.
    revision: str | None = None
    #: The address of another branch's text of the entry this one conflicts with on the reader's line; empty for none.
    revision_conflict: str | None = None
    #: What knowledge review found about the two texts — relation, the reviewer's words, when, the request — as
    #: graph-service shapes it (`claim_revision_conflicts.conflict_review`); absent while review has not answered.
    revision_conflict_review: dict[str, Any] | None = None


class KnowledgeListResponse(BaseModel):
    """List of knowledge entries.

    The envelope fields below are not decoration: a response model is a FILTER, so a key
    graph-service returns and this model does not declare is dropped between the two
    services and nobody is told. That is what happened to pagination — measured on the live
    base, `list_knowledge(name_match="budget", limit=2)` answered `shown="2" total="6"` and
    printed no continuation, because ``has_more`` never survived this hop and the MCP
    renderer reads exactly that key to decide whether to offer the next offset. An agent was
    shown two of six entries with nothing to say four more existed (AF-30, found while
    fixing the same surface).
    """

    entries: list[KnowledgeItem]
    total: int = 0
    #: Every type the base holds, with how many of it the whole filter leaves — the type filter
    #: itself left out, so a badge reads 0 instead of vanishing (ADR-203). Counted over the
    #: filter, never over the page.
    by_type: dict[str, int] = Field(default_factory=dict)
    #: The base this listing searches: every filter but the search and the type (ADR-203). The
    #: Knowledge page reads "N of M entries" off it now that it holds one page, not the base.
    base_total: int = 0
    #: Echoed back so a caller can page without re-deriving what it asked for.
    offset: int = 0
    limit: int = 0
    #: Whether entries remain past this page. The renderer turns it into `next_offset`.
    has_more: bool = False
    #: Where the filtered word lives when NO title carries it. Declared here for the reason
    #: this docstring already gives, and the author of these two fields proved it again by
    #: shipping them, deploying, and finding the answer unchanged: the keys were computed in
    #: graph-service, returned by the route, and removed by this model in between.
    #:
    #: They exist because an empty title filter is 29 % of what this surface answers — 120 of
    #: 415 real listings — and said four words and stopped. The commonest filter word in this
    #: project's history, `agentmemory`, was typed 37 times, matches no TITLE, and appears in
    #: 27 bodies and 10 tag sets: a dead end printed on top of a full shelf.
    #: `None` means NOT COMPUTED, and that is a third state rather than a tidier zero.
    #: The producer answers this question only for an empty page; on a page with rows it omits
    #: the key, and `int = 0` used to invent one here — so a caller could not tell "we looked,
    #: the word is nowhere" from "nobody asked". Both readings were observed live on the same
    #: day, by a reader who was deliberately hunting for this class of defect.
    word_in_bodies: int | None = None
    #: …and the TAGS themselves, `[{"tag": …, "entries": …}]`, not a count of them.
    #:
    #: A count was the first shape and it sent readers into a second dead end: it asked
    #: `tags CONTAINS "agentmemory"` (a substring, 10 entries) while `list_knowledge(tags=…)`
    #: asks for a whole tag, of which there were none — the real ones are
    #: `agentmemory-adoption`, `agentmemory-audit`, `audit-agentmemory`. Producer and consumer
    #: asked different questions about one field, inside one answer, and the mechanism worked
    #: and was wrong. Naming the values leaves the reader nothing to guess.
    word_in_tags: list[dict[str, object]] = Field(default_factory=list)
    #: The tagged entries THEMSELVES, handed over rather than recommended.
    #:
    #: This base measured what a hint to a SEARCHER is worth: the empty listing already carried
    #: a diagnosis, a number and a next step, and across 25 real cases it was taken FOUR times.
    #: Seven agents left the base; five went and wrote a new entry — a duplicate of what lay
    #: beside them. A failing filter does not only lose an answer, it corrupts the base.
    #:
    #: They are a different answer to a different question and are labelled as such: `entries`
    #: stays empty, `total` stays 0, and nothing here claims they matched the title filter.
    entries_by_tag: list[dict[str, object]] = Field(default_factory=list)
    #: The filter as typed, echoed back so the renderer can say WHAT the counts above are for —
    #: a whole phrase on a multi-word filter, where `partial_total` beside them counts any one
    #: word. Declared here for the reason this docstring gives; it is the fourth key this hop
    #: would have eaten in one night.
    name_match: str = ""
    #: Per-word hit counts on an empty multi-word page, `[{"word": …, "entries": …}]`.
    #:
    #: `partial_total` says how big the union is, and a union's size is carried by its
    #: COMMONEST word — so the number and the word worth searching are usually different words.
    #: Measured over 35 real retries after an empty listing, scored on whether the search ended
    #: in an OPENED entry: narrowing to one's own words got there 7 % of the time against 10 %
    #: for a different word (second zeros 36 % against 19 %), and the old hint advised
    #: narrowing. An earlier form counted any non-empty page as success and was retracted.
    word_hits: list[dict[str, object]] = Field(default_factory=list)
    #: Matches this filter DOES have, outside the reader's branch scope:
    #: `{"total": N, "branches": [...], "branches_total": N}`.
    #:
    #: Declared here because this model is a FILTER — a key the producer computes and this
    #: schema does not name is dropped silently, and this one carries the difference between
    #: an answer that is merely unhelpful and one that is FALSE. Under branch scoping the
    #: empty listing said "no title carries that word" about words that 2 live titles carry
    #: on `research/associative-memory`; sessions 0d and f2 reproduced it independently. No
    #: population count is quoted: the first one was withdrawn by its own author, and the
    #: reproduction justifies the key without it.
    out_of_scope: dict[str, object] = Field(default_factory=dict)
    #: Why some line of the reader's branch scope was read whole instead of as of the reader's
    #: fork or base (ADR-233), or ``""``. Declared for the reason ``out_of_scope`` is: this model
    #: drops a key it does not name, and the renderer reads exactly this one.
    cutoff_unknown: str = ""
    #: Retired entries this filter matches. Declared for the reason the docstring above
    #: gives for `has_more`: this hop drops what it does not name, and the renderer reads
    #: exactly this key to tell a searcher that what they are looking for existed.
    deleted_matches: int = 0
    #: Entries a ticket's distillation wrote that this filter matches and the listing left out because
    #: its caller asked (`exclude_ticket_history`, CD-1). Declared for the same reason: the renderer
    #: reads exactly this key to say how many there are and how to list them.
    ticket_history_hidden: int = 0
    #: How many entries a LOOSER reading of a multi-word ``name_match`` would have found
    #: (AF-30). Present only on an empty page, where "nothing matches all your words" and
    #: "the project knows nothing about this" would otherwise look the same.
    partial_total: int | None = None
    #: The words that had to appear, as the caller typed them — so the renderer states the
    #: question that was actually asked instead of re-splitting the query itself.
    name_words: list[str] = Field(default_factory=list)
    #: Entries whose title carries no letter of any script the caller typed in:
    #: `{"count": N, "query_scripts": ["latin", ...], "tagged": M, "tagged_in_query_scripts": Q}` —
    #: Unicode script names, any of them; M of those entries carry any tag, Q a tag with a letter
    #: of those scripts. Absent when the query contains no letters, and when the count is zero.
    #:
    #: Unlike every other key in this block it is NOT conditional on an empty page. A session
    #: searched `green coincidence`, got rows back, and concluded the base held nothing on the
    #: subject; it held `knowledge/note/1c3159abc28c4e38817bcf0cd6102bdd`, titled with no Latin
    #: letter, with seven linked entities. Ten wrong rows
    #: read as a finished answer where zero rows read as a question, so the signpost that only
    #: fires on emptiness is silent exactly where the reader is most certain — the same defect
    #: AF-214 corrected for `out_of_scope` on the branch axis.
    titles_out_of_script: dict[str, object] = Field(default_factory=dict)
    #: The requested TAGS no live entry carries: `{"tags": [{"tag", "near": [{"tag", "entries"}]}],
    #: "scripts_absent": [...], "common": [{"tag", "entries"}]}`. Absent when every tag matched.
    #:
    #: Not conditional on an empty page either: `tags` is ANY-of, so a page full of entries from
    #: one tag can hide that another matched nothing. It exists because an agent filtered
    #: `tags=` by a Cyrillic word on production (2026-09-22) and got an empty page that said nothing —
    #: every tag of that project is in Latin letters, and nothing told the reader so.
    tags_unmatched: dict[str, object] = Field(default_factory=dict)
    #: How many live entries carry each `tags_all` tag on its own, `[{"tag", "entries"}]` — present only when the
    #: intersection came back empty, so "no entry carries one of them" and "each is carried, never together" differ.
    #: `None` is not computed: the producer omits the key on a page with rows or without `tags_all`.
    tags_all_apart: list[dict[str, object]] | None = None


class KnowledgeMerge(BaseModel):
    """Request body for merging knowledge entries."""

    target_fqn: str = Field(..., description="FQN of entry to keep")
    source_fqns: list[str] = Field(..., min_length=1, description="FQNs of entries to merge into target")
    merged_content: str = Field(..., min_length=1, description="New combined content")
    merged_title: str | None = Field(None, description="New title (keeps current if omitted)")
    merged_tags: list[str] | None = Field(None, description="Combined tags (union of all if omitted)")
    merged_patterns: list[str] | None = Field(None, description="Combined patterns (union of all if omitted)")
    #: AF-82 compare-and-set: the ``content_hash`` the caller read on this entry.
    #: Empty means "do not guard me" — every pre-existing caller sends nothing, and a
    #: body that moved since that read is refused with 409 rather than overwritten.
    expected_content_hash: str = ""
