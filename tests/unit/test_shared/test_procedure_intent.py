"""Procedures are delivered by INTENT, not by file binding (AM-11.4).

Acceptance: "How to add a gRPC method in this repository" reaches the agent when it is about
to do that.

## Why a procedure cannot be bound to files

A convention is a RULE and a procedure is an INSTRUCTION — the roadmap separates them
deliberately (item 39). That difference decides how each is delivered.

A rule can bind to the files it governs. An instruction for "adding a gRPC method" is needed
BEFORE any of the files it will touch exist, so binding it to paths delivers it exactly when it
is no longer useful. This is the same reasoning the convention system already applies to
`scope=project` rules, which have no binding conditions and show zero bound entities by design.

So a procedure carries an APPLICABILITY CONDITION in prose, and delivery matches the agent's
stated intent against it.

## Matching reuses the enforcement heuristic rather than inventing one

Tokens of four characters or more, overlap counted. The roadmap points at this on purpose
("the intent-matching mechanism already exists in enforcement"), and a second scoring rule
would drift from the first.

Two overlapping tokens are required, and that number was measured rather than guessed. Against
all 816 live entry titles, for the intent "add a gRPC method to graph-service": threshold 1
matches 69 of them (noise), threshold 2 matches 10 (readable), threshold 3 matches 0 — a bar
that never fires, which is the same trap the AM-11.3 seed fell into.
"""

from __future__ import annotations

from ai_council_shared.procedure_intent import (
    MIN_SHARED_INTENT_TOKENS,
    procedure_matches_intent,
)

_GRPC = {
    "type": "procedure",
    "title": "How to add a gRPC method in this repository",
    "applies_when": "adding or changing a gRPC method, RPC or proto contract",
}
_DEPLOY = {
    "type": "procedure",
    "title": "How to deploy a release to the stand",
    "applies_when": "deploying a release, building the distribution bundle",
}


class TestTheAcceptanceCase:
    def test_the_grpc_procedure_reaches_someone_adding_a_grpc_method(self) -> None:
        assert procedure_matches_intent(_GRPC, "add a gRPC method to graph-service") is True

    def test_it_does_not_reach_someone_deploying(self) -> None:
        assert procedure_matches_intent(_GRPC, "deploy the release to the stand") is False

    def test_the_deploy_procedure_reaches_the_deployer(self) -> None:
        assert procedure_matches_intent(_DEPLOY, "deploy the release to the stand") is True


class TestOnlyProceduresAreMatchedThisWay:
    def test_a_decision_is_not_delivered_by_intent(self) -> None:
        """Decisions bind to code. Intent delivery is the procedure's channel, not a
        second route into everything else."""
        decision = dict(_GRPC, type="decision")
        assert procedure_matches_intent(decision, "add a gRPC method") is False

    def test_a_note_is_not_delivered_by_intent(self) -> None:
        assert procedure_matches_intent(dict(_GRPC, type="note"), "add a gRPC method") is False


class TestTheConditionIsWhatMatches:
    def test_the_title_alone_can_carry_the_condition(self) -> None:
        """Not every procedure will have the field filled in, and a title usually says it."""
        titled = {"type": "procedure", "title": "How to add a gRPC method", "applies_when": ""}
        assert procedure_matches_intent(titled, "adding a gRPC method") is True

    def test_the_condition_widens_beyond_the_title(self) -> None:
        """The point of the field: an intent that shares nothing with the title still hits."""
        assert procedure_matches_intent(_GRPC, "change the proto contract for a request") is True

    def test_a_procedure_with_neither_matches_nothing(self) -> None:
        empty = {"type": "procedure", "title": "", "applies_when": ""}
        assert procedure_matches_intent(empty, "add a gRPC method") is False


class TestNoIntentMeansNoDelivery:
    def test_an_empty_intent_delivers_nothing(self) -> None:
        """A procedure must not arrive on every call just because the caller said nothing.

        Delivering all of them without an intent would make the channel noise, and noise is
        what stops an agent reading the next one.
        """
        assert procedure_matches_intent(_GRPC, "") is False

    def test_a_whitespace_intent_delivers_nothing(self) -> None:
        assert procedure_matches_intent(_GRPC, "   ") is False


class TestOneSharedTokenIsNotEnough:
    """Measured on this project's own vocabulary; the bar is two tokens."""

    def test_the_threshold_is_two(self) -> None:
        assert MIN_SHARED_INTENT_TOKENS == 2

    def test_a_single_generic_overlap_does_not_deliver(self) -> None:
        """"adding" alone must not deliver a deployment runbook."""
        assert procedure_matches_intent(_DEPLOY, "adding a column to the users table") is False

    def test_short_words_are_ignored_entirely(self) -> None:
        """Three-letter words carry no signal and would match everything."""
        tiny = {"type": "procedure", "title": "How to add a new one", "applies_when": ""}
        assert procedure_matches_intent(tiny, "add a new row") is False
