"""The seam where a model's judgement becomes a row in the unified problem feed.

`knowledge/decision/91c55d5bffef4c7696438401579b55c6` measured this seam open on
one side: `author_finding` had no production caller, so no `:Finding` with
`source_kind = 'model'` could exist. That half closed — `domain/run.py` composes
the findings it authors into the run's nodes, and the graph holds three of them.

The other side stayed open, and the failure was quieter than an absent writer:
the reader ran, matched nothing, and said nothing. Measured 2026-09-10 on the
overlay of `feat/planted-defects`, with the control that decides whether the
emptiness belongs to the predicate or to the scope:

    candidate :Finding nodes under that scope        3   <- CONTROL
    rows through coalesce(smell_type, rule_id)       0
    rows through coalesce(smell_type, rule_id, rule) 3, in 2 kinds

The design entry for the feed (`knowledge/decision/cd51db08…`) puts it plainly:
"source is metadata, never a separating dimension". A producer whose vocabulary
the query does not speak is separated by the query — and the separation reads as
a clean project.

**What this gate does NOT do**, stated here because this is where it is read:

* It is STRUCTURAL. It shows the query ASKS for the model's property names; it
  cannot show Neo4j answers. The behavioural half needs a live database with an
  authored finding in it, and the measurement above is that half, taken once,
  by hand. A reader who needs it again re-runs the probe in this docstring.
* It says nothing about whether the row REACHES a person. The gateway route is a
  JSON passthrough and the UI renders what arrives; that hop is governed by
  `a-field-the-producer-returns-must-be-declared-at-every-hop-to-the-reader`
  and has its own gates.
"""

from __future__ import annotations

import re

import pytest
from graph_service.domain import quality
from review_service.domain.anchoring import Anchor
from review_service.domain.authored import author_finding
from review_service.domain.excerpt import Excerpt, ExcerptLine
from review_service.domain.finding import Place, Severity, Unplaceable
from review_service.domain.reply import RawFinding

#: The three queries that make up the unified feed. Named together because a
#: vocabulary arm added to one and not the others is the worse failure: the
#: kinds list offers a kind whose problems come back empty, and the reader
#: concludes the kind is clean rather than that the query is deaf.
_FEED_QUERIES = {
    "GET_PROBLEM_KINDS_CYPHER": quality.GET_PROBLEM_KINDS_CYPHER,
    "GET_PROBLEMS_BY_KIND_CYPHER": quality.GET_PROBLEMS_BY_KIND_CYPHER,
    "GET_RISKIEST_PROBLEMS_CYPHER": quality.GET_RISKIEST_PROBLEMS_CYPHER,
}

#: The query behind the Quality screen's Issues list (`GET /findings`). It is not
#: one of the three above — it lists rows instead of grouping kinds, and names its
#: node `f` — so the per-query assertions below do not apply to it. It IS part of
#: the feed a person reads, and since ADR-162 it carries review findings whenever a
#: branch is named, so a property it reads counts as read. Until then this gate did
#: not look at it at all: a title projected here alone would have left it green.
_LIST_QUERIES = {
    "GET_FINDINGS_CYPHER": quality.GET_FINDINGS_CYPHER,
}

