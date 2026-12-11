"""The delivery road can finally be asked the review question — and answer it.

Two fields were measured missing and left open deliberately, on the rule that a
field is added together with the code that reads it:

    audience     `ConventionsForPathRequest` carried none, so the servicer had
                 nothing to pass and delivery ALWAYS answered with the authoring
                 set. Not a refusal — a VALID set, just the wrong one.
    content_hash the five queries that filter `audience` projected no hash; the
                 two that projected one filtered nothing. The intersection was
                 EMPTY, so a review runner had nothing to sign a rule with.

Both halves are asserted from the PRODUCER side here — the Cypher constants and
the resolver — because the reader lives in another service and a test of the
reader alone would be checking its author's belief about this road.

**The discriminating input for the audience half is a caller that ASKS.** With
the default, a producer that reads the parameter and one that ignores it are
byte-identical: that is exactly how the axis's own M4 mutation stayed green on
every test but one.
"""

from __future__ import annotations

import pytest
from graph_service.domain import conventions

#: Every read whose job is to put a rule's TEXT in front of a reader. Derived by
#: the audience gate from the bodies themselves; restated here as the list the
#: hash must reach, because "delivers the rule" and "can sign the rule" have to
#: be the same set or a rule arriving by one road is unsignable while its
#: siblings are fine.
_DELIVERY_QUERIES = (
    "ENTITY_CONVENTIONS_CYPHER",
    "PROJECT_CONVENTIONS_CYPHER",
    "_ENTITY_SCOPE_DELIVERY_CYPHER",
    "_PARENT_CHAIN_CYPHER",
)


def _return_aliases(query: str) -> set[str]:
    """The names a query's RETURN actually binds.

    A substring test is NOT enough here, and finding that out cost a mutation.
    These constants are built by concatenating adjacent string literals, so a
    dropped comma glues two columns into one — `c.category AS categoryc.content_hash
    AS content_hash` — which is broken Cypher and still CONTAINS "content_hash".
    A column carrying two ` AS ` is malformed, so it yields no alias here and the
    assertion goes red where a substring check stayed green.
    """
    tail = query.rsplit("RETURN ", 1)[-1].split(" ORDER BY ")[0]
    aliases: set[str] = set()
    for column in tail.split(","):
        parts = column.split(" AS ")
        if len(parts) == 2:
            aliases.add(parts[1].strip())
    return aliases


def test_the_alias_parser_can_see_a_glued_column() -> None:
    """The positive control for the instrument above.

    Without it, a parser that returned nothing for every input would make every
    assertion below fail loudly — but one that returned the alias regardless of
    the gluing would make them all PASS, which is the direction that matters and
    the one a substring check actually took.
    """
    clean = "MATCH (c) RETURN c.name AS name, c.content_hash AS content_hash"
    glued = "MATCH (c) RETURN c.name AS namec.content_hash AS content_hash"

    assert _return_aliases(clean) == {"name", "content_hash"}
    assert "content_hash" not in _return_aliases(glued)
    assert "content_hash" in glued, (
        "the glued form still contains the word — which is exactly why the "
        "substring check this replaces could not see it"
    )


@pytest.mark.parametrize("name", _DELIVERY_QUERIES)
def test_a_delivering_read_projects_the_text_it_delivers(name: str) -> None:
    """The intersection that used to be empty.

    A rule's identity is its address AND its text. A delivery road that hands
    over the text without the hash lets two versions of one rule sign
    identically — the stored verdict is reused and the unit reads as covered
    against a rule that no longer says what it said.
    """
    query = getattr(conventions, name)

    assert "content_hash" in _return_aliases(query), (
        f"{name} binds no `content_hash` column; a caller assembling a review "
        f"rule set from this road cannot express the rule. If the word appears "
        f"in the query but not as an alias, a comma is missing and the column "
        f"is glued to its neighbour"
    )
    assert "$audiences" in query, (
        f"{name} would deliver a review rule into an authoring turn"
    )


def test_the_two_halves_are_the_same_set() -> None:
    """The measurement that made this work necessary, as an assertion.

    Before 2026-09-01: five queries filtered `audience`, three projected
    `content_hash`, and no query did both. A gate on either half alone stays
    green while the pair is unusable, so the property is the INTERSECTION.
    """
    bodies = {
        name: value for name, value in vars(conventions).items()
        if isinstance(value, str) and "c.description AS description" in value
    }
    assert bodies, "no delivery bodies found — the walk is measuring nothing"

    filters = {n for n, q in bodies.items() if "$audiences" in q}
    signs = {n for n, q in bodies.items() if "content_hash" in _return_aliases(q)}

    assert filters, "no body filters by audience; the gate is vacuous"
    assert filters <= signs, (
        f"these bodies deliver a rule to a review reader and give it nothing to "
        f"sign with: {sorted(filters - signs)}"
    )


