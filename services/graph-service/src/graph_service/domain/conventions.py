"""Convention CRUD, binding engine, and entity/path queries."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, get_args

from ai_council_shared.content_hash import convention_content_hash
from ai_council_shared.convention_binding import ConventionScope, binding_contract_refusal
from ai_council_shared.convention_state import is_operator_deleted
from ai_council_shared.default_conventions import (
    DEFAULT_CONVENTION_MARKER,
    load_default_conventions,
    load_retired_conventions,
)
from ai_council_shared.graph_labels import base_entity_mark, node_type_expr
from ai_council_shared.pattern_matching import path_matches_globs

from graph_service.domain.drafts import draft_visibility_filter
from graph_service.domain.file_scope import (
    anchors_for_paths,
    contents_by_start,
    contents_walk,
    entity_speaks_for,
    glob_spellings,
    place_paths,
)
from graph_service.domain.fqn import qualify_fqn
from graph_service.domain.hash_guard import content_hash_guard
from graph_service.domain.import_state import carried_state_props, state_value
from graph_service.domain.pattern_matching import (
    PROJECT_FQN_SEPARATOR,
    mandatory_literal,
    normalize_pattern_for_match,
)
from graph_service.domain.rebind_budget import REBIND_BUDGET_S
from graph_service.rows import integer, prop, text

if TYPE_CHECKING:
    from graph_service.domain.file_scope import FileAnchor
    from graph_service.repository import GraphTransaction, Neo4jRepository

logger = logging.getLogger(__name__)

#: The label a rule is written under: what a writer names to `write_transaction` and to
#: `create_node_if_absent`, which is what puts ``idx_fqn_convention`` in place.
CONVENTION_LABEL = "Convention"

# ---------------------------------------------------------------------------
# Cypher queries
# ---------------------------------------------------------------------------

# Draft visibility filter: show non-drafts to everyone, drafts only to owner.
# One definition, three labels' worth of readers — see `domain/drafts.py`.
_CONV_DRAFT_FILTER = draft_visibility_filter("c")

# Who a rule is written for. The axis is NOT a partition of the rulebook: a
# reviewer's question is "did the writer follow the rules the writer was given",
# so everything an author must obey is also something a reviewer must check.
# `review` therefore means "the reviewer needs this IN ADDITION" — a checklist
# item that would spend authoring channel budget every turn for nothing — and
# never "instead of the authoring set".
#
# Built disjoint at first, which made the reviewer structurally blind: measured
# 2026-09-10, all 78 live conventions here were `authoring`, and not one rule
# reached review on any project of the installation. A run over an empty rulebook
# stores its units as reviewed and reports coverage byte-identical to a real one.
AUDIENCE_AUTHORING = "authoring"
AUDIENCE_REVIEW = "review"
AUDIENCE_BOTH = "both"
CONVENTION_AUDIENCES: tuple[str, ...] = (
    AUDIENCE_AUTHORING, AUDIENCE_REVIEW, AUDIENCE_BOTH,
)

#: What an authoring reader asks for — the hooks, the MCP briefs, the enforcement
#: assembly. It is the DEFAULT of every delivery function, so a consumer that has
#: never heard of this axis keeps behaving exactly as it did before the axis
#: existed. Forgetting it costs an authoring reader nothing and can never hand it
#: the review set.
AUTHORING_DELIVERY_AUDIENCES: tuple[str, ...] = (AUDIENCE_AUTHORING, AUDIENCE_BOTH)
#: What the review runner asks for. Passed explicitly, always, and a SUPERSET of
#: the authoring set — see the note above. Widening it can only add rules to a
#: review; it can never remove one, and it never touches the authoring channel.
REVIEW_DELIVERY_AUDIENCES: tuple[str, ...] = (
    *AUTHORING_DELIVERY_AUDIENCES, AUDIENCE_REVIEW,
)


def convention_audience_filter(alias: str = "c") -> str:
    """The WHERE term that keeps a rule inside the audience that asked for it.

    The query must bind ``$audiences``.

    ``coalesce`` is load-bearing and is not defensive style. Two real populations
    carry no ``audience`` at read time: nodes that exist while the startup
    backfill is still running, and conventions imported from an installation
    older than this axis (``ImportConvention`` writes whatever the bundle held).
    Without the default both vanish from every channel at once — a silent, total
    loss of the rulebook, which is the failure this axis exists to avoid rather
    than to cause.
    """
    return f"coalesce({alias}.audience, '{AUDIENCE_AUTHORING}') IN $audiences"


_CONV_AUDIENCE_FILTER = convention_audience_filter("c")


def normalise_audience(value: str | None) -> str:
    """The stored form of a caller-supplied audience.

    An unknown value is REFUSED rather than coerced. Silently rewriting it to
    ``authoring`` would be the third variant of this project's own recorded
    failure — input accepted, quietly changed beyond recognition, and nobody
    told — and here the change is invisible in both directions: a rule the
    author meant for review would keep arriving in authoring turns forever, and
    the author would have every reason to believe otherwise.
    """
    if value is None or value == "":
        return AUDIENCE_AUTHORING
    if value not in CONVENTION_AUDIENCES:
        raise ValueError(
            f"audience must be one of {', '.join(CONVENTION_AUDIENCES)}; got {value!r}",
        )
    return value


#: Reader role -> the audiences whose rules reach that reader.
#:
#: `both` is deliberately ABSENT as a key, and refusing it is the whole reason
#: this exists instead of a caller reusing `normalise_audience`. That function
#: answers "what may be STORED on a rule", where `both` is valid; this one
#: answers "who is asking", where it is not — a reader is writing code or
#: reviewing it, never simultaneously. The two questions share a vocabulary and
#: are not the same question, and a caller who conflated them would get, from
#: the obvious `(value, AUDIENCE_BOTH)`, the set `("both", "both")`: rules marked
#: `both` and NOTHING addressed to either side. Wrong, plausible, and silent.
_READER_AUDIENCES: dict[str, tuple[str, ...]] = {
    AUDIENCE_AUTHORING: AUTHORING_DELIVERY_AUDIENCES,
    AUDIENCE_REVIEW: REVIEW_DELIVERY_AUDIENCES,
}


def delivery_audiences_for_reader(reader: str | None) -> tuple[str, ...]:
    """What to deliver to a reader who says they are *reader*.

    Empty means an authoring reader — which every caller predating this axis is,
    so the default preserves their behaviour to the letter. That is the same
    direction `AUTHORING_DELIVERY_AUDIENCES` already chose at the producer:
    forgetting the parameter costs an authoring reader nothing and can never
    hand it the review set.

    An unknown role is REFUSED, `both` included. Coercing it to authoring would
    be invisible in both directions — a review runner would silently score its
    units against the authoring rulebook, and its fingerprints would look
    perfectly healthy while signing the wrong set.
    """
    if reader is None or reader == "":
        return AUTHORING_DELIVERY_AUDIENCES
    audiences = _READER_AUDIENCES.get(reader)
    if audiences is None:
        known = ", ".join(sorted(_READER_AUDIENCES))
        extra = (
            f"; {AUDIENCE_BOTH!r} is what a RULE may say, not who a reader is"
            if reader == AUDIENCE_BOTH else ""
        )
        raise ValueError(
            f"reader_audience must be one of {known} (or empty for "
            f"{AUDIENCE_AUTHORING}); got {reader!r}{extra}",
        )
    return audiences


# The predicates a DELIVERY read carries, in one place. Three independent
# lifecycle rules decide whether a rule reaches a reader — the enabled flag
# (soft-delete and retirement both ride it), draft ownership, and now audience —
# and a read carrying two of the three does not fail: it answers, and the answer
# is wrong. `tests/unit/test_graph_service/test_convention_audience.py` derives
# the population from the module and fails on any body-read that carries neither
# these predicates nor a declared reason.
_CONV_DELIVERY_MATCH = "(c:Convention {project_id: $pid, enabled: 'true'})"
_CONV_DELIVERY_FILTER = f"{_CONV_DRAFT_FILTER} AND {_CONV_AUDIENCE_FILTER}"

# Severity ordering: the strongest rules come first everywhere a convention list is
# rendered. This matters most for delivery — the UserPromptSubmit hook concatenates
# project-scope conventions verbatim, so a `must` buried behind twenty `should`s is a
# `must` the agent skims past.
_SEVERITY_RANK = (
    "CASE c.severity WHEN 'must' THEN 0 WHEN 'should' THEN 1 WHEN 'note' THEN 2 ELSE 3 END"
)

LIST_CONVENTIONS_CYPHER = (
    "MATCH (c:Convention {project_id: $pid}) "
    f"WHERE {_CONV_DRAFT_FILTER} "
    "OPTIONAL MATCH (c)-[r:APPLIES_TO]->() "
    "WITH c, count(r) AS bound_count "
    "RETURN c.fqn AS fqn, c.name AS name, c.description AS description, "
    "c.severity AS severity, c.category AS category, "
    "c.binding_conditions AS binding_conditions, "
    # Without it every path rule decoded with no globs and was listed as reaching nothing
    # (`binds_nothing`) while it was being delivered — ADR-140, found on the first one made.
    "c.path_globs AS path_globs, "
    "c.scope AS scope, c.enabled AS enabled, c.audience AS audience, "
    "c.author_ids AS author_ids, "
    "c.is_draft AS is_draft, c.draft_owner_id AS draft_owner_id, "
    # Deletion stamps: the listing deliberately does NOT filter on
    # `enabled`, so an operator can still find and restore what they
    # deleted. Without these the node would look merely disabled.
    "c.deleted_at AS deleted_at, c.deleted_by AS deleted_by, "
    "c.retired_by AS retired_by, c.superseded_by_fqn AS superseded_by_fqn, "
    "c.content_hash AS content_hash, "
    "c.seeded_content_hash AS seeded_content_hash, "
    "bound_count "
    f"ORDER BY {_SEVERITY_RANK}, c.name"
)

GET_CONVENTION_CYPHER = (
    "MATCH (c:Convention {fqn: $fqn, project_id: $pid}) "
    f"WHERE {_CONV_DRAFT_FILTER} "
    "OPTIONAL MATCH (c)-[r:APPLIES_TO]->(e) "
    "WITH c, [x IN collect({fqn: e.fqn, name: e.name, "
    f"node_type: {node_type_expr('e')}}}) WHERE x.fqn IS NOT NULL] "
    "AS bound_entities "
    "RETURN c.fqn AS fqn, c.name AS name, c.description AS description, "
    "c.severity AS severity, c.category AS category, "
    "c.binding_conditions AS binding_conditions, "
    "c.path_globs AS path_globs, "
    "c.scope AS scope, c.enabled AS enabled, c.audience AS audience, "
    "c.author_ids AS author_ids, "
    "c.is_draft AS is_draft, c.draft_owner_id AS draft_owner_id, "
    "c.retired_by AS retired_by, c.superseded_by_fqn AS superseded_by_fqn, "
    "c.deleted_at AS deleted_at, c.deleted_by AS deleted_by, "
    "c.content_hash AS content_hash, "
    "c.seeded_content_hash AS seeded_content_hash, "
    "size(bound_entities) AS bound_count, bound_entities"
)

ENTITY_CONVENTIONS_CYPHER = (
    # The CONVENTION stays pinned to the real project — conventions are global
    # and never live in an overlay (ADR-061 §9). Only the ENTITY end may sit in
    # another layer, which is why its project_id is a list rather than $pid.
    #
    # `$fqns` is what the entity speaks for (`file_scope.entity_speaks_for`): the
    # entity itself, and for a file its modules and everything they define — a rule
    # bound to a Java class reaches the brief of the class's file (ADR-186). DISTINCT
    # because one rule can be bound to several of them.
    f"MATCH {_CONV_DELIVERY_MATCH}"
    "-[:APPLIES_TO]->(n:Entity) "
    f"WHERE n.fqn IN $fqns AND n.project_id IN $pids AND {_CONV_DELIVERY_FILTER} "
    "RETURN DISTINCT c.fqn AS fqn, c.name AS name, c.description AS description, "
    "c.severity AS severity, c.category AS category, "
    "c.author_ids AS author_ids, "
    # The rule's TEXT, projected on the delivery road and nowhere else before
    # 2026-09-01. A review runner signs a unit's fingerprint with the identity of
    # the rules that apply to it, and identity is address AND text: without the
    # hash two versions of one rule sign identically, a stored verdict is reused,
    # and the unit reads as covered against a rule that no longer says what it
    # said. That is AF-31 exactly, one label to the left — there a listing
    # projection did not ask for `content_hash` and 354 verdicts signed
    # `sha256("")`. `RuleIdentity` refuses an empty hash, so a caller that cannot
    # read it cannot express a rule at all; this is what gives it something to read.
    "c.content_hash AS content_hash "
    f"ORDER BY {_SEVERITY_RANK}, c.name"
)

# Path-scoped rules (ADR-111). Fetched WHOLE and filtered in Python, deliberately:
# Neo4j has no glob operator, and expressing one as a regex predicate would be
# unindexable — the exact shape that made rebind take 26 minutes
# (`knowledge/decision/a9e00c1efc4d4a769bce948dc65a9078`). The population is small
# by construction (a project has a handful of path rules, against ~60 project ones
# and hundreds of entity ones), and the alternative costs a full label scan per
# delivered file.
#
# `path_globs` is projected because the CALLER does the matching. A projection that
# forgot it would deliver every path rule to every file — the failure direction that
# looks like the feature working.
PATH_CONVENTIONS_CYPHER = (
    f"MATCH {_CONV_DELIVERY_MATCH} "
    f"WHERE c.scope = 'path' AND {_CONV_DELIVERY_FILTER} "
    "RETURN c.fqn AS fqn, c.name AS name, c.description AS description, "
    "c.severity AS severity, c.category AS category, "
    "c.author_ids AS author_ids, c.path_globs AS path_globs, "
    "c.content_hash AS content_hash "
    f"ORDER BY {_SEVERITY_RANK}, c.name"
)


PROJECT_CONVENTIONS_CYPHER = (
    f"MATCH {_CONV_DELIVERY_MATCH} "
    f"WHERE c.scope = 'project' AND {_CONV_DELIVERY_FILTER} "
    "RETURN c.fqn AS fqn, c.name AS name, c.description AS description, "
    "c.severity AS severity, c.category AS category, "
    "c.author_ids AS author_ids, "
    # The rule's TEXT, projected on the delivery road and nowhere else before
    # 2026-09-01. A review runner signs a unit's fingerprint with the identity of
    # the rules that apply to it, and identity is address AND text: without the
    # hash two versions of one rule sign identically, a stored verdict is reused,
    # and the unit reads as covered against a rule that no longer says what it
    # said. That is AF-31 exactly, one label to the left — there a listing
    # projection did not ask for `content_hash` and 354 verdicts signed
    # `sha256("")`. `RuleIdentity` refuses an empty hash, so a caller that cannot
    # read it cannot express a rule at all; this is what gives it something to read.
    "c.content_hash AS content_hash "
    f"ORDER BY {_SEVERITY_RANK}, c.name"
)

# Removing a DRAFT outright is deliberate: a draft is its author's scratch, not
# project policy, so soft-deleting it would leave litter nobody can see or clean.
# Accepted conventions take the soft path below.
HARD_DELETE_DRAFT_CONVENTION_CYPHER = (
    "MATCH (c:Convention {fqn: $fqn, project_id: $pid}) "
    "DETACH DELETE c "
    "RETURN count(c) AS deleted"
)

# The manual delete now says what retirement already said (ADR-053): switch the
# rule off, keep the node. Authorship, the APPLIES_TO edges and the audit history
# survive, so a restore is `UpdateConvention(enabled=true)` and the rule comes
# back already bound. Every DELIVERY query filters `enabled='true'`, so the rule
# stops reaching agents the moment this runs.
#
# `deleted_at` / `deleted_by` are what keep this distinguishable from the other
# two ways a convention can be inactive — superseded by policy (`retired_by`) and
# simply switched off. One flag for three causes is how a re-sync ends up
# reviving something an operator deleted on purpose.
#
# The stamps are keyed on whether the rule was ENABLED, not on whether a stamp
# already exists. Restoring (`enabled=true`) deliberately keeps the old
# `deleted_at` as history, so a plain `coalesce` would make a LATER delete report
# the FIRST deletion's time — the record would say a rule was removed months
# before the removal being looked at. A fresh delete therefore re-stamps, while
# deleting something already deleted leaves the original alone and is a true
# no-op.
SOFT_DELETE_CONVENTION_CYPHER = (
    "MATCH (c:Convention {fqn: $fqn, project_id: $pid}) "
    "WITH c, c.enabled AS was_enabled "
    "SET c.enabled = 'false', "
    "    c.deleted_at = CASE WHEN was_enabled = 'true' "
    "                        THEN $now ELSE coalesce(c.deleted_at, $now) END, "
    "    c.deleted_by = CASE WHEN was_enabled = 'true' "
    "                        THEN $uid ELSE coalesce(c.deleted_by, $uid) END, "
    "    c.updated_at = $now "
    "RETURN count(c) AS deleted, was_enabled, "
    "       c.deleted_at AS deleted_at"
)

DELETE_BINDINGS_CYPHER = (
    "MATCH (c:Convention {fqn: $fqn})-[r:APPLIES_TO]->() "
    "DELETE r RETURN count(r) AS deleted"
)

#: APPLIES_TO edges are how an ENTITY rule binds, and nothing else binds by them. A rule whose
#: scope moved away before ADR-148 kept its edges — the full rebind only walks `scope='entity'` —
#: and every delivery road that follows edges went on handing it to the entities its old
#: conditions had bound. Edges are derived data, recomputed from conditions, so dropping them
#: loses nothing and is not audited. Two sweeps, one predicate: the full rebind after every
#: analysis (one project), and the startup reconciliation (every project, because a project nobody
#: re-analyses never reaches the first). The conditions themselves are authored data, removed only
#: by :func:`reconcile_convention_bindings`, with an audit row.
_OUTSIDE_ENTITY_SCOPE = "coalesce(c.scope, 'entity') <> 'entity'"
UNBIND_OUTSIDE_ENTITY_SCOPE_CYPHER = (
    "MATCH (c:Convention {project_id: $pid})-[r:APPLIES_TO]->() "
    f"WHERE {_OUTSIDE_ENTITY_SCOPE} "
    "DELETE r RETURN count(r) AS dropped"
)
UNBIND_OUTSIDE_ENTITY_SCOPE_EVERYWHERE_CYPHER = (
    "MATCH (c:Convention)-[r:APPLIES_TO]->() "
    f"WHERE {_OUTSIDE_ENTITY_SCOPE} "
    "DELETE r RETURN count(r) AS dropped"
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

#: Cyrillic letters of Russian, Ukrainian and Belarusian, for the identity slug only (ADR-141).
#: Chosen to be read, not reversed: ``ё`` reads as ``е`` the way people type it, so two spellings
#: of one word stay one rule.
_CYRILLIC_TO_LATIN = str.maketrans({
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh",
    "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o",
    "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "kh", "ц": "ts",
    "ч": "ch", "ш": "sh", "щ": "shch", "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu",
    "я": "ya", "є": "ye", "і": "i", "ї": "yi", "ґ": "g", "ў": "u",
})

#: Hex digits of the hash that names a rule with nothing to transliterate. Forty bits: a
#: collision inside one project's rulebook is not a realistic event, and one would be refused by
#: create rather than merged.
_NAME_HASH_LEN = 10


def _convention_slug(name: str) -> str:
    """The name-derived tail of a convention's identity — never empty (ADR-141).

    What it does NOT do, first:

    * It renames nothing already stored. A rule created before ADR-141 keeps the identity it was
      created with even where this now derives another ("SQL-запрос — …" was stored as
      ``…/sql``). ``resolve_convention_identity`` finds such a rule by its NAME, so a second rule
      of the same name is still refused.
    * It does not tell apart names that differ only in case, punctuation or ``е``/``ё``: those
      are one rule by construction, and create refuses the second.
    * It is an address, not a reversible transliteration — the name keeps the text.

    For an ASCII name the result is exactly what it always was, which is what keeps the default
    rulebook — found by the seed pass through its derived identity — where it was seeded (pinned
    against the YAML in tests/unit/test_graph_service/test_convention_identity.py).

    Before ADR-141 only ``[a-z0-9]`` survived, so every name with no Latin letter or digit derived the
    empty slug: ONE identity, ``<project>::convention/``, for all of them, and each create
    silently replaced the rule before it. Cyrillic is now transliterated, and a name with nothing
    to transliterate (CJK, emoji, punctuation) is named ``name-<hash>``: stable, distinct per
    name.
    """
    lowered = name.lower().strip()
    slug = re.sub(r"[^a-z0-9]+", "-", lowered.translate(_CYRILLIC_TO_LATIN)).strip("-")
    if slug:
        return slug
    digest = hashlib.sha256(lowered.encode("utf-8")).hexdigest()[:_NAME_HASH_LEN]
    return f"name-{digest}"


def _convention_fqn(project_id: str, name: str) -> str:
    """Build convention FQN: {project_id}::convention/{slug}."""
    return project_id + _convention_fqn_tail(name)


def _convention_fqn_tail(name: str) -> str:
    """The part of a convention's FQN its name decides: ``::convention/{slug}``.

    One rule with `_convention_fqn`, which is the project id followed by this — so a statement that
    builds the addresses of many projects at once (`projects_missing_defaults`) spells exactly the
    address the seed writes.
    """
    return f"::convention/{_convention_slug(name)}"


def _parse_bool(val: object) -> bool:
    """Parse boolean from Neo4j string property."""
    if isinstance(val, bool):
        return val
    return str(val).lower() in ("true", "1", "yes")


def _parse_json_list(val: object) -> list[str]:
    """Parse a JSON array string into a Python list.

    `str(v)` on BOTH branches, and on every member. `json.loads` returns whatever the JSON
    held, and `isinstance(parsed, list)` accepts a list of ANYTHING — ints, dicts, nulls —
    so the annotation was a promise this function did not keep. Nothing downstream re-checks
    and pyright cannot see it: `isinstance(val, list)` narrows `object` to `list[Unknown]`,
    which assigns to `list[str]` legally, and `json.loads` returns `Any`. Executing the two
    spellings side by side is the only instrument that sees it — see
    `tests/unit/test_shared/test_a_json_spelling_of_a_list_yields_the_same_strings.py`.
    """
    if isinstance(val, list):
        return [str(v) for v in val]
    if isinstance(val, str) and val:
        try:
            parsed = json.loads(val)
            return [str(v) for v in parsed] if isinstance(parsed, list) else []
        except (json.JSONDecodeError, TypeError):
            return []
    return []


def _parse_binding_conditions(raw: object) -> dict[str, Any] | None:
    """Stored conditions as an object, or ``None`` — never another JSON shape.

    The return type used to be a promise this function did not keep: it handed
    back whatever ``json.loads`` produced, so a stored array or bare string
    escaped as a ``list``/``str``. Two things then break on it — the response
    model, which types this as an object and fails the whole list rather than
    the row; and :func:`_build_match_cypher`, which calls ``.get`` on it. The
    current write path can only produce an object, but the store holds what
    older paths and cross-project imports put there, and 2026-07-21 is proof
    that non-canonical shapes did get in.

    A non-object carries no conditions we can evaluate, so it is reported as no
    conditions — which ``binds_nothing`` then surfaces to the author.
    """
    if not raw:
        return None
    try:
        parsed = json.loads(raw)  # type: ignore[arg-type]
    except (json.JSONDecodeError, TypeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _bound_entities(raw: object) -> list[dict[str, Any]] | None:
    """The bound-entity list, keeping only the map-shaped rows.

    ``None`` (the column was not selected) stays ``None`` — the gateway
    distinguishes "not asked for" from "none bound".
    """
    if raw is None:
        return None
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, dict)]


def _binds_nothing(
    scope: str, conditions: dict[str, Any] | None, path_globs: list[str] | None = None,
) -> bool:
    """True when a rule carries nothing to bind BY, and so reaches nobody.

    Two shapes, one meaning. An entity rule with no conditions, and — since
    ADR-111 — a PATH rule with no globs: `path_matches_globs` answers False for an
    empty list deliberately, so such a rule is delivered to nobody and no rebind
    will change that. Reading an empty list as "every path" instead would turn a
    half-written rule into a project-wide MUST on every file, which is the loudest
    possible consequence for the smallest possible mistake.

    Such a rule is inert by construction, not merely unlucky: the initial
    binding pass and the rebind Cypher both select ``scope = 'entity'`` and
    then evaluate the conditions, so an empty condition list can never match
    an entity — the rule is delivered to nobody, and re-running rebind will
    not change that.

    Conventions land in this state because the create path used to swallow a
    mis-shaped ``binding_conditions`` (fixed 2026-07-24, ``extra="forbid"`` +
    ``min_length=1`` on the request model). Rows written before that fix are
    still stored, and listing them as ordinary rules repeats the original
    silence — the author sees a rule that looks alive and is not. Project
    scope is never inert: it reaches every file precisely by having no
    conditions.
    """
    if scope == "path":
        return not path_globs
    if scope != "entity":
        return False
    return not (conditions or {}).get("conditions")


def _has_conditions(conditions: Mapping[str, Any] | None) -> bool:
    """At least one condition — not merely a conditions OBJECT.

    ``{"operator": "AND", "conditions": []}`` is how older writers stored "no conditions" on a
    project rule; reading the object's truthiness would call that rule off-contract.
    """
    return bool((conditions or {}).get("conditions"))


@dataclass(frozen=True)
class BindingPlan:
    """What an update leaves the node binding by — the merged state, already judged.

    ``conditions_json`` / ``globs_json`` are what to WRITE: ``None`` leaves the stored value,
    ``""`` clears it (the encoding the create path uses for "none").
    """

    scope: str
    conditions: dict[str, Any] | None
    globs: list[str]
    conditions_json: str | None
    globs_json: str | None
    unbind: bool
    rebind: bool


def plan_binding_update(
    stored: Mapping[str, Any],
    *,
    scope: str | None,
    conditions: dict[str, Any] | None,
    globs: list[str] | None,
) -> BindingPlan | None:
    """Judge a partial update against the stored rule — the contract on the merged state (ADR-148).

    ``None`` when the update names none of scope, conditions or globs: a text edit does not touch
    the binding, and does not judge it either — an off-contract rule stays as it is and keeps
    saying so (``contract_issue``) rather than blocking an edit of its wording.

    Otherwise the new scope keeps only its own half. The conditions of a rule that leaves
    ``entity`` and the globs of a rule that leaves ``path`` are cleared, because the UI sends only
    the new scope's half and refusing the stored leftover would refuse every scope switch. The
    result is then judged by :func:`binding_contract_refusal` — the same sentences the gateway and
    the MCP tool refuse with — and a refusal raises :class:`ConventionContractRefused` before
    anything is written.

    What it does not do: judge a rule nobody is editing. A stored half the scope never reads is
    taken away at startup by :func:`reconcile_convention_bindings`; a rule that would be left
    inert stays for its author, and the read path flags it.
    """
    if scope is None and conditions is None and globs is None:
        return None
    stored_scope = str(stored.get("scope") or "entity")
    new_scope = scope or stored_scope
    stored_conditions = _parse_binding_conditions(stored.get("binding_conditions"))
    stored_globs = _parse_json_list(stored.get("path_globs"))

    if conditions is not None:
        final_conditions = conditions if _has_conditions(conditions) else None
    else:
        final_conditions = stored_conditions if new_scope == "entity" else None
    final_globs = list(globs) if globs is not None else (stored_globs if new_scope == "path" else [])

    refusal = binding_contract_refusal(
        new_scope, has_conditions=_has_conditions(final_conditions), globs=final_globs,
    )
    if refusal:
        raise ConventionContractRefused(refusal)

    if conditions is not None:
        conditions_json: str | None = json.dumps(final_conditions) if final_conditions else ""
    elif stored_conditions and final_conditions is None:
        conditions_json = ""
    else:
        conditions_json = None
    if globs is not None:
        globs_json: str | None = json.dumps(final_globs) if final_globs else ""
    elif stored_globs and not final_globs:
        globs_json = ""
    else:
        globs_json = None
    return BindingPlan(
        scope=new_scope,
        conditions=final_conditions,
        globs=final_globs,
        conditions_json=conditions_json,
        globs_json=globs_json,
        # APPLIES_TO edges are how an ENTITY rule binds and nothing else does — a rule that left
        # that scope kept reaching the entities its old conditions had bound.
        unbind=new_scope != "entity",
        rebind=new_scope == "entity" and (conditions is not None or stored_scope != "entity"),
    )


def _add_draft_fields(entry: dict[str, Any], row: dict[str, Any]) -> None:
    """Add draft fields to entry dict if the row is a draft."""
    if row.get("is_draft") == "true":
        entry["is_draft"] = True
        entry["draft_owner_id"] = text(row, "draft_owner_id")


def default_convention_body_hash(dc: Any) -> str:  # noqa: ANN401 — DefaultConvention
    """Body hash of one convention in the shipped default set.

    Single source of the formula: the seed stamps it, the startup backfill
    compares against it, and the read path below uses it to tell the UI whether
    a rule still matches the default Council ships.  Three places computing
    "the hash of a default" independently is exactly how they would drift.
    """
    return convention_content_hash(
        name=dc.name,
        description=dc.description,
        severity=dc.severity,
        category=dc.category,
        scope=dc.scope,
        binding_conditions=None,
        # Part of the body, so a default whose globs change is a CHANGED default
        # and the re-sync refreshes an un-edited copy. Without this the seed would
        # rewrite the globs while the hash still described the old rule, and the
        # next import would read that as "unchanged" and skip a real update — the
        # exact invariant `test_content_hash_invariant.py` exists to hold.
        path_globs=list(dc.path_globs),
    )


def default_convention_hashes_by_fqn(project_id: str) -> dict[str, str]:
    """FQN → body hash for every convention in the CURRENT default set."""
    return {
        _convention_fqn(project_id, dc.name): default_convention_body_hash(dc)
        for dc in load_default_conventions()
    }


def _add_default_slot_fields(
    entry: dict[str, Any],
    row: dict[str, Any],
    default_hashes: dict[str, str],
) -> None:
    """Say whether this convention occupies a default's slot, and whether it has
    diverged from what Council ships there.

    ``overrides_default`` answers the question the admin would otherwise have to
    dig out of a container log: *why has this rule not picked up the new
    wording?*  Because its body no longer matches the copy the seed wrote, so the
    seed will never touch it again — either the operator reworded it, or they
    hand-authored a rule on the same name-derived FQN.  Both are respected by
    design (human work is never clobbered); both are silent without this flag.

    The rule here is deliberately IDENTICAL to the seed's ``user_edited`` branch
    — if the two ever disagreed, the badge would lie.  An un-edited copy of an
    OLDER wording (``seeded_content_hash == content_hash``) is NOT an override:
    the next seed pass refreshes it, so flagging it would cry wolf.
    """
    yaml_hash = default_hashes.get(entry.get("fqn", ""))
    if yaml_hash is None:
        return  # An ordinary convention — the default set says nothing about it.
    content_hash = row.get("content_hash") or ""
    seeded_hash = row.get("seeded_content_hash") or ""
    entry["is_default_slot"] = True
    entry["overrides_default"] = bool(
        content_hash
        and content_hash != yaml_hash
        and content_hash != seeded_hash,
    )


def _add_retirement_fields(entry: dict[str, Any], row: dict[str, Any]) -> None:
    """Add retirement provenance when the default set superseded this rule.

    Absent on ordinary conventions.  The UI needs both to explain a disabled rule
    that the next deploy would disable again — otherwise the toggle looks broken.
    """
    retired_by = text(row, "retired_by")
    if retired_by:
        entry["retired_by"] = retired_by
        entry["superseded_by_fqn"] = text(row, "superseded_by_fqn")


def _add_deletion_fields(entry: dict[str, Any], row: dict[str, Any]) -> None:
    """Add deletion provenance when an operator deleted this rule.

    Absent on ordinary conventions. A disabled convention now has three possible
    causes — superseded by policy (`retired_by`), deleted by an operator (these
    fields), or simply switched off (neither) — and a reader that cannot tell them
    apart will eventually treat one as another. That is the failure this exists to
    prevent: a policy re-sync reviving what a human removed on purpose.
    """
    deleted_at = text(row, "deleted_at")
    if deleted_at:
        entry["deleted_at"] = deleted_at
        entry["deleted_by"] = text(row, "deleted_by")


def _row_to_convention(
    row: dict[str, Any],
    default_hashes: dict[str, str],
) -> dict[str, Any]:
    scope = text(row, "scope", "entity")
    conditions = _parse_binding_conditions(prop(row, "binding_conditions", ""))
    globs = _parse_json_list(prop(row, "path_globs", ""))
    entry: dict[str, Any] = {
        "fqn": text(row, "fqn"),
        "name": text(row, "name"),
        "description": text(row, "description"),
        "severity": text(row, "severity", "should"),
        "category": text(row, "category", "architecture"),
        "binding_conditions": conditions,
        "path_globs": globs,
        "scope": scope,
        "enabled": _parse_bool(prop(row, "enabled", True)),
        # Same default as the delivery filter's `coalesce`, and for the same
        # reason: a node the backfill has not reached yet must read as what it
        # behaves as, not as blank.
        "audience": text(row, "audience", AUDIENCE_AUTHORING) or AUDIENCE_AUTHORING,
        "author_ids": _parse_json_list(row.get("author_ids")),
        "bound_count": integer(row, "bound_count"),
        # Only the map-shaped rows: the gateway types these as objects, and a
        # stray scalar in the collection would fail the whole response instead
        # of just itself.
        "bound_entities": _bound_entities(row.get("bound_entities")),
        "binds_nothing": _binds_nothing(scope, conditions, globs),
        # The stored rule judged by the contract every write is judged by (ADR-148) — the same
        # sentence the gateway would refuse it with today. Shown, never auto-repaired: whether a
        # project rule's leftover conditions were meant as an entity rule is its author's call.
        # "" means the rule binds exactly one way, the one its scope names.
        "contract_issue": binding_contract_refusal(
            scope, has_conditions=_has_conditions(conditions), globs=globs,
        ) or "",
        # What a compare-and-set edit sends back as `expected_content_hash` (ADR-148). Carried,
        # never invented: "" is a node the startup backfill has not reached, and the guard lets
        # such an edit through unverified rather than refuse a rule nobody can sign.
        "content_hash": text(row, "content_hash"),
    }
    _add_draft_fields(entry, row)
    _add_retirement_fields(entry, row)
    _add_deletion_fields(entry, row)
    _add_default_slot_fields(entry, row, default_hashes)
    return entry


def _row_to_summary(row: dict[str, Any]) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "fqn": row.get("fqn", ""),
        "name": row.get("name", ""),
        "description": row.get("description", ""),
        "severity": row.get("severity", "should"),
        "category": row.get("category", "architecture"),
        "author_ids": _parse_json_list(row.get("author_ids")),
        # Carried, never defaulted to a plausible value. An empty string here is
        # a real population — nodes the startup backfill has not reached, and
        # conventions imported from an installation older than `content_hash` —
        # and `RuleIdentity` refuses it by name. A hash invented to fill the gap
        # would be a rule identity nobody can check.
        "content_hash": str(row.get("content_hash") or ""),
    }
    _add_draft_fields(entry, row)
    return entry


def delivery_key(row: Mapping[str, Any]) -> str:
    """What makes two delivered rows the same RULE: its FQN, the node's identity.

    Not its name. Since ADR-141 two distinct rules share a name by design — a rule created while
    another user's draft holds the name gets `<fqn>-N`, and that draft's author reads both — and a
    name key handed that author whichever of the two a road reached first. The name stands in only
    for a row without an FQN, and every delivery projection asks for `c.fqn`
    (`tests/unit/test_graph_service/test_a_rule_is_delivered_once_by_its_identity.py`).

    Every road that keeps a `seen` set asks here: the roads of `get_conventions_for_path` and
    `get_conventions_for_entity`, and `context._delivered_conventions`.
    """
    return str(row.get("fqn") or row.get("name") or "")


def _collect_unique(
    rows: list[dict[str, Any]],
    seen: set[str],
    result: list[dict[str, Any]],
) -> None:
    for row in rows:
        key = delivery_key(row)
        if key not in seen:
            seen.add(key)
            result.append(_row_to_summary(row))


# ---------------------------------------------------------------------------
# Binding engine — translates JSON conditions to Cypher
# ---------------------------------------------------------------------------
#
# **The precision guard does NOT apply here, and that is a decision (AF-213).**
#
# Knowledge binding caps a pattern at `pattern_bindings.MAX_PATTERN_MATCHES` and drops
# anything broader, because `affected_patterns` are free text an agent INFERS from an entry's
# body — `.*chat.*` matched 568 entities and was nobody's intent. Breadth there is an accident,
# so refusing it protects delivery.
#
# A convention's `binding_conditions` are the opposite kind of input: typed, canonical, written
# deliberately and confirmed by a person. `{"type": "node_type_match", "labels": ["Class"]}`
# is MEANT to match every class in the project, and `scope="project"` is meant to reach every
# file. Capping them would silently disarm the rules whose whole purpose is to be broad — the
# same failure as the knowledge cap, pointing the other way.
#
# What conventions owe their author instead is the VERDICT: which condition bound how much.
# That is `diagnose_binding`, and since AF-213 it runs on the read path too, not only at
# creation.

def _build_where(
    conditions_json: dict[str, Any], *, param_prefix: str = "",
) -> tuple[str, dict[str, Any]]:
    """The predicate over ``n`` that binding conditions compile to, and its parameters.

    The ONE compiler of binding conditions: `_build_match_cypher` wraps it in a MATCH for a
    rule asked on its own, `_live_rules_many` puts several rules' predicates into one query
    (ADR-169) — hence ``param_prefix``, which keeps each rule's parameters apart. Returns
    ``("", {})`` when no condition compiles.
    """
    operator = conditions_json.get("operator", "AND").upper()
    conditions = conditions_json.get("conditions", [])

    if not conditions:
        return "", {}

    fragments: list[str] = []
    params: dict[str, Any] = {}

    for i, cond in enumerate(conditions):
        cond_type = cond.get("type", "")
        suffix = str(i)

        if cond_type == "fqn_match":
            normalized = normalize_pattern_for_match(cond.get("pattern", ""))
            if normalized is None:
                logger.warning(
                    "Skipping fqn_match condition with invalid pattern: %s",
                    cond.get("pattern"),
                )
                continue
            fragments.append(f"n.fqn =~ ${param_prefix}fqn_pat_{suffix}")
            params[f"{param_prefix}fqn_pat_{suffix}"] = normalized

        elif cond_type == "name_match":
            # ``name`` carries no ``<project_id>::`` prefix, so an anchor in a
            # name pattern already means what it says — do not re-anchor it.
            normalized = normalize_pattern_for_match(
                cond.get("pattern", ""), target="name",
            )
            if normalized is None:
                logger.warning(
                    "Skipping name_match condition with invalid pattern: %s",
                    cond.get("pattern"),
                )
                continue
            fragments.append(f"n.name =~ ${param_prefix}name_pat_{suffix}")
            params[f"{param_prefix}name_pat_{suffix}"] = normalized

        elif cond_type == "node_type_match":
            labels = cond.get("labels", [])
            if labels:
                fragments.append(
                    f"any(l IN labels(n) WHERE l IN ${param_prefix}labels_{suffix})"
                )
                params[f"{param_prefix}labels_{suffix}"] = labels

        elif cond_type == "has_property":
            key = cond.get("key", "")
            value = cond.get("value", "")
            fragments.append(f"n[${param_prefix}prop_key_{suffix}] = ${param_prefix}prop_val_{suffix}")
            params[f"{param_prefix}prop_key_{suffix}"] = key
            params[f"{param_prefix}prop_val_{suffix}"] = value

        elif cond_type == "has_smell":
            smell_types = cond.get("smell_types", [])
            if smell_types:
                fragments.append(
                    f"EXISTS {{MATCH (s{suffix}:ArchSmell)-[:DETECTED_IN]->(n) "
                    f"WHERE s{suffix}.smell_type IN ${param_prefix}smell_types_{suffix}}}"
                )
                params[f"{param_prefix}smell_types_{suffix}"] = smell_types

        elif cond_type == "has_pattern":
            pattern_types = cond.get("pattern_types", [])
            if pattern_types:
                fragments.append(
                    f"EXISTS {{MATCH (n)-[:IMPLEMENTS_PATTERN]->(p{suffix}:DetectedPattern) "
                    f"WHERE p{suffix}.type IN ${param_prefix}pattern_types_{suffix}}}"
                )
                params[f"{param_prefix}pattern_types_{suffix}"] = pattern_types

        elif cond_type == "dependency_match":
            normalized = normalize_pattern_for_match(cond.get("pattern", ""))
            if normalized is None:
                logger.warning(
                    "Skipping dependency_match condition with invalid pattern: %s",
                    cond.get("pattern"),
                )
                continue
            direction = cond.get("direction", "outgoing")
            if direction == "incoming":
                fragments.append(
                    f"EXISTS {{MATCH (dep{suffix})-[:DEPENDS_ON|IMPORTS]->(n) "
                    f"WHERE dep{suffix}.fqn =~ ${param_prefix}dep_pat_{suffix}}}"
                )
            else:
                fragments.append(
                    f"EXISTS {{MATCH (n)-[:DEPENDS_ON|IMPORTS]->(dep{suffix}) "
                    f"WHERE dep{suffix}.fqn =~ ${param_prefix}dep_pat_{suffix}}}"
                )
            params[f"{param_prefix}dep_pat_{suffix}"] = normalized

        else:
            logger.warning("Unknown binding condition type: %s", cond_type)

    if not fragments:
        return "", {}

    joiner = " AND " if operator == "AND" else " OR "
    return joiner.join(fragments), params


def _build_match_cypher(
    conditions_json: dict[str, Any],
    project_id: str,
    scopes: list[str] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Translate binding conditions JSON to a Cypher MATCH + WHERE clause.

    Returns (cypher_fragment, params) where cypher_fragment starts with
    MATCH and ends with a WHERE that identifies matching entity nodes as `n`.

    ``scopes`` widens which layers the ENTITY may live in (ADR-061 §9, B5.3.b).
    Left ``None`` it produces exactly the pre-branch Cypher, which is what the
    binding path — materialising ``APPLIES_TO`` edges over the base graph — must
    keep using: an edge into an overlay node does not survive the next recompute
    and leaks the overlay into base-scoped reads.
    """
    where_clause, where_params = _build_where(conditions_json)
    if not where_clause:
        return "", {}
    params: dict[str, Any] = {"pid": project_id, **where_params}

    if scopes:
        params["pids"] = list(scopes)
        cypher = (
            f"MATCH (n:Entity) "
            f"WHERE n.project_id IN $pids "
            f"  AND NOT n:Convention AND ({where_clause})"
        )
    else:
        cypher = (
            f"MATCH (n:Entity {{project_id: $pid}}) "
            f"WHERE NOT n:Convention AND ({where_clause})"
        )
    return cypher, params