#: Properties a model finding carries that the feed deliberately does NOT read,
#: each with the reason. This is the classification half of
#: `Correctness must not depend on a hand-maintained registry`: the POPULATION is
#: derived by executing the producer, so a new property cannot slip through — it
#: arrives unclassified and fails by name. What a reader maintains is the
#: judgement about each one, which is the part that genuinely needs a human.
_NOT_FOR_THE_FEED = {
    # `fingerprint` left this list with ADR-162: every feed query now reads it, to
    # leave out a finding a person marked "not an issue" on its change — the mark is
    # keyed by the line and this hash.
    "overlay_authored": (
        "a stamp for `prune_overlay`'s orphan pass, saying this node is not "
        "derived from a file. It is a message to the sweep, not to a person."
    ),
    "unplaceable": (
        "the reason anchoring found no line. It qualifies a place the feed "
        "already renders as absent; surfacing it belongs to the review screen, "
        "where the four causes mean different things to a reviewer."
    ),
    "suggestion": (
        "the model's proposed fix. The feed is a ranked list of problems, not a "
        "patch view — `judgement` is what a row shows."
    ),
    "reasoning": (
        "why the model said it. Same reason as `suggestion`: it belongs to the "
        "finding's own surface, not to a one-line row."
    ),
    "violates_fqn": (
        "the project rule the finding breaks (defect b23c7fb8), resolved against the rules its "
        "call was given. Rendered on the review screen's finding, where the screen promises "
        "'checked against your project's rules'; the feed's row names the problem by its title."
    ),
    "violates_name": (
        "that rule's name, beside `violates_fqn` and for the same surface."
    ),
    "review_units": (
        "the units whose verdict raised the finding — bookkeeping for retiring it "
        "when a new verdict on them says something else. A person acts on the "
        "place, which `file_path` already carries."
    ),
    "excerpt": (
        "the code the finding was placed on, encoded for the review screen "
        "(ADR-160). A one-line row in a ranked list has no room for a code block, "
        "and the feed already carries the place."
    ),
}


#: The three shapes a model finding actually takes, by what anchoring returned.
#: `file_only` is not a curiosity: an architectural judgement is about a module
#: rather than a line, and 650 such findings already live in this graph.
_SHAPES = ("placed", "file_only", "unplaceable")


def _authored_properties(*, shape: str) -> dict[str, str]:
    """Run the REAL composer and read its output.

    Derived, never restated: a list of property names typed here would be typed
    by whoever forgot one, so it would forget the same one.

    THREE shapes are sampled, not one, because a model finding grows different
    properties in each and a gate that runs one shape proves one shape. The
    third was not planned — the first version of this file classified
    `unplaceable` while sampling only placed findings, so the property was never
    in the population and the classification described nothing. The gate said
    so by name; that is the whole reason the stale-classification half exists.
    """
    raw = RawFinding(
        file_path="services/api-gateway/src/api_gateway/routes/quality.py",
        fragment="except Exception:\n    return {}",
        comment="this swallows the cause before degrading",
        category="error-handling",
        severity=Severity.HIGH,
        suggestion="log with exc_info=True first",
        reasoning="the operator cannot open your container logs",
        title="Failure swallowed before degrading",
    )
    anchors = {
        # With the code it was placed on, as `anchor_fragment` hands every placed
        # finding over (ADR-160) — a probe without it never emits `excerpt`, and
        # the gate would classify a population that lacks the property.
        "placed": Anchor(
            place=Place(file_path=raw.file_path, line=42),
            excerpt=Excerpt(
                start_line=42,
                lines=(
                    ExcerptLine(text="except Exception:", added=True),
                    ExcerptLine(text="    return {}", added=True),
                ),
                focus_first=42,
                focus_last=43,
            ),
        ),
        "file_only": Anchor(place=Place(file_path=raw.file_path)),
        "unplaceable": Anchor(unplaceable=Unplaceable.NOT_IN_DIFF),
    }
    anchor = anchors[shape]
    authoring = author_finding(
        project_id="p", repo_id="r", branch="feat/x",
        rule="log-the-cause-before-degrading", raw=raw, anchor=anchor,
        speaks_for=(raw.file_path,),
    )
    assert authoring.finding is not None, (
        "the composer refused this finding, so there are no properties to "
        f"classify and every assertion below would pass vacuously: "
        f"{authoring.refused_reason}"
    )
    return authoring.finding.properties


