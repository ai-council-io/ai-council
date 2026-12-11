"""A model's finding is addressed in the branch's overlay, and survives the sweep.

Three properties, and each has a mechanism that would quietly break it:

* **the base graph is unreachable** — review writes to the line it reviews and
  nowhere else, and the scope is composed rather than accepted;
* **the node is stamped AUTHORED** — `prune_overlay` removes overlay nodes that
  describe no file in the diff, which is precisely what a judgement looks like;
* **the kind is `model` and it is IN the fingerprint** — an analyzer finding that
  happens to share a rule name is a different finding with a different verdict.

The last two are invisible on a happy path: a finding written without the stamp
reads correctly until the next sweep, and a kind hashed nowhere makes two sources
collide only when they agree on everything else.
"""

from __future__ import annotations

import pytest
from ai_council_shared.finding_identity import SourceKind, finding_fingerprint
from ai_council_shared.overlays import (
    OVERLAY_AUTHORED,
    branch_overlay_id,
    is_overlay_project_id,
)
from ai_council_shared.severity import Severity
from review_service.domain.anchoring import Anchor, Unplaceable
from review_service.domain.authored import (
    SOURCE_KIND,
    AuthoredFinding,
    Authoring,
    author_finding,
)
from review_service.domain.finding import Place
from review_service.domain.reply import RawFinding

PROJECT = "11111111-2222-3333-4444-555555555555"
REPO = "repo-1"
BRANCH = "feat/x"


def _raw(**overrides: object) -> RawFinding:
    fields: dict[str, object] = {
        "file_path": "api/main.py",
        "fragment": "db.execute(sql)",
        "comment": "reaches the database directly",
        "category": "architecture",
        "severity": Severity.HIGH,
    }
    fields.update(overrides)
    return RawFinding(**fields)  # type: ignore[arg-type]


def _author(anchor: Anchor | None = None, **raw_overrides: object) -> Authoring:
    return author_finding(
        project_id=PROJECT, repo_id=REPO, branch=BRANCH,
        rule="convention/no-smart-gateway",
        raw=_raw(**raw_overrides),
        anchor=anchor or Anchor(place=Place(file_path="api/main.py", line=40)),
        speaks_for=("api/main.py",),
    )


# --- the base graph is unreachable ------------------------------------------


def test_the_finding_is_addressed_in_the_branch_overlay() -> None:
    result = _author()

    assert result.finding is not None
    assert result.finding.fqn.startswith(
        branch_overlay_id(PROJECT, REPO, BRANCH) + "::")


def test_no_argument_can_aim_this_at_the_base_graph() -> None:
    """The discriminating property, asserted structurally because the
    interesting failure is a future SIGNATURE change.

    A `scope` parameter would let a caller pass the base project id, and the
    write would land in the shared graph — which review must never touch. The
    scope is composed from project, repository and branch instead, so the base is
    not a value this function accepts.
    """
    import inspect

    params = set(inspect.signature(author_finding).parameters)

    assert "scope" not in params
    assert "project_id" in params
    assert {"repo_id", "branch"} <= params, (
        "without both, the composed scope cannot name one line of development"
    )


def test_the_composed_scope_is_an_overlay_id() -> None:
    """The positive control for the two above: a composer that returned the bare
    project id would satisfy the signature check and still write to the base."""
    result = _author()

    assert result.finding is not None
    scope = result.finding.fqn.split("::finding/")[0]
    assert is_overlay_project_id(scope)


# --- the node must survive the orphan sweep ---------------------------------


def test_the_node_is_stamped_as_authored() -> None:
    """The discriminating input for the stamp, and it cannot be seen at write
    time: `prune_overlay` removes overlay nodes describing no file in the diff,
    which is exactly the shape of a judgement. Without this the finding is
    correct until the next sweep and gone afterwards.
    """
    result = _author()

    assert result.finding is not None
    assert result.finding.properties[OVERLAY_AUTHORED] == "true"


# --- the kind is model, and it is part of the identity ----------------------


def test_the_node_names_its_source_kind() -> None:
    result = _author()

    assert result.finding is not None
    assert result.finding.properties[SOURCE_KIND] == "model"