# ---------------------------------------------------------------------------
# CRUD operations
# ---------------------------------------------------------------------------

def _build_convention_props(
    name: str,
    description: str,
    severity: str,
    category: str,
    binding_conditions: dict[str, Any] | None,
    scope: str,
    project_id: str,
    author_ids: list[str] | None = None,
    is_draft: bool = False,
    draft_owner_id: str = "",
    enabled: bool = True,
    audience: str | None = None,
    path_globs: list[str] | None = None,
) -> dict[str, Any]:
    now = datetime.now(UTC).isoformat()
    props: dict[str, Any] = {
        "name": name,
        "description": description,
        "severity": severity,
        "category": category,
        "audience": normalise_audience(audience),
        "binding_conditions": json.dumps(binding_conditions) if binding_conditions else "",
        # `scope="path"` (ADR-111): the rule is matched against the request PATH,
        # so it reaches a file the graph has never seen. Stored as JSON beside the
        # conditions because it is the same kind of thing — what the rule binds by —
        # and because a Neo4j list property cannot be empty-vs-absent distinguished.
        "path_globs": json.dumps(path_globs) if path_globs else "",
        "scope": scope,
        "enabled": "true" if enabled else "false",
        "author_ids": json.dumps(author_ids or []),
        "project_id": project_id,
        "created_at": now,
        "updated_at": now,
        # Second identity key next to the name-derived FQN.  The FQN alone
        # cannot distinguish "the same convention again" from "the same
        # convention, re-worded", so import and seed decisions compare this
        # too.  Every writer keeps it in step with the body — the invariant
        # is pinned by test_content_hash_invariant.py.  ``enabled`` is
        # deliberately NOT hashed: it is an operator toggle, not body.
        # ``audience`` is out for the same reason and for a second one: it is
        # ROUTING, and a review unit's fingerprint already moves when the
        # audience flips, because the flip changes which rules are applicable
        # to that unit — set membership, not a hash of the rule's text.
        "content_hash": convention_content_hash(
            name=name,
            description=description,
            severity=severity,
            category=category,
            scope=scope,
            binding_conditions=binding_conditions,
            path_globs=path_globs,
        ),
    }
    if is_draft:
        props["is_draft"] = "true"
        props["draft_owner_id"] = draft_owner_id
    return props