def test_the_producer_emits_something_at_all() -> None:
    """The control, without which every classification below is over nothing."""
    props = _authored_properties(shape="placed")
    assert props, "author_finding returned no properties; fix the probe first"
    assert props["source_kind"] == "model"
    assert props["file_path"], (
        "a PLACED finding reached the graph with no file. The place is what "
        "`prune_overlay`'s by-path pass matches on and what the hotspot list "
        "ranks by, so dropping it here makes the finding invisible to both."
    )
    assert props["line"] == "42", (
        "the line is missing or is not a string. `BatchUpsert` carries "
        "`map<string, string>`, so a non-string cannot survive the wire — if "
        "this is now an int, the transport changed and the comment at the "
        "writer is stale."
    )


def test_every_property_the_writer_emits_is_read_or_classified() -> None:
    """The whole gate, and it fails BY NAME on a property nobody decided about.

    The population comes from executing the composer, so the next author cannot
    add a property that this file silently ignores: it arrives unclassified and
    the failure names it.
    """
    emitted: set[str] = set()
    for shape in _SHAPES:
        emitted |= set(_authored_properties(shape=shape))

    every_query = " ".join([*_FEED_QUERIES.values(), *_LIST_QUERIES.values()])
    unread = {
        name for name in emitted
        if not re.search(rf"\b[nf]\.{re.escape(name)}\b", every_query)
    }

    unclassified = unread - set(_NOT_FOR_THE_FEED)
    assert not unclassified, (
        f"a model finding carries {sorted(unclassified)}, which no feed query "
        f"reads and no entry in `_NOT_FOR_THE_FEED` explains. Either add the "
        f"property to the queries' coalesce chains, or classify it here with "
        f"the reason it must not cross — an undocumented omission is "
        f"indistinguishable from an oversight, and the next reader either "
        f"'fixes' it or copies it."
    )

    stale = set(_NOT_FOR_THE_FEED) - unread
    assert not stale, (
        f"{sorted(stale)} are classified as 'not for the feed' and the queries "
        f"now read them by name. A classification that no longer describes the "
        f"code is worse than none: it tells the next reader the opposite of "
        f"what the query does."
    )


@pytest.mark.parametrize("name", sorted(_FEED_QUERIES))
def test_the_kind_axis_admits_a_model_rule(name: str) -> None:
    """`kind` is what every one of the three queries groups and filters by.

    Without `n.rule` in the chain a model finding computes a NULL kind: the
    kinds list drops it on `WHERE kind IS NOT NULL`, the by-kind list can never
    match it, and the hotspot list collects a kind of null beside a real
    message. Three different shapes of the same silence.
    """
    query = _FEED_QUERIES[name]
    assert re.search(r"coalesce\(n\.smell_type, n\.rule_id, n\.rule\)", query), (
        f"{name} derives `kind` without `n.rule`, so a model's judgement has no "
        f"kind and falls out of this query. Measured live: the same predicate "
        f"returned 0 rows over a scope holding 3 such findings."
    )


def test_the_source_is_not_laundered_into_the_analyzers_name() -> None:
    """The arm that keeps the feed HONEST, not merely complete.

    This one is not about visibility. `coalesce(n.source, 'ai-council')` gives a
    model's sentence the analyzer's name — the feed would show the judgement AND
    attribute it to the wrong producer, which is worse than hiding it, because a
    reader has no way to tell.

    The ORDER is asserted too: `n.source` must stay first, or an external
    finding that ever gained a `source_kind` would start reporting that instead
    of the vendor it actually came from.
    """
    for name, query in _FEED_QUERIES.items():
        assert re.search(r"coalesce\(n\.source, n\.source_kind, 'ai-council'\)", query), (
            f"{name} reports a producer without consulting `source_kind`. A "
            f"model finding carries no `source`, so it is filed under "
            f"'ai-council' — the analyzer credited with a sentence a model "
            f"wrote."
        )