def test_the_row_summary_carries_the_hash_to_the_caller() -> None:
    """The single hand-written dict every delivered row passes through.

    Projecting the hash in Cypher and dropping it here would lose it with no
    error and no failing query — the field-loss shape, at the one hop where it
    is a plain `dict.get`.
    """
    row = {
        "fqn": "p::convention/x", "name": "x", "description": "body",
        "severity": "must", "category": "architecture",
        "author_ids": "[]", "content_hash": "abc123",
    }

    summary = conventions._row_to_summary(row)

    assert summary["content_hash"] == "abc123"


def test_a_rule_with_no_stored_hash_arrives_empty_rather_than_invented() -> None:
    """Two real populations carry no hash — nodes the startup backfill has not
    reached, and conventions imported from an older installation. An empty string
    is what `RuleIdentity` refuses by name; a manufactured one would be an
    identity nobody can check."""
    summary = conventions._row_to_summary({"fqn": "p::convention/x", "name": "x"})

    assert summary["content_hash"] == ""


# --- who is asking is not what a rule says -----------------------------------


def test_an_absent_reader_role_means_authoring() -> None:
    """Every caller predating this field is an authoring reader, so the default
    preserves their behaviour to the letter."""
    assert conventions.delivery_audiences_for_reader("") == (
        conventions.AUTHORING_DELIVERY_AUDIENCES
    )
    assert conventions.delivery_audiences_for_reader(None) == (
        conventions.AUTHORING_DELIVERY_AUDIENCES
    )


def test_a_review_reader_gets_the_review_set() -> None:
    """And the review set INCLUDES the authoring one.

    This assertion was the opposite until 2026-09-10, on the reasoning that an
    authoring-only rule would otherwise be signed into a review unit's
    fingerprint. That reads the fingerprint backwards: it exists to say WHICH
    rules a verdict was reached against, so a rule the reviewer actually checks
    The cost is real and it is NOT one-off, which the first version of this note
    got wrong. Widening the set changes how OFTEN the cache invalidates, not just
    once:

        before  the review set was EMPTY, so editing any rule moved no
                fingerprint at all — there was nothing in the signature
        after   editing any of the 58 rules that reach a unit moves that unit's
                fingerprint, and the next run re-reviews it

    So the rulebook and the review cache are now coupled, and this rulebook is
    edited often. That is the mechanism working — a verdict reached against an
    older rule IS stale — but it is a standing cost, not a migration.

    What the old shape cost instead: a reviewer whose whole rulebook was the
    empty set. Measured that day, 78 live conventions here and every one
    `authoring`.
    """
    audiences = conventions.delivery_audiences_for_reader("review")

    assert audiences == conventions.REVIEW_DELIVERY_AUDIENCES
    assert conventions.AUDIENCE_AUTHORING in audiences, (
        "a reviewer checks whether the writer followed the writer's rules; "
        "without them it checks nothing"
    )
    assert conventions.AUDIENCE_REVIEW in audiences, (
        "the reviewer-only half is what the axis is FOR — a set that lost it "
        "would be the authoring set under another name"
    )
    assert conventions.AUDIENCE_BOTH in audiences, (
        "a rule addressed to everyone must still reach the reviewer"
    )


def test_both_is_refused_as_a_reader_role_and_the_refusal_says_why() -> None:
    """The load-bearing refusal, and the reason the resolver exists at all.

    `both` is a valid thing for a RULE to say and a meaningless thing for a
    READER to be. A caller reusing `normalise_audience` — which accepts it — and
    forming the obvious `(value, AUDIENCE_BOTH)` would get `("both", "both")`:
    rules marked `both` and NOTHING addressed to either side. Wrong, plausible,
    and silent.
    """
    with pytest.raises(ValueError, match="not who a reader is"):
        conventions.delivery_audiences_for_reader(conventions.AUDIENCE_BOTH)

    # The control: the same value IS acceptable on a rule, so the refusal is
    # about the question being asked and not about the vocabulary.
    assert conventions.normalise_audience(conventions.AUDIENCE_BOTH) == "both"


def test_an_unknown_role_is_refused_rather_than_coerced() -> None:
    """Coercing to authoring would be invisible in both directions: a review
    runner would score its units against the authoring rulebook, and its
    fingerprints would look perfectly healthy while signing the wrong set."""
    with pytest.raises(ValueError, match="reader_audience must be one of"):
        conventions.delivery_audiences_for_reader("reviewer")