async def _run_initial_binding(
    repo: Neo4jRepository,
    project_id: str,
    fqn: str,
    scope: str,
    binding_conditions: dict[str, Any] | None,
) -> int:
    if scope == "entity" and binding_conditions:
        return await bind_convention(repo, project_id, fqn)
    return 0


# ---------------------------------------------------------------------------
# Binding diagnostics — make a mis-aimed pattern self-correcting
# ---------------------------------------------------------------------------
#
# ``bound_count`` alone cannot answer the two questions an author actually has:
# "which of my conditions is dead?" (invisible inside an OR, fatal inside an
# AND) and "what does an FQN in this project even look like?". The stored form
# carries the REPOSITORY segment — ``file/<repo>/<path>``,
# ``python_class/<repo>.<dotted.path>`` — so a pattern written from the repo
# layout (``file/ui/src/…``) binds nothing, and the author has no way to see why.
# Reporting per-condition counts plus real sample FQNs turns that guess into a
# mechanical fix.

BOUND_SAMPLE_LIMIT = 5
ENTITY_SHAPE_SAMPLE_LIMIT = 5


def _display_fqn(fqn: str) -> str:
    """Strip the ``<project_id>::`` prefix — authors never write it."""
    _, sep, body = fqn.partition(PROJECT_FQN_SEPARATOR)
    return body if sep else fqn


async def _count_condition_matches(
    repo: Neo4jRepository,
    project_id: str,
    condition: dict[str, Any],
) -> int:
    """How many entities this ONE condition matches, ignoring its siblings."""
    match_cypher, params = _build_match_cypher(
        {"operator": "AND", "conditions": [condition]}, project_id,
    )
    if not match_cypher:
        return 0
    rows = await repo.query(f"{match_cypher} RETURN count(n) AS matched", **params)
    return int(rows[0].get("matched", 0)) if rows else 0


async def _sample_bound_fqns(repo: Neo4jRepository, convention_fqn: str) -> list[str]:
    rows = await repo.query(
        "MATCH (c:Convention {fqn: $conv_fqn})-[:APPLIES_TO]->(n) "
        f"RETURN n.fqn AS fqn LIMIT {BOUND_SAMPLE_LIMIT}",
        conv_fqn=convention_fqn,
    )
    return [_display_fqn(str(r.get("fqn", ""))) for r in rows if r.get("fqn")]


async def _sample_entity_fqns(repo: Neo4jRepository, project_id: str) -> list[str]:
    """Real FQNs from the project — the shape a pattern has to match.

    Files first (that is what most conventions target), then code entities, so
    both the ``/slashed`` and the ``.dotted`` form are visible. Knowledge and
    convention nodes are excluded: they are not what an author is aiming at.
    """
    rows = await repo.query(
        "MATCH (n:Entity {project_id: $pid}) "
        "WHERE NOT n:Convention AND NOT n.fqn CONTAINS '::knowledge/' "
        "WITH n, CASE WHEN n.fqn CONTAINS '::file/' THEN 0 ELSE 1 END AS kind "
        f"RETURN n.fqn AS fqn ORDER BY kind LIMIT {ENTITY_SHAPE_SAMPLE_LIMIT}",
        pid=project_id,
    )
    return [_display_fqn(str(r.get("fqn", ""))) for r in rows if r.get("fqn")]


async def diagnose_binding(
    repo: Neo4jRepository,
    project_id: str,
    convention_fqn: str,
    binding_conditions: dict[str, Any],
    bound_count: int,
) -> dict[str, Any]:
    """Explain a binding outcome so a wrong pattern can be fixed without guessing."""
    # Accept the short fqn every surface prints — see `qualify_fqn`.
    convention_fqn = qualify_fqn(project_id, convention_fqn)
    per_condition = [
        {
            "index": i,
            "type": cond.get("type", ""),
            "pattern": cond.get("pattern", "") or "",
            "matched": await _count_condition_matches(repo, project_id, cond),
        }
        for i, cond in enumerate(binding_conditions.get("conditions", []))
    ]
    diagnostics: dict[str, Any] = {
        "per_condition": per_condition,
        "bound_sample": await _sample_bound_fqns(repo, convention_fqn),
    }
    if bound_count == 0:
        diagnostics["entity_fqn_examples"] = await _sample_entity_fqns(repo, project_id)
    return diagnostics


def _convention_response(
    fqn: str, name: str, description: str, severity: str,
    category: str, binding_conditions: dict[str, Any] | None,
    scope: str, bound_count: int,
    author_ids: list[str] | None = None,
    audience: str = AUDIENCE_AUTHORING,
    path_globs: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "fqn": fqn, "name": name, "description": description,
        "severity": severity, "category": category,
        "binding_conditions": binding_conditions,
        # Carried back, or the gateway's schema default answers `[]` for a path rule that
        # has globs — the same false "reaches nothing" the listing used to print (ADR-140).
        "path_globs": list(path_globs or []),
        "scope": scope, "enabled": True,
        "author_ids": author_ids or [],
        "bound_count": bound_count,
        "audience": audience,
    }


class ConventionAlreadyExists(Exception):  # noqa: N818 — the name states the fact the caller reads
    """A create whose name is already a rule the caller can see (ADR-141).

    Deliberately NOT a ``ValueError``: the servicer maps those to INVALID_ARGUMENT, and this is a
    different fact — the input is fine, the name is taken — which the wire states as
    ALREADY_EXISTS and the gateway as 409.
    """


class ConventionContractRefused(ValueError):  # noqa: N818 — the name states the fact the caller reads
    """A write that would leave a rule binding nobody, or binding by what its scope ignores.

    A ``ValueError`` on purpose: the input is the caller's to fix, and the servicer maps it to
    INVALID_ARGUMENT, which the gateway answers 400 with this sentence (ADR-148). The sentence is
    `binding_contract_refusal`'s, so the gateway, the MCP tool and this owner say the same thing.
    """


class ConventionChangedSinceRead(Exception):  # noqa: N818 — the name states the fact the caller reads
    """A compare-and-set update whose caller read a body that has since moved (ADR-148).

    Carries the CURRENT hash so the caller can re-read and compose again. FAILED_PRECONDITION on
    the wire, 409 at the gateway — the same answer `update_knowledge` gives for AF-82.
    """

    def __init__(self, message: str, current_content_hash: str) -> None:
        super().__init__(message)
        self.current_content_hash = current_content_hash


#: Every convention of one project, with the state that decides whether it blocks a new name.
#: A label scan of `:Convention` under the project filter, the same shape as the listing.
_CONVENTION_IDENTITY_ROWS_CYPHER = (
    "MATCH (c:Convention {project_id: $pid}) "
    "RETURN c.fqn AS fqn, c.name AS name, c.enabled AS enabled, "
    "c.deleted_at AS deleted_at, c.retired_by AS retired_by, "
    "c.is_draft AS is_draft, c.draft_owner_id AS draft_owner_id"
)


def _blocks_a_new_name(row: Mapping[str, Any], caller_id: str) -> bool:
    """Whether a stored rule stands in the way of a new one of its name.

    Only a rule the caller can SEE and could edit instead: not deleted (it waits in the bin and
    stays restorable), not retired (policy took it out of force, and the seed pass would switch a
    revived one off again), and not another user's draft (invisible to the caller, and naming it
    would reveal it). A rule that is merely switched off DOES block — it is in the book, and the
    remedy is to switch it on.
    """
    if is_operator_deleted(dict(row)) or row.get("retired_by"):
        return False
    return not (row.get("is_draft") == "true" and row.get("draft_owner_id") != caller_id)


def resolve_convention_identity(
    project_id: str,
    name: str,
    rows: Sequence[Mapping[str, Any]],
    caller_id: str,
) -> str:
    """The identity a new convention called ``name`` gets, or ``ConventionAlreadyExists``.

    What it does NOT do: it is a read followed by a decision, not a lock. Two creates of the same
    name committed at the same instant can both pass it, and both can find the identity free in
    ``create_node_if_absent`` as well — the store carries no uniqueness constraint. What the
    primitive does catch is a node committed between this read and that write. Closing the rest
    needs a uniqueness constraint on ``:Convention(fqn)``, which conflicts with the fqn index the
    write path creates (``_ensure_label_index``) — a separate decision, recorded in ADR-141.

    Refused when a rule the caller can see (``_blocks_a_new_name``) already holds the derived
    identity, or carries the same name under an older one — "the same name" compared through the
    slug, so a legacy rule stored under a lossy identity (``…/sql``) is still found by what it is
    called. The message names that rule, because the fix is to edit it.

    Otherwise the derived identity when free; and when a rule that does not block (deleted,
    retired, another user's draft) holds it, the first free ``<identity>-N`` — the new rule gets
    an identity of its own and the old one stays exactly as it was (ADR-141: the owner chose this
    over refusing and over replacing a deleted rule).
    """
    base = _convention_fqn(project_id, name)
    slug = _convention_slug(name)
    for row in rows:
        if not _blocks_a_new_name(row, caller_id):
            continue
        row_name = str(row.get("name") or "")
        if row.get("fqn") == base or _convention_slug(row_name) == slug:
            raise ConventionAlreadyExists(
                f"A convention named {row_name!r} already exists in this project "
                f"({row.get('fqn')}). Edit that rule instead of creating a second one, "
                "or choose a different name.",
            )
    return _free_identity(base, {str(row.get("fqn") or "") for row in rows})


def _free_identity(base: str, taken: set[str]) -> str:
    """``base`` when nothing holds it, else the first free ``base-N`` (N >= 2)."""
    if base not in taken:
        return base
    suffix = 2
    while f"{base}-{suffix}" in taken:
        suffix += 1
    return f"{base}-{suffix}"


#: Conventions stored under the identity the pre-ADR-141 slug gave every name with no Latin
#: letter: `<project>::convention/`. Unaddressable behind a proxy that merges `//`.
_EMPTY_SLUG_CONVENTIONS_CYPHER = (
    "MATCH (c:Convention) WHERE c.fqn = c.project_id + '::convention/' "
    "RETURN c.project_id AS project_id, c.fqn AS fqn, c.name AS name"
)

#: Moves one convention to a new identity. The node, its body and its APPLIES_TO edges stay as
#: they are — the identity is a property and the edges hang off the node. Refuses (no row) when
#: anything already holds the target.
_REKEY_CONVENTION_CYPHER = (
    "MATCH (c:Convention {fqn: $old, project_id: $pid}) "
    "WHERE NOT EXISTS { MATCH (x:Entity {fqn: $new}) } "
    "SET c.fqn = $new "
    "RETURN c.fqn AS fqn"
)


async def rekey_unaddressable_conventions(repo: Neo4jRepository) -> list[dict[str, str]]:
    """Move every convention stored under ``<project>::convention/`` onto an identity of its own.

    What it does NOT do, first. It repairs the IDENTITY only. A rule that a later create
    overwrote before ADR-141 is not brought back — its text is gone from the graph and survives
    only in `audit_log` — and what such a create inherited from the rule it replaced (a stale
    `deleted_at`, say) stays, because nothing on the node tells an inherited stamp from its own.

    The target is the identity ``_convention_fqn`` derives from the rule's name now, with a
    suffix when something holds it: a repair never refuses, because the rule is already stored and
    must become addressable. Idempotent — a moved node no longer matches, so a steady-state start
    reads one empty scan and writes nothing. Returns the moves the graph actually made; the caller
    audits them (``graph_service.audit.emit_rekeys``).
    """
    moved: list[dict[str, str]] = []
    for row in await repo.query(_EMPTY_SLUG_CONVENTIONS_CYPHER):
        project_id = str(row.get("project_id") or "")
        old = str(row.get("fqn") or "")
        name = str(row.get("name") or "")
        siblings = await repo.query(_CONVENTION_IDENTITY_ROWS_CYPHER, pid=project_id)
        new = _free_identity(
            _convention_fqn(project_id, name), {str(r.get("fqn") or "") for r in siblings},
        )
        if not await repo.query(_REKEY_CONVENTION_CYPHER, old=old, new=new, pid=project_id):
            logger.warning(
                "Convention %s (%r) could not be moved to %s — the target was taken meanwhile; "
                "the next start retries", old, name, new,
            )
            continue
        logger.info("Moved convention %r from %s to %s (ADR-141)", name, old, new)
        moved.append({"project_id": project_id, "old_fqn": old, "new_fqn": new, "name": name})
    return moved


# ---------------------------------------------------------------------------
# The half of a binding a scope never reads (ADR-148, reconciliation)
# ---------------------------------------------------------------------------


_KNOWN_SCOPES = frozenset(get_args(ConventionScope))


@dataclass(frozen=True)
class _OwnHalf:
    """What a rule keeps once the halves its scope never reads are gone, and whether that is a
    rule the contract accepts (``refusal`` empty) or one that would reach no one."""

    conditions: dict[str, Any] | None
    globs: list[str]
    refusal: str | None


def _own_half(
    scope: str, conditions: Mapping[str, Any] | None, globs: Sequence[str],
) -> _OwnHalf | None:
    """``None`` when the binding carries nothing its scope never reads — or when the scope is not
    one the product knows, because which half it reads is then not known either."""
    if scope not in _KNOWN_SCOPES:
        return None
    foreign_conditions = scope != "entity" and _has_conditions(conditions)
    foreign_globs = scope != "path" and any(str(g).strip() for g in globs)
    if not (foreign_conditions or foreign_globs):
        return None
    kept_conditions = None if foreign_conditions or not conditions else dict(conditions)
    kept_globs = [] if foreign_globs else [str(g) for g in globs]
    refusal = binding_contract_refusal(
        scope, has_conditions=_has_conditions(kept_conditions), globs=kept_globs,
    )
    return _OwnHalf(kept_conditions, kept_globs, refusal)


def drop_foreign_binding(
    scope: str, conditions: Mapping[str, Any] | None, globs: Sequence[str],
) -> tuple[dict[str, Any] | None, list[str]] | None:
    """What a rule of ``scope`` keeps once the halves its scope never reads are gone.

    What it does not do, first: decide for a rule the removal would leave INERT — an entity rule
    with no conditions, a path rule with no globs. That rule reached no one before and would reach
    no one after, and its foreign half is the only record of what its author meant it to reach, so
    ``None`` comes back and the rule stays as it is; the read path flags it (``contract_issue``).
    ``None`` also when there is nothing to drop. An empty conditions OBJECT is not a half — older
    writers stored "none" that way, and rewriting it would move the hash of every such rule.

    Otherwise conditions survive only on an entity rule and globs only on a path rule: the one
    reading each scope has (:func:`binding_contract_refusal`). Shared by the startup pass and the
    import, so a rule stored before the contract and a rule copied from an installation that still
    stores one end up the same.
    """
    own = _own_half(scope, conditions, globs)
    if own is None or own.refusal:
        return None
    return own.conditions, own.globs