def test_the_row_carries_text_a_person_can_read() -> None:
    """A kind and a severity with nothing to read is a blank line, not a row.

    Only the two queries that return a MESSAGE are asserted. The kinds list
    aggregates and carries no message by construction, so requiring one there
    would be a gate over a column that does not exist.
    """
    for name in ("GET_PROBLEMS_BY_KIND_CYPHER", "GET_RISKIEST_PROBLEMS_CYPHER"):
        query = _FEED_QUERIES[name]
        assert re.search(
            r"coalesce\(n\.message, n\.description, n\.judgement\)", query,
        ), (
            f"{name} builds its message without `n.judgement`, which is where a "
            f"model finding keeps its text. The row would arrive with a kind, a "
            f"severity and nothing to read."
        )


def test_the_hotspot_list_still_refuses_a_placeless_finding() -> None:
    """The control in the other direction — and it must NOT gain an arm.

    Every assertion above widens a query. This one pins where widening stops:
    the hotspot list ranks FILES, so a judgement about the change as a whole
    ("this MR does two unrelated things") has no file to belong to and is
    legitimately absent. Without this test the obvious next edit is to relax the
    predicate for symmetry, and a placeless finding would then be grouped under
    a null file.
    """
    query = _FEED_QUERIES["GET_RISKIEST_PROBLEMS_CYPHER"]
    assert "n.file_path IS NOT NULL" in query, (
        "the hotspot list no longer requires a place. It groups by "
        "`n.file_path`, so findings without one collapse into a single null "
        "hotspot that names no file and cannot be opened."
    )


def test_naming_a_branch_never_costs_the_base_half() -> None:
    """The control my own three could not be, and it caught a real break.

    The first live verification read a project with NO analyzer findings, so
    every "base -> 0" was expected and could not go red on the axis the merge
    exists for: break the base half and those zeros look identical. The peer
    session `ai-council-2d` named the discriminating input — a project whose base
    is NOT empty — and it went red immediately:

        ai_council, no branch     127 kinds over 3 276 problems
        ai_council, branch named    0 kinds          <- the whole feed, gone

    Cause: a branch with no repository reached `branch_overlay_key`, which
    refuses half an address, and the `ValueError` took the request with it. The
    reader saw an empty feed under a 200 — a failure dressed as "clean".

    This asserts the SHAPE that makes it impossible: the scope list is built
    base-first and the base survives whatever the branch resolves to. Structural,
    and it says so — the behavioural half is the live probe above.
    """
    from graph_service.domain.quality import _scopes

    base = "p"
    overlay = "p::overlay/branch/r/feat-x"

    assert _scopes(base, None) == [base], (
        "with no branch the scope must be the base alone — byte-identical to "
        "what every caller got before the parameter existed"
    )
    assert _scopes(base, [base, overlay]) == [base, overlay]
    assert _scopes(base, [overlay]) == [base, overlay], (
        "a caller passing only an overlay must still get the base: without it a "
        "branch read answers about the branch alone while calling itself unified"
    )
    assert _scopes(base, [base]) == [base], (
        "a branch the graph has never seen resolves to no overlay, and the "
        "honest answer is the base — reported, not refused, and not duplicated"
    )


def test_the_answer_says_which_lines_it_actually_read() -> None:
    """Two states end in rows that all read `origin: base`, and they differ.

        the branch is known, its overlay holds nothing  -> nothing differs there
        the branch is unknown, the base came back        -> nobody looked

    `origin` cannot separate them — it describes a ROW, and in the second state
    there are no branch rows to describe. So the envelope carries the scopes that
    were consulted, and it travels WITH the rows: a message the render never
    prints is a third state collapsed into the first, which is the defect
    `origin` closes one level up. Raised by `ai-council-2d`, whose question was
    not "is it reported" but WHERE.
    """
    from graph_service.domain.quality import _branch_note

    base = "p"
    overlay = "p::overlay/branch/r/feat-x"

    unscoped = _branch_note(base, None)
    assert unscoped == {"branch_scopes": [], "branch_scoped": False, "branch_status": "base"}

    unknown_branch = _branch_note(base, [base])
    assert unknown_branch == {"branch_scopes": [], "branch_scoped": False, "branch_status": "unresolved"}, (
        "a branch the graph has never seen resolves to no overlay, and the "
        "answer must say so rather than look like a branch that was read and "
        "found empty"
    )

    read_one = _branch_note(base, [base, overlay])
    assert read_one == {"branch_scopes": [overlay], "branch_scoped": True, "branch_status": "overlay"}

    # A branch named without a repository binds to EVERY repository carrying it,
    # so the plural is the normal case on a multi-repo project, not an edge one.
    other = "p::overlay/branch/r2/feat-x"
    read_two = _branch_note(base, [base, overlay, other])
    assert read_two["branch_scopes"] == [overlay, other]