def test_the_fingerprint_is_the_model_kind_signing_the_quoted_fragment() -> None:
    """Derived from the producer rather than restated.

    Writing the expected digest as a literal would pin today's algorithm and pass
    over a version that signed the wrong evidence.
    """
    expected = finding_fingerprint(
        kind=SourceKind.MODEL,
        rule="convention/no-smart-gateway",
        fragment="db.execute(sql)",
    )
    result = _author()

    assert result.finding is not None
    assert expected.value
    assert result.finding.properties["fingerprint"] == expected.value


def test_a_finding_quoting_different_code_gets_a_different_address() -> None:
    first = _author(fragment="db.execute(sql)")
    second = _author(fragment="cursor.execute(sql)")

    assert first.finding is not None
    assert second.finding is not None
    assert first.finding.fqn != second.finding.fqn


def test_the_same_rule_and_fragment_collapse_to_one_node() -> None:
    """Deliberate, and the opposite of the external scheme's repeat numbering.

    Two analyzer findings on one file are two defects. A model stating the same
    rule about the same fragment twice has said one thing twice, so one node is
    the honest record.
    """
    assert _author().finding == _author().finding


def test_the_fqn_key_is_one_segment() -> None:
    """`graph_service/domain/search.py` splits FQNs on `/` to strip the
    repository segment, so a key carrying a separator changes the shape of the
    FQN for everyone who parses it. The review unit is a FILE PATH and therefore
    cannot be in the address at all.
    """
    result = _author()

    assert result.finding is not None
    key = result.finding.fqn.split("::finding/model/", 1)[1]
    assert "/" not in key


# --- an unplaceable finding is stored WITH its cause ------------------------


def test_an_unplaceable_finding_is_stored_and_names_why() -> None:
    """Block B4's third state, carried to the node.

    Dropping it loses a real finding; storing it without the cause makes "the
    model was probably wrong" and "the model was probably right with no line to
    attach to" read alike.
    """
    result = _author(Anchor(unplaceable=Unplaceable.ONLY_REMOVED))

    assert result.finding is not None
    assert result.finding.places == ()
    assert result.finding.properties["unplaceable"] == "ONLY_REMOVED"


def test_a_placed_finding_carries_no_unplaceable_cause() -> None:
    """The positive control: a node that always carried a cause would satisfy the
    test above and tell every reader the finding could not be placed."""
    result = _author()

    assert result.finding is not None
    assert "unplaceable" not in result.finding.properties
    assert [p.line for p in result.finding.places] == [40]


# --- a finding that cannot be identified is refused -------------------------


def test_a_finding_that_quoted_nothing_is_refused_not_stored() -> None:
    """The discriminating input, and the reason the refusal exists.

    With no fragment there is no content to sign, so no stable address. Storing
    it anyway would create a NEW node on every run — the finding multiplies and
    each copy reads as a fresh judgement, which is worse than not storing it.
    """
    result = _author(fragment="   ")

    assert result.finding is None
    assert "every run" in result.refused_reason
    assert "quoted" in result.refused_reason, (
        "the refusal must name the missing input, or the caller cannot fix it"
    )


def test_a_refusal_is_a_value_the_caller_records_not_an_exception() -> None:
    """Raising would make the whole turn fail over one unidentifiable finding;
    the other findings of that turn are real and must survive."""
    result = _author(fragment="")

    assert isinstance(result, Authoring)
    assert result.refused_reason


def test_an_authoring_assembled_by_hand_is_refused() -> None:
    """The fourth combination — a finding AND a refusal — says two contradictory
    things, and whichever a reader trusts the other is a lie."""
    with pytest.raises(TypeError, match="authored"):
        Authoring(
            finding=AuthoredFinding(fqn="x", properties={}),
            refused_reason="also it failed",
        )


def test_even_an_empty_authoring_is_refused() -> None:
    """The discriminating input for the guard itself: refusing only the
    contradictory pair leaves `Authoring()` passing, which is how the next caller
    learns the type may be built directly."""
    with pytest.raises(TypeError, match="refused"):
        Authoring()