@dataclass(frozen=True)
class BindingReconciliation:
    """One rule's stored binding with the half its scope never reads taken away — what the start
    writes, and everything its audit row needs to undo it."""

    fqn: str
    project_id: str
    name: str
    scope: str
    conditions_before: dict[str, Any] | None
    globs_before: tuple[str, ...]
    conditions_after: dict[str, Any] | None
    globs_after: tuple[str, ...]
    content_hash_before: str
    content_hash_after: str

    @property
    def drops_conditions(self) -> bool:
        return self.conditions_before != self.conditions_after

    @property
    def drops_globs(self) -> bool:
        return self.globs_before != self.globs_after


@dataclass(frozen=True)
class BindingReconciliationOutcome:
    """What one start changed."""

    reconciled: tuple[BindingReconciliation, ...] = ()
    #: ``(fqn, why)`` — a rule carrying a half its scope never reads, whose removal would leave a
    #: rule the contract refuses. Named so the start can say it, not repaired.
    left_for_author: tuple[tuple[str, str], ...] = ()
    #: APPLIES_TO edges of rules outside entity scope, across every project.
    edges_dropped: int = 0


def plan_binding_reconciliation(row: Mapping[str, Any]) -> BindingReconciliation | None:
    """The reconciliation of one stored rule, or ``None`` when it has nothing to give up or when
    giving it up would leave it inert (:func:`drop_foreign_binding`).

    The new body hash comes from :func:`_convention_hash_from_row` with a plan standing for the
    remaining binding — exactly how an edit that cleared the half would hash it.
    """
    scope = str(row.get("scope") or "entity")
    conditions = _parse_binding_conditions(row.get("binding_conditions"))
    globs = _parse_json_list(row.get("path_globs"))
    kept = drop_foreign_binding(scope, conditions, globs)
    if kept is None:
        return None
    kept_conditions, kept_globs = kept
    remaining = BindingPlan(
        scope=scope, conditions=kept_conditions, globs=kept_globs,
        conditions_json=None, globs_json=None, unbind=False, rebind=False,
    )
    return BindingReconciliation(
        fqn=str(row.get("fqn") or ""),
        project_id=str(row.get("project_id") or ""),
        name=str(row.get("name") or ""),
        scope=scope,
        conditions_before=conditions,
        globs_before=tuple(globs),
        conditions_after=kept_conditions,
        globs_after=tuple(kept_globs),
        content_hash_before=str(row.get("content_hash") or ""),
        content_hash_after=_convention_hash_from_row(dict(row), {}, remaining),
    )


#: Every rule whose stored binding MIGHT carry a half its scope never reads. It only narrows the
#: scan: "has conditions" means at least one condition, not a non-empty string, so the planner
#: decides.
_FOREIGN_HALF_CANDIDATES_CYPHER = (
    "MATCH (c:Convention) "
    f"WHERE ({_OUTSIDE_ENTITY_SCOPE} AND coalesce(c.binding_conditions, '') <> '') "
    "OR (coalesce(c.scope, 'entity') <> 'path' AND coalesce(c.path_globs, '') <> '') "
    "RETURN c.fqn AS fqn, c.project_id AS project_id, c.name AS name, "
    "c.description AS description, c.severity AS severity, c.category AS category, "
    "c.scope AS scope, c.binding_conditions AS binding_conditions, "
    "c.path_globs AS path_globs, c.content_hash AS content_hash "
    "ORDER BY c.fqn"
)

#: Takes the half away — and only that half: the kept one is not rewritten. Compare-and-set
#: against the body hash the scan read, so a rule edited meanwhile keeps its edit and the next
#: start looks again. `updated_at` does not move: nobody edited the rule.
_RECONCILE_BINDING_CYPHER = (
    "MATCH (c:Convention {fqn: $fqn}) "
    "WHERE coalesce(c.content_hash, '') = $expected_hash "
    "SET c.binding_conditions = CASE WHEN $drop_conditions THEN '' ELSE c.binding_conditions END, "
    "c.path_globs = CASE WHEN $drop_globs THEN '' ELSE c.path_globs END, "
    "c.content_hash = $new_hash "
    "RETURN c.fqn AS fqn"
)


async def write_binding_reconciliation(
    repo: Neo4jRepository, plan: BindingReconciliation,
) -> bool:
    """Write one reconciliation; ``False`` when the rule's body moved since it was read."""
    rows = await repo.query(
        _RECONCILE_BINDING_CYPHER,
        fqn=plan.fqn,
        expected_hash=plan.content_hash_before,
        drop_conditions=plan.drops_conditions,
        drop_globs=plan.drops_globs,
        new_hash=plan.content_hash_after,
    )
    return bool(rows)


async def reconcile_convention_bindings(repo: Neo4jRepository) -> BindingReconciliationOutcome:
    """Take away, on every installation, each half of a stored binding its scope never reads.

    What it does NOT do, first. It never decides for a rule the removal would leave inert — an
    entity rule with no conditions, a path rule with no globs: nothing stored says what such a rule
    was meant to reach, so it keeps everything, is named in the outcome, and stays flagged on every
    read (``contract_issue``). It does not judge whether a scope is the RIGHT one — a project rule
    whose leftover conditions show it once meant a few files stays a project rule. It does not look
    for inert rules that carry no foreign half: they are flagged on read, and nothing here could
    repair them. And it runs at start, so a rule a restored backup brings back off-contract stays so
    until the next one; create, update and import are judged on their own.

    What it does. Conditions of a project or path rule and globs of an entity or project rule go
    where what remains passes the contract (:func:`drop_foreign_binding`). The body hash is
    recomputed as an edit would recompute it, and each write is compare-and-set against the hash
    the scan read. APPLIES_TO edges of every rule outside entity scope are dropped in every project
    — derived data, so nothing is lost and nothing is audited. Idempotent: a reconciled rule has no
    foreign half left, so a steady-state start writes nothing. Returns what the graph actually
    changed; the caller audits each rule (``graph_service.audit.emit_binding_reconciliations``).

    Measured on the stand 2026-09-23 (ADR-148): of 463 live rules, four project rules in ai_council
    carried conditions — created WITH them between April and June, before anything refused the
    pair — plus one soft-deleted rule, and one project rule carried 27 edges from the minute it had
    been an entity rule.
    """
    swept = await repo.query(UNBIND_OUTSIDE_ENTITY_SCOPE_EVERYWHERE_CYPHER)
    edges = int(swept[0].get("dropped", 0) or 0) if swept else 0
    reconciled: list[BindingReconciliation] = []
    left: list[tuple[str, str]] = []
    for row in await repo.query(_FOREIGN_HALF_CANDIDATES_CYPHER):
        plan = plan_binding_reconciliation(row)
        if plan is None:
            own = _own_half(
                str(row.get("scope") or "entity"),
                _parse_binding_conditions(row.get("binding_conditions")),
                _parse_json_list(row.get("path_globs")),
            )
            if own is not None and own.refusal:
                left.append((str(row.get("fqn") or ""), own.refusal))
            continue
        if await write_binding_reconciliation(repo, plan):
            reconciled.append(plan)
        else:
            logger.info(
                "Convention %s changed while its binding was being reconciled; the next start "
                "looks at it again", plan.fqn,
            )
    return BindingReconciliationOutcome(tuple(reconciled), tuple(left), edges)


async def create_convention(
    repo: Neo4jRepository,
    project_id: str,
    name: str,
    description: str,
    severity: str = "should",
    category: str = "architecture",
    binding_conditions: dict[str, Any] | None = None,
    scope: str = "entity",
    author_ids: list[str] | None = None,
    is_draft: bool = False,
    draft_owner_id: str = "",
    audience: str | None = None,
    path_globs: list[str] | None = None,
    repo_roots: Sequence[str] = (),
) -> dict[str, Any]:
    """Create a convention — never on top of another one (ADR-141).

    Raises ``ConventionAlreadyExists`` when the name is a rule the caller can see, and when the
    identity was taken between the check and the write. Nothing is written in either case.
    Before ADR-141 this wrote through ``upsert_node``, and a create landing on an existing
    identity silently REPLACED that rule — eight rules in one production project.

    Raises ``ConventionContractRefused`` — before anything is read — when the scope and its
    binding disagree (ADR-148). The gateway and the MCP tool refuse the same input with the same
    sentence first; this is the owner's check, so a caller that skips both still cannot store it.
    """
    refusal = binding_contract_refusal(
        scope, has_conditions=_has_conditions(binding_conditions), globs=path_globs or [],
    )
    if refusal:
        raise ConventionContractRefused(refusal)
    caller_id = draft_owner_id or (author_ids[0] if author_ids else "")
    rows = await repo.query(_CONVENTION_IDENTITY_ROWS_CYPHER, pid=project_id)
    fqn = resolve_convention_identity(project_id, name, rows, caller_id)
    props = _build_convention_props(
        name, description, severity, category,
        binding_conditions, scope, project_id,
        author_ids=author_ids,
        is_draft=is_draft,
        draft_owner_id=draft_owner_id,
        audience=audience,
        path_globs=path_globs,
    )
    if not await repo.create_node_if_absent(CONVENTION_LABEL, fqn, props):
        raise ConventionAlreadyExists(
            f"The identity {fqn} was taken by another convention while this one was being "
            "created. Reload the conventions and choose a different name.",
        )
    logger.info("Created convention: %s (fqn=%s, draft=%s)", name, fqn, is_draft)

    bound_count = await _run_initial_binding(
        repo, project_id, fqn, scope, binding_conditions,
    )
    result = _convention_response(
        fqn, name, description, severity, category,
        binding_conditions, scope, bound_count,
        author_ids=author_ids,
        audience=props["audience"],
        path_globs=path_globs,
    )
    if scope == "entity" and binding_conditions:
        result["binding_diagnostics"] = await diagnose_binding(
            repo, project_id, fqn, binding_conditions, bound_count,
        )
    if scope == "path":
        # The path rule's `bound_count`: what its globs name today, read as delivery reads them.
        result["glob_preview"] = await glob_preview(repo, project_id, path_globs or [], repo_roots)
    if is_draft:
        result["is_draft"] = True
        result["draft_owner_id"] = draft_owner_id
    return result


_AUDIENCE_BACKFILL_CYPHER = (
    "MATCH (c:Convention) WHERE c.audience IS NULL "
    f"SET c.audience = '{AUDIENCE_AUTHORING}' "
    "RETURN count(c) AS stamped"
)


async def backfill_convention_audience(repo: Neo4jRepository) -> int:
    """Stamp ``audience`` on every convention written before the axis existed.

    Deliberately explicit rather than left to the seed pass: seeding writes
    ``ON CREATE SET`` and does not touch a node that already exists, so a
    hand-authored rule — which is most of any real rulebook — would never
    receive the field from there.

    It is also deliberately NOT the only line of defence. The delivery filter
    coalesces a missing value to ``authoring``, so a rulebook is correct while
    this runs, if it fails, and on a node an import writes afterwards. A backfill
    that is the sole guarantee is one whose failure is a silent outage; this one
    only tidies.

    Project-blind on purpose: an installation-wide sweep over a property every
    project's conventions need, in the same shape as ``backfill_content_hashes``.
    """
    rows = await repo.query(_AUDIENCE_BACKFILL_CYPHER)
    stamped = int(rows[0].get("stamped", 0)) if rows else 0
    if stamped:
        logger.info("Convention audience backfill: stamped=%d", stamped)
    return stamped


# ---------------------------------------------------------------------------
# Default-convention seeding (ADR-048)
# ---------------------------------------------------------------------------
#
# Seed the universal default conventions (shared source of truth) into a
# project's graph, and RE-SYNC the ones whose YAML text has since changed.
#
# The old contract was ``MERGE`` + ``ON CREATE SET`` only: a convention already
# present at the derived FQN was left completely untouched.  That made seeding
# safe to re-run, but it also froze the defaults forever — the FQN is a slug of
# the NAME, so a re-worded default matched its own old node by name and was
# skipped.  Existing projects never saw a single wording fix.  (This module's
# own docstring promised the marker was there "so a future version bump can
# re-sync only the un-edited defaults"; this is that re-sync.)
#
# What makes the re-sync safe is the body hash.  Two stamps are written on
# every seed:
#
#   ``content_hash``         what the node's body hashes to right now.  Every
#                            writer maintains it, so a user edit through the UI
#                            or MCP moves it.
#   ``seeded_content_hash``  what WE last wrote here from the YAML.
#
# Equal means the operator has not touched our copy → we may refresh its text.
# Different means they edited it → we leave it alone and report ``user_edited``.
# A hand-authored convention that merely shares the name has no
# ``seeded_content_hash`` at all and is likewise never touched.  So policy
# updates flow, and human work is never clobbered.
#
# The re-sync deliberately does NOT write ``enabled``, ``created_at`` or
# ``author_ids``: the text is Council policy, but the on/off toggle belongs to
# the operator (the retirement pass is the only thing allowed to flip it).
#
# The ``_seed_created`` scratch flag is set only in the ON CREATE branch, read
# back, then removed — the only portable way to learn from Neo4j whether the
# MERGE created vs matched, so the caller can report created/skipped counts.

_SEED_CONVENTION_CYPHER = """
MERGE (c:Convention {fqn: $fqn})
ON CREATE SET c += $props, c._seed_created = true
SET c:Entity
""" + base_entity_mark("c") + """
WITH c, coalesce(c._seed_created, false) AS created
REMOVE c._seed_created
RETURN created,
       coalesce(c.content_hash, '') AS content_hash,
       coalesce(c.seeded_content_hash, '') AS seeded_content_hash
"""

# Refresh an un-edited seeded convention to the current YAML text.  ``$props``
# carries the body + both hash stamps + updated_at, and nothing else — see the
# comment above for why ``enabled``/``created_at``/``author_ids`` are excluded.
_RESYNC_CONVENTION_CYPHER = """
MATCH (c:Convention {fqn: $fqn, project_id: $pid})
SET c += $props
RETURN c.name AS name
"""


# Retirement counterpart.  A default set may supersede an older rule — typically a
# weaker restatement of a rule the set now seeds as ``must``.  We DISABLE rather
# than delete: delivery (``PROJECT_``/``ENTITY_CONVENTIONS_CYPHER``) already
# filters on ``enabled='true'``, so the rule stops reaching the agent at once,
# while the node keeps its authorship, bindings and audit history and an operator
# can re-enable it with one click.  A hard delete would be irreversible in prod
# and would silently destroy a same-named rule a project had repurposed.
#
# Matching only ``enabled='true'`` makes a re-run a no-op, so no audit entry is
# emitted for a node that is already off.  There is deliberately NO
# ``retired_by IS NULL`` guard: the default set is policy, so a rule an operator
# re-enables is switched off again on the next graph-service start.  The UI
# surfaces ``retired_by`` + ``superseded_by_fqn`` so this reads as policy rather
# than as a bug.

_RETIRE_CONVENTION_CYPHER = """
MATCH (c:Convention {fqn: $fqn, project_id: $pid})
WHERE c.enabled = 'true'
SET c.enabled = 'false',
    c.retired_by = $marker,
    c.superseded_by_fqn = $superseded_fqn,
    c.updated_at = $now
RETURN c.name AS name
"""


async def retire_superseded_conventions(
    repo: Neo4jRepository,
    project_id: str,
) -> list[dict[str, str]]:
    """Switch off the rules this default set has superseded.

    Returns one entry per convention actually switched off (an already-disabled
    or absent rule yields nothing), so the caller can emit exactly one audit
    record per real state change.
    """
    if not project_id:
        raise ValueError("project_id must be non-empty")
    now = datetime.now(UTC).isoformat()
    retired: list[dict[str, str]] = []
    for rc in load_retired_conventions():
        fqn = _convention_fqn(project_id, rc.name)
        superseded_fqn = _convention_fqn(project_id, rc.superseded_by)
        records = await repo.query(
            _RETIRE_CONVENTION_CYPHER,
            fqn=fqn,
            pid=project_id,
            marker=DEFAULT_CONVENTION_MARKER,
            superseded_fqn=superseded_fqn,
            now=now,
        )
        if records:
            retired.append(
                {"fqn": fqn, "name": rc.name, "superseded_by_fqn": superseded_fqn},
            )
    if retired:
        logger.info(
            "Retired %d superseded conventions for project %s: %s",
            len(retired), project_id, [r["name"] for r in retired],
        )
    return retired


def _seed_props(project_id: str, dc: Any) -> dict[str, Any]:  # noqa: ANN401 — DefaultConvention
    """Full property set written when a default convention is first created."""
    props = _build_convention_props(
        dc.name,
        dc.description,
        dc.severity,
        dc.category,
        binding_conditions=None,
        scope=dc.scope,
        project_id=project_id,
        author_ids=[],
        enabled=True,
        path_globs=list(dc.path_globs),
    )
    props["seeded_default"] = DEFAULT_CONVENTION_MARKER
    # Remember what WE wrote, so a later seed can tell an un-edited copy of our
    # own text (safe to refresh) from one the operator has since reworded.
    props["seeded_content_hash"] = props["content_hash"]
    return props


# Written by the re-sync; everything else in the seed props is either identity
# (created_at), operator state (enabled) or authorship — none of which a policy
# text update may touch.
# `enabled` and the deletion stamps are excluded so a policy text refresh can
# never revive — or silently launder — a convention an operator deleted.
_RESYNC_EXCLUDED_PROPS = frozenset({
    "created_at", "enabled", "author_ids", "deleted_at", "deleted_by",
})


async def _resync_default_convention(
    tx: GraphTransaction,
    project_id: str,
    fqn: str,
    props: dict[str, Any],
) -> None:
    await tx.query(
        _RESYNC_CONVENTION_CYPHER,
        fqn=fqn,
        pid=project_id,
        props={
            k: v for k, v in props.items() if k not in _RESYNC_EXCLUDED_PROPS
        },
    )


#: What seeding one default into one project came to. A MERGE that answered no row counts under no heading.
_SEEDED_NOTHING = ""
_SEEDED_CREATED = "created"
_SEEDED_SKIPPED = "skipped"
_SEEDED_UPDATED = "updated"
_SEEDED_USER_EDITED = "user_edited"


async def _seed_one(tx: GraphTransaction, project_id: str, dc: Any) -> str:  # noqa: ANN401 — DefaultConvention
    """One default into one project, inside the project's seed transaction: what came of it."""
    fqn = _convention_fqn(project_id, dc.name)
    props = _seed_props(project_id, dc)
    records = await tx.query(_SEED_CONVENTION_CYPHER, fqn=fqn, props=props)
    if not records:
        return _SEEDED_NOTHING
    row = records[0]
    if row.get("created"):
        return _SEEDED_CREATED

    stored_hash = row.get("content_hash", "")
    seeded_hash = row.get("seeded_content_hash", "")
    if stored_hash == props["content_hash"]:
        # Already carries this exact text.
        return _SEEDED_SKIPPED
    if seeded_hash and seeded_hash == stored_hash:
        # Our own un-edited copy, and the YAML has moved on → refresh it.
        await _resync_default_convention(tx, project_id, fqn, props)
        return _SEEDED_UPDATED
    # Either the operator reworded our copy (stored_hash drifted away
    # from seeded_content_hash) or this FQN belongs to a convention we
    # never seeded (no seeded_content_hash at all — including a legacy
    # node the backfill could not prove un-edited).  Not ours to
    # overwrite.
    return _SEEDED_USER_EDITED


