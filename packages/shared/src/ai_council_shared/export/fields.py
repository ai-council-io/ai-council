"""What an export bundle carries, and — for everything it does not — why (AF-28).

The seam between a `:Convention` / `:KnowledgeEntry` node and a canonical bundle
is **ten hops** long: the export projection, the raw snapshot dataclass, the
envelope renderer, the format spec, the bundle parser, the parsed dataclass, the
gRPC import request, the request builder in rag-service, the servicer, and the
property map the domain writes.  Before this module each hop carried its own
hand-written list of property names, so a property added to the graph could be
absent from any of them and nothing failed.

That is not a hypothetical.  Measured on the live graph when this module was
written, the export dropped **twelve** properties that decide how an entry is
treated:

* conventions — `deleted_at`, `deleted_by`, `retired_by`, `superseded_by_fqn`.
  A convention has three distinct reasons to be inactive (deleted by an
  operator, retired by policy, simply switched off) and the export collapsed all
  three into `enabled=false`.  The domain already knows why that is dangerous:
  see the comment on ``SOFT_DELETE_CONVENTION_CYPHER`` — one flag for three
  causes is how a policy re-sync revives what a human deleted on purpose.
* knowledge — `provisional_until` (389 live nodes), `archived_at`,
  `archived_by`, `archive_reason`, `applies_when`, `provenance_source`,
  `provenance_files`, `provenance_work_ref`.  The first one is the expensive
  one: every delivery query filters `provisional_until IS NULL`, so a
  provisional (machine-written, unverified) entry that loses its stamp starts
  being delivered to agents as verified truth.

So the property list lives here **once**, each entry carrying its verdict, its
encoding and — where the verdict is not obvious — the reason.  One member, not
a name in one list and a reason in a comment somewhere else.

The three verdicts
------------------

``CARRIED``
    Travels with the bundle.  Anything describing what the entry *is* or how it
    *stands*: its body, its authorship, its deletion / retirement / archival /
    provisional stamps, its provenance.

``RECOMPUTED``
    Deliberately absent, because the target derives it and deriving it is more
    honest than trusting the bundle.  ``validation_state`` is the model case and
    predates this module: import keeps the source body byte-for-byte, therefore
    it cannot claim to have validated it, therefore it stamps `unvalidated` and
    lets the revalidation sweep decide (see ``import_knowledge``).

``SOURCE_LOCAL``
    Deliberately absent, because the value means nothing outside the project
    that wrote it.

A property with no verdict at all is a bug, and
``tests/unit/test_graph_service/test_node_properties_are_declared.py`` fails the
build for it: that gate runs the real domain write paths and asks Neo4j-bound
Cypher what it wrote, so a new property forces a verdict instead of being
silently dropped.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class Verdict(StrEnum):
    """Whether a node property crosses the bundle boundary."""

    CARRIED = "carried"
    RECOMPUTED = "recomputed"
    SOURCE_LOCAL = "source_local"


class Kind(StrEnum):
    """How a property is encoded on the way in and out of a bundle.

    The kind — not the property name — decides the encoder, so a new timestamp
    or a new user reference needs no new code anywhere on the seam.
    """

    #: The node's identity. Projected without a COALESCE default and never
    #: rewritten by the state merge.
    IDENTITY = "identity"
    #: Opaque string, copied verbatim.
    TEXT = "text"
    #: ISO-8601 UTC, normalised to ``YYYY-MM-DDTHH:MM:SSZ`` in the bundle.
    TIMESTAMP = "timestamp"
    #: Neo4j stores these as the strings ``"true"`` / ``"false"``.
    BOOL = "bool"
    #: JSON-encoded array of strings in Neo4j, a real array in the bundle.
    JSON_LIST = "json_list"
    #: JSON-encoded object in Neo4j, a real object (or ``null``) in the bundle.
    JSON_OBJECT = "json_object"
    #: A single user UUID. Emitted as an email — bundles key authorship by
    #: email (format spec §2.3), because a UUID means nothing in another
    #: Council.
    USER_ID = "user_id"
    #: A JSON-encoded array of user UUIDs. Emitted as an array of emails.
    USER_ID_LIST = "user_id_list"
    #: An FQN inside the source project. Must be rekeyed to the target project
    #: on import, and dropped when it does not resolve there.
    FQN = "fqn"
    #: Not a property at all — collected from edges by the export projection
    #: and restored by the import as edges. Handled explicitly at both ends.
    EDGE = "edge"


class CodeRef(StrEnum):
    """How a carried field names code — and therefore carries a REPOSITORY's directory name.

    FQNs and paths begin with the repository the code lives in (`file/keycloak/services/…`,
    `keycloak.js.apps…`, `keycloak/services/…`, ADR-046), and that name belongs to the SOURCE
    project. An import into a project whose repository is named differently rewrites it in every
    field declared here (`export.repositories.translate_bundle`). A field that names code and is
    not declared keeps the source's name and silently binds nothing in the target — which is what
    every import did until 2026-10-23, so a new field naming code is declared here or it is wrong.

    The kind decides how the rewrite is chosen, because the name is ambiguous: keycloak's Java
    sources live under `org/keycloak/…`, and the repository `v2rayN` holds a directory `v2rayN/`.
    """

    #: Binding patterns matched against entity FQNs; the record's EVIDENCE says which reading
    #: matched in the source.
    PATTERNS = "patterns"
    #: Binding conditions holding FQN patterns; judged by the rule's EVIDENCE like `PATTERNS`.
    CONDITIONS = "conditions"
    #: File paths. Nothing in a bundle shows which reading a path had, so both travel.
    PATHS = "paths"
    #: Path-rule globs. Same as `PATHS`: no evidence, both readings travel.
    GLOBS = "globs"
    #: The FQNs the record bound in the source — the evidence the two kinds above are judged by.
    EVIDENCE = "evidence"


@dataclass(frozen=True)
class NodeField:
    """One property of an exportable node, with its verdict and encoding.

    ``prop`` is the Neo4j property name and doubles as the Cypher alias, the
    ``Raw*`` attribute name and the ``carried_state`` key, so those three can
    never drift apart.  Where a name has to differ — ``author_ids`` is rendered
    as ``authors``, ``draft_owner_id`` as ``draft_owner_email`` — the difference
    is stated here rather than reimplemented per hop.
    """

    prop: str
    verdict: Verdict
    kind: Kind = Kind.TEXT
    #: The COALESCE default in the export projection. Neo4j nulls arrive as the
    #: literal string ``"null"`` through the Query RPC, so every optional
    #: property needs one.
    default: str = ""
    #: Key in the bundle JSON. Empty means "same as ``prop``".
    bundle_key: str = ""
    #: Attribute name on the parsed (``Imported*``) dataclass. Empty means
    #: "same as ``prop``".
    parsed_attr: str = ""
    #: Emit only when this other property is Neo4j-true. Empty means always.
    emit_if: str = ""
    #: Leave the key out of the bundle when the value is empty. False keeps a
    #: key that the v1.0 spec declared mandatory.
    omit_when_empty: bool = False
    #: Render an empty value as JSON ``null`` instead of an empty string. Set
    #: only where the v1.0 spec already declared the key nullable — turning a
    #: mandatory string into ``null`` would break every 1.0 reader.
    nullable: bool = False
    #: For a ``BOOL``: false has to be SAID, not left out. ``enabled`` is the
    #: case — the write path defaults it to true, so a disabled convention that
    #: merely omits the value silently comes back on. ``is_draft`` is the
    #: opposite: absent means "not a draft", and writing ``"false"`` onto every
    #: imported entry would add a property the normal write path leaves off.
    explicit_false: bool = False
    #: Whether, and how, the value names code through a repository's directory name — see
    #: `CodeRef`. `None` for a field that names no code.
    names_code: CodeRef | None = None
    #: Why. Mandatory for every non-CARRIED verdict, and for a CARRIED one
    #: whose presence is a decision rather than an obvious consequence.
    reason: str = ""

    def __post_init__(self) -> None:
        if self.verdict is not Verdict.CARRIED and not self.reason:
            raise ValueError(
                f"{self.prop}: a non-carried verdict must say why "
                f"(verdict={self.verdict.value})",
            )

    @property
    def key(self) -> str:
        """Name of this field in the bundle JSON."""
        return self.bundle_key or self.prop

    @property
    def attr(self) -> str:
        """Name of this field on the parsed dataclass."""
        return self.parsed_attr or self.prop


# ---------------------------------------------------------------------------
# :Convention
# ---------------------------------------------------------------------------

CONVENTION_FIELDS: tuple[NodeField, ...] = (
    NodeField("fqn", Verdict.CARRIED, Kind.IDENTITY),
    NodeField("name", Verdict.CARRIED),
    NodeField("description", Verdict.CARRIED),
    NodeField("severity", Verdict.CARRIED, default="should"),
    NodeField("category", Verdict.CARRIED, default="architecture"),
    NodeField(
        "binding_conditions", Verdict.CARRIED, Kind.JSON_OBJECT, names_code=CodeRef.CONDITIONS,
    ),
    # `scope="path"` globs (ADR-111). CARRIED for the same reason as
    # `binding_conditions`: they ARE what the rule binds by, so a copy that lost
    # them would arrive governing nothing — and `binds_nothing` would then report
    # it as a half-written rule the operator never wrote that way.
    #
    # Unlike the conditions it cannot be re-derived on the target: a glob names
    # PATHS, which exist identically in both installations, so there is nothing
    # for an import to recompute and no reason to drop it.
    #
    # A LIST. Declared `JSON_OBJECT` from ADR-111 until 2026-09-23, and the object
    # encoder turns a list into `null`: every exported path rule lost its globs,
    # while the round-trip gate — whose sentinel is chosen by this very kind — stayed
    # green. Bundles rendered in that window carry `"path_globs": null`, which the
    # parser reads as absent (ADR-148).
    NodeField(
        "path_globs", Verdict.CARRIED, Kind.JSON_LIST, omit_when_empty=True,
        names_code=CodeRef.GLOBS,
    ),
    NodeField("scope", Verdict.CARRIED, default="entity"),
    # Who the rule is written for: `authoring` | `review` | `both`. CARRIED,
    # because a rule addressed to a reviewer is still that rule in the target
    # installation — dropping it would silently move every review rule into
    # the authoring channel there, which is exactly the load this axis exists
    # to remove. The default matches the delivery filter's `coalesce`, so a
    # bundle from an installation older than the axis lands as `authoring`
    # rather than blank.
    # `omit_when_empty` keeps the addition ADDITIVE: the parser derives its
    # required set from what the renderer always emits, so a field that is
    # always rendered would silently become mandatory and stop 1.0 bundles
    # parsing. Absence decodes to the default above.
    NodeField(
        "audience", Verdict.CARRIED, default="authoring", omit_when_empty=True,
    ),
    # Fail-safe to disabled, matching ``_neo4j_bool``: a missing value reads as
    # False. Existing CRUD always writes 'true'/'false', so this only fires on
    # legacy or corrupt data.
    NodeField("enabled", Verdict.CARRIED, Kind.BOOL, explicit_false=True),
    NodeField(
        "author_ids", Verdict.CARRIED, Kind.USER_ID_LIST,
        default="[]", bundle_key="authors", parsed_attr="author_emails",
    ),
    NodeField("created_at", Verdict.CARRIED, Kind.TIMESTAMP),
    NodeField("updated_at", Verdict.CARRIED, Kind.TIMESTAMP),
    NodeField("is_draft", Verdict.CARRIED, Kind.BOOL),
    NodeField(
        "draft_owner_id", Verdict.CARRIED, Kind.USER_ID,
        bundle_key="draft_owner_email", parsed_attr="draft_owner_email",
        emit_if="is_draft",
    ),
    # --- the four causes of inactivity the export used to collapse (AF-28) ---
    NodeField(
        "deleted_at", Verdict.CARRIED, Kind.TIMESTAMP, omit_when_empty=True,
        reason=(
            "An operator's deletion is soft (ADR-053 / AM-1.6.a-followup). "
            "Without the stamp the target sees a rule that is merely switched "
            "off, and the next policy re-sync may switch it back on."
        ),
    ),
    NodeField(
        "deleted_by", Verdict.CARRIED, Kind.USER_ID,
        bundle_key="deleted_by_email", parsed_attr="deleted_by_email",
        omit_when_empty=True,
        reason="Who deleted it — the other half of the deletion record.",
    ),
    NodeField(
        "retired_by", Verdict.CARRIED, omit_when_empty=True,
        reason=(
            "Retirement by policy is the second reason a rule is inactive, and "
            "a retired rule still belongs in the book: superseded, but "
            "explanatory."
        ),
    ),
    NodeField(
        "superseded_by_fqn", Verdict.CARRIED, Kind.FQN, omit_when_empty=True,
        reason=(
            "Names the replacement, so the target can explain the retirement "
            "instead of showing a rule that is off for no visible cause."
        ),
    ),
    NodeField(
        "seeded_default", Verdict.CARRIED, omit_when_empty=True,
        reason=(
            "Without it a restored default arrives looking hand-authored, and "
            "the seed loop reports it `user_edited` forever — policy text stops "
            "being refreshable from YAML. Carrying it is safe in the other "
            "direction too: a reworded copy no longer matches "
            "`seeded_content_hash`, so the re-sync leaves it alone."
        ),
    ),
    NodeField(
        "seeded_content_hash", Verdict.CARRIED, omit_when_empty=True,
        reason="The other half of the seeded-default decision above.",
    ),
    # --- edges ---
    NodeField(
        "bindings", Verdict.CARRIED, Kind.EDGE,
        default="[]", parsed_attr="binding_target_fqns", names_code=CodeRef.EVIDENCE,
    ),
    # --- deliberately absent ---
    NodeField(
        "content_hash", Verdict.RECOMPUTED,
        reason=(
            "Derived from the body the bundle already carries. Importing it "
            "would let a stale hash outlive an edited body."
        ),
    ),
    NodeField(
        "project_id", Verdict.RECOMPUTED,
        reason="The target's own id; the source's is envelope metadata.",
    ),
    NodeField(
        "imported_source_fqn", Verdict.SOURCE_LOCAL,
        reason=(
            "Provenance of the SOURCE project's own import. The target writes "
            "its own stamp, and copying this one would make a re-import think "
            "it already owned the node."
        ),
    ),
    NodeField(
        "bound_at", Verdict.RECOMPUTED,
        reason=(
            "When the SOURCE installation's full rebind last re-evaluated the rule — the key "
            "of that pass's least-recently-bound-first frontier (ADR-137). The bindings "
            "travel as edges computed against the SOURCE graph; carrying the stamp would "
            "tell the target they were re-evaluated a moment ago, so the rule would sort "
            "LAST and a pass cut short by its budget would skip exactly the imports that "
            "need it most. The target's own rebind stamps it."
        ),
    ),
    NodeField(
        "_seed_created", Verdict.SOURCE_LOCAL,
        reason=(
            "Scratch flag the policy seed sets and REMOVEs inside one statement, "
            "so the ON CREATE branch can report whether it created. Never "
            "outlives its query — declared rather than excepted, because an "
            "exception list is where the next real property would hide."
        ),
    ),
)


# ---------------------------------------------------------------------------
# :KnowledgeEntry
# ---------------------------------------------------------------------------

KNOWLEDGE_FIELDS: tuple[NodeField, ...] = (
    NodeField("fqn", Verdict.CARRIED, Kind.IDENTITY),
    NodeField("type", Verdict.CARRIED),
    NodeField("title", Verdict.CARRIED),
    NodeField("content", Verdict.CARRIED),
    NodeField("format", Verdict.CARRIED, default="markdown"),
    NodeField("tags", Verdict.CARRIED, Kind.JSON_LIST, default="[]"),
    NodeField(
        "affected_patterns", Verdict.CARRIED, Kind.JSON_LIST, default="[]",
        names_code=CodeRef.PATTERNS,
    ),
    NodeField(
        "author_ids", Verdict.CARRIED, Kind.USER_ID_LIST,
        default="[]", bundle_key="authors", parsed_attr="author_emails",
    ),
    NodeField("created_at", Verdict.CARRIED, Kind.TIMESTAMP),
    NodeField("updated_at", Verdict.CARRIED, Kind.TIMESTAMP),
    # Declared mandatory by the v1.0 spec, so it stays present as ``null``
    # rather than being omitted.
    NodeField("deleted_at", Verdict.CARRIED, Kind.TIMESTAMP, nullable=True),
    NodeField("is_draft", Verdict.CARRIED, Kind.BOOL),
    NodeField(
        "draft_owner_id", Verdict.CARRIED, Kind.USER_ID,
        bundle_key="draft_owner_email", parsed_attr="draft_owner_email",
        emit_if="is_draft",
    ),
    # --- the standing of an entry, which the export used to launder (AF-28) ---
    NodeField(
        "provisional_until", Verdict.CARRIED, Kind.TIMESTAMP, omit_when_empty=True,
        reason=(
            "THE expensive one. Every delivery query filters "
            "`provisional_until IS NULL`, so an entry that loses this stamp "
            "stops being a machine draft and starts being delivered as "
            "verified truth — the one thing the provisional layer exists to "
            "prevent."
        ),
    ),
    NodeField(
        "held_reason", Verdict.CARRIED, omit_when_empty=True,
        reason=(
            "HK-D25: an entry whose line is not established is held — every delivery "
            "query filters `held_reason IS NULL`. A copy that loses it delivers, as "
            "knowledge of every line, a claim nobody has placed on one."
        ),
    ),
    NodeField(
        "held_at", Verdict.CARRIED, Kind.TIMESTAMP, omit_when_empty=True,
        reason="When it was held; the reason without its moment cannot be aged.",
    ),
    NodeField(
        "held_lines", Verdict.CARRIED, omit_when_empty=True,
        reason=(
            "HK-D25, third amendment: the lines a hold between lines offers its agent (a JSON list). The graph "
            "accepts a choice only among them; a copy that drops them leaves the entry held with nothing to choose."
        ),
    ),
    NodeField(
        "held_author_lines", Verdict.CARRIED, omit_when_empty=True,
        reason=(
            "HK-D25, second amendment: the lines the writer's working trees reported on, kept with a hold by the "
            "table (a JSON list). The review checks the entry there after the default line; a copy that drops them "
            "can resolve the hold on the default line only."
        ),
    ),
    NodeField(
        "line_unmeasured", Verdict.CARRIED, omit_when_empty=True,
        reason=(
            "HK-D25 rule 8: the writer's line was not measured, and why. Readers show it so an "
            "entry visible on every line can be found and moved; a copy that drops it hides the doubt."
        ),
    ),
    NodeField(
        "project_knowledge", Verdict.RECOMPUTED,
        reason=(
            "HK-D25: whether the entry is knowledge of the whole project rather than one line. The target "
            "derives it from the anchors and import placement it writes; carrying the source project's "
            "answer would label a branch-bound copy as project-wide."
        ),
    ),
    NodeField(
        "archived_at", Verdict.CARRIED, Kind.TIMESTAMP, omit_when_empty=True,
        reason="Otherwise an archived entry comes back unarchived.",
    ),
    NodeField(
        "archived_by", Verdict.CARRIED, Kind.USER_ID,
        bundle_key="archived_by_email", parsed_attr="archived_by_email",
        omit_when_empty=True,
        reason="Who archived it; the stamp exists to be argued with later.",
    ),
    NodeField(
        "archive_reason", Verdict.CARRIED, omit_when_empty=True,
        reason="Why it was archived; same argument.",
    ),
    NodeField(
        "applies_when", Verdict.CARRIED, omit_when_empty=True,
        reason=(
            "Body, not metadata: a procedure's trigger condition (AM-11.4). "
            "Losing it leaves an imported procedure that never fires."
        ),
    ),
    NodeField(
        "former_titles", Verdict.CARRIED, omit_when_empty=True,
        reason=(
            "The wording an entry used to answer to. `list_knowledge(name_match=...)` is the "
            "surface agents actually use — 410 calls against 31 to ask_question across 225 "
            "transcripts — and it filters on the title, so a rename cuts every path that "
            "reached the entry by its old words. That follows from the query rather than from "
            "a sample; the measured magnitude that first justified it was withdrawn by its "
            "author and is currently unknown. Dropping this on import would reproduce the loss "
            "on every copied project."
        ),
    ),
    NodeField(
        "provenance_source", Verdict.CARRIED, omit_when_empty=True,
        reason=(
            "Where the claim came from (AM-10.1). Dropped, a distilled or "
            "machine-written entry arrives looking hand-authored."
        ),
    ),
    NodeField(
        "provenance_files", Verdict.CARRIED, Kind.JSON_LIST, omit_when_empty=True,
        names_code=CodeRef.PATHS,
        reason="The files the claim cited; the other half of provenance.",
    ),
    NodeField(
        "provenance_basis", Verdict.CARRIED, omit_when_empty=True,
        reason=(
            "How `provenance_files` were obtained: cited by somebody, or a writing session's "
            "window (2026-10-28). Travels with the list it qualifies — dropped, a window arrives "
            "as a list of unknown basis and stops reaching nothing it should, but a CITED list "
            "would stop marking the entry as written over its work in the target."
        ),
    ),
    NodeField(
        "promoted_at", Verdict.CARRIED, Kind.TIMESTAMP, omit_when_empty=True,
        reason=(
            "The record that this entry grew out of a machine draft and was "
            "reviewed (AM-6.2). Dropped, a promoted entry is indistinguishable "
            "from one written by hand — and the promotion is the only evidence "
            "somebody looked."
        ),
    ),
    NodeField(
        "promoted_from_hash", Verdict.CARRIED, omit_when_empty=True,
        reason=(
            "WHICH draft text it grew out of. Promotion happens in place, so "
            "there is no second node to point at and the hash is the whole link."
        ),
    ),
    NodeField(
        "assembled_at", Verdict.CARRIED, Kind.TIMESTAMP, omit_when_empty=True,
        reason=(
            "AF-232. That an entry was ASSEMBLED out of several entries is a fact "
            "about the text itself, and the text is what crosses the boundary — a "
            "reader in the target Council needs the same warning the source one "
            "does, or the import launders a curator assembly into prose."
        ),
    ),
    NodeField(
        "assembled_from_count", Verdict.CARRIED, omit_when_empty=True,
        reason=(
            "How many entries went into it. Travels with `assembled_at` because "
            "'assembled' and 'assembled out of nine' are different warnings."
        ),
    ),
    NodeField(
        "provenance_work_ref", Verdict.CARRIED, omit_when_empty=True,
        reason=(
            "The unit of work the entry came out of. Names a SOURCE-project "
            "artefact, which is why an unresolved ref must never be read as "
            "justification (AF-4)."
        ),
    ),
    # --- edges ---
    NodeField(
        "documents", Verdict.CARRIED, Kind.EDGE,
        default="[]", parsed_attr="document_target_fqns", names_code=CodeRef.EVIDENCE,
    ),
    NodeField(
        "branches", Verdict.CARRIED, Kind.EDGE, default="[]",
        parsed_attr="branch_anchors",
        reason=(
            "Knowledge is branch-scoped (ADR-061) and the bundle carried no "
            "trace of it: every branch collapsed onto the target's default, "
            "and the user-facing export handed private feature-branch entries "
            "to anyone who could download it."
        ),
    ),
    # --- deliberately absent ---
    NodeField(
        "content_hash", Verdict.RECOMPUTED,
        reason=(
            "Derived from the body the bundle already carries; also the twin "
            "key the import dedups on, which must be computed locally."
        ),
    ),
    NodeField(
        "content_chars", Verdict.RECOMPUTED,
        reason=(
            "The body's length, which the review sweep reads instead of the body (KR-49): "
            "the import's writer measures the body it writes."
        ),
    ),
    NodeField(
        "requirements_named", Verdict.RECOMPUTED,
        reason=(
            "The requirement numbers the body names, which the coverage report reads instead of "
            "the body (KR-51): the import's writer reads them off the body it writes."
        ),
    ),
    NodeField(
        "requirements_named_rule", Verdict.RECOMPUTED,
        reason=(
            "Which rule of the notation read those numbers (KR-51) — the target's own, stamped "
            "by its writer; a source's stamp would claim a reading the target never made."
        ),
    ),
    NodeField(
        "validation_state", Verdict.RECOMPUTED,
        reason=(
            "Import keeps the source body byte-for-byte and therefore did NOT "
            "look at it. Carrying a `valid` stamp would say it did — the exact "
            "lie ADR-054 exists to stop. The target stamps `unvalidated` and "
            "the revalidation sweep decides."
        ),
    ),
    NodeField(
        "pattern_bindings", Verdict.RECOMPUTED,
        reason=(
            "A verdict about the SOURCE project's graph: how many of its "
            "entities each pattern matched, and whether that was too many. "
            "The same pattern in the target matches a different set, so "
            "carrying it would import a diagnosis of somebody else's code. "
            "The target's own linker writes it — `affected_patterns` travels, "
            "and re-linking on import produces the verdict that is true there."
        ),
    ),
    # --- the retired freshness stamp (AF-173, retired with the curator in KC-2.21) ---
    #
    # Nothing writes or reads these any more: the only writer was the curator's staleness
    # axis, and graph-service start removes them from every entry
    # (`graph_service.domain.curation_retirement`). They are declared because that removal
    # still names them, and a property the domain names carries a decision. Never carried: a
    # verdict about the SOURCE repository's git history means nothing in another Council.
    *(
        NodeField(name, Verdict.SOURCE_LOCAL, reason=(
            "Part of the retired freshness stamp: no writer, removed from every entry at "
            "graph-service start, and never meaningful outside the repository it was measured on."
        ))
        for name in (
            "freshness_verdict", "freshness_reason", "freshness_changed_files",
            "freshness_checked_at", "freshness_checked_hash",
        )
    ),
    # --- written over uncommitted work (R-KR-55, R-KR-54) ---
    #
    # The writer's tree read against the entry's line in THIS graph: the commit it stood on, the
    # line's fingerprint of each file then, when the review pass last looked. In another Council the
    # line, its files and their fingerprints are another graph's, so a copy starts with no reading —
    # which is what an entry nobody's hook reported on has.
    *(
        NodeField(name, Verdict.SOURCE_LOCAL, reason=(
            "A reading of the writer's working tree measured against this graph's line and its file "
            "fingerprints; meaningless against another graph, where the entry has no reading."
        ))
        for name in (
            "uncommitted_state", "uncommitted_over", "uncommitted_files", "uncommitted_line",
            "uncommitted_at", "uncommitted_checked_at", "uncommitted_landed_at",
            # KC-2.29: every file the entry is about, as the entry saw it — against this graph's line.
            "written_against",
            # ADR-061 amendment 2026-10-28: the HEAD the writer's tree stood on while ahead of this
            # project's default — the sweep's witness for a fast-forward of the entry's line here.
            "written_ahead_of_default",
        )
    ),
    NodeField(
        "based_on", Verdict.CARRIED, Kind.JSON_LIST, omit_when_empty=True,
        reason=(
            "The hashes of the texts an edit of the head was made from (ADR-233, BR-D5). A hash is computed from "
            "the text, so it names the same text in any graph, and the entry's revisions travel with it: dropped, "
            "a head edited from a branch's text would stop sharing a chain with that text, and the reader would "
            "see a conflict the source never had."
        ),
    ),
    NodeField(
        "revision_seq", Verdict.SOURCE_LOCAL,
        reason=(
            "How many revisions (ADR-233, BR-D4) this graph has recorded of the entry, the counter their "
            "numbers come from. The revisions travel in `revisions`, ordered by their numbers; a copy's are "
            "numbered by the target's one writer of revisions, from a counter of its own."
        ),
    ),
    NodeField(
        "revisions", Verdict.CARRIED, Kind.EDGE, default="[]", omit_when_empty=True,
        reason=(
            "The entry's other texts (ADR-233, BR-D4): a branch's edit, a copy of the head's former text, a "
            "deletion on one line. Each is a `REVISION_FIELDS` record with its own anchors. Dropped, a copy "
            "or a restore would hand every line the head's text — a branch would lose its edit, and a line "
            "that deleted the entry would have it back."
        ),
    ),
    NodeField(
        "_LOCK_", Verdict.SOURCE_LOCAL,
        reason=(
            "Not stored: Neo4j's lost-update idiom sets and removes it in one statement to take the entry's "
            "write lock before a revision reads the entry (graph_service.domain.knowledge.revisions). No "
            "committed node carries it, so there is nothing to carry."
        ),
    ),
    NodeField(
        "merged_into", Verdict.SOURCE_LOCAL,
        reason=(
            "The fqn of the entry that absorbed this one, stamped when a merge retires its "
            "sources so a reader arriving on an old fqn can be told where the content went. "
            "It names a node in the SOURCE project, and an export carries a selection: the "
            "target may hold that entry under a different fqn, or not hold it at all. A "
            "pointer that resolves to nothing is worse than none — it reads as 'the successor "
            "exists, go and find it'. Source-local, not recomputed: the target cannot derive "
            "this from anything it holds, so it simply has no answer until a merge happens "
            "there."
        ),
    ),
    NodeField(
        "bound_at", Verdict.RECOMPUTED,
        reason=(
            "When the SOURCE project's linker last took that decision — bookkeeping for its "
            "own rebind, which walks entries least-recently-bound first so that a pass cut "
            "short still advances. Carrying it would tell the target that an "
            "entry it has never evaluated was already handled, and that entry would then sort "
            "LAST on every pass: the frontier would skip exactly the imports needing it most. "
            "The target stamps its own the first time it links."
        ),
    ),
    NodeField(
        "project_id", Verdict.RECOMPUTED,
        reason="The target's own id; the source's is envelope metadata.",
    ),
    NodeField(
        "imported_source_fqn", Verdict.SOURCE_LOCAL,
        reason=(
            "Provenance of the SOURCE project's own import; the target writes "
            "its own."
        ),
    ),
)


# ---------------------------------------------------------------------------
# :KnowledgeRevision — travels inside its entry's `revisions`, never on its own
# ---------------------------------------------------------------------------

REVISION_FIELDS: tuple[NodeField, ...] = (
    NodeField(
        "revision", Verdict.CARRIED, Kind.IDENTITY,
        reason=(
            "The text's number among its entry's revisions: the order the bundle lists them in and the order "
            "an import writes them in. Not an address in the target, whose writer numbers them itself."
        ),
    ),
    NodeField("title", Verdict.CARRIED),
    NodeField("content", Verdict.CARRIED),
    NodeField("format", Verdict.CARRIED, default="markdown"),
    NodeField("tags", Verdict.CARRIED, Kind.JSON_LIST, default="[]"),
    NodeField(
        "author_ids", Verdict.CARRIED, Kind.USER_ID_LIST,
        default="[]", bundle_key="authors", parsed_attr="author_emails",
    ),
    NodeField(
        "based_on", Verdict.CARRIED, Kind.JSON_LIST, default="[]",
        reason=(
            "The hashes of the texts this one was made from — what tells an edit that followed another from "
            "two edits that crossed (BR-D5). Text hashes, so they mean the same in any graph."
        ),
    ),
    NodeField(
        "tombstone", Verdict.CARRIED, Kind.BOOL, explicit_false=True,
        reason="A deletion of the entry on the revision's lines: it carries no text, and says so.",
    ),
    NodeField("created_at", Verdict.CARRIED, Kind.TIMESTAMP),
    NodeField(
        "provenance_source", Verdict.CARRIED, omit_when_empty=True,
        reason="Where this text's claim came from — a citation belongs to the text it cites (BR-4.3c-2b-3).",
    ),
    NodeField(
        "provenance_files", Verdict.CARRIED, Kind.JSON_LIST, omit_when_empty=True,
        names_code=CodeRef.PATHS,
        reason="The files this text cited; the target derives the TOUCHED marks of the text from them.",
    ),
    NodeField(
        "provenance_basis", Verdict.CARRIED, omit_when_empty=True,
        reason="How this text's `provenance_files` were obtained; travels with the list it qualifies.",
    ),
    NodeField("branches", Verdict.CARRIED, Kind.EDGE, default="[]", parsed_attr="branch_anchors"),
    # --- deliberately absent ---
    NodeField(
        "fqn", Verdict.RECOMPUTED,
        reason="`<entry fqn>@<n>`: the target's entry fqn and the number its writer gives the revision.",
    ),
    NodeField(
        "entry_fqn", Verdict.RECOMPUTED,
        reason="The entry the revision travels inside; the target writes the fqn its entry landed on.",
    ),
    NodeField("project_id", Verdict.RECOMPUTED, reason="The target's own id."),
    NodeField(
        "content_hash", Verdict.RECOMPUTED,
        reason=(
            "Derived from the text the bundle carries, as the entry's is. It is the same value in both "
            "graphs, which is what lets `based_on` name it."
        ),
    ),
    NodeField(
        "merged_into", Verdict.SOURCE_LOCAL,
        reason=(
            "The entry a deletion on this line says covers this one — an fqn in the SOURCE project, left "
            "behind for the reason the entry's own `merged_into` is: the target may not hold that entry."
        ),
    ),
    *(
        NodeField(name, Verdict.SOURCE_LOCAL, reason=(
            "A reading of the writer's working tree measured against this graph's line and its file "
            "fingerprints; meaningless against another graph, where the text has no reading."
        ))
        for name in (
            "uncommitted_state", "uncommitted_over", "uncommitted_files", "uncommitted_line",
            "uncommitted_at", "uncommitted_checked_at", "uncommitted_landed_at", "written_against",
        )
    ),
    # Declared because the domain names them on a variable that may hold a revision, not because a revision
    # stores them: a predicate over either text (`anchors.holds_a_text`) reads `deleted_at`, and the module that
    # stamps `written_ahead_of_default` on an ENTRY binds a revision to the same variable in another statement.
    *(
        NodeField(name, Verdict.SOURCE_LOCAL, reason=(
            "Never stored on a revision — a deletion on a line is a tombstone revision, and the fast-forward "
            "witness is the entry's. Named only where a statement reads either text."
        ))
        for name in ("deleted_at", "written_ahead_of_default")
    ),
)


NODE_FIELDS: dict[str, tuple[NodeField, ...]] = {
    "Convention": CONVENTION_FIELDS,
    "KnowledgeEntry": KNOWLEDGE_FIELDS,
    "KnowledgeRevision": REVISION_FIELDS,
}


# ---------------------------------------------------------------------------
# Views over the registry
# ---------------------------------------------------------------------------


def carried(fields: tuple[NodeField, ...]) -> tuple[NodeField, ...]:
    """Fields that travel with the bundle, edges included."""
    return tuple(f for f in fields if f.verdict is Verdict.CARRIED)


def carried_properties(fields: tuple[NodeField, ...]) -> tuple[NodeField, ...]:
    """Carried fields that are real node properties (no edges)."""
    return tuple(f for f in carried(fields) if f.kind is not Kind.EDGE)


#: Properties ``_build_convention_props`` / ``_build_knowledge_props`` already
#: receive as explicit arguments — they are the entry's body, not its standing,
#: and they reach the node through the normal write path.
_BODY_PROPS = frozenset({
    "name", "description", "severity", "category", "binding_conditions", "scope",
    "path_globs",
    "type", "title", "content", "format", "tags", "affected_patterns",
})

#: Properties the import derives rather than replays: the identity, the
#: timestamps the write path stamps itself, and the authorship the importer has
#: already re-resolved to target-project UUIDs.
_DERIVED_ON_IMPORT = frozenset({"fqn", "created_at", "updated_at", "author_ids"})


def state_properties(fields: tuple[NodeField, ...]) -> tuple[NodeField, ...]:
    """Carried properties the import replays onto the node verbatim.

    Everything except the identity and the fields the import derives from its
    own arguments (the body, its authorship and the timestamps ``_build_*_props``
    writes itself).  This is the key set of the ``carried_state`` map on the
    import RPC, so the domain can validate what it is handed instead of taking
    a bag of strings on trust.
    """
    return tuple(
        f
        for f in carried_properties(fields)
        if f.prop not in _DERIVED_ON_IMPORT and f.prop not in _BODY_PROPS
    )


def by_prop(fields: tuple[NodeField, ...]) -> dict[str, NodeField]:
    """Index a field tuple by Neo4j property name."""
    return {f.prop: f for f in fields}


def declared_properties(fields: tuple[NodeField, ...]) -> frozenset[str]:
    """Every property name with a verdict, whatever the verdict is.

    The write-path gate compares what the domain actually wrote against this.
    """
    return frozenset(f.prop for f in fields if f.kind is not Kind.EDGE)


def user_id_fields(fields: tuple[NodeField, ...]) -> tuple[NodeField, ...]:
    """Carried fields holding user references, single or list.

    Used to build the set the author resolver has to resolve — adding a
    ``deleted_by``-style field must not require remembering a second list.
    """
    return tuple(
        f
        for f in carried(fields)
        if f.kind in (Kind.USER_ID, Kind.USER_ID_LIST)
    )


def fqn_fields(fields: tuple[NodeField, ...]) -> tuple[NodeField, ...]:
    """Carried fields holding an FQN, which the import must rekey."""
    return tuple(f for f in carried(fields) if f.kind is Kind.FQN)


def code_fields(fields: tuple[NodeField, ...]) -> tuple[NodeField, ...]:
    """Carried fields that name code through a repository's name — the ones a rename rewrites.

    The evidence field is not among them: it is what they are judged by, not what is rewritten.
    """
    return tuple(
        f for f in carried(fields)
        if f.names_code is not None and f.names_code is not CodeRef.EVIDENCE
    )


def evidence_field(fields: tuple[NodeField, ...]) -> NodeField | None:
    """The edge field recording what a record bound in the source, if the node kind has one."""
    return next(
        (f for f in carried(fields) if f.names_code is CodeRef.EVIDENCE), None,
    )


def required_bundle_keys(fields: tuple[NodeField, ...]) -> tuple[str, ...]:
    """Bundle keys a valid record must contain.

    Derived, not listed: a key is required exactly when the renderer always
    emits it.  Fields added after v1.0 are omitted when empty and are therefore
    optional, which is what keeps v1.0 bundles readable.
    """
    return tuple(
        f.key
        for f in carried(fields)
        if not f.omit_when_empty and not f.emit_if
    )