def test_a_row_says_which_line_it_came_from_not_merely_that_it_was_a_branch() -> None:
    """`origin` alone folds two repositories' branches into one population.

    Two repositories of one project routinely both call a branch `main`
    (ADR-046), and a branch named with no repository binds to every one of them.
    Without the scope on the row, those arrive as one `branch` population under
    one word — the very collapse `origin` exists to prevent, one level down.

    The scope is carried VERBATIM rather than parsed back into a repository id:
    an overlay key is not a path, and the project has already paid for reading
    one of its segments as another.
    """
    for name, query in _FEED_QUERIES.items():
        assert re.search(r"\bn\.project_id AS origin_scope\b", query) or re.search(
            r"origin_scope: n\.project_id", query,
        ), (
            f"{name} reports `origin` without the scope it came from, so two "
            f"repositories' branches of one name are indistinguishable in it"
        )


@pytest.mark.parametrize(
    "scopes",
    [None, [], ["p"], ["p", "p::overlay/branch/r/x"], ["p::overlay/branch/r/x"],
     ["p", "p::overlay/branch/r/x", "p::overlay/branch/r2/x"]],
)
def test_the_two_branch_fields_cannot_disagree(scopes: list[str] | None) -> None:
    """`branch_scoped` is DERIVED, not computed a second time — and that IS the claim.

    Two fields answering one question is the shape the tri-state rule forbids:
    "two rules for one question drift, and the drift is invisible — both look
    right in isolation." Writing "it is derived" in a comment is not the same as
    it being underivable any other way, and the peer session `ai-council-2d`
    pointed out that neither existing mutation asserts the two AGREE: one hits
    the scope filter, the other the row column.

    So this is that mutation's target. Desynchronising them requires computing
    `branch_scoped` independently, and the moment somebody does, this goes red on
    the first input where the two answers differ.

    **Which is NOT most of them, and that is why the list is six.** A second
    computation over `scopes` agrees with the derived one on three of the six —
    anything carrying an overlay answers True either way. The discriminating
    inputs are the ones where `scopes` is non-empty and holds NO overlay:
    `["p"]` above all, which reads as the most boring row in the list and is the
    first a future author would cut for speed. Cutting it makes the mutation pass
    green over a defect already sitting in the code.
    """
    from graph_service.domain.quality import _branch_note

    note = _branch_note("p", scopes)
    assert note["branch_scoped"] == bool(note["branch_scopes"]), (
        f"over {scopes!r} the envelope says branch_scoped="
        f"{note['branch_scoped']} while branch_scopes={note['branch_scopes']}. "
        f"One of the two is now computed separately, and a reader trusting "
        f"either one alone is being told the opposite of the other."
    )


def test_a_review_finding_is_named_by_its_title_on_every_surface_of_the_feed() -> None:
    """The reviewer's short name reaches each list a person or an agent reads (ADR-162).

    Asserted per query, not over the union: the general test above would pass with
    the title read by ONE query, and a list that shows the judgement paragraph where
    its neighbours show a name is exactly the gap this closes.
    """
    for name, query in {**_FEED_QUERIES, **_LIST_QUERIES}.items():
        if name == "GET_PROBLEM_KINDS_CYPHER":
            continue  # aggregates kinds; it lists no finding to name
        assert re.search(r"\b[nf]\.title\b", query), (
            f"{name} does not read the title a model finding carries, so its rows "
            f"name a review finding by a paragraph of judgement instead."
        )