async def seed_default_conventions(
    repo: Neo4jRepository,
    project_id: str,
) -> dict[str, Any]:
    """Seed the universal default conventions into a project, and refresh the
    ones whose YAML text has changed since they were seeded.

    Safe to re-run: it never duplicates (MERGE on the name-derived FQN) and it
    never clobbers human work.  A default whose stored body still hashes to what
    we last seeded is ours to refresh; anything else — an operator-reworded copy,
    or a hand-authored convention that merely shares the name — is left exactly
    as it is and reported under ``user_edited``.

    All defaults are ``scope=project`` (apply project-wide, no entity binding),
    so no binding pass runs.  Retirement of superseded rules runs strictly AFTER
    the seed loop — that order is the guarantee that a replacement is already in
    the graph before its predecessor is switched off.

    One transaction per project around the loop (KR-29): a project seeded halfway reads as a whole
    set and is worse than one not seeded, and naming the label is what puts ``idx_fqn_convention`` in
    place on a store where no person has written a rule yet. Retirement stays outside it, as it was.

    Returns ``{"created", "updated", "skipped", "user_edited", "total",
    "retired"}``.  ``updated`` carries one ``{"fqn", "name"}`` entry per
    refreshed convention so the caller can audit each real state change (a
    no-op re-run reports none).
    """
    if not project_id:
        raise ValueError("project_id must be non-empty")
    defaults = load_default_conventions()
    came_to: Counter[str] = Counter()
    updated: list[dict[str, str]] = []

    async with repo.write_transaction(CONVENTION_LABEL) as tx:
        for dc in defaults:
            outcome = await _seed_one(tx, project_id, dc)
            came_to[outcome] += 1
            if outcome == _SEEDED_UPDATED:
                updated.append({"fqn": _convention_fqn(project_id, dc.name), "name": dc.name})

    logger.info(
        "Seeded default conventions for project %s: created=%d updated=%d "
        "skipped=%d user_edited=%d total=%d",
        project_id, came_to[_SEEDED_CREATED], len(updated), came_to[_SEEDED_SKIPPED],
        came_to[_SEEDED_USER_EDITED], len(defaults),
    )
    retired = await retire_superseded_conventions(repo, project_id)
    return {
        "created": came_to[_SEEDED_CREATED],
        "updated": updated,
        "skipped": came_to[_SEEDED_SKIPPED],
        "user_edited": came_to[_SEEDED_USER_EDITED],
        "total": len(defaults),
        "retired": retired,
    }


# A default is missing from a project when no :Convention sits at the address the seed MERGEs —
# exactly the case in which `seed_default_conventions` would CREATE it. Read through the universal
# :Entity(fqn) index (`_ensure_indexes` makes it at start, and the seed sets :Entity on every node it
# writes), so each (project, default) pair is one index seek whatever label indexes exist. A deleted
# default counts as present — the seed does not bring back a rule a person removed — hence no
# lifecycle predicate, and an alias of its own: `c` is the governed convention everywhere else in
# this module (`test_governed_labels_derived` resolves aliases per module).
PROJECTS_MISSING_DEFAULTS_CYPHER = """
UNWIND $pids AS pid
UNWIND $tails AS tail
OPTIONAL MATCH (seeded:Entity {fqn: pid + tail})
WHERE seeded:Convention
WITH pid, count(seeded) AS present
WHERE present < size($tails)
RETURN pid
ORDER BY pid
"""


async def projects_missing_defaults(
    repo: Neo4jRepository, project_ids: list[str],
) -> list[str]:
    """The projects among ``project_ids`` that lack at least one default convention of the set.

    What it does NOT do, first:

    * It does not say whether a default that IS there carries the current text, nor whether a rule
      the set retired is still on. Both follow a change of the YAML, which only a deploy brings, and
      the start pass that every deploy runs seeds every project whole (`seed_default_conventions`).
    * A default an operator deleted is not missing: a delete keeps the node, the seed's MERGE matches
      it and leaves it deleted, and this check answers the same — a node at the address in any state.
    * It knows only the ids it is given. Which projects are live is state-service's answer; a project
      it does not list is not looked at.

    One statement whatever the number of projects: a seek per project and default on the
    :Entity(fqn) index. Held at ten times the largest measured installation by
    ``tests/integration/test_a_project_its_create_seed_missed_gets_its_defaults_neo4j.py``.
    """
    tails = [_convention_fqn_tail(dc.name) for dc in load_default_conventions()]
    if not project_ids or not tails:
        return []
    rows = await repo.query(PROJECTS_MISSING_DEFAULTS_CYPHER, pids=list(project_ids), tails=tails)
    return [row["pid"] for row in rows]


# ---------------------------------------------------------------------------
# Import path (T12.2.c.0, P12.2)
# ---------------------------------------------------------------------------
#
# The regular ``create_convention`` derives the FQN from the name and
# silently overwrites on collision (via ``upsert_node``'s MERGE on FQN).
# That contract is unsafe for the import path — operator-created
# conventions would be clobbered by imports.  ``import_convention``
# takes an explicit ``target_fqn`` and decides, in one atomic Cypher
# round-trip, where to land the node.
#
# TWO identity keys, not one.  The FQN answers "is this slot taken?"; the
# body hash (``content_hash``, see ai_council_shared.content_hash) answers
# "is it taken by the SAME entry, or by the same entry CHANGED?".  Name
# alone could answer neither: a byte-identical convention forked into an
# ``-imported-<hash8>`` duplicate on every import, and a knowledge entry —
# whose FQN is a random UUID, so the title is not a key at all — could not
# be recognised across a re-create in the source project.
#
#   1. Nothing at ``target_fqn``,        → write at ``target_fqn``.
#      no twin
#   2. ``target_fqn`` holds OUR OWN      → same body → NOTHING is written
#      prior import (``imported_source_     (``was_unchanged``: the caller
#      fqn`` == ``$source_fqn``)            skips re-indexing and rebinding);
#                                           changed body → update in place.
#   3. ``target_fqn`` holds a foreign /  → same body → it IS this entry, just
#      operator-created node               authored locally: adopt in place,
#                                          stamping provenance (``was_adopted``).
#                                          NO duplicate is forked.
#   4. ``target_fqn`` holds a foreign    → a real conflict, resolved by
#      node with a DIFFERENT body          ``$overwrite``: False → write at the
#                                          suffixed FQN ``…-imported-<hash8>``;
#                                          True → replace in place (the
#                                          selective-copy path, where the user
#                                          explicitly approved it).
#   5. ``target_fqn`` free, but a live   → adopt the twin (``was_adopted``).
#      node of the same project already    Only enabled for knowledge
#      carries the same ``content_hash``   (``$dedup_by_hash``); see below.
#      ("twin")
#
# Why the twin lookup is knowledge-only: a convention's NAME is part of its
# body hash, so an identical hash implies an identical name implies the same
# name-derived FQN — such an entry always collides at ``target_fqn`` and can
# never be a twin.  A knowledge FQN carries a UUID, so the same entry
# re-created in the source project arrives under an FQN the target has never
# seen; the body hash is the only thing that can recognise it.  Soft-deleted
# tombstones and drafts are excluded as twins — adopting either would
# resurrect or hijack an entry the operator did not offer.
#
# Provenance (``imported_source_fqn``) is the linchpin of case 2: without it
# the node's own first import looks identical to a foreign collision on the
# second run, so run #2 forked to the suffixed slot and left a permanent
# duplicate (the historical bug this design replaces).
#
# Suffix = sha256(source_fqn)[:8] → keyed on source identity alone, so a
# fresh re-export of the same data (new ``exported_at``) still resolves
# to the same suffixed slot instead of accreting copies.
#
# ``was_unchanged`` compares the node against EVERY property this import
# would write (``keys($on_match_props)``, minus the always-moving
# ``updated_at``) rather than against the body hash alone — ``enabled``,
# ``deleted_at``, draft state and author ids are imported but deliberately
# NOT hashed, and a flip of any of them is a real change that must land.
# Deriving the comparison from the write-map itself keeps it honest if a
# future field joins the import payload.
#
# The comparison MUST be null-safe (``node[k] IS NOT NULL AND …``, wrapped in
# ``coalesce(…, false)``).  A property the node does not carry yet — an
# adopted foreign node has no ``imported_source_fqn`` — makes ``node[k] = …``
# evaluate to NULL, and ``all()`` over a NULL predicate returns NULL, not
# false.  ``NOT NULL`` is NULL, so the FOREACH guard below would silently
# choose the empty list and write NOTHING: the node was reported adopted while
# its provenance stamp never landed, and every later import re-adopted it.
#
# NO auto-binding here: ``rebind_conventions`` runs separately after
# every imported convention lands, so cross-references resolve.


_IMPORT_NODE_CYPHER = """
OPTIONAL MATCH (existing:{label} {{fqn: $candidate}})
WITH existing
OPTIONAL MATCH (twin:{label} {{project_id: $pid, content_hash: $content_hash}})
  WHERE $dedup_by_hash AND existing IS NULL
        AND twin.deleted_at IS NULL
        AND coalesce(twin.is_draft, '') <> 'true'
WITH existing, twin ORDER BY twin.created_at
WITH existing, head(collect(twin)) AS twin
WITH coalesce(existing, twin) AS node,
     (existing IS NULL AND twin IS NOT NULL) AS via_twin
WITH node, via_twin,
     (node IS NOT NULL
        AND coalesce(node.imported_source_fqn, '') = $source_fqn) AS is_own,
     (node IS NOT NULL
        AND coalesce(node.content_hash, '') = $content_hash) AS same_body
WITH node, is_own, same_body,
     CASE
       WHEN node IS NULL THEN $candidate
       WHEN via_twin THEN node.fqn
       WHEN is_own THEN $candidate
       WHEN same_body THEN $candidate
       WHEN $overwrite THEN $candidate
       ELSE $suffixed
     END AS final_fqn
WITH node, final_fqn,
     (final_fqn = $suffixed) AS was_renamed,
     (node IS NOT NULL AND NOT is_own AND same_body) AS was_adopted,
     (node IS NOT NULL AND NOT is_own AND NOT same_body
        AND $overwrite) AS was_overwritten,
     coalesce(
       node IS NOT NULL AND final_fqn = node.fqn
       AND all(k IN keys($on_match_props)
               WHERE k = 'updated_at'
                  OR (node[k] IS NOT NULL
                      AND node[k] = $on_match_props[k])),
       false
     ) AS was_unchanged
MERGE (c:{label} {{fqn: final_fqn}})
ON CREATE SET c += $on_create_props, c.fqn = final_fqn
SET c:Entity
FOREACH (_ IN CASE WHEN node IS NOT NULL AND NOT was_unchanged
                   THEN [1] ELSE [] END |
  SET c += $on_match_props, c.fqn = final_fqn)
""" + base_entity_mark("c") + """
RETURN final_fqn, was_renamed, was_overwritten, was_adopted, was_unchanged
"""


async def _write_imported_rule(
    repo: Neo4jRepository, **params: Any,  # noqa: ANN401 — Cypher params are dynamic
) -> list[dict[str, Any]]:
    """The import statement, in a transaction naming its label: on a store where nothing has written a
    rule yet the statement would otherwise look it up by ``fqn`` with no index (KR-29)."""
    async with repo.write_transaction(CONVENTION_LABEL) as tx:
        return await tx.query(_IMPORT_NODE_CYPHER.format(label=CONVENTION_LABEL), **params)


def _compute_import_suffix(source_fqn: str) -> str:
    """Return a deterministic 8-char hex suffix for the import path.

    Keyed on the source FQN ALONE: FQN is unique per source project, so
    the same source entry always maps to the same suffixed slot.  This
    makes collision-resolution idempotent across re-exports too — a
    fresh export of the same data (different ``exported_at``) collides
    onto the same node instead of creating a second suffixed copy.
    """
    return hashlib.sha256(source_fqn.encode()).hexdigest()[:8]


def _validate_import_target_fqn(project_id: str, target_fqn: str) -> None:
    """Defensive boundary check shared by import_convention/import_knowledge.

    The orchestration layer (T12.2.c.1) always produces target FQNs
    whose prefix matches the destination project — but a direct gRPC
    caller could pass mismatched values and create a cross-project
    orphan (entry stored with `project_id=A` but `fqn` namespaced
    under project B).  Reject loudly here so the namespace invariant
    cannot be bypassed regardless of caller.

    Also rejects empty target_fqn — would otherwise upsert a node at
    the empty FQN, corrupting downstream lookups.
    """
    if not project_id:
        raise ValueError("project_id must be non-empty")
    if not target_fqn:
        raise ValueError("target_fqn must be non-empty")
    expected_prefix = f"{project_id}::"
    if not target_fqn.startswith(expected_prefix):
        raise ValueError(
            f"target_fqn {target_fqn!r} does not belong to project "
            f"{project_id!r}: expected prefix {expected_prefix!r}",
        )


def _import_result(
    records: list[dict[str, Any]],
    target_fqn: str,
    suffix: str,
    *,
    kind: str,
) -> dict[str, Any]:
    """Decode the ``_IMPORT_NODE_CYPHER`` answer into the domain result.

    Shared by ``import_convention`` and ``knowledge.import_knowledge`` — both
    run the same Cypher and must report the same five outcomes, or the
    orchestrator's counters would mean different things per axis. No row at all
    is a write the store did not report, never an outcome.
    """
    if not records:
        raise RuntimeError(
            f"import_{kind}: Cypher returned no records for target_fqn={target_fqn!r}",
        )
    record = records[0]
    result = {
        "final_fqn": record["final_fqn"],
        "was_renamed": bool(record["was_renamed"]),
        "was_overwritten": bool(record["was_overwritten"]),
        "was_adopted": bool(record["was_adopted"]),
        "was_unchanged": bool(record["was_unchanged"]),
    }
    result["suffix_hash"] = suffix if result["was_renamed"] else ""
    logger.info(
        "Imported %s: target=%s final=%s renamed=%s overwritten=%s "
        "adopted=%s unchanged=%s",
        kind, target_fqn, result["final_fqn"], result["was_renamed"],
        result["was_overwritten"], result["was_adopted"], result["was_unchanged"],
    )
    return result


async def import_convention(
    repo: Neo4jRepository,
    *,
    project_id: str,
    target_fqn: str,
    source_fqn: str,
    name: str,
    description: str,
    severity: str,
    category: str,
    binding_conditions: dict[str, Any] | None,
    scope: str,
    author_ids: list[str],
    carried_state: Mapping[str, str] | None = None,
    on_conflict: str = "rename",
    path_globs: list[str] | None = None,
) -> dict[str, Any]:
    """Atomic exists-check + upsert at target or suffixed FQN.

    The binding lands on the contract (ADR-148): a bundle from an installation that still stores a
    half the scope never reads — conditions on a project rule, say — is written without it, through
    the same :func:`drop_foreign_binding` the start runs, and the hash is computed for what is
    written, so a re-import still reads as unchanged. A rule that would be left inert is imported as
    it stood and flagged on read on the target, as it was on the source.

    Returns ``{"final_fqn", "was_renamed", "was_overwritten", "was_adopted",
    "was_unchanged", "suffix_hash"}``.  When ``was_renamed`` is True,
    ``suffix_hash`` is the 8-char hex applied to the FQN; empty otherwise.

    ``on_conflict`` governs the FOREIGN-collision branch only, and only when
    the foreign node's body actually DIFFERS: ``"rename"`` (default) forks to
    the suffixed FQN; ``"overwrite"`` replaces it in place (used by the
    selective cross-project copy path after the user approves it).  A foreign
    node whose body is identical is adopted in place either way — there is
    nothing to overwrite and nothing to fork.

    Idempotency rests on two stamps: ``imported_source_fqn`` (whose copy is
    this?) and ``content_hash`` (has the body moved?).  A re-import of
    unchanged data therefore writes NOTHING and reports ``was_unchanged`` —
    the caller uses that to skip vector re-indexing and the rebind pass.

    ``carried_state`` replays the source's standing — ``enabled``, draft
    ownership, and the deletion / retirement stamps that say WHY a rule is
    inactive.  See :mod:`graph_service.domain.import_state` for why it is a map
    rather than a keyword argument per property.
    """
    _validate_import_target_fqn(project_id, target_fqn)
    suffix = _compute_import_suffix(source_fqn)
    suffixed_fqn = f"{target_fqn}-imported-{suffix}"

    kept = drop_foreign_binding(scope, binding_conditions, path_globs or [])
    if kept is not None:
        logger.info(
            "Imported convention %s leaves behind the half of its binding scope %r never reads "
            "(ADR-148)", target_fqn, scope,
        )
        binding_conditions, path_globs = kept
    on_create_props = _build_convention_props(
        name, description, severity, category,
        binding_conditions, scope, project_id,
        author_ids=author_ids,
        path_globs=path_globs,
    )
    # Replay the source's standing over the freshly built body: enabled state,
    # draft ownership, and the three separate reasons a rule can be inactive.
    # Absent keys leave the builder's defaults alone, so a caller sending no
    # state still gets a live, non-draft convention.
    on_create_props.update(carried_state_props(CONVENTION_LABEL, carried_state))
    # Provenance stamp — lets a re-import match its own prior node at
    # ``target_fqn`` (the import-decision CASE keys on this).
    on_create_props["imported_source_fqn"] = source_fqn
    # ON MATCH branch preserves the original created_at (re-imports
    # of the same bundle should not reset the creation timestamp).
    on_match_props = {k: v for k, v in on_create_props.items() if k != "created_at"}

    records = await _write_imported_rule(
        repo,
        candidate=target_fqn,
        suffixed=suffixed_fqn,
        source_fqn=source_fqn,
        pid=project_id,
        content_hash=on_create_props["content_hash"],
        # A convention's name IS part of its body hash, so an identical hash
        # implies an identical name-derived FQN — it would always collide at
        # ``target_fqn`` and can never be a twin elsewhere.  See the
        # import-path comment above.
        dedup_by_hash=False,
        overwrite=(on_conflict == "overwrite"),
        on_create_props=on_create_props,
        on_match_props=on_match_props,
    )
    result = _import_result(records, target_fqn, suffix, kind="convention")
    result.update(await _bind_imported(repo, project_id, result, scope, carried_state))
    return result


async def _bind_imported(
    repo: Neo4jRepository,
    project_id: str,
    result: Mapping[str, Any],
    scope: str,
    carried_state: Mapping[str, str] | None,
) -> dict[str, Any]:
    """The imported rule's `APPLIES_TO`, written in the call that wrote the rule.

    The twin of `knowledge._link_imported`, and for the same reason: an import used to leave this to
    one rebind of the whole project after its last entry, which an import cut short never reached
    and an all-unchanged repeat skipped. An unchanged rule the rebind never stamped (`bound_at`
    unset) is bound too; one that carries the stamp is left alone.

    Only an enabled, live, entity-scope rule binds by edges (ADR-148): any other is not bound, and
    the receipt says so with ``relinked`` false rather than a count of nothing.
    """
    fqn = str(result.get("final_fqn") or "")
    skip = (
        not fqn or scope != "entity"
        or bool(state_value(carried_state, "deleted_at"))
        or state_value(carried_state, "enabled") == "false"
    )
    if not skip and result.get("was_unchanged"):
        rows = await repo.query(_BOUND_STAMP_CYPHER, fqn=fqn)
        skip = bool(rows and rows[0].get("bound"))
    if skip:
        return {"relinked": False, "link_count": 0, "link_error": ""}
    try:
        count = await bind_convention(repo, project_id, fqn)
        await repo.query(_STAMP_REBOUND_CYPHER, fqn=fqn)
    except Exception as exc:  # noqa: BLE001 — the rule is written; the receipt says why it is not bound
        logger.warning("Could not bind imported convention %s", fqn, exc_info=True)
        return {"relinked": False, "link_count": 0, "link_error": f"binding failed: {exc}"}
    return {"relinked": True, "link_count": count, "link_error": ""}


#: Whether a pass of the binding engine has stamped the rule (`_STAMP_REBOUND_CYPHER`).
_BOUND_STAMP_CYPHER = (
    "MATCH (c:Convention {fqn: $fqn}) RETURN c.bound_at IS NOT NULL AS bound"
)


_READ_CONVENTION_BODY_CYPHER = (
    "MATCH (c:Convention {fqn: $fqn, project_id: $pid}) "
    "RETURN c.name AS name, c.description AS description, "
    "c.severity AS severity, c.category AS category, c.scope AS scope, "
    "c.binding_conditions AS binding_conditions, c.author_ids AS author_ids, "
    # Part of the BODY since ADR-111, so a partial update that does not touch the
    # globs must still hash them in — otherwise every unrelated edit would rewrite
    # the hash as though the rule governed nothing, and the next import would read
    # that as a changed rule.
    "c.path_globs AS path_globs, "
    # What a compare-and-set update is compared against (ADR-148).
    "c.content_hash AS content_hash"
)


def _convention_hash_from_row(
    row: dict[str, Any],
    vals: dict[str, str | None],
    plan: BindingPlan | None,
) -> str:
    """Body hash of a stored convention with a partial update applied on top.

    ``update_convention`` sets only the fields the caller passed, so the
    post-update body exists only as *stored row + overrides*.  Hashing the
    overrides alone would describe a convention that does not exist.

    The binding comes from the PLAN when there is one, not from "sent, else stored": a scope
    change CLEARS the old scope's half, and "not sent" must then hash as none, not as the
    stored leftover the write is about to remove.
    """
    def pick(field: str, default: str) -> str:
        provided = vals.get(field)
        if provided is not None:
            return provided
        return str(row.get(field) or default)

    return convention_content_hash(
        name=pick("name", ""),
        description=pick("description", ""),
        severity=pick("severity", "should"),
        category=pick("category", "architecture"),
        scope=pick("scope", "entity"),
        binding_conditions=(
            plan.conditions if plan else _parse_binding_conditions(row.get("binding_conditions"))
        ),
        path_globs=plan.globs if plan else _parse_json_list(row.get("path_globs")),
    )


_UPDATE_FIELD_MAP: list[tuple[str, str, str]] = [
    ("name", "c.name = $name", "name"),
    ("description", "c.description = $desc", "desc"),
    ("severity", "c.severity = $severity", "severity"),
    ("category", "c.category = $cat", "cat"),
    ("scope", "c.scope = $scope", "scope"),
    ("audience", "c.audience = $audience", "audience"),
]


def _build_update_sets(
    vals: dict[str, str | None],
    enabled: bool | None,
    *,
    conditions_json: str | None = None,
    globs_json: str | None = None,
) -> tuple[list[str], dict[str, Any]]:
    """The SET clauses of a partial update. ``None`` leaves a binding half alone; ``""`` clears it
    — the encoding the create path uses — so "this rule binds by nothing here" is stored, not
    silently ignored. Both come already judged from :func:`plan_binding_update`."""
    set_parts: list[str] = []
    params: dict[str, Any] = {}

    for field, clause, param_key in _UPDATE_FIELD_MAP:
        if vals.get(field) is not None:
            set_parts.append(clause)
            params[param_key] = vals[field]

    if conditions_json is not None:
        set_parts.append("c.binding_conditions = $bc")
        params["bc"] = conditions_json
    if globs_json is not None:
        set_parts.append("c.path_globs = $path_globs")
        params["path_globs"] = globs_json
    if enabled is not None:
        set_parts.append("c.enabled = $enabled")
        params["enabled"] = str(enabled).lower()

    return set_parts, params


def _build_update_clause(
    fqn: str, project_id: str,
    extra_sets: list[str], extra_params: dict[str, Any],
) -> tuple[str, dict[str, Any]]:
    now = datetime.now(UTC).isoformat()
    all_sets = ["c.updated_at = $now", *extra_sets]
    params = {"fqn": fqn, "pid": project_id, "now": now, **extra_params}
    cypher = (
        f"MATCH (c:Convention {{fqn: $fqn, project_id: $pid}}) "
        f"SET {', '.join(all_sets)} "
        f"RETURN c.fqn AS fqn"
    )
    return cypher, params


async def update_convention(
    repo: Neo4jRepository,
    project_id: str,
    fqn: str,
    *,
    name: str | None = None,
    description: str | None = None,
    severity: str | None = None,
    category: str | None = None,
    binding_conditions: dict[str, Any] | None = None,
    scope: str | None = None,
    enabled: bool | None = None,
    author_ids: list[str] | None = None,
    caller_user_id: str = "",
    audience: str | None = None,
    path_globs: list[str] | None = None,
    expected_content_hash: str = "",
    repo_roots: Sequence[str] = (),
) -> dict[str, Any]:
    """Apply a partial update, judged on the merged state (ADR-148).

    Raises ``ConventionChangedSinceRead`` when ``expected_content_hash`` is given and the stored
    body has moved since — the compare-and-set `update_knowledge` has (AF-82) — and
    ``ConventionContractRefused`` when the update would leave the rule binding nobody or binding
    by what its scope ignores. Nothing is written in either case. A missing rule is answered as a
    dict carrying ``not_found``, which the servicer turns into NOT_FOUND.
    """
    # Accept the short fqn every surface prints — see `qualify_fqn`. Before the read, so the
    # compare-and-set, the binding plan and the answer all speak of the same node.
    fqn = qualify_fqn(project_id, fqn)
    vals = {
        "name": name, "description": description,
        "severity": severity, "category": category, "scope": scope,
        # Refused here rather than at the Cypher: an unknown value would
        # otherwise be stored and then match no audience set at all, so the rule
        # would stop reaching every channel while looking healthy in the listing.
        "audience": normalise_audience(audience) if audience is not None else None,
    }

    # The stored body is read unconditionally: the new content hash describes
    # the node AFTER the partial update, so the fields the caller omitted have
    # to come from the node itself — and so does the half of the binding the
    # caller did not send, which the contract is judged on.
    existing_rows = await repo.query(
        _READ_CONVENTION_BODY_CYPHER, fqn=fqn, pid=project_id,
    )
    if not existing_rows:
        return {"error": "Convention not found", "fqn": fqn, "not_found": True}
    existing = existing_rows[0]

    stored_hash = str(existing.get("content_hash") or "")
    guard = content_hash_guard(stored=stored_hash, expected=expected_content_hash, subject="convention")
    if guard.conflict is not None:
        raise ConventionChangedSinceRead(guard.conflict, stored_hash)

    plan = plan_binding_update(existing, scope=scope, conditions=binding_conditions, globs=path_globs)
    extra_sets, extra_params = _build_update_sets(
        vals, enabled,
        conditions_json=plan.conditions_json if plan else None,
        globs_json=plan.globs_json if plan else None,
    )
    extra_sets.append("c.content_hash = $content_hash")
    extra_params["content_hash"] = _convention_hash_from_row(existing, vals, plan)

    if author_ids is not None:
        existing_authors = _parse_json_list(existing.get("author_ids"))
        merged = list(dict.fromkeys(existing_authors + author_ids))
        extra_sets.append("c.author_ids = $author_ids")
        extra_params["author_ids"] = json.dumps(merged)

    cypher, params = _build_update_clause(fqn, project_id, extra_sets, extra_params)
    rows = await repo.query(cypher, **params)
    if not rows:
        return {"error": "Convention not found", "fqn": fqn, "not_found": True}

    if plan and plan.unbind:
        await repo.query(DELETE_BINDINGS_CYPHER, fqn=fqn)
    if plan and plan.rebind:
        await bind_convention(repo, project_id, fqn)

    uid = caller_user_id or (author_ids[0] if author_ids else "")
    result = await get_convention(repo, project_id, fqn, caller_user_id=uid)
    if plan and plan.scope == "path" and "error" not in result:
        # Only when the binding was touched: a wording edit does not pay for a scan of every file.
        result["glob_preview"] = await glob_preview(repo, project_id, plan.globs, repo_roots)
    return result


async def delete_convention(
    repo: Neo4jRepository,
    project_id: str,
    fqn: str,
    caller_user_id: str = "",
) -> dict[str, Any]:
    """Switch a convention off, keeping the node — a draft is removed outright.

    Reversible by design (user decision 2026-08-13, matching ADR-053's reasoning
    for retirement): the node, its authorship and its ``APPLIES_TO`` edges
    survive, so a restore is ``update_convention(..., enabled=True)`` and the
    rule comes back already bound. Delivery stops immediately because every
    delivery query filters ``enabled='true'``.

    Drafts are the exception and stay hard-deleted: a draft is its author's
    scratch rather than project policy, and only its owner may remove it.

    A rule that is not there, and a draft that is not the caller's, are REFUSALS: they carry
    ``not_found`` / ``forbidden``, and the servicer turns them into NOT_FOUND and
    PERMISSION_DENIED — the shape `update_convention` has had since ADR-148. Until 2026-10-13
    both fell out of here as an ordinary payload: the gateway's write helper hands a payload
    back as a 200, so a caller reading the status learned the rule was gone. The receipt was
    the louder half of that — `deleted: False` with no `error` at all, and `restorable: True`
    about a node nobody had found.
    """
    # Accept the short fqn every surface prints — see `qualify_fqn`. The hook prints a rule as
    # `(convention/<slug>)`, and until 2026-10-13 a delete by that line answered
    # `deleted: False` for a rule that was there.
    fqn = qualify_fqn(project_id, fqn)
    check_rows = await repo.query(
        "MATCH (c:Convention {fqn: $fqn, project_id: $pid}) "
        "RETURN c.is_draft AS is_draft, c.draft_owner_id AS draft_owner_id",
        fqn=fqn, pid=project_id,
    )
    if not check_rows:
        # The probe carries no draft filter, so an empty answer means the node is absent —
        # not hidden. Answered as missing rather than walked on into a statement that can only
        # match nothing and then report what it did not do.
        return {"error": "Convention not found", "fqn": fqn, "not_found": True}
    row = check_rows[0]
    is_draft = row.get("is_draft") == "true"
    if (
        is_draft
        and caller_user_id
        and row.get("draft_owner_id") != caller_user_id
    ):
        return {
            "error": "Cannot delete another user's draft",
            "fqn": fqn,
            "forbidden": True,
        }

    if is_draft:
        rows = await repo.query(
            HARD_DELETE_DRAFT_CONVENTION_CYPHER, fqn=fqn, pid=project_id,
        )
        deleted = rows[0].get("deleted", 0) if rows else 0
        logger.info("Removed draft convention: fqn=%s, deleted=%s", fqn, deleted)
        return {"fqn": fqn, "deleted": bool(deleted), "hard_deleted": True}

    now = datetime.now(UTC).isoformat()
    rows = await repo.query(
        SOFT_DELETE_CONVENTION_CYPHER,
        fqn=fqn, pid=project_id, now=now, uid=caller_user_id or "",
    )
    deleted = rows[0].get("deleted", 0) if rows else 0
    # Already deleted iff it was not enabled when we matched it — see the cypher's
    # note on why this is not derived from the presence of a stamp.
    already = bool(rows and str(rows[0].get("was_enabled", "true")).lower() != "true")
    logger.info(
        "Disabled convention (soft delete): fqn=%s, matched=%s, already_deleted=%s",
        fqn, deleted, already,
    )
    return {
        "fqn": fqn,
        "deleted": bool(deleted),
        "hard_deleted": False,
        "already_deleted": already,
        # A promise about THIS rule, so it is made only about a rule this call matched. The
        # node can go between the probe above and this statement, and a receipt offering a
        # restore for something nobody switched off is the claim this branch exists to stop
        # making.
        "restorable": bool(deleted),
    }


async def get_convention(
    repo: Neo4jRepository,
    project_id: str,
    fqn: str,
    caller_user_id: str = "",
) -> dict[str, Any]:
    """Get a single convention with its bound entities and a fresh binding verdict."""
    # Accept the short fqn every surface prints — see `qualify_fqn`.
    fqn = qualify_fqn(project_id, fqn)
    rows = await repo.query(GET_CONVENTION_CYPHER, fqn=fqn, pid=project_id, uid=caller_user_id)
    if not rows:
        return {"error": "Convention not found", "fqn": fqn, "not_found": True}
    entry = _row_to_convention(rows[0], default_convention_hashes_by_fqn(project_id))
    # The per-condition verdict, RE-DERIVED here rather than remembered from creation.
    #
    # `create_convention` already runs `diagnose_binding`, and until 2026-08-24 that was the
    # only place it ran — so the author was warned exactly once, at the moment they wrote the
    # rule, and never again. Conditions die later: a path is renamed, a class moves, a smell
    # stops being detected. The listing carries `bound_count`, which answers "is the whole
    # rule dead" — and misses the case this diagnosis exists for, a dead condition inside an
    # `OR`, where the total stays non-zero and nothing warns at all.
    #
    # Fresh rather than stored, unlike the knowledge side's `pattern_bindings`: this reads ONE
    # convention on a detail view, so the cost is a handful of counts, and a remembered verdict
    # would go stale in exactly the situation that makes it worth having (AF-213).
    if entry.get("scope") == "entity" and entry.get("binding_conditions"):
        entry["binding_diagnostics"] = await diagnose_binding(
            repo, project_id, fqn,
            entry["binding_conditions"],
            int(entry.get("bound_count", 0)),
        )
    return entry


async def list_conventions(
    repo: Neo4jRepository,
    project_id: str,
    caller_user_id: str = "",
) -> dict[str, Any]:
    """List all conventions for a project."""
    rows = await repo.query(LIST_CONVENTIONS_CYPHER, pid=project_id, uid=caller_user_id)
    default_hashes = default_convention_hashes_by_fqn(project_id)
    conventions = [_row_to_convention(r, default_hashes) for r in rows]

    by_severity: dict[str, int] = {}
    total_bindings = 0
    deleted = 0
    for c in conventions:
        # A deletion is listed but not counted, and the two halves pull opposite
        # ways on purpose: it stays in `conventions` so an operator can find and
        # restore it, and out of the totals because those answer "what is in
        # force here". Its `APPLIES_TO` edges are kept too, and they deliver
        # nothing — summing them would overstate the rulebook's reach, which is
        # the one number an operator reads to judge exactly that.
        if is_operator_deleted(c):
            deleted += 1
            continue
        sev = c["severity"]
        by_severity[sev] = by_severity.get(sev, 0) + 1
        total_bindings += c.get("bound_count", 0)

    return {
        "conventions": conventions,
        "total": len(conventions) - deleted,
        "by_severity": by_severity,
        "total_bindings": total_bindings,
        "deleted": deleted,
    }


# ---------------------------------------------------------------------------
# Binding operations
# ---------------------------------------------------------------------------

_READ_BINDING_INFO_CYPHER = (
    "MATCH (c:Convention {fqn: $fqn, project_id: $pid}) "
    "RETURN c.binding_conditions AS bc, c.scope AS scope, c.enabled AS enabled"
)


async def _read_binding_conditions(
    repo: Neo4jRepository,
    project_id: str,
    convention_fqn: str,
) -> dict[str, Any] | None:
    rows = await repo.query(
        _READ_BINDING_INFO_CYPHER, fqn=convention_fqn, pid=project_id,
    )
    if not rows:
        return None

    row = rows[0]
    if row.get("scope") == "project":
        return None
    if not _parse_bool(row.get("enabled", True)):
        return None

    conditions = _parse_binding_conditions(row.get("bc", ""))
    if conditions is None:
        return None
    return conditions


async def _create_binding_edges(
    repo: Neo4jRepository,
    convention_fqn: str,
    match_cypher: str,
    params: dict[str, Any],
) -> int:
    # The old bindings go in the statement that writes the new ones. One statement is one
    # transaction, so a reader sees the rule's previous bindings or its new ones, never none —
    # measured 2026-09-30 on keycloak while the delete and the create were two statements: the rule
    # was bound to nothing for ~3 s at the end of every analysis, and every read in between said so.
    bind_cypher = (
        f"MATCH (c:Convention {{fqn: $conv_fqn}}) "
        f"CALL (c) {{ OPTIONAL MATCH (c)-[old:APPLIES_TO]->() DELETE old }} "
        f"WITH c {match_cypher} "
        f"CREATE (c)-[:APPLIES_TO {{bound_at: datetime(), bound_by: 'auto'}}]->(n) "
        f"RETURN count(n) AS bound"
    )
    params["conv_fqn"] = convention_fqn

    result = await repo.query(bind_cypher, **params)
    bound = result[0].get("bound", 0) if result else 0
    logger.info("Bound convention %s to %d entities", convention_fqn, bound)
    return int(bound)


async def bind_convention(
    repo: Neo4jRepository,
    project_id: str,
    convention_fqn: str,
) -> int:
    # Accept the short fqn every surface prints — see `qualify_fqn`.
    convention_fqn = qualify_fqn(project_id, convention_fqn)
    conditions = await _read_binding_conditions(repo, project_id, convention_fqn)
    if conditions is None:
        return 0

    match_cypher, params = _build_match_cypher(conditions, project_id)
    if not match_cypher:
        return 0

    return await _create_binding_edges(repo, convention_fqn, match_cypher, params)


#: When the full rebind last re-evaluated a convention — the key of its frontier. Written by the
#: pass itself, so a convention bound by a create or an edit still sorts by when the PASS last
#: reached it; that is the question the ordering asks.
_STAMP_REBOUND_CYPHER = (
    "MATCH (c:Convention {fqn: $fqn}) SET c.bound_at = toString(datetime()) RETURN 1 AS ok"
)


async def rebind_all_conventions(
    repo: Neo4jRepository,
    project_id: str,
) -> dict[str, Any]:
    """Re-evaluate every entity-scoped convention of a project, under a budget, and say how far.

    Called after every analysis to pick up new entities. Three properties, each missing until
    2026-09-23 and each the one the knowledge rebind was given on 2026-08-23:

    * **A budget below the caller's** (:data:`REBIND_BUDGET_S`). The orchestrator runs this under a
      two-minute ``start_to_close`` and swallows a kill as "(non-critical)"; on big-crm —
      118 entity-scoped conventions over 176 712 entities — it was killed in every analysis from
      2026-09-20, and nothing said how many had been re-bound.
    * **Least-recently-bound first.** A pass that stops early must advance a frontier, not
      re-bind its own prefix: unordered, Neo4j returns the same conventions first every time and
      the rest keep bindings from whenever they last fit.
    * **Coverage in the answer** — processed of available — so a partial pass reads as partial.

    What it does not bound: one convention's binding, once started. The budget is checked
    between conventions, so a single binding that outlasts the remaining margin still runs past
    it; measured per convention on big-crm (ADR-137, knowledge base).

    First it drops the edges of rules that do not bind by edges (ADR-148) — a scope moved away
    before the update path learned to unbind left them, and this pass is the one that runs after
    every analysis.
    """
    swept = await repo.query(UNBIND_OUTSIDE_ENTITY_SCOPE_CYPHER, pid=project_id)
    dropped = int(swept[0].get("dropped", 0) or 0) if swept else 0
    if dropped:
        logger.info(
            "Dropped %d APPLIES_TO edges of conventions outside entity scope in project %s",
            dropped, project_id,
        )
    rows = await repo.query(
        "MATCH (c:Convention {project_id: $pid, enabled: 'true'}) "
        "WHERE c.scope = 'entity' "
        "RETURN c.fqn AS fqn "
        "ORDER BY coalesce(c.bound_at, '')",
        pid=project_id,
    )
    fqns = [str(row["fqn"]) for row in rows if row.get("fqn")]

    total_bound = 0
    convention_count = 0
    deadline = time.monotonic() + REBIND_BUDGET_S
    for fqn in fqns:
        if time.monotonic() >= deadline:
            break
        total_bound += await bind_convention(repo, project_id, fqn)
        await repo.query(_STAMP_REBOUND_CYPHER, fqn=fqn)
        convention_count += 1

    logger.info(
        "Rebound %d of %d conventions for project %s: %d total bindings",
        convention_count, len(fqns), project_id, total_bound,
    )
    if convention_count < len(fqns):
        logger.warning(
            "Convention rebind covered %d of %d conventions for project %s — the remaining %d "
            "keep the bindings they already had. Least-recently-bound conventions are processed "
            "first, so the next run advances the frontier.",
            convention_count, len(fqns), project_id, len(fqns) - convention_count,
        )
    return {
        "conventions_processed": convention_count,
        "conventions_available": len(fqns),
        "total_bindings": total_bound,
    }


# One rule's bindings on the entities being re-evaluated, for a rule whose conditions cannot be
# read (it binds nothing). Two restrictions, both load-bearing:
#
#   * the scope FQNs — a convention's edges to everything else in the project must survive. This
#     is the one thing that separates a scoped rebind from a project-wide one.
#   * one rule, named by the loop, which walks only the enabled entity-scope rules
#     (`_ENTITY_SCOPE_CONVENTIONS_CYPHER`). Unbinding more than we re-bind would bleed a disabled
#     convention's bindings away one edited file at a time, so its bound_count would decay to zero
#     while it sits switched off.
#
# A rule that CAN bind drops the same bindings inside the statement that rebinds it (ADR-193).
SCOPED_UNBIND_CYPHER = (
    "MATCH (c:Convention {fqn: $conv_fqn}) "
    "CALL (c) { UNWIND $scope_fqns AS f "
    "MATCH (c)-[old:APPLIES_TO]->(:Entity {fqn: f}) DELETE old } "
    "RETURN 0 AS bound"
)

# The BINDING engine's selector. Audience-blind on purpose: bindings are how a
# reviewer learns which rules apply to a file, so an entity-scope review rule
# must bind exactly like an authoring one. Draft-blind for the same reason — a
# draft's bindings are what make it deliverable to its own author the moment it
# is approved. Neither omission leaks anything: the body never leaves this
# query, and every read that DOES carry a body applies all three predicates.
_ENTITY_SCOPE_CONVENTIONS_CYPHER = (
    "MATCH (c:Convention {project_id: $pid, enabled: 'true'}) "
    "WHERE c.scope = 'entity' "
    "RETURN c.fqn AS fqn, c.binding_conditions AS bc"
)

# The live-overlay DELIVERY selector. It carries the conditions AND the body,
# because the live path both evaluates and delivers — and until this axis landed
# it did neither safely: it selected on `enabled` alone and then read each
# matching body by fqn with no predicate at all, so a private draft rule bound to
# a branch-only file reached every reader of that branch. The `enabled` term
# sitting upstream in a selector shared with the binding engine is exactly what
# made the omission invisible.
_ENTITY_SCOPE_DELIVERY_CYPHER = (
    f"MATCH {_CONV_DELIVERY_MATCH} "
    f"WHERE c.scope = 'entity' AND {_CONV_DELIVERY_FILTER} "
    "RETURN c.fqn AS fqn, c.binding_conditions AS bc, "
    "c.name AS name, c.description AS description, "
    "c.severity AS severity, c.category AS category, "
    "c.author_ids AS author_ids, c.content_hash AS content_hash"
)


async def rebind_conventions_for_entities(
    repo: Neo4jRepository,
    project_id: str,
    fqns: list[str],
) -> dict[str, Any]:
    """Re-evaluate every entity-scope convention against a bounded set of entities.

    Incremental analysis deletes and re-creates a file's nodes on each edit, so
    their inbound APPLIES_TO edges die with them; a file created after the last
    full analysis never had any to begin with. Without this, a rule silently
    stops reaching the agent for exactly the file that is being worked on.

    Rebinding the whole project on every keystroke would be far too costly, so
    the work is scoped: conditions are evaluated only against *fqns*, and only
    those entities' bindings are dropped and rebuilt.
    """
    if not fqns:
        return {"conventions_processed": 0, "total_bindings": 0}

    # Accept the short fqn every surface prints — see `qualify_fqn`.
    fqns = [qualify_fqn(project_id, f) for f in fqns]
    rows = await repo.query(_ENTITY_SCOPE_CONVENTIONS_CYPHER, pid=project_id)

    total_bound = 0
    convention_count = 0
    for row in rows:
        conv_fqn = row.get("fqn", "")
        if not conv_fqn:
            continue
        # Conditions that cannot be read bind nothing, so such a rule's bindings on these entities
        # only go — in a statement of the rule's own, like every other rule's.
        conditions = _parse_binding_conditions(row.get("bc", ""))
        if conditions is None:
            await repo.query(SCOPED_UNBIND_CYPHER, conv_fqn=conv_fqn, scope_fqns=fqns)
            continue
        match_cypher, params = _build_match_cypher(conditions, project_id)
        if not match_cypher:
            await repo.query(SCOPED_UNBIND_CYPHER, conv_fqn=conv_fqn, scope_fqns=fqns)
            continue

        params["conv_fqn"] = conv_fqn
        params["scope_fqns"] = fqns
        # The rule's bindings on the edited entities go INSIDE the statement that writes them
        # again (ADR-193). Until 2026-10-01 one statement unbound every rule, then each rule
        # rebound in a statement of its own, so the last rule of the loop was off the file for
        # the whole loop — right after an edit, when the agent reads the file next.
        cypher = (
            f"MATCH (c:Convention {{fqn: $conv_fqn}}) "
            f"CALL (c) {{ UNWIND $scope_fqns AS f "
            f"MATCH (c)-[old:APPLIES_TO]->(:Entity {{fqn: f}}) DELETE old }} "
            f"WITH c {match_cypher} AND n.fqn IN $scope_fqns "
            f"CREATE (c)-[:APPLIES_TO {{bound_at: datetime(), bound_by: 'auto'}}]->(n) "
            f"RETURN count(n) AS bound"
        )
        result = await repo.query(cypher, **params)
        total_bound += int(result[0].get("bound", 0)) if result else 0
        convention_count += 1

    logger.info(
        "Scoped rebind: %d conventions over %d entities → %d bindings (project %s)",
        convention_count, len(fqns), total_bound, project_id,
    )
    return {
        "conventions_processed": convention_count,
        "total_bindings": total_bound,
    }


# ---------------------------------------------------------------------------
# Query helpers for entity context and hooks
# ---------------------------------------------------------------------------

async def get_project_conventions(
    repo: Neo4jRepository,
    project_id: str,
    caller_user_id: str = "",
    audiences: Sequence[str] = AUTHORING_DELIVERY_AUDIENCES,
) -> list[dict[str, Any]]:
    rows = await repo.query(
        PROJECT_CONVENTIONS_CYPHER,
        pid=project_id,
        uid=caller_user_id,
        audiences=list(audiences),
    )
    return [_row_to_summary(row) for row in rows]


#: Where an entity lives — its file, or for a directory or package the directory — and whether a
#: File node carries exactly that path. Functions and classes carry `file_path`; files, modules,
#: directories and packages carry `path` (measured on the stand 2026-09-23). The File match rides
#: the composite index `idx_file_project_path`.
ENTITY_PATH_CYPHER = (
    "MATCH (n:Entity {fqn: $fqn}) WHERE n.project_id IN $pids "
    "WITH n, coalesce(n.file_path, n.path) AS path "
    "WHERE path IS NOT NULL AND path <> '' "
    "OPTIONAL MATCH (f:File {project_id: n.project_id, path: path}) "
    "USING INDEX f:File(project_id, path) "
    "RETURN path, n.project_id AS layer, f IS NOT NULL AS is_file LIMIT 1"
)

#: The files under a directory, in the layer the directory was found in.
FILES_UNDER_CYPHER = (
    "MATCH (f:File) USING INDEX f:File(project_id, path) "
    "WHERE f.project_id = $layer AND f.path STARTS WITH $prefix "
    "RETURN f.path AS path"
)


async def path_rules_for_entity(
    repo: Neo4jRepository,
    project_id: str,
    fqn: str,
    *,
    scopes: list[str] | None = None,
    caller_user_id: str = "",
    audiences: Sequence[str] = AUTHORING_DELIVERY_AUDIENCES,
    repo_roots: Sequence[str] = (),
) -> list[dict[str, Any]]:
    """The path rules of the place an entity lives in (ADR-148).

    What it does not do: reach a file that does not exist yet under a directory — for a directory
    entity it returns the rules governing at least one file the graph holds under it, while a glob
    that names only a file still to be created is seen by the path roads alone. An entity with no
    place (a knowledge entry, a column) gets no path rules at all.

    A file entity (a function or class through its `file_path`, a file or module through its
    `path`) receives the rules whose globs name that file; a directory or package receives the
    rules that govern some file under it — what an agent meets somewhere inside that place. Globs
    are read from the repository root, as on every path road (``path_matches_globs``).

    Until ADR-148 the entity roads — `brief_me_on` and `explore_entity` — delivered entity bindings
    only, while `brief_me_on` alone was called fifty times as often as the path road.
    """
    # Accept the short fqn every surface prints — see `qualify_fqn`.
    fqn = qualify_fqn(project_id, fqn)
    places = await repo.query(ENTITY_PATH_CYPHER, fqn=fqn, pids=scopes or [project_id])
    if not places:
        return []
    place = str(places[0].get("path") or "")
    if not place:
        return []
    candidates = await repo.query(
        PATH_CONVENTIONS_CYPHER,
        pid=project_id,
        uid=caller_user_id,
        audiences=list(audiences),
    )
    if not candidates:
        return []
    files = [place]
    if not places[0].get("is_file"):
        layer = str(places[0].get("layer") or project_id)
        under = await repo.query(FILES_UNDER_CYPHER, layer=layer, prefix=place.rstrip("/") + "/")
        files.extend(str(row.get("path") or "") for row in under)
    return [
        row for row in candidates
        if any(
            path_matches_globs(path, _parse_json_list(row.get("path_globs")), repo_roots)
            for path in files
        )
    ]


async def get_conventions_for_entity(
    repo: Neo4jRepository,
    project_id: str,
    fqn: str,
    caller_user_id: str = "",
    scopes: list[str] | None = None,
    audiences: Sequence[str] = AUTHORING_DELIVERY_AUDIENCES,
    repo_roots: Sequence[str] = (),
) -> list[dict[str, Any]]:
    # Accept the short fqn every surface prints — see `qualify_fqn`. Here the address is an
    # ENTITY's, and the MCP formatters shorten those too.
    fqn = qualify_fqn(project_id, fqn)
    audience_list = list(audiences)
    layers = scopes or [project_id]
    entity_rows = await repo.query(
        ENTITY_CONVENTIONS_CYPHER,
        # The entity, and for code in a file what holds it: a rule on the file or its module governs
        # the code in it, and the path roads already deliver it there (ADR-186 amendment 2026-10-27).
        fqns=(await entity_speaks_for(repo, fqn, layers)).fqns,
        pid=project_id,
        pids=layers,
        uid=caller_user_id,
        audiences=audience_list,
    )
    path_rows = await path_rules_for_entity(
        repo, project_id, fqn,
        scopes=scopes, caller_user_id=caller_user_id, audiences=audiences, repo_roots=repo_roots,
    )
    project_rows = await repo.query(
        PROJECT_CONVENTIONS_CYPHER,
        pid=project_id,
        uid=caller_user_id,
        audiences=audience_list,
    )

    conventions: list[dict[str, Any]] = []
    seen: set[str] = set()
    # Tag origin scope so downstream consumers can drop project-scope
    # conventions when they are already delivered by another channel (e.g. the
    # brief_me_on caller receiving them via the UserPromptSubmit hook). Entity
    # bindings win when both queries return the same rule (collected first), so a
    # convention that is BOTH project-scope and APPLIES_TO the target is kept as
    # "entity". Two distinct rules that merely share a name are two rules. A path
    # rule keeps its own tag: it governs this place, and must survive the filter
    # that drops project rules (ADR-148).
    _collect_unique(entity_rows, seen, conventions)
    _tag_scope(conventions, 0, "entity")
    for rows, tag in ((path_rows, "path"), (project_rows, "project")):
        boundary = len(conventions)
        _collect_unique(rows, seen, conventions)
        _tag_scope(conventions, boundary, tag)
    return conventions


#: The rules bound to an entity OR to anything it contains, for every entity of a batch, in ONE
#: query — the depth-0 hop is the entity's own binding, and "contains" is `file_scope.contents_walk`,
#: the one definition every reader of containment shares. Both ends walk the reader's layers; the
#: convention itself never does (§9).
#:
#: It starts from the file and the modules each path resolved to (`file_scope.anchors_for_paths`),
#: by their indexed fqn. Until ADR-169 it started from ``f.fqn =~ '.*<path>.*'`` — a regex over
#: every entity of every layer, which no index can serve: 86 % of a file's delivery on the stand's
#: mirror of big-crm (1.19 s of 1.38 s, 2026-09-26), and a substring match besides, so ``a/b.php``
#: also found ``x/a/b.php``. Until ADR-186 it walked ``CONTAINS|DEFINES`` and no method was ever
#: reached: a method hangs off its class by ``HAS_METHOD`` in every language.
_PARENT_CHAIN_CYPHER = (
    "UNWIND $fqns AS start "
    "MATCH (f:Entity {fqn: start}) WHERE f.project_id IN $pids "
    f"MATCH {contents_walk('f', 'target')} "
    "WHERE target.project_id IN $pids "
    "WITH DISTINCT start, target "
    f"MATCH {_CONV_DELIVERY_MATCH}"
    "-[:APPLIES_TO]->(target) "
    f"WHERE {_CONV_DELIVERY_FILTER} "
    "RETURN DISTINCT start AS at, c.fqn AS fqn, c.name AS name, "
    "c.description AS description, c.severity AS severity, c.category AS category, "
    "c.author_ids AS author_ids, "
    # A review runner signs a unit with the identity of the rules that apply to it, and a rule
    # reaching a file through what the file defines must be signable like any other.
    "c.content_hash AS content_hash, "
    f"{_SEVERITY_RANK} AS rank"
)


async def _bound_rules_many(
    repo: Neo4jRepository,
    project_id: str,
    entity_fqns: Sequence[str],
    layers: list[str],
    caller_user_id: str,
    audiences: Sequence[str],
) -> dict[str, list[dict[str, Any]]]:
    """Rules bound to each entity or to what it contains, strongest first, keyed by entity."""
    if not entity_fqns:
        return {}
    rows = await repo.query(
        _PARENT_CHAIN_CYPHER,
        fqns=list(entity_fqns),
        pid=project_id,
        pids=list(layers),
        uid=caller_user_id,
        audiences=list(audiences),
    )
    bound: dict[str, list[dict[str, Any]]] = {}
    for row in sorted(rows, key=lambda r: (int(r.get("rank") or 3), str(r.get("name") or ""))):
        bound.setdefault(str(row.get("at") or ""), []).append(row)
    return bound


#: How many entity-scope rules one live query evaluates (ADR-169). Measured at ten times big-crm
#: (one 200-file call, every file on the branch overlay, real Neo4j, 2026-09-26): 1 190 rules
#: asked one query each took 17.9 s. Grouped, what decides the cost is how often a query finds
#: its entities: 690 literal-less rules as UNION ALL parts that each seek the 200 files, 13-15 s;
#: one seek per group with every rule's predicate in a CASE, 3.2-3.3 s at 25 or 100 rules a
#: query, the same 138 hits. 25 keeps a query's text, and the fallback of a failed one, small.
LIVE_RULES_PER_QUERY = 25

#: How every live query starts: the group's entities, found once by the indexed fqn. Pinned,
#: because the alternative the planner can pick — every node of the overlay layers by
#: ``project_id`` — grows with the branch instead of with the question (`knowledge.counting.TEXT_INDEX_HINT`
#: records the same drift on the rebind).
LIVE_QUERY_HEAD = (
    "MATCH (n:Entity) USING INDEX n:Entity(fqn) "
    "WHERE n.fqn IN $targets AND n.project_id IN $pids AND NOT n:Convention "
)


def _literal_prefilter(conditions_json: dict[str, Any]) -> Callable[[str], bool] | None:
    """A NECESSARY condition for the rule to match an entity, judged on its FQN — or ``None``
    when the FQN cannot narrow the rule at all.

    ``fqn_match`` needs its `mandatory_literal` in the FQN — the prefilter the rebind uses, which
    returns a literal only when every matching string provably contains it: text between groups
    and classes, and ``None`` for a ``|`` outside every group, an inline flag, or a stem shorter
    than three characters. A condition it cannot judge from
    the FQN (``None``, or any other kind) constrains nothing, so an OR rule holding one such
    condition cannot be narrowed. The compiled predicate still decides; this only decides what
    is worth asking. The operator is read as `_build_where` reads it.
    """
    operator = str(conditions_json.get("operator") or "AND").upper()
    literals: list[str | None] = []
    for cond in conditions_json.get("conditions", []):
        literal = None
        if cond.get("type") == "fqn_match":
            regex = normalize_pattern_for_match(cond.get("pattern", ""))
            literal = mandatory_literal(regex) if regex else None
        literals.append(literal)
    if operator == "AND":
        required = [literal for literal in literals if literal]
        if not required:
            return None
        return lambda fqn: all(literal in fqn for literal in required)
    if not literals or None in literals:
        return None
    alternatives = [literal for literal in literals if literal]
    return lambda fqn: any(literal in fqn for literal in alternatives)


@dataclass(frozen=True)
class _LiveAsk:
    """One rule to evaluate live: its compiled predicate, and the entities worth asking about.

    ``targets is None`` means every overlay entity of the batch: the rule's FQN prefilter could
    not narrow it, so it is asked about all of them without a per-rule list — a list checked
    with ``IN`` on every node would cost more than the predicate it guards.
    """

    #: Unique within one read: it names the rule's parameters (``r<index>_…``, ``t<index>``,
    #: ``c<index>``), so any group of asks can share one query.
    index: int
    row: dict[str, Any]
    where: str
    params: dict[str, Any]
    targets: tuple[str, ...] | None


async def _live_rules_many(
    repo: Neo4jRepository,
    project_id: str,
    overlay_entities: Mapping[str, str],
    scopes: list[str],
    caller_user_id: str,
    audiences: Sequence[str],
    *,
    delivered_by_base: Mapping[str, set[str]],
) -> dict[str, list[dict[str, Any]]]:
    """Evaluate the entity-scope rules LIVE on the overlay entities of a batch, keyed by entity.

    The base graph is served by stored ``APPLIES_TO`` edges, and stays that way. An overlay
    cannot be: it is pruned and rebuilt on every recompute, so an edge into it vanishes with the
    node — and an edge from a base-scoped convention into an overlay node leaks the overlay into
    base-scoped reads (ADR-061 §5, B4.1.c). Two mechanisms for one question, and §9 records why it
    is forced.

    ``overlay_entities`` maps each overlay entity of the batch to its path. A rule the FQN
    prefilter narrows (`_literal_prefilter`) is asked only about the entities that pass it and
    whose path the base has not already given it (``delivered_by_base``, keyed by path); a rule
    it cannot narrow is asked about every one — a hit the base already delivered is dropped at
    assembly, by `delivery_key`, like any second road to one rule. What is asked goes to the graph
    `LIVE_RULES_PER_QUERY` rules a query, each rule's predicate from `_build_where`, the
    narrowed rules and the unnarrowed ones in separate queries so a narrowed query seeks only
    its candidates. A query that fails is asked again rule by rule, so one malformed rule costs
    that rule, not the others in its group.

    **What this does NOT do.** It does not narrow a rule whose condition the FQN cannot judge — a
    ``name_match``, or a regex with a ``|`` outside every group (`_literal_prefilter`): such a rule
    is asked about EVERY entity of the batch, and the batch is files times what they contain. It
    asks about each branch file, the modules mapped to it and everything they define in the
    overlay's own layer (``overlay_entities``, built by `_overlay_entities`), so a rule bound live
    to a class or a method of a branch file reaches the file, as the base's stored edges reach a
    base file's contents (ADR-186). Measured 2026-09-30 at ten times big-crm (2 700 paths, 1 420
    rules, every file on the overlay with the profile's contents, real Neo4j,
    ``tests/integration/test_rules_for_many_paths_neo4j.py``): 68.6 s in all, the slowest
    200-path call 10.1 s — against 32.3 s when only the files were asked, which missed every rule
    bound live to a method, and 154 s before `mandatory_literal` read past a group to the literal
    outside it. What still costs: the 140 name rules of that rulebook, asked everywhere.
    """
    overlays = [s for s in scopes if s != project_id]
    if not overlays or not overlay_entities:
        return {}
    rows = await repo.query(
        _ENTITY_SCOPE_DELIVERY_CYPHER,
        pid=project_id,
        uid=caller_user_id,
        audiences=list(audiences),
    )
    everywhere: list[_LiveAsk] = []
    narrowed: list[_LiveAsk] = []
    for row in rows:
        conditions = _parse_binding_conditions(row.get("bc"))
        if not row.get("fqn") or not conditions:
            continue
        index = len(everywhere) + len(narrowed)
        where, params = _build_where(conditions, param_prefix=f"r{index}_")
        if not where:
            continue
        could_match = _literal_prefilter(conditions)
        if could_match is None:
            everywhere.append(
                _LiveAsk(index=index, row=row, where=where, params=params, targets=None),
            )
            continue
        key = delivery_key(row)
        targets = tuple(
            fqn for fqn, path in overlay_entities.items()
            if key not in delivered_by_base.get(path, set()) and could_match(fqn)
        )
        if targets:
            narrowed.append(
                _LiveAsk(index=index, row=row, where=where, params=params, targets=targets),
            )

    by_fqn = {ask.row["fqn"]: ask.row for ask in (*everywhere, *narrowed)}
    hits: dict[str, list[dict[str, Any]]] = {}
    for asks in (everywhere, narrowed):
        for start in range(0, len(asks), LIVE_RULES_PER_QUERY):
            group = asks[start:start + LIVE_RULES_PER_QUERY]
            for found in await _ask_live(repo, group, overlays, overlay_entities):
                rule = by_fqn.get(str(found.get("rule") or ""))
                entity = str(found.get("hit") or "")
                # The selector already carried the body, so there is no second read to get
                # wrong: whatever predicates chose this row also chose its text.
                if rule is not None and entity and rule not in hits.get(entity, []):
                    hits.setdefault(entity, []).append(rule)
    return hits


def _live_query(group: Sequence[_LiveAsk], all_targets: Sequence[str]) -> tuple[str, dict[str, Any]]:
    """One seek of the group's entities, then every rule's predicate on each of them."""
    params: dict[str, Any] = {}
    targets: dict[str, None] = {}
    cases: list[str] = []
    for ask in group:
        index = ask.index
        params.update(ask.params)
        params[f"c{index}"] = ask.row["fqn"]
        if ask.targets is None:
            targets.update(dict.fromkeys(all_targets))
            cases.append(f"CASE WHEN ({ask.where}) THEN $c{index} END")
        else:
            targets.update(dict.fromkeys(ask.targets))
            params[f"t{index}"] = list(ask.targets)
            cases.append(f"CASE WHEN n.fqn IN $t{index} AND ({ask.where}) THEN $c{index} END")
    params["targets"] = list(targets)
    cypher = (
        f"{LIVE_QUERY_HEAD}UNWIND [{', '.join(cases)}] AS rule "
        "WITH n, rule WHERE rule IS NOT NULL RETURN rule, n.fqn AS hit"
    )
    return cypher, params


async def _ask_live(
    repo: Neo4jRepository,
    group: Sequence[_LiveAsk],
    overlays: list[str],
    overlay_entities: Mapping[str, str],
) -> list[dict[str, Any]]:
    """One grouped live query, or — when it fails — its rules one by one."""
    cypher, params = _live_query(group, list(overlay_entities))
    try:
        return await repo.query(cypher, pids=overlays, **params)
    except Exception:
        logger.warning(
            "grouped live evaluation of %d rules failed; asking them one by one", len(group),
            exc_info=True,
        )
    found: list[dict[str, Any]] = []
    for ask in group:
        cypher, params = _live_query([ask], list(overlay_entities))
        try:
            found.extend(await repo.query(cypher, pids=overlays, **params))
        except Exception:
            # One malformed rule must not cost the reader every other rule.
            logger.warning(
                "live binding evaluation failed for %s", ask.row.get("fqn"), exc_info=True,
            )
    return found


async def get_conventions_for_paths(
    repo: Neo4jRepository,
    project_id: str,
    file_paths: Sequence[str],
    caller_user_id: str = "",
    scopes: list[str] | None = None,
    audiences: Sequence[str] = AUTHORING_DELIVERY_AUDIENCES,
    repo_roots: Sequence[str] = (),
) -> dict[str, list[dict[str, Any]]]:
    """The conventions reaching each of *file_paths*, read for the whole batch at once (ADR-169).

    **What this does NOT do.** It does not bound the batch: the caller cuts its paths into
    chunks (`review_service.rules_reader`), because the answer grows with the batch and a
    sender that can see the size is the one that can keep it bounded. And its live evaluation
    still costs one query per entity-scope RULE — work that grows with the rulebook, not with
    the files.

    Per path, the answer is the one `get_conventions_for_path` gives — that function IS this
    one with a single path, so the two roads cannot drift:

    * **entity** — rules bound to the file (or to what it contains) through stored edges, then
      rules evaluated live on the reader's overlay layers;
    * **path** — rules whose globs name the path, whether or not the graph knows the file;
    * **project** — rules that reach every file.

    Each row says which of the three delivered it (``scope``), and a rule reaching a path by two
    roads arrives once, under the first. ``scopes`` are the layers to look for the files in —
    base plus the reader's branch overlays (ADR-061 §9); it defaults to the base alone.

    Why a batch: a review of 270 files read its rules one file at a time for 23 minutes in
    production (2026-09-25). Here the files are resolved by one query, their bound rules by
    one more, each entity-scope rule is evaluated once for the whole batch, and the project and
    path rules are read once — on the stand's big-crm mirror a file cost 1.38 s alone.

    A path is resolved to its file and the file's modules by `file_scope.anchors_for_paths` —
    the resolver every path road shares (ADR-186), so a Java or TypeScript file reaches the same
    rules a Python one does.
    """
    paths = list(dict.fromkeys(file_paths))
    anchors = await anchors_for_paths(repo, paths, scopes or [project_id], repo_roots)
    return await conventions_for_anchored_paths(
        repo, project_id, paths, anchors,
        caller_user_id=caller_user_id, scopes=scopes, audiences=audiences, repo_roots=repo_roots,
    )


async def _overlay_entities(
    repo: Neo4jRepository,
    project_id: str,
    addressing: Mapping[str, Mapping[str, str]],
    scopes: Sequence[str] | None,
) -> dict[str, str]:
    """Each entity a live evaluation asks about on the reader's branch, mapped to its path.

    The files and modules the paths resolved to in an overlay layer, and everything they define
    in that layer (`file_scope.contents_by_start`): a rule bound live to a class or a method of a
    branch file reaches the file, as the base's stored edges reach a base file's contents.
    """
    anchored = {
        fqn: path
        for path, entities in addressing.items()
        for fqn, layer in entities.items()
        if layer != project_id
    }
    if not anchored or not scopes:
        return anchored
    entities = dict(anchored)
    for start, contained in (await contents_by_start(repo, list(anchored), scopes)).items():
        for fqn in contained:
            entities.setdefault(fqn, anchored.get(start, ""))
    return entities


async def conventions_for_anchored_paths(
    repo: Neo4jRepository,
    project_id: str,
    paths: Sequence[str],
    anchors: Mapping[str, Sequence[FileAnchor]],
    *,
    caller_user_id: str = "",
    scopes: list[str] | None = None,
    audiences: Sequence[str] = AUTHORING_DELIVERY_AUDIENCES,
    repo_roots: Sequence[str] = (),
    project_rules: bool = True,
) -> dict[str, list[dict[str, Any]]]:
    """`get_conventions_for_paths` for paths already resolved to their files (``anchors``).

    The one implementation of "which rules reach this path": the batch road resolves and calls
    it, and so does `context.get_context_for_path`, which resolves once for its knowledge and its
    problems as well. ``project_rules=False`` leaves out the rules that reach every file — the
    hook's road does not deliver them, the prompt hook does.
    """
    layers = scopes or [project_id]
    audience_list = list(audiences)

    # A file several layers hold keeps the LAST of them: anchors come in `layers` order, which is
    # `visibility.read_layers` order — base first, the reader's own branch last, later layers
    # overriding earlier ones. So the copy the reader's branch sees is evaluated live, and the
    # stored edges of every layer's copy are read below regardless.
    addressing: dict[str, dict[str, str]] = {
        path: {fqn: anchor.layer for anchor in anchors.get(path, ()) for fqn in anchor.fqns}
        for path in paths
    }
    entity_fqns = sorted({fqn for fqns in addressing.values() for fqn in fqns})
    bound = await _bound_rules_many(
        repo, project_id, entity_fqns, layers, caller_user_id, audience_list,
    )
    delivered_by_base: dict[str, set[str]] = {
        path: {delivery_key(r) for fqn in addressing.get(path, {}) for r in bound.get(fqn, [])}
        for path in paths
    }
    overlay_entities = await _overlay_entities(repo, project_id, addressing, scopes)
    live = (
        await _live_rules_many(
            repo, project_id, overlay_entities, scopes, caller_user_id, audience_list,
            delivered_by_base=delivered_by_base,
        )
        if scopes else {}
    )
    live_by_path: dict[str, list[dict[str, Any]]] = {}
    for fqn, rules in live.items():
        live_by_path.setdefault(overlay_entities.get(fqn, ""), []).extend(rules)
    # A path rule reads BOTH spellings of the file: the project's (`place_paths`) and the caller's.
    # The project's spelling carries the repository segment, which only the roots strip, so when
    # state-service cannot list them the caller's spelling from the repository root is the one a
    # glob still reads. Both name the same file; the rules are read once.
    places = place_paths(paths, anchors)
    by_place = await path_scoped_conventions_many(
        repo, project_id, glob_spellings(places, paths), caller_user_id,
        audience_list, repo_roots,
    )
    project_rows = (
        await repo.query(
            PROJECT_CONVENTIONS_CYPHER, pid=project_id, uid=caller_user_id, audiences=audience_list,
        )
        if project_rules else []
    )

    answer: dict[str, list[dict[str, Any]]] = {}
    for path in paths:
        delivered: list[dict[str, Any]] = []
        seen: set[str] = set()
        for fqn in addressing.get(path, {}):
            _collect_unique(bound.get(fqn, []), seen, delivered)
        _collect_unique(live_by_path.get(path, []), seen, delivered)
        _tag_scope(delivered, 0, "entity")
        boundary = len(delivered)
        _collect_unique(by_place.get(places.get(path, path), []), seen, delivered)
        _collect_unique(by_place.get(path, []), seen, delivered)
        _tag_scope(delivered, boundary, "path")
        boundary = len(delivered)
        _collect_unique(project_rows, seen, delivered)
        _tag_scope(delivered, boundary, "project")
        answer[path] = delivered
    return answer


def pack_rules_by_path(per_path: Mapping[str, Sequence[Mapping[str, Any]]]) -> dict[str, Any]:
    """The batch answer as it travels: every distinct rule ONCE, and per path the rules reaching it.

    ``{"rules": [row, ...], "paths": {path: [[index, scope], ...]}}`` — ``index`` points into
    ``rules``, ``scope`` names the road that delivered the rule to THAT path (the same rule can
    be ``entity`` for one file and ``project`` for none, but a rule reaching two files by two
    roads is one row with two references). A path that nothing reaches maps to ``[]``: the
    answer mentions every path it was asked about, so a path missing from it is a defect the
    reader can name, not an empty rulebook.

    One review shares one rulebook across thousands of files, and a row per (file, rule) grows
    the answer with files × rules; this grows it with files + rules (ADR-169). It is the only
    producer of the shape — `review_service.rules_reader` decodes it, and that reader's tests
    build their payloads through this function rather than by hand.
    """
    rules: list[dict[str, Any]] = []
    index_of: dict[str, int] = {}
    paths: dict[str, list[list[Any]]] = {}
    for path, rows in per_path.items():
        refs: list[list[Any]] = []
        for row in rows:
            key = delivery_key(row)
            if key not in index_of:
                index_of[key] = len(rules)
                rules.append({k: v for k, v in row.items() if k != "scope"})
            refs.append([index_of[key], row.get("scope", "")])
        paths[path] = refs
    return {"rules": rules, "paths": paths}


async def get_conventions_for_path(
    repo: Neo4jRepository,
    project_id: str,
    file_path: str,
    caller_user_id: str = "",
    scopes: list[str] | None = None,
    audiences: Sequence[str] = AUTHORING_DELIVERY_AUDIENCES,
    repo_roots: Sequence[str] = (),
) -> list[dict[str, Any]]:
    """Conventions that reach *file_path*: `get_conventions_for_paths` with one path.

    One implementation for one question (ADR-169). Until then this function had its own, which
    re-read the project's project and path rules once per entity the file resolved to and found
    the file's contents by a regex no index could serve.
    """
    answer = await get_conventions_for_paths(
        repo, project_id, [file_path],
        caller_user_id=caller_user_id, scopes=scopes, audiences=audiences,
        repo_roots=repo_roots,
    )
    return answer.get(file_path, [])


def _tag_scope(rows: list[dict[str, Any]], start: int, scope: str) -> None:
    """Label the rows collected from ``start`` on with the scope that delivered them."""
    for row in rows[start:]:
        row["scope"] = scope


async def path_scoped_conventions(
    repo: Neo4jRepository,
    project_id: str,
    file_path: str,
    caller_user_id: str = "",
    audiences: Sequence[str] = AUTHORING_DELIVERY_AUDIENCES,
    repo_roots: Sequence[str] = (),
) -> list[dict[str, Any]]:
    """Rules whose globs name this path, whether or not the graph knows the file.

    What it does not do: find the repository roots itself. The caller hands them in
    (``graph_service.domain.repo_roots``, state-service's repository names); with none, a
    glob is compared with the caller's spelling of the path exactly, as before ADR-148. Nor
    does it resolve anything: no entity, no layer, no branch.

    With the roots, a glob is read from the repository root whatever spelling the caller
    sent — the stand's ``ai-council/services/…`` and the host hook's ``services/…`` name one
    file (``path_matches_globs``). Until ADR-148 a rule reached only the surfaces that spelled
    the path its author's way, and this project's own path rule carried every glob twice.

    Resolving nothing is the point. `bind_convention` materialises edges against base
    `:Entity` nodes, so a rule bound by conditions cannot reach a file that does not
    exist yet. Measured over 200 commits of this repository, 9.6% of changed files
    silently got no applicable rule for exactly that reason, and 14 of the 21 rules
    involved were MUST (`knowledge/decision/e29b77d4651b4d01a4e4c59d37c8ddb7`). With no
    entity end it also cannot re-open "widen the entity end, never the convention end":
    no layer can smuggle another project's rules in through a shared overlay id shape.

    Every road that answers "which rules reach this path" asks HERE —
    `get_conventions_for_path` and `context.get_context_for_path`. The second once
    collected entity rules only, so a path rule reached the review runner and never the
    Read/Edit hook or `check_conventions_before_editing` (measured 2026-09-23, ADR-140).
    `tests/unit/test_graph_service/test_every_path_road_delivers_path_rules.py` derives
    the roads from the servicer and holds each of them.
    """
    answer = await path_scoped_conventions_many(
        repo, project_id, [file_path], caller_user_id, audiences, repo_roots,
    )
    return answer.get(file_path, [])


async def path_scoped_conventions_many(
    repo: Neo4jRepository,
    project_id: str,
    file_paths: Sequence[str],
    caller_user_id: str = "",
    audiences: Sequence[str] = AUTHORING_DELIVERY_AUDIENCES,
    repo_roots: Sequence[str] = (),
) -> dict[str, list[dict[str, Any]]]:
    """`path_scoped_conventions` for many paths: the project's path rules read ONCE, then matched
    to each path (ADR-169). An empty path is matched to nothing, and a batch of empty paths asks
    nothing at all — there is no place to govern."""
    wanted = [path for path in dict.fromkeys(file_paths) if path]
    if not wanted:
        return {}
    rows = await repo.query(
        PATH_CONVENTIONS_CYPHER,
        pid=project_id,
        uid=caller_user_id,
        audiences=list(audiences),
    )
    parsed = [(row, _parse_json_list(row.get("path_globs"))) for row in rows]
    return {
        path: [row for row, globs in parsed if path_matches_globs(path, globs, repo_roots)]
        for path in wanted
    }


#: Every path of the project's base graph — what a path rule's globs are previewed against. Served
#: by the composite index `idx_file_project_path`. Branch overlays are left out on purpose: the
#: preview answers "what does this rule govern in the project as analysed", not per branch.
PROJECT_FILE_PATHS_CYPHER = (
    "MATCH (f:File) USING INDEX f:File(project_id, path) "
    "WHERE f.project_id = $pid AND f.path IS NOT NULL RETURN f.path AS path"
)

#: How many of the matched paths a preview names. Enough to recognise the place, few enough that a
#: glob matching thousands of files costs its reader five lines.
GLOB_PREVIEW_SAMPLE = 5


async def glob_preview(
    repo: Neo4jRepository,
    project_id: str,
    globs: Sequence[str],
    repo_roots: Sequence[str] = (),
) -> dict[str, Any]:
    """What a path rule's globs name in the analysed project today (ADR-148).

    What it does not do: call zero an error. A path rule exists to reach files that do not exist
    yet, so "matches nothing today" is a fact for the author to read, not a refusal. And it does not
    look at branch overlays, only the base graph. ``files_known`` is what makes the zero readable:
    ``0 of 3925`` is most likely the spelling, ``0 of 0`` means nothing is analysed to compare with.

    The globs are read exactly as delivery reads them — ``path_matches_globs`` with the same
    repository roots — so the preview cannot promise a match delivery would not make.

    ``unmatched_globs`` names each glob that reaches no known file, because a total hides it: a
    rule of three globs with one misspelt reports a healthy ``matched``. With nothing analysed the
    list is empty — no glob could have matched, so none is called dead.
    """
    rows = await repo.query(PROJECT_FILE_PATHS_CYPHER, pid=project_id)
    paths = [str(row.get("path") or "") for row in rows]
    matched = sorted(path for path in paths if path_matches_globs(path, globs, repo_roots))
    unmatched = [
        glob for glob in globs
        if paths and not any(path_matches_globs(path, [glob], repo_roots) for path in matched)
    ]
    return {
        "matched": len(matched),
        "files_known": len(paths),
        "sample": matched[:GLOB_PREVIEW_SAMPLE],
        "unmatched_globs": unmatched,
    }


# ---------------------------------------------------------------------------
# Draft operations
# ---------------------------------------------------------------------------

_APPROVE_CONVENTION_CYPHER = (
    "MATCH (c:Convention {fqn: $fqn, project_id: $pid}) "
    "WHERE c.is_draft = 'true' "
    "REMOVE c.is_draft, c.draft_owner_id "
    "SET c.updated_at = $now "
    "RETURN c.fqn AS fqn, c.name AS name"
)

_CLEAR_DRAFT_CONVENTIONS_CYPHER = (
    "MATCH (c:Convention {project_id: $pid}) "
    "WHERE c.is_draft = 'true' AND c.draft_owner_id = $uid "
    "WITH c, c.fqn AS fqn "
    "DETACH DELETE c "
    "RETURN fqn"
)


async def approve_convention(
    repo: Neo4jRepository,
    project_id: str,
    fqn: str,
    caller_user_id: str = "",
) -> dict[str, Any]:
    """Approve a draft convention — makes it visible to everyone."""
    # Accept the short fqn every surface prints — see `qualify_fqn`.
    fqn = qualify_fqn(project_id, fqn)
    rows = await repo.query(
        "MATCH (c:Convention {fqn: $fqn, project_id: $pid}) "
        "RETURN c.is_draft AS is_draft, c.draft_owner_id AS draft_owner_id",
        fqn=fqn, pid=project_id,
    )
    if not rows:
        return {"error": "Convention not found", "fqn": fqn, "not_found": True}

    row = rows[0]
    if row.get("is_draft") != "true":
        return {
            "error": "Convention is not a draft — it is already visible to everyone", "fqn": fqn,
            "precondition": "not_a_draft",
        }
    if caller_user_id and row.get("draft_owner_id") != caller_user_id:
        return {"error": "Only the draft owner can approve", "fqn": fqn, "forbidden": True}

    now = datetime.now(UTC).isoformat()
    result = await repo.query(_APPROVE_CONVENTION_CYPHER, fqn=fqn, pid=project_id, now=now)
    if not result:
        return {
            "error": "The draft was approved or removed while this call ran — read it again",
            "fqn": fqn, "race": True,
        }

    logger.info("Approved draft convention: %s", fqn)
    return {"fqn": fqn, "approved": True, "name": result[0].get("name", "")}


async def clear_all_draft_conventions(
    repo: Neo4jRepository,
    project_id: str,
    user_id: str,
) -> dict[str, Any]:
    """Delete all draft conventions for a user. Returns deleted FQNs."""
    rows = await repo.query(_CLEAR_DRAFT_CONVENTIONS_CYPHER, pid=project_id, uid=user_id)
    deleted_fqns = [r.get("fqn", "") for r in rows if r.get("fqn")]
    logger.info("Cleared %d draft conventions for user %s", len(deleted_fqns), user_id)
    return {"deleted_fqns": deleted_fqns, "deleted_count": len(deleted_fqns)}
