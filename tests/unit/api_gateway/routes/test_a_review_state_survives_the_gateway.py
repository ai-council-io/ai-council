"""The last hop of the read side: does the answer still say what it said?

`response_model` is a FILTER. A key it does not declare is dropped with no error,
no warning and no failing test — this gateway has already lost `deleted_at`,
`deleted`, `branches` and `has_more` that way, and `branches` died three separate
times across four services. On THIS surface the loss inverts a meaning rather
than hiding a number: the three answers are

    coverage present, reason ""      a run happened; empty findings means clean
    coverage absent,  reason ""      nobody has looked
    coverage absent,  reason "..."   we could not tell

so a schema that dropped `unavailable_reason` would report a broken read as an
unreviewed line, and one that manufactured a `coverage` would report it as a
clean review.

**The expectations here are DERIVED from the producer, never enumerated.** The
gate below executes review-service's real `_to_proto` — the function that builds
the response — and reads the key list off what it actually returned. A test that
listed the keys by hand would be written by whoever forgot one, and would forget
the same one. That is why it reaches across a service boundary for a private
function: the alternative is a list nobody's future self maintains.

`grouping` and `placement` do NOT cross this hop, and that omission is checked
rather than trusted: `test_the_two_omitted_objects_carry_nothing_on_this_path`
fails the day the read path starts filling them, which is the day the omission
stops being a decision and becomes a loss.
"""

from __future__ import annotations

import dataclasses
import inspect
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import betterproto
import pytest
from ai_council_proto.ai_council.orchestrator.v1 import ResolveReviewBasesResponse
from ai_council_proto.ai_council.review.v1 import (
    GetReviewStateResponse,
    ReviewActivity,
    ReviewRunHandle,
)
from ai_council_proto.ai_council.state.v1 import ReviewRequest as StoredReviewRequest
from ai_council_proto.ai_council.state.v1 import ReviewRequestClosure
from ai_council_shared.severity import Severity
from api_gateway.main import GLOBAL_DEPENDENCIES
from api_gateway.routes import review as review_module
from api_gateway.routes.review import (
    CoverageSchema,
    FindingSchema,
    ReviewStateResponse,
)
from api_gateway.routes.review import router as review_router
from api_gateway.routes.review_activity import ReviewActivitySchema, ReviewRequestSchema
from betterproto import Casing
from betterproto.casing import snake_case
from fastapi import FastAPI, Request
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from httpx import ASGITransport, AsyncClient
from review_service.domain.dismissal import Dismissal
from review_service.domain.excerpt import Excerpt, ExcerptLine
from review_service.domain.finding import Place, ReviewFinding, Unplaceable
from review_service.domain.reconcile import Coverage, RuleReach
from review_service.domain.state import (
    ReviewState,
    StateAnswer,
    never_reviewed,
    reviewed,
    unavailable,
)
from review_service.run_registry import RunRecord, RunState
from review_service.servicer import _request_view, _running, _to_proto

#: betterproto annotates `to_dict(casing: Casing)` and then makes every member of
#: `Casing` a plain function — so the members never become enum members at all
#: (`list(Casing)` is empty), `Casing.SNAKE` is unreadable to pyright, and the
#: function it IS (`Casing.SNAKE is snake_case` -> True) does not satisfy the
#: annotation. The cast names that inconsistency in one place rather than
#: scattering an ignore over each call, where it would also hide a real mistake.
_SNAKE = cast("Casing", snake_case)

#: What the read path never fills, stated as data so the assertion below can
#: check the claim instead of restating it.
DOCUMENTED_OMISSIONS = ("grouping", "placement")


class _Review:
    """A review-service stub. Answers with a real proto, or raises."""

    def __init__(self, answer: GetReviewStateResponse | Exception) -> None:
        self._answer = answer
        self.requests: list[Any] = []

    async def get_review_state(self, request: Any) -> GetReviewStateResponse:  # noqa: ANN401
        self.requests.append(request)
        if isinstance(self._answer, Exception):
            raise self._answer
        return self._answer


def _app(review: _Review) -> FastAPI:
    """The router under the app-level dependencies production actually applies.

    `GLOBAL_DEPENDENCIES`, never a bare `FastAPI()`: a bare test app once kept 829
    gateway tests green while every WebSocket handshake in production failed, and
    it also lets a test drive requests the edge would have refused. Under the real
    guard a non-UUID `project_id` 404s before the handler, which is why the URLs
    below carry a real one.
    """
    app = FastAPI(dependencies=GLOBAL_DEPENDENCIES)
    pool = MagicMock()
    pool.review = review
    app.state.grpc_pool = pool
    app.include_router(review_router)
    # The RBAC gate moved from the include site ONTO the routes when this router
    # stopped being single-action, so it now runs inside every test app. These
    # tests are about the payload and the status mapping, not about rights — the
    # rights are asserted, unmocked, by the `_gated_app` tests further down, and
    # neutralising the gate HERE keeps the two questions from being answered by
    # one fixture. Keyed on the dependency object rather than the name so a
    # renamed gate fails loudly instead of silently overriding nothing.
    for gate in (review_module._view, review_module._run):  # noqa: SLF001
        app.dependency_overrides[gate.dependency] = lambda: None
    return app


def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://gw",
    )


#: A real UUID, because `enforce_uuid_path_params` runs app-wide and refuses
#: anything else before the handler is reached.
_PROJECT = "11111111-1111-1111-1111-111111111111"
_URL = f"/api/v1/projects/{_PROJECT}/repos/r1/branches/feat/x/review-state"


def _coverage(**overrides: Any) -> Coverage:
    values: dict[str, Any] = {
        "selected": 4, "reused": 1, "checked": 2, "failed": 1, "waived": 0,
        "verdict": "partial", "reasons": {"stopped_early": 1},
        # Set by the branch road since ADR-160: which commit was judged, by whom.
        "reviewed_sha": "675321f0c1", "reviewer_model": "claude-opus-5",
        # And who ANSWERED (ADR-166) — a model other than the signature, so a hop
        # that dropped or defaulted it would arrive as a different value.
        "answered_by": {"qwen3-coder-plus": 2, "claude-opus-5": 1},
        # Where the reviewed change starts and what merged it (ADR-169): non-empty, so
        # a hop that dropped either arrives as "" — a different value.
        "reviewed_from_sha": "b4d45975aa", "merged_in_sha": "4ef529ea77",
        # Why the three units not reused were judged instead (ADR-170) — two reasons with
        # different counts, so a hop that dropped, defaulted or swapped them arrives different.
        "rechecked_because": {
            "a finding it raised was never confirmed by the second pass": 1,
            "no stored result for this file": 2,
        },
    }
    values.update(overrides)
    return Coverage(**values)


def _finding() -> ReviewFinding:
    """A finding as the READ path builds one, four fields included.

    `severity`, `category`, `suggestion` and `reasoning` are set here because
    the read path sets them (2026-09-02) — the fixture stands in for
    review-service's answer and must match what that answer now carries, or the
    gate below measures a producer that no longer exists.
    """
    return ReviewFinding(
        rule="convention/no-smart-gateway",
        judgement="this route holds business logic",
        places=(Place(file_path="api/routes.py", line=42),),
        severity=Severity.HIGH,
        category="layering",
        suggestion="move it into the domain service",
        reasoning="every other route does",
        # Set by the read path since defect b23c7fb8: the project rule the finding breaks.
        violates_fqn="p::convention/no-smart-gateway",
        violates_name="No smart API gateway",
        # Set by the read path since 2026-09-23: the publisher keys its journal
        # by the first and decides whether to ask a person by the second.
        fingerprint="3f2a" * 16,
        second_pass="performed",
        # Set by the read path since ADR-160: the reviewer's name for the problem
        # and the code it was placed on.
        title="Route holds business logic",
        # Line 42 is a CONTEXT line here, so the producer sets `not_on_a_line_because`
        # (ADR-162): a finding on an added line would leave it empty, and an empty
        # field is invisible to this gate.
        excerpt=Excerpt(
            start_line=41,
            lines=(
                ExcerptLine(text="def create(order):", added=True),
                ExcerptLine(text="    total = order.price * order.qty", added=False),
            ),
            focus_first=42,
            focus_last=42,
            omitted=1,
        ),
        # Set by the read path since ADR-162 on a finding a person marked "not an
        # issue": who and when, the snapshot left to the unmatched marks.
        dismissal=Dismissal(
            fingerprint="3f2a" * 16, dismissed_by="user-7",
            dismissed_by_name="dev@example.com", dismissed_at="2026-09-24T10:00:00Z",
        ),
    )


def _finding_with_no_place() -> ReviewFinding:
    """A finding whose quote could not be placed, as the read path builds one since
    ADR-171: the CAUSE is read back, so `unplaceable` moves on the wire and its sentence
    fills `not_on_a_line_because`. Without this input no scenario sets the cause, and the
    gate could not see whether it crosses."""
    return dataclasses.replace(
        _finding(), places=(), excerpt=None, unplaceable=Unplaceable.ONLY_REMOVED,
    )


#: A mark whose finding the review no longer raises (ADR-162) — whole, snapshot
#: included, because that is how the read path builds one.
_UNMATCHED = Dismissal(
    fingerprint="9c1d" * 16, dismissed_by="user-7", dismissed_by_name="dev@example.com",
    dismissed_at="2026-09-23T09:00:00Z", title="Module placed at the repository root",
    category="convention", severity=Severity.MEDIUM, file_path="export_report.py", line=3,
)


def _answers() -> dict[str, StateAnswer]:
    """The three answers, each an input where a wrong schema answers differently."""
    return {
        "reviewed": reviewed(ReviewState(
            coverage=_coverage(), findings=(_finding(),), unmatched_dismissals=(_UNMATCHED,),
        )),
        # A run whose coverage carries a RULE REACH — the state every real run has
        # been in since the field shipped, and the one the other three cannot
        # express. `_emitted` reports the fields the producer MOVED, so a scenario
        # whose `rule_reach` is None leaves the key out of the comparison
        # entirely: the gate then cannot see it dropped at the gateway, however
        # correctly it is written.
        #
        # Measured 2026-09-02: with only the three scenarios below, deleting
        # `rule_reach` from `CoverageSchema` left all 1589 api-gateway tests
        # green. This is the fourth field this hop would have eaten — after
        # `deleted_at`, `deleted`, `branches` and `has_more` — and the gate that
        # exists to stop exactly that was blind to it for want of an input.
        "reviewed_against_no_rules": reviewed(ReviewState(
            coverage=_coverage(
                rule_reach=RuleReach(with_rules=0, without_rules=4, unknown=0),
            ),
            findings=(_finding(),),
        )),
        "reviewed_a_finding_with_no_place": reviewed(ReviewState(
            coverage=_coverage(), findings=(_finding_with_no_place(),),
        )),
        "never_reviewed": never_reviewed(),
        "unavailable": unavailable("the review state could not be read: neo4j", transient=True),
    }


# --- the field-loss gate, derived from the producer ---------------------------


def _emitted(answer: StateAnswer) -> dict[str, Any]:
    """What review-service actually SET for this answer.

    `to_dict` omits proto defaults as well as absent optionals, so what comes
    back is the set of fields the producer moved — not the set the message could
    hold. Snake casing so the keys compare against pydantic's without a second
    translation living here.
    """
    return _to_proto(answer).to_dict(casing=_SNAKE)


def _every_field(answer: StateAnswer) -> dict[str, Any]:
    """Every field the message carries, defaults included.

    The pair `_emitted` / `_every_field` exists because `to_dict()` omits an
    absent optional and a proto3 default IDENTICALLY, and on this message those
    two absences mean opposite things: `selected` missing is a real zero
    ("there was nothing to review"), `rate` missing is "the share cannot be
    computed". A gate reading only the first can never see a field that the read
    path starts emitting at its default — so the difference between the two is
    asserted below rather than assumed empty.
    """
    return _to_proto(answer).to_dict(
        casing=_SNAKE, include_default_values=True,
    )


@pytest.mark.parametrize("name", sorted(_answers()))
def test_every_key_the_producer_sets_is_declared_by_the_schema(name: str) -> None:
    """The gate. Executed against the real builder, over all three answers.

    Scenarios, not just the happy one: this envelope grows keys only in a
    particular state — `unavailable_reason` exists on exactly one of the three,
    and a gate that ran only the reviewed case would prove one shape.
    """
    emitted = _emitted(_answers()[name])

    undeclared = (
        set(emitted)
        - set(ReviewStateResponse.model_fields)
        - set(DOCUMENTED_OMISSIONS)
    )
    assert not undeclared, (
        f"review-service emits {sorted(undeclared)} on the {name!r} answer and "
        f"the gateway schema declares neither — pydantic drops them silently"
    )

    for finding in emitted.get("findings", []):
        missing = set(finding) - set(FindingSchema.model_fields) - WITHHELD_FROM_A_FINDING
        assert not missing, f"a finding's {sorted(missing)} is dropped at the gateway"

    coverage = emitted.get("coverage")
    if coverage is not None:
        missing = set(coverage) - set(CoverageSchema.model_fields)
        assert not missing, f"the coverage's {sorted(missing)} is dropped at the gateway"


def test_every_rule_reach_count_survives_with_its_value() -> None:
    """The gate above compares KEY SETS and stops at `coverage`. Both limits let
    the same field through twice.

    `entity_rules_could_not_bind` was DECLARED on `RuleReachSchema` from the day
    it shipped — with a comment naming exactly the harm of losing it — and never
    ASSIGNED by the constructor. So the key-set gate saw a declared field and
    passed, while the wire carried the schema's `= 0` default: measured live
    2026-09-09, a run that recorded 11 units no entity rule could bind to
    answered `"entity_rules_could_not_bind": 0`.

    A dropped field is absent and noticeable. A DECLARED field left unassigned
    arrives as a measurement, which is worse, and no key-set comparison can tell
    the two apart — so this one compares values, and gives each count a distinct
    one so a constructor wiring the wrong source also fails.

    **This gate stands INSTEAD of the runtime one for this class, not beside
    it.** `response_fidelity` is blind here twice over, and the second reason is
    the one that surprises: (a) it also compares KEYS (`dropped_keys`), and the
    key is present by construction; (b) it can only compare anything when the
    handler returns a `dict`, and `get_review_state` is annotated
    `-> ReviewStateResponse` — measured 2026-09-01, 127 routes wrapped, 60 of
    them returning a model and therefore recording nothing however much traffic
    they carry. Anyone reading "field loss is covered at runtime" and deleting
    this test would remove the only instrument that looks at the VALUE.

    Nor does the usual fix apply. `knowledge/decision/cd30fc8a` concluded that
    when two instruments are blind the same way you change the MOMENT of
    measurement rather than the instrument — true for a DROPPED key, which
    exists only in the producer and so becomes visible later. It does not reach
    an unassigned field: the key is present at every moment, so a later
    measurement removes the blindness about COMPLETENESS and leaves the one
    about VALUE. Seeing that needs the producer's own number in hand, which is
    what this test has and the runtime wrapper never does.

    Both halves were seen red, 2026-09-09, by mutating the real code:
    a fifth counter on the domain dataclass (the derived list went 4 → 5 and the
    hop assertion failed by name), and the original defect itself — deleting the
    constructor's assignment made this answer `0` where the producer said `4`.
    """
    counters = [f.name for f in dataclasses.fields(RuleReach)]
    assert counters, (
        "no counters derived from RuleReach — the inference is reading the wrong "
        "object, and a loop over nothing is green for the same reason a clean "
        "tree is"
    )

    # A DISTINCT value per counter, minted from the derived list rather than
    # written out. A fifth counter added tomorrow gets its own number here, so
    # a constructor that never assigns it compares that number against the
    # schema's `= 0` and fails -- which is precisely how this test's own subject
    # got through the key-set gate.
    reach = RuleReach(**{name: i for i, name in enumerate(counters, start=1)})
    answer = reviewed(ReviewState(coverage=_coverage(rule_reach=reach), findings=()))
    proto_coverage = _to_proto(answer).coverage
    assert proto_coverage is not None, "the proto answer carries no coverage at all"
    proto_reach = proto_coverage.rule_reach

    built = review_module._coverage(proto_coverage)

    # Both halves asserted, and NOT for the type checker's sake: either being
    # None would make every comparison below vacuous, and the test would pass
    # over a wire that carried no counters at all.
    assert proto_reach is not None, "the proto coverage carries no rule_reach"
    assert built is not None
    assert built.rule_reach is not None, "the gateway built a coverage with no rule_reach"

    # The two hops, each derived from the side that OWNS the field list, so a
    # counter added to one and forgotten on the other fails by name.
    assert [f.name for f in dataclasses.fields(proto_reach)] == counters, (
        "the proto message and the domain dataclass disagree about which "
        f"counters exist: proto {[f.name for f in dataclasses.fields(proto_reach)]} "
        f"vs domain {counters}"
    )
    assert set(type(built.rule_reach).model_fields) == set(counters), (
        "the gateway schema declares "
        f"{sorted(type(built.rule_reach).model_fields)} where the producer "
        f"carries {sorted(counters)} -- the enclosing key-set gate stops at "
        "`coverage` and cannot see one level down"
    )

    for field in counters:
        assert getattr(built.rule_reach, field) == getattr(proto_reach, field), (
            f"the gateway answers {field}="
            f"{getattr(built.rule_reach, field)} where review-service said "
            f"{getattr(proto_reach, field)} — a declared field left unassigned "
            "arrives as a measurement, not as an absence"
        )


#: What `_finding_to_proto` never touches — fields with no producer anywhere,
#: which is why they are omitted from the gateway schema rather than forwarded
#: as proto defaults. Asserted, not assumed: the day one of them starts moving,
#: it stops being a documented omission and becomes a loss.
#:
#: It SHRANK on 2026-09-02, and the gate is what noticed. `severity`, `category`,
#: `suggestion` and `reasoning` were on this list because the domain finding had
#: no field for them — the model stated all four and they died between
#: `RawFinding` and `ReviewFinding`. Both roads carry them now, so listing them
#: here would assert that a field the producer sets is never set, and the schema
#: would drop them one hop later in silence.
NEVER_SET_ON_A_FINDING = frozenset({
    "kind", "fingerprint_unusable_reason",
})

#: SET by the read path and deliberately not forwarded — a decision, named here and in the
#: route's docstring. `unplaceable` left `NEVER_SET_ON_A_FINDING` with ADR-171, when the read
#: began to keep a finding's cause: the page reads the sentence composed FROM it
#: (`not_on_a_line_because`), and forwarding the enum too would invite the page to compose
#: its own — how three surfaces came to explain every such finding by a cause it did not have.
WITHHELD_FROM_A_FINDING = frozenset({"unplaceable"})


def test_a_finding_field_the_read_path_starts_setting_would_be_caught() -> None:
    """The other half of the field-loss gate, and the one `to_dict()` cannot see.

    The gate above reads what the producer SET. A field the read path begins to
    emit at its proto default — an empty `severity`, a `kind` left UNSPECIFIED —
    is invisible there and would cross no hop while looking handled. So the
    difference between "every field the message carries" and "the fields this
    answer moved" is pinned: it must be exactly the omissions declared in the
    route's own docstring.

    Taken over EVERY scenario, not one: a field only one shape of finding sets — the cause
    of a finding with no place — is unset on the others, and read off one placed finding it
    would look never set.
    """
    every: set[str] = set()
    ever_set: set[str] = set()
    for answer in _answers().values():
        for finding in _every_field(answer).get("findings", []):
            every |= set(finding)
        for finding in _emitted(answer).get("findings", []):
            ever_set |= set(finding)

    unset = every - ever_set
    assert unset == set(NEVER_SET_ON_A_FINDING), (
        f"the read path's finding fields moved: newly set {sorted(set(NEVER_SET_ON_A_FINDING) - unset)}, "
        f"newly unset {sorted(unset - set(NEVER_SET_ON_A_FINDING))}"
    )
    assert not (set(NEVER_SET_ON_A_FINDING) & set(FindingSchema.model_fields)), (
        "the gateway declares a finding field the read path never sets — it "
        "would render as an empty severity nobody assigned"
    )
    assert ever_set >= WITHHELD_FROM_A_FINDING, (
        "a field withheld by decision must be one the read path SETS — withholding a field "
        "nothing sets is furniture, and the scenario that sets it has gone"
    )
    assert not (WITHHELD_FROM_A_FINDING & set(FindingSchema.model_fields)), (
        "a field is both withheld by decision and declared by the schema — one of the two "
        "is stale"
    )


def test_the_two_omitted_objects_carry_nothing_on_this_path() -> None:
    """The omission is a DECISION only while it costs nothing.

    `graph_reader` leaves grouping and placement `None` because they are per-RUN
    facts and nothing stores them, so the servicer emits zeros with the shares
    absent. Forwarding two counters whose only producer cannot move them would be
    furniture; the day the read path starts filling them, this fails and the keys
    have to cross.
    """
    emitted = _emitted(_answers()["reviewed"])

    for key in DOCUMENTED_OMISSIONS:
        assert emitted.get(key, {}) == {}, (
            f"{key!r} now carries {emitted[key]} — the read path started "
            f"measuring it, so the gateway must stop omitting it"
        )


def _is_enum_field(message: object, name: str) -> bool:
    """Whether a proto field is an enum — read off a DECODED copy, because betterproto
    keeps an assigned enum as a raw int in-process and restores the Enum only on decode."""
    decoded = type(message)().parse(bytes(message))  # type: ignore[call-arg]
    # betterproto's own Enum, which is an int subclass and not a stdlib `enum.Enum`.
    return isinstance(getattr(decoded, name, None), betterproto.Enum)


def _enum_text(value: object) -> str:
    """An enum as this surface spells it: its lowercased name, UNSPECIFIED as empty."""
    text = str(value).lower()
    return "" if text == "unspecified" else text


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["reviewed", "reviewed_against_no_rules"])
async def test_every_value_the_producer_sets_arrives_with_that_value(name: str) -> None:
    """The VALUE half of the field-loss gate, derived rather than picked.

    The key-set gate above passes a field the schema DECLARES and the constructor never
    ASSIGNS: the key is present, carrying the schema's default. That shipped once as a
    measurement of 0 in place of 11 (`entity_rules_could_not_bind`), and the value
    tests that followed were written per field — so the next field (a finding's
    `title`, 2026-09-24) passed them all with its constructor line deleted, seen by a
    mutation, not by a test. Every field the producer SET is compared here, by value,
    against what the route answers: a new field is covered the day it is emitted.

    Enum fields cross as their lowercased name on this surface (`HIGH` -> `high`), so
    they are compared case-blind; every other value must arrive exactly.
    """
    answer = _answers()[name]
    proto = _to_proto(answer)
    every = _every_field(answer)
    emitted = _emitted(answer)
    app = _app(_Review(proto))

    async with _client(app) as client:
        body = (await client.get(_URL)).json()

    compared = 0
    for key in set(emitted["findings"][0]) & set(FindingSchema.model_fields):
        want, have = every["findings"][0][key], body["findings"][0][key]
        if _is_enum_field(proto.findings[0], key):
            want, have = str(want).lower(), str(have).lower()
        elif isinstance(want, dict):
            # A nested message — a finding's "not an issue" mark (ADR-162). Its enum
            # fields cross the way a finding's own do, and an UNSPECIFIED one is the
            # absence this surface spells as the empty string ("ungraded").
            nested = getattr(proto.findings[0], key)
            want = {k: _enum_text(v) if _is_enum_field(nested, k) else v for k, v in want.items()}
            have = {k: _enum_text(v) if _is_enum_field(nested, k) else v for k, v in have.items()}
        assert have == want, f"a finding's {key!r} arrives as {have!r}, not {want!r}"
        compared += 1
    # The marks whose finding the review no longer raises (ADR-162), each whole.
    marks = every.get("unmatched_dismissals") or []
    assert len(body.get("unmatched_dismissals") or []) == len(marks), (
        "the unmatched marks were dropped on the way through the gateway"
    )
    for sent, arrived, message in zip(
        marks, body.get("unmatched_dismissals") or [], proto.unmatched_dismissals,
        strict=True,
    ):
        want = {k: _enum_text(v) if _is_enum_field(message, k) else v for k, v in sent.items()}
        have = {k: _enum_text(v) if _is_enum_field(message, k) else v for k, v in arrived.items()}
        assert have == want, f"an unmatched mark arrives as {have!r}, not {want!r}"
        compared += 1
    for key in set(emitted["coverage"]) & set(CoverageSchema.model_fields):
        assert body["coverage"][key] == every["coverage"][key], (
            f"the coverage's {key!r} arrives as {body['coverage'][key]!r}, "
            f"not {every['coverage'][key]!r}"
        )
        compared += 1
    # The control: a comparison over nothing passes on any mapper.
    assert compared >= 15, f"only {compared} fields were compared — the walk is not reading the producer"


# --- the three answers survive the hop ----------------------------------------


@pytest.mark.asyncio
async def test_a_reviewed_line_arrives_with_its_coverage_and_findings() -> None:
    app = _app(_Review(_to_proto(_answers()["reviewed"])))

    async with _client(app) as client:
        body = (await client.get(_URL)).json()

    assert body["coverage"]["selected"] == 4
    assert body["coverage"]["verdict"] == "partial"
    assert body["coverage"]["reasons"] == {"stopped_early": 1}
    assert body["unavailable_reason"] == ""
    assert body["findings"][0]["places"] == [
        {"file_path": "api/routes.py", "line": 42}]
    assert body["findings"][0]["comment_form"] == "INLINE"


@pytest.mark.asyncio
async def test_what_a_publisher_acts_on_survives_with_its_value() -> None:
    """Values, not keys: both fields have a schema default of "", so a mapper that
    stopped assigning them would keep every KEY the gate above compares and ship
    an empty value — the journal would then match nothing, and every finding would
    read as never checked."""
    finding = _finding()
    app = _app(_Review(_to_proto(_answers()["reviewed"])))

    async with _client(app) as client:
        body = (await client.get(_URL)).json()

    assert body["findings"][0]["fingerprint"] == finding.fingerprint != ""
    assert body["findings"][0]["second_pass"] == "performed"


@pytest.mark.asyncio
async def test_a_finding_whose_pass_nobody_recorded_crosses_as_empty() -> None:
    """Not "skipped" and not "unspecified": the reader asks a person before
    publishing on anything but "performed", and must say WHICH — a pass that was
    not asked, and a finding stored before anything recorded the pass."""
    answer = reviewed(ReviewState(
        coverage=_coverage(),
        findings=(dataclasses.replace(_finding(), second_pass=""),),
    ))
    app = _app(_Review(_to_proto(answer)))

    async with _client(app) as client:
        body = (await client.get(_URL)).json()

    assert body["findings"][0]["second_pass"] == ""


@pytest.mark.asyncio
async def test_a_line_nobody_reviewed_has_no_coverage_and_no_reason() -> None:
    """The discriminating input against a schema that declared `coverage` as a
    plain object: a `{selected: 0, ...}` here would say "reviewed, covered
    nothing" about a line nobody looked at."""
    app = _app(_Review(_to_proto(_answers()["never_reviewed"])))

    async with _client(app) as client:
        body = (await client.get(_URL)).json()

    assert body["coverage"] is None
    assert body["unavailable_reason"] == ""
    assert body["findings"] == []


@pytest.mark.asyncio
async def test_a_failed_read_keeps_its_reason_rather_than_reading_as_unreviewed() -> None:
    """The load-bearing one. Drop `unavailable_reason` at this hop and a broken
    read becomes indistinguishable from a clean line nobody has touched."""
    app = _app(_Review(_to_proto(_answers()["unavailable"])))

    async with _client(app) as client:
        body = (await client.get(_URL)).json()

    assert body["coverage"] is None
    assert "neo4j" in body["unavailable_reason"]


@pytest.mark.asyncio
async def test_a_rate_over_an_empty_selection_arrives_null_not_zero() -> None:
    """A share over an empty denominator is not a small number.

    Declaring `rate: float` would let pydantic invent a `0.0` at the last hop the
    reader can still be misled at — "nothing passed" where the truth is "there
    was nothing to pass".
    """
    empty = reviewed(ReviewState(
        coverage=_coverage(
            selected=0, reused=0, checked=0, failed=0, waived=0,
            verdict="covered", reasons={}),
        findings=(),
    ))
    app = _app(_Review(_to_proto(empty)))

    async with _client(app) as client:
        body = (await client.get(_URL)).json()

    assert body["coverage"] is not None, "an empty run is still a run"
    # BOTH keys present, and that is the assertion. On the wire `selected = 0`
    # and `rate = absent` are the same omission and opposite facts; the JSON has
    # to carry them apart, so a reader gets ONE rule — a number is measured,
    # `null` is not, and nothing is missing. A route serialising with
    # `exclude_defaults` or `exclude_none` would drop one of these and hand the
    # reader two rules, each correct for a different field.
    assert "rate" in body["coverage"] and "selected" in body["coverage"]
    assert body["coverage"]["rate"] is None
    assert body["coverage"]["selected"] == 0


# --- the address survives the URL ---------------------------------------------


@pytest.mark.asyncio
async def test_a_branch_name_with_slashes_reaches_the_service_whole() -> None:
    """`{branch:path}`, not `{branch}`.

    A plain path parameter matches one segment, so `feat/x` would either 404 or —
    worse, on a two-segment route — answer about `feat`. That is an answer about
    a branch nobody asked for, which is the one failure this whole read side
    exists to prevent.
    """
    review = _Review(_to_proto(_answers()["never_reviewed"]))
    app = _app(review)

    async with _client(app) as client:
        response = await client.get(
            f"/api/v1/projects/{_PROJECT}/repos/r1/branches/feat/deep/name/review-state")

    assert response.status_code == 200
    assert review.requests[0].branch == "feat/deep/name"
    assert review.requests[0].project_id == _PROJECT
    assert review.requests[0].repo_id == "r1"


# --- a caller's mistake comes back as the caller's mistake --------------------


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (GRPCStatus.INVALID_ARGUMENT, 400),
        (GRPCStatus.NOT_FOUND, 404),
        (GRPCStatus.PERMISSION_DENIED, 403),
    ],
)
@pytest.mark.asyncio
async def test_a_caller_fixable_status_is_not_buried_in_a_500(
    status: GRPCStatus, expected: int,
) -> None:
    """review-service refuses an unaddressable request and an overlay scope by
    NAME. A blanket 500 would tell the caller the server is broken and invite a
    retry that cannot succeed."""
    app = _app(_Review(GRPCError(status, "project_id must name a project")))

    async with _client(app) as client:
        response = await client.get(_URL)

    assert response.status_code == expected
    assert "project_id" in response.json()["detail"]["message"]


@pytest.mark.asyncio
async def test_a_non_grpc_failure_is_still_a_500() -> None:
    """The positive control. Without it a route mapping EVERYTHING to 4xx would
    pass the parametrised test above, and the 500 branch — which exists for
    genuinely unexpected faults — would be silently dead."""
    app = _app(_Review(TypeError("the stub was built wrong")))

    async with _client(app) as client:
        response = await client.get(_URL)

    assert response.status_code == 500


# --- the route exists in the real app, behind the grant it claims -------------


def _route_dependencies(app: FastAPI, suffix: str) -> list[Any]:
    """Every dependency guarding the route serving `suffix` — from BOTH places.

    FastAPI keeps a gate in one of two places depending on how it was attached,
    and reading either one alone is blind to half the population:

        include site   `node.include_context.dependencies` on the WRAPPER, since
                       FastAPI 0.141 stopped flattening included routers
        the route      `route.dependant.dependencies`, when the gate is on the
                       decorator

    This router used the first until it stopped being single-action; it now uses
    the second, because a `view` gate at the include site would make a run require
    view AND run. A reader written for only the old place would have reported this
    route as UNGATED after that move — a plausible-looking finding rather than an
    obvious instrument failure, which is the dangerous direction.

    **Declared blind spot:** both shapes are internal and one of them has already
    moved once. This is written against ATTRIBUTES rather than class names, and
    the caller asserts a non-empty result, so the next move fails loudly here
    instead of quietly reporting an ungated route as gated.
    """
    found: list[Any] = []
    for node in app.routes:
        inner = getattr(node, "original_router", None)
        if inner is None:
            continue
        matching = [
            r for r in getattr(inner, "routes", [])
            if getattr(r, "path", "").endswith(suffix)
        ]
        if not matching:
            continue
        context = getattr(node, "include_context", None)
        found.extend(getattr(context, "dependencies", None) or [])
        for route in matching:
            dependant = getattr(route, "dependant", None)
            found.extend(getattr(dependant, "dependencies", None) or [])
    return found


@pytest.mark.asyncio
async def test_the_real_app_serves_this_route_behind_review_view(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Registration and RBAC, read off the assembled app rather than restated.

    A route file that nobody includes is a file, not a surface — and this one
    exists to close an acceptance row about RIGHTS, so "the gate is on it" has to
    be measured somewhere other than the include line's own text.

    `review:view` and not `review:run`: reading what a previous run found costs
    nothing, while a run spends model time on somebody's behalf and a publish
    writes into their colleagues' merge request. Three grants, deliberately.
    """
    import api_gateway.dependencies as deps
    from api_gateway.main import create_app
    from api_gateway.response_fidelity import _api_routes

    app = create_app()
    # `_api_routes`, never `app.routes`: since FastAPI 0.141 an included router
    # stays wrapped, so the plain attribute yields the docs endpoints and
    # NOTHING else — a walk that finds zero and reads as a clean sweep. The
    # project already paid for that once (AF-117), and this assertion caught it
    # a second time only because it has a floor rather than a subset check.
    routes = [r for r in _api_routes(app) if r.path.endswith("/review-state")]
    assert len(routes) == 1, "the review-state route is not registered in the app"
    assert "{branch:path}" in routes[0].path, (
        "the assembled app matches one branch segment, so `feat/x` reaches the "
        "service as `feat` — an answer about a line nobody asked about"
    )

    dependencies = _route_dependencies(app, "/review-state")
    assert dependencies, (
        "no dependencies were found guarding the review-state route — either the "
        "gate is gone or FastAPI moved where it keeps them; both need a look"
    )

    asked: list[tuple[str, str, str]] = []

    async def _record(
        request: object, project_id: str, *, feature: str, action: str,
    ) -> None:
        asked.append((project_id, feature, action))

    monkeypatch.setattr(deps, "enforce_project_permission", _record)

    # A real UUID, because the app-level `enforce_uuid_path_params` runs first
    # and 404s a malformed project id before any permission is consulted. That
    # it fires here is itself the answer to "does the global guard cover this
    # route" — it does, and a made-up `p-42` never reaches the gate at all.
    request = MagicMock()
    request.path_params = {"project_id": _PROJECT}
    request.scope = {"type": "http"}
    for dependency in dependencies:
        # The two places hold two SHAPES: `include_context` yields `Depends`,
        # which names its callable `.dependency`; `route.dependant` yields
        # `Dependant`, which names it `.call`. Reading only the first found the
        # objects and called none of them — `asked` stayed empty and the route
        # read as ungated, which is the plausible-looking wrong answer rather
        # than an obvious instrument failure.
        call = getattr(dependency, "dependency", None) or getattr(
            dependency, "call", None)
        if call is None or not callable(call):
            continue
        result = call(request)
        if inspect.isawaitable(result):
            # `isawaitable`, not `hasattr(result, "__await__")`: the latter
            # narrows nothing, so `await result` is an error on `object` and
            # pyright said so twice. Same runtime behaviour, and the type
            # checker can now see which branch is reached.
            await result

    assert (_PROJECT, "review", "view") in asked, (
        f"the route is not gated on review:view — it asked for {asked}"
    )


def _gated_app(review: _Review, monkeypatch: pytest.MonkeyPatch, *,
               allowed: bool) -> tuple[FastAPI, list[dict[str, Any]]]:
    """The router behind the gate the ASSEMBLED app puts in front of it.

    The gate is NOT restated here and NOT re-attached: it now lives on the route
    itself, so including the router brings it along. What is still read off
    `create_app()` is whether a gate exists at all — a router that lost its gate
    makes `_route_dependencies` empty, and this fixture refuses to build an app
    that would then answer 200 to everyone while looking like a rights test.
    """
    from api_gateway.authz_cache import permission_cache
    from api_gateway.main import create_app

    checked: list[dict[str, Any]] = []

    async def _decide(_pool: object, **kwargs: Any) -> bool:  # noqa: ANN401
        checked.append(kwargs)
        return allowed

    monkeypatch.setattr(permission_cache, "check", _decide)

    app = FastAPI()
    pool = MagicMock()
    pool.review = review
    # A project in the caller's company, owned by somebody else: cross-company
    # 404 off, owner bypass off, so the permission check is what decides.
    project = MagicMock(id=_PROJECT, owner_id="someone-else", company_id="co-1")
    pool.state.get_project = AsyncMock(return_value=MagicMock(project=project))
    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _auth(request: Request, call_next: Any) -> Any:  # noqa: ANN401
        request.state.user_id = "caller-1"
        request.state.user_role = "user"
        request.state.company_id = "co-1"
        return await call_next(request)

    assert _route_dependencies(create_app(), "/review-state"), (
        "the review route carries no gate in the assembled app — every assertion "
        "below would then be about an unguarded surface"
    )
    # Plainly: the route's own `Depends` travels with it. Re-attaching what was
    # read above would run the same check twice and, worse, would keep passing if
    # the route's gate were deleted.
    app.include_router(review_router)
    return app, checked


@pytest.mark.asyncio
async def test_a_member_without_the_grant_is_refused_and_the_service_is_not_called(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The acceptance property itself, driven rather than inspected.

    The gate is not restated here: the dependencies are read off the ASSEMBLED
    app and handed to a test app, so a change at the include site reaches this
    test instead of being described twice.

    Two assertions, and the second is the one that matters. A 403 whose handler
    ran anyway would still have asked review-service for the line — and on a
    surface that answers "was this reviewed", the call itself is the leak: a
    refused caller would learn whether a branch exists from the timing and from
    whatever the service logged.
    """
    review = _Review(_to_proto(_answers()["reviewed"]))
    app, checked = _gated_app(review, monkeypatch, allowed=False)

    async with _client(app) as client:
        response = await client.get(_URL)

    assert response.status_code == 403
    assert review.requests == [], (
        "the handler asked review-service about a line the caller may not read"
    )
    assert any(
        c.get("feature") == "review" and c.get("action") == "view"
        and c.get("scope_id") == _PROJECT
        for c in checked
    ), f"the gate checked {checked}"


@pytest.mark.asyncio
async def test_a_member_with_the_grant_reaches_the_service(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The positive control for the test above.

    Without it a route that answered 403 to everyone — a broken gate, a wrong
    path, a handler that never runs — would pass the refusal test and look like
    working authorisation.
    """
    review = _Review(_to_proto(_answers()["reviewed"]))
    app, _ = _gated_app(review, monkeypatch, allowed=True)

    async with _client(app) as client:
        response = await client.get(_URL)

    assert response.status_code == 200
    assert response.json()["coverage"]["selected"] == 4
    assert len(review.requests) == 1


def _run_handle(**overrides: Any) -> Any:  # noqa: ANN401
    """A `ReviewRunHandle` built by the REAL message type, not a mock.

    A mock would answer any attribute the route asked for, so a route reading a
    field the proto does not carry would pass — which is the opposite of what a
    field-loss test is for.

    The defaults are what a STARTED run looks like: an id to poll and RUNNING. A
    handle whose `run_id` is empty is the other case, and every test that wants
    it says so.
    """
    from ai_council_proto.ai_council.review.v1 import ReviewRunHandle, ReviewRunState

    values: dict[str, Any] = {
        "run_id": "run-1", "state": ReviewRunState.RUNNING, "unavailable_reason": "",
    }
    values.update(overrides)
    return ReviewRunHandle(**values)


def _run_result(**overrides: Any) -> Any:  # noqa: ANN401
    """A `RunReviewResponse` — no longer any route's body, now the poll's `result`."""
    from ai_council_proto.ai_council.review.v1 import RunReviewResponse

    return RunReviewResponse(**overrides)


def _poll_response(**overrides: Any) -> Any:  # noqa: ANN401
    """A `GetReviewRunResponse` built by the real message type."""
    from ai_council_proto.ai_council.review.v1 import (
        GetReviewRunResponse,
        ReviewRunState,
    )

    values: dict[str, Any] = {"state": ReviewRunState.RUNNING, "run_id": "run-1"}
    values.update(overrides)
    return GetReviewRunResponse(**values)



# --- the run route, and the grant that is NOT implied by looking --------------


@pytest.mark.asyncio
async def test_starting_a_run_asks_for_review_run_and_never_for_view_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The property the gate MOVED for, asserted on the assembled app.

    While the router was gated at the include site with `view`, a run route
    inside it would have required view AND run — so a role granted exactly
    `review:run`, with `view` denied by the lattice's default, could not start a
    review. That is a misconfiguration nobody would diagnose from the 403.

    The discriminating check is not "run is asked for" but "view is NOT also
    asked for on this route": a router that kept its include-site gate asks for
    both, and every other assertion here passes for it.
    """
    import api_gateway.dependencies as deps  # noqa: PLC0415
    from api_gateway.main import create_app  # noqa: PLC0415

    app = create_app()
    dependencies = _route_dependencies(app, "/review-run")
    assert dependencies, "the review-run route carries no gate at all"

    asked: list[tuple[str, str, str]] = []

    async def _record(
        request: object, project_id: str, *, feature: str, action: str,
    ) -> None:
        asked.append((project_id, feature, action))

    monkeypatch.setattr(deps, "enforce_project_permission", _record)

    request = MagicMock()
    request.path_params = {"project_id": _PROJECT}
    request.scope = {"type": "http"}
    for dependency in dependencies:
        call = getattr(dependency, "dependency", None) or getattr(
            dependency, "call", None)
        if call is None or not callable(call):
            continue
        result = call(request)
        if inspect.isawaitable(result):
            # `isawaitable`, not `hasattr(result, "__await__")`: the latter
            # narrows nothing, so `await result` is an error on `object` and
            # pyright said so twice. Same runtime behaviour, and the type
            # checker can now see which branch is reached.
            await result

    assert (_PROJECT, "review", "run") in asked, (
        f"starting a run is not gated on review:run — it asked for {asked}"
    )
    assert (_PROJECT, "review", "view") not in asked, (
        "the run route also demands review:view, so a role granted exactly "
        "review:run cannot start a review — the trap the gate moved to avoid"
    )


@pytest.mark.asyncio
async def test_a_run_comes_back_as_a_handle_to_poll_and_not_as_an_answer() -> None:
    """The dispatch, asserted on the SHAPE of what crosses rather than on a number.

    Waiting here made this road only as long as the shortest cap on it, and there
    were three of that shape with three different owners: nginx's generic 60 s,
    its scoped 3600 s, and httpx's own 60 s default inside mcp-server, which no
    nginx setting reaches because that hop bypasses the proxy. The fix is the
    form, so the property to pin is the form: an id to come back for, and no
    answer in this reply.

    The second assertion is the discriminating one. A route that still returned
    the run's result would carry `run_id` too the moment somebody added it, and
    every other assertion here would pass for it.
    """
    captured: dict[str, Any] = {}

    class _Runner:
        async def run_review(self, request: Any, **kwargs: Any) -> Any:  # noqa: ANN401
            captured.update(kwargs)
            captured["files"] = len(request.files)
            captured["base_sha"] = request.base_sha
            return _run_handle()

    app = _app(_Runner())  # type: ignore[arg-type]
    body = {
        "base_sha": "caller-base",
        "files": [
            {"operation": "modified", "path": f"src/f{i}.py"} for i in range(3)
        ],
        "hunks": [],
    }
    async with _client(app) as client:
        response = await client.post(
            f"/api/v1/projects/{_PROJECT}/repos/r/branches/feat/x/review-run",
            json=body,
        )

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["run_id"] == "run-1", "the caller was handed nothing to poll"
    assert payload["state"] == "RUNNING"
    # The handle's own fields, read off the message review-service sends — never a
    # list here, which the next field added to the handle (`not_started`, 2026-09-23)
    # would have outgrown while the route stayed right.
    assert set(payload) == set(ReviewRunHandle.__dataclass_fields__), (
        "the dispatch reply carries the run's ANSWER as well as its handle, so "
        "the call still waits for the run and every cap on this road still binds"
    )
    assert captured["base_sha"] == "caller-base", (
        "the commit the diff applies to did not reach review-service, so the reviewer "
        "has nowhere to stand on a line with no overlay"
    )
    assert "timeout" not in captured, (
        "the dispatch was sent under a derived deadline. The budget belonged to "
        "the RUN, which no longer happens inside this call — what is left is a "
        "map write, and a review-sized deadline on it would hide a dead peer for "
        "the length of a whole review"
    )


@pytest.mark.asyncio
async def test_a_run_that_could_not_start_says_so_and_hands_back_no_id() -> None:
    """`unavailable_reason` crosses, and it arrives WITHOUT an id to poll.

    The schema is a FILTER: had the reason gone undeclared, a deployment with no
    runner would answer `run_id: "", state: "FAILED"` and nothing would say why.

    The empty `run_id` is the other half and is asserted here rather than
    assumed. A handle carrying both a reason and an id would send the caller to
    poll a run that does not exist, where it would read UNKNOWN — "we have no
    such run" — and conclude it had LOST one it started.
    """
    from ai_council_proto.ai_council.review.v1 import ReviewRunState

    class _Runner:
        async def run_review(self, request: Any, **kwargs: Any) -> Any:  # noqa: ANN401
            return _run_handle(
                run_id="", state=ReviewRunState.FAILED,
                unavailable_reason="this review-service was started without a runner",
            )

    app = _app(_Runner())  # type: ignore[arg-type]
    async with _client(app) as client:
        response = await client.post(
            f"/api/v1/projects/{_PROJECT}/repos/r/branches/feat/x/review-run",
            json={"base_sha": "caller-base"},
        )

    payload = response.json()
    assert payload["unavailable_reason"] == (
        "this review-service was started without a runner"
    )
    assert payload["run_id"] == ""
    assert payload["state"] == "FAILED"


@pytest.mark.asyncio
async def test_the_answer_is_collected_from_the_poll_whole() -> None:
    """The other half of the dispatch: everything the run produced still crosses.

    This is where the field-loss gate now points. The run's result stopped being
    a route's body and became a nested object, and a nested object is exactly the
    shape a schema drops keys from in silence.
    """
    from ai_council_proto.ai_council.review.v1 import Coverage as ProtoCoverage
    from ai_council_proto.ai_council.review.v1 import ReviewRunState

    captured: dict[str, Any] = {}

    class _Runner:
        async def get_review_run(self, request: Any, **kwargs: Any) -> Any:  # noqa: ANN401
            captured["project_id"] = request.project_id
            captured["run_id"] = request.run_id
            return _poll_response(
                state=ReviewRunState.COMPLETED,
                result=_run_result(
                    coverage=ProtoCoverage(selected=4, checked=2, verdict="partial"),
                    stored=True,
                    hunks_unreadable="the branch tip moved while the run was reading",
                ),
            )

    app = _app(_Runner())  # type: ignore[arg-type]
    async with _client(app) as client:
        response = await client.get(
            f"/api/v1/projects/{_PROJECT}/review-runs/run-1",
        )

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["state"] == "COMPLETED"
    assert payload["result"]["coverage"]["selected"] == 4
    assert payload["result"]["stored"] is True
    assert payload["result"]["hunks_unreadable"] == (
        "the branch tip moved while the run was reading"
    ), (
        "the run said its findings could not be PLACED and the gateway dropped "
        "the sentence — the reader sees findings with no places and no reason"
    )
    assert captured == {"project_id": _PROJECT, "run_id": "run-1"}, (
        "the poll addressed review-service with something other than the project "
        "and the id, which is all `GetReviewRunRequest` carries"
    )


@pytest.mark.asyncio
async def test_a_run_nobody_knows_reads_as_unknown_and_never_as_a_clean_review() -> None:
    """The expensive confusion, pinned at the last hop.

    UNKNOWN and RUNNING are one letter apart on this surface and opposite in
    consequence: a caller reading UNKNOWN as RUNNING waits forever, and one
    reading RUNNING as UNKNOWN pays for the entire review again. Neither may
    arrive as an empty result under a finished-looking state.
    """
    from ai_council_proto.ai_council.review.v1 import ReviewRunState

    class _Runner:
        async def get_review_run(self, request: Any, **kwargs: Any) -> Any:  # noqa: ANN401
            return _poll_response(state=ReviewRunState.UNKNOWN, run_id="run-9")

    app = _app(_Runner())  # type: ignore[arg-type]
    async with _client(app) as client:
        response = await client.get(
            f"/api/v1/projects/{_PROJECT}/review-runs/run-9",
        )

    payload = response.json()
    assert payload["state"] == "UNKNOWN"
    assert payload["result"] is None, (
        "an unknown run arrived carrying a result, which reads as a review of a "
        "line nobody judged"
    )
    assert payload["failure_reason"] == ""


@pytest.mark.asyncio
async def test_a_failed_run_carries_the_cause_the_caller_cannot_read_from_logs() -> None:
    """FAILED without its reason is a 200 that says nothing happened and why not."""
    from ai_council_proto.ai_council.review.v1 import ReviewRunState

    class _Runner:
        async def get_review_run(self, request: Any, **kwargs: Any) -> Any:  # noqa: ANN401
            return _poll_response(
                state=ReviewRunState.FAILED,
                failure_reason="the model refused every group",
            )

    app = _app(_Runner())  # type: ignore[arg-type]
    async with _client(app) as client:
        response = await client.get(
            f"/api/v1/projects/{_PROJECT}/review-runs/run-1",
        )

    payload = response.json()
    assert payload["state"] == "FAILED"
    assert payload["failure_reason"] == "the model refused every group"
    assert payload["result"] is None


@pytest.mark.asyncio
async def test_a_member_without_review_run_cannot_start_one_and_nothing_is_dispatched(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The acceptance property for the RUN half, driven rather than inspected.

    The second assertion is the one that matters, and it matters more here than on
    the read route. A 403 whose handler ran anyway would have sent the material to
    review-service — which starts a Temporal workflow and spends model time. On the
    read surface a leaked call costs an answer; on this one it costs money and
    writes into somebody's overlay.
    """
    calls: list[Any] = []

    class _Runner:
        async def run_review(self, request: Any, **kwargs: Any) -> Any:  # noqa: ANN401
            calls.append(request)
            return _run_handle()

    app, checked = _gated_app(_Runner(), monkeypatch, allowed=False)  # type: ignore[arg-type]
    async with _client(app) as client:
        response = await client.post(
            f"/api/v1/projects/{_PROJECT}/repos/r/branches/feat/x/review-run",
            json={"base_sha": "caller-base"},
        )

    assert response.status_code == 403
    assert calls == [], (
        "a refused caller still reached review-service — the run was dispatched "
        "before the grant was checked"
    )
    assert any(c.get("action") == "run" for c in checked), (
        f"the refusal was not decided on review:run — it checked {checked}"
    )


@pytest.mark.asyncio
async def test_a_member_with_review_run_starts_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The positive control. Without it "403 for everyone" would read as working
    authorisation, which is the shape this file already guards on the read side."""
    calls: list[Any] = []

    class _Runner:
        async def run_review(self, request: Any, **kwargs: Any) -> Any:  # noqa: ANN401
            calls.append(request)
            return _run_handle()

    app, _ = _gated_app(_Runner(), monkeypatch, allowed=True)  # type: ignore[arg-type]
    async with _client(app) as client:
        response = await client.post(
            f"/api/v1/projects/{_PROJECT}/repos/r/branches/feat/x/review-run",
            json={"base_sha": "caller-base"},
        )

    assert response.status_code == 200, response.text
    assert len(calls) == 1
    assert calls[0].branch == "feat/x", (
        "the branch lost a segment on the way — an answer about a line nobody asked "
        "about, and on this route a RUN against it"
    )


@pytest.mark.asyncio
async def test_collecting_a_run_asks_for_review_run_and_never_for_view_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The poll is gated on `run`, and that is a decision rather than a copy.

    `view` would be the obvious choice — it is a read. It is also the trap: a
    role granted exactly `review:run` (with `view` denied by the lattice's
    default) could then START a run and never collect its answer, having paid for
    model time it cannot see. It is the same shape that moved the gate off this
    router's include site, one route further along.

    `run` also hands such a role exactly what the synchronous POST used to give
    it and nothing more: before the dispatch, `review:run` returned the whole
    result in the POST's own reply.
    """
    import api_gateway.dependencies as deps  # noqa: PLC0415
    from api_gateway.main import create_app  # noqa: PLC0415

    app = create_app()
    dependencies = _route_dependencies(app, "/review-runs/{run_id}")
    assert dependencies, "the poll route carries no gate at all"

    asked: list[tuple[str, str, str]] = []

    async def _record(
        request: object, project_id: str, *, feature: str, action: str,
    ) -> None:
        asked.append((project_id, feature, action))

    monkeypatch.setattr(deps, "enforce_project_permission", _record)

    request = MagicMock()
    request.path_params = {"project_id": _PROJECT}
    request.scope = {"type": "http"}
    for dependency in dependencies:
        call = getattr(dependency, "dependency", None) or getattr(
            dependency, "call", None)
        if call is None or not callable(call):
            continue
        result = call(request)
        if inspect.isawaitable(result):
            await result

    assert (_PROJECT, "review", "run") in asked, (
        f"collecting a run is not gated on review:run — it asked for {asked}"
    )
    assert (_PROJECT, "review", "view") not in asked, (
        "the poll demands review:view, so a role granted exactly review:run can "
        "start a run and never collect the answer it paid for"
    )


@pytest.mark.asyncio
async def test_a_member_without_review_run_cannot_collect_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The negative control for the poll, driven rather than inspected."""
    calls: list[Any] = []

    class _Runner:
        async def get_review_run(self, request: Any, **kwargs: Any) -> Any:  # noqa: ANN401
            calls.append(request)
            return _poll_response()

    app, checked = _gated_app(_Runner(), monkeypatch, allowed=False)  # type: ignore[arg-type]
    async with _client(app) as client:
        response = await client.get(
            f"/api/v1/projects/{_PROJECT}/review-runs/run-1",
        )

    assert response.status_code == 403
    assert calls == [], "a refused caller still read somebody else's run"
    assert any(c.get("action") == "run" for c in checked), (
        f"the refusal was not decided on review:run — it checked {checked}"
    )


@pytest.mark.asyncio
async def test_a_member_with_review_run_collects_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The positive control. Without it "403 for everyone" reads as working
    authorisation — the shape this file already guards on the other routes."""
    calls: list[Any] = []

    class _Runner:
        async def get_review_run(self, request: Any, **kwargs: Any) -> Any:  # noqa: ANN401
            calls.append(request)
            return _poll_response()

    app, _ = _gated_app(_Runner(), monkeypatch, allowed=True)  # type: ignore[arg-type]
    async with _client(app) as client:
        response = await client.get(
            f"/api/v1/projects/{_PROJECT}/review-runs/run-1",
        )

    assert response.status_code == 200, response.text
    assert len(calls) == 1
    assert calls[0].run_id == "run-1"


# --- the RUN path gets the same producer-derived gate ------------------------
#
# The read path has had one since it shipped (above). The run path did not, and
# the omission is exactly the shape the field-loss rule names: its schema was
# written by hand, by the author of the producer, in the same hour — so a key
# forgotten in one place is forgotten in both, and nothing fails.
#
# The gate is the same instrument pointed at `_run_to_proto`, over the scenarios
# whose results differ in SHAPE. A run's envelope grows keys per state exactly as
# the read's does: `degraded` exists only on a run whose reuse read failed,
# `unavailable_reason` only on one that did not complete, and `rechecked_because`
# only where something was actually re-checked.


def _run_outcomes() -> dict[str, Any]:
    """Real `RunOutcome`s, built from the domain rather than hand-assembled.

    A hand-built outcome would be this test's author asserting against their own
    memory of the dataclass — the fixture standing in for a producer must come
    from the producer.
    """
    from review_service.domain.persist import compose_run
    from review_service.domain.reconcile import Ledger, Outcome
    from review_service.domain.run import RunReport
    from review_service.domain.unit_identity import (
        DiffFile,
        Fingerprint,
        select_units,
    )
    from review_service.graph_writer import StoreOutcome
    from review_service.runner import RunOutcome

    units = select_units([DiffFile(operation="modified", path="src/a.py")])
    ledger = Ledger(units)
    ledger.record(units[0].key, Outcome.CHECKED)
    prints = {u.key: Fingerprint(value="fp") for u in units}
    nodes = compose_run(
        reach=None,
        project_id="pid", repo_id="repo", branch="feat/x", incarnation="1",
        ledger=ledger, fingerprints=prints,
    )
    report = RunReport(
        # Why the unit was judged — inside the COVERAGE since ADR-170, where it is stored.
        coverage=dataclasses.replace(
            ledger.finalise(reach=None),
            rechecked_because={"no stored result for this file": 1},
        ),
        nodes=nodes,
    )
    stored = StoreOutcome(requested=len(nodes), written=len(nodes))
    partial = StoreOutcome(requested=len(nodes), written=0, reason="neo4j refused")

    # A fourth shape, and the reason it exists is the defect it caught. `to_dict`
    # OMITS an empty field, so a gate run only over the three scenarios above saw
    # no `hunks_unreadable` key to demand — and the gateway had been dropping it
    # since the day the field was added. A producer-derived gate is only as wide
    # as the states its scenarios reach.
    unreadable = RunReport(
        coverage=report.coverage,
        nodes=report.nodes,
        hunks_unreadable="the branch tip moved while the run was reading",
    )

    return {
        "complete": RunOutcome(report=report, stored=stored),
        "degraded": RunOutcome(
            report=report, stored=stored, degraded="the stored results could not be read"),
        "unstored": RunOutcome(report=report, stored=partial),
        "unplaceable": RunOutcome(report=unreadable, stored=stored),
    }


@pytest.mark.parametrize("name", sorted(_run_outcomes()))
def test_every_key_the_run_path_sets_is_declared_by_the_schema(name: str) -> None:
    """The run half of the gate, executed against review-service's real mapper."""
    from api_gateway.routes.review import ReviewRunResultSchema as RunSchema
    from review_service.servicer import _run_to_proto

    emitted = _run_to_proto(_run_outcomes()[name]).to_dict(casing=_SNAKE)

    undeclared = set(emitted) - set(RunSchema.model_fields)
    assert not undeclared, (
        f"review-service emits {sorted(undeclared)} on the {name!r} run and the "
        f"gateway schema declares neither — pydantic drops them silently"
    )

    coverage = emitted.get("coverage")
    if coverage is not None:
        missing = set(coverage) - set(CoverageSchema.model_fields)
        assert not missing, f"the run coverage's {sorted(missing)} is dropped"

    for finding in emitted.get("findings", []):
        missing = set(finding) - set(FindingSchema.model_fields)
        assert not missing, f"a run finding's {sorted(missing)} is dropped"


def test_the_run_scenarios_actually_differ_in_shape() -> None:
    """The control the parametrisation needs, and it is not decorative.

    Three scenarios that emitted identical key sets would make the gate a
    three-times-repeated single case — green, and proving one shape. This asserts
    they diverge, so a future change that collapses them fails HERE rather than
    quietly reducing the gate's coverage to one.
    """
    from review_service.servicer import _run_to_proto

    shapes = {
        name: frozenset(_run_to_proto(outcome).to_dict(casing=_SNAKE))
        for name, outcome in _run_outcomes().items()
    }
    assert len(set(shapes.values())) > 1, (
        f"every run scenario emits the same keys {shapes}; the parametrisation "
        f"is running one case three times"
    )
    assert "degraded" in shapes["degraded"] - shapes["complete"], (
        "the degraded run does not emit `degraded`, so the scenario that exists "
        "to grow that key proves nothing about it"
    )


def test_the_run_schema_declares_the_grouping_and_placement_it_forwards() -> None:
    """Both are omitted on the READ route by decision and forwarded on the RUN
    route by decision — and the asymmetry is only safe if the run's nested schemas
    actually declare what the producer sets.

    Executed on a report that CARRIES both, because an outcome without them
    emits neither and the assertion would pass over an empty set.
    """
    from api_gateway.routes.review import GroupingSchema, PlacementSchema
    from review_service.domain.anchoring import PlacementCounts, Unplaceable
    from review_service.domain.grouping import group_units
    from review_service.domain.unit_identity import DiffFile, select_units
    from review_service.servicer import _run_to_proto

    base = _run_outcomes()["complete"]
    # `group_units`, not a hand-built Grouping: the shape belongs to the grouper,
    # and a fixture that assembled it here would assert against this author's
    # memory of a dataclass rather than against what the domain produces. Two
    # files of one directory plus a lone one, so both counters are non-zero.
    grouping = group_units(select_units([
        DiffFile(operation="modified", path="src/pkg/a.py"),
        DiffFile(operation="modified", path="src/pkg/b.py"),
        DiffFile(operation="modified", path="other/c.py"),
    ]))
    report = dataclasses.replace(
        base.report,
        grouping=grouping,
        placement=PlacementCounts(
            placed=1, unplaced=1, by_cause={Unplaceable.NOT_IN_DIFF: 1}),
    )
    emitted = _run_to_proto(
        dataclasses.replace(base, report=report),
    ).to_dict(casing=_SNAKE)

    assert emitted.get("grouping"), "the grouping did not reach the wire at all"
    assert emitted.get("placement"), "the placement did not reach the wire at all"
    assert not set(emitted["grouping"]) - set(GroupingSchema.model_fields)
    assert not set(emitted["placement"]) - set(PlacementSchema.model_fields)


# --- asking whether a base resolves ------------------------------------------
#
# The last hop before an MCP tool can refuse material honestly. Three states
# cross, and the middle one is the whole reason the endpoint exists: a base
# ABSENT from the remote and one merely DEEPER than the fetch give git the same
# emptiness, and only the second is fixed by digging. Reported as one, they tell
# a developer their sha is wrong when the truth is our clone is shallow.


def _bases_response(**over: Any) -> Any:  # noqa: ANN401
    return ResolveReviewBasesResponse(**over)


def _bases_app(orchestrator: Any) -> FastAPI:  # noqa: ANN401
    app = FastAPI(dependencies=GLOBAL_DEPENDENCIES)
    pool = MagicMock()
    pool.orchestrator = orchestrator
    app.state.grpc_pool = pool
    app.include_router(review_router)
    for gate in (review_module._view, review_module._run):  # noqa: SLF001
        app.dependency_overrides[gate.dependency] = lambda: None
    return app


class _Bases:
    def __init__(self, answer: Any) -> None:  # noqa: ANN401
        self._answer = answer
        self.calls: list[Any] = []
        self.kwargs: dict[str, Any] = {}

    async def resolve_review_bases(self, req: Any, **kw: Any) -> Any:  # noqa: ANN401
        self.calls.append(req)
        self.kwargs.update(kw)
        return self._answer


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ({"resolvable": ["abc"], "deepened": True}, "resolvable"),
        ({"unresolved_reason": "deepened to 5000 and abc did not appear"},
         "unresolved_reason"),
        ({"unreadable_reason": "git could not be asked"}, "unreadable_reason"),
        ({"unaddressable_reason": "this project has no repository with id r"},
         "unaddressable_reason"),
    ],
)
async def test_each_of_the_four_states_survives_the_gateway(
    answer: dict[str, Any], expected: str,
) -> None:
    """Parametrised over the states, not over one happy answer.

    A schema that declared only `resolvable` passes a test that sends only a
    resolvable answer — and drops, silently, the fields a caller needs in order to
    say anything useful to a developer. The fourth (2026-09-22) is the one that
    names the project's configuration rather than our clone as the thing to fix.
    """
    stub = _Bases(_bases_response(**answer))
    async with _client(_bases_app(stub)) as client:
        response = await client.post(
            f"/api/v1/projects/{_PROJECT}/repos/r/review-bases",
            json={"wanted": ["abc"]},
        )

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload[expected], f"{expected} did not cross the gateway"
    # The others must be present and empty rather than absent: a reader
    # branching on them cannot tell a missing key from an empty one. The set is
    # the PRODUCER's — every field the wire declares — not a list typed here.
    assert set(payload) == {
        f.name for f in dataclasses.fields(ResolveReviewBasesResponse)
    }


@pytest.mark.asyncio
async def test_the_callers_remote_does_not_reach_the_check() -> None:
    """Where the repository lives is Council's record, not the caller's word.

    An older client still sends `remote`; the route accepts the body and drops the
    field, because the wire no longer has anywhere to put it (`reserved`). The check
    fetching a caller-supplied address is how a local project's review asked a private
    forge, anonymously, for a commit sitting in the mounted tree.
    """
    stub = _Bases(_bases_response(resolvable=["abc"]))
    async with _client(_bases_app(stub)) as client:
        response = await client.post(
            f"/api/v1/projects/{_PROJECT}/repos/r/review-bases",
            json={"remote": "https://forge/x.git", "wanted": ["abc"]},
        )

    assert response.status_code == 200, response.text
    sent = stub.calls[0]
    assert not hasattr(sent, "remote"), (
        "the request to the orchestrator still carries the caller's remote"
    )
    assert list(sent.wanted) == ["abc"]


@pytest.mark.asyncio
async def test_the_wait_is_derived_and_outlives_the_orchestrator_s_own() -> None:
    """The transport deadline comes from the SHARED ceiling.

    The orchestrator awaits its workflow on that same number; a literal here
    would be a second cap, and the shorter one wins with an error naming the
    transport instead of the fetch.
    """
    from ai_council_shared.review_material import resolve_bases_wait_seconds

    stub = _Bases(_bases_response(resolvable=["abc"]))
    async with _client(_bases_app(stub)) as client:
        await client.post(
            f"/api/v1/projects/{_PROJECT}/repos/r/review-bases",
            json={"wanted": ["abc"]},
        )

    timeout = stub.kwargs.get("timeout")
    assert timeout is not None, "the call went out on the generic default"
    assert timeout > resolve_bases_wait_seconds(), (
        "the transport deadline does not outlive the wait the orchestrator "
        "itself applies — it would cut a healthy fetch and blame the network"
    )


def test_asking_about_a_base_is_gated_on_run_not_view() -> None:
    """Answering can materialise and DEEPEN a clone, which spends network and
    disk. That is the line `run` draws — and a route that asked for `view`
    would let a read-only member spend it."""
    import inspect

    from api_gateway.routes import review as route

    source = inspect.getsource(route)
    marker = '"/{project_id}/repos/{repo_id}/review-bases"'
    block = source[source.index(marker):source.index(marker) + 400]
    assert "dependencies=[_run]" in block, (
        "the base-resolution route is not gated on review:run"
    )


@pytest.mark.asyncio
async def test_the_route_does_not_retry_a_fetch() -> None:
    """A repeat here can cost a second fetch of a repository's history, and the
    orchestrator never fails the call anyway — both fetch failures come back as
    reasons. So there is nothing for a retry to rescue and something to pay."""
    import ast
    import inspect

    from api_gateway.routes import review as route

    # The DOCSTRING names the helper — it explains why the route does not use
    # it. A substring search over the source therefore reports the opposite of
    # the truth, which is what the first version of this test did. Parse and
    # walk the CALLS instead: a name in prose is not a call.
    tree = ast.parse(inspect.getsource(route.resolve_review_bases).strip())
    called = {
        node.func.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert "retry_idempotent_grpc" not in called, (
        "the base-resolution call is retried; a repeat re-fetches history and "
        "rescues nothing, because a failed fetch is already an answer"
    )
    # The control: the walk must be able to SEE calls at all, or an empty set
    # passes this assertion for any route whatsoever.
    assert "deadline_for_budget" in called, (
        f"the call walk found {sorted(called)} and not the deadline helper the "
        f"route demonstrably uses — the instrument is blind, not the code clean"
    )


@pytest.mark.asyncio
async def test_the_rule_reach_arrives_with_its_three_counts_not_merely_declared() -> None:
    """Declaring the key is not carrying the value, and the gate above cannot tell.

    `test_every_key_the_producer_sets_is_declared_by_the_schema` answers "is this
    key declared". A mapper that declares `rule_reach` and always forwards `None`
    satisfies it completely — measured: mutating `_coverage` to send `None`
    unconditionally left the whole file green until this test existed.

    The three counts are asserted separately rather than as an object, because
    `without_rules` is the one that carries the meaning today (a project that
    wrote no review rules) and `unknown` is the one that must NOT absorb it (a
    rule set that could not be read). A round trip that collapsed them would keep
    the key, keep the type, and lose the distinction.
    """
    answer = reviewed(ReviewState(
        coverage=_coverage(
            rule_reach=RuleReach(with_rules=1, without_rules=2, unknown=3),
        ),
        findings=(),
    ))
    app = _app(_Review(_to_proto(answer)))

    async with _client(app) as client:
        body = (await client.get(_URL)).json()

    reach = body["coverage"]["rule_reach"]
    assert reach is not None, (
        "the reach was measured and arrived absent — the reader cannot tell that "
        "from a run that never recorded one"
    )
    assert (reach["with_rules"], reach["without_rules"], reach["unknown"]) == (1, 2, 3), reach


@pytest.mark.asyncio
async def test_an_unrecorded_reach_arrives_absent_and_never_as_three_zeros() -> None:
    """The control, and the inverse substitution.

    `None` means the run did not record what it had rules to judge against;
    `{0, 0, 0}` means it recorded that nothing did. A schema defaulting the object
    into existence would report the first as the second — telling the reader the
    project has no review rules on the strength of a missing record.
    """
    app = _app(_Review(_to_proto(_answers()["reviewed"])))

    async with _client(app) as client:
        body = (await client.get(_URL)).json()

    assert body["coverage"]["rule_reach"] is None


@pytest.mark.asyncio
async def test_a_running_run_says_how_far_it_has_got() -> None:
    """ADR-169: a long run and a stuck one read the same without the calls it has made."""
    from ai_council_proto.ai_council.review.v1 import ReviewRunState

    class _Runner:
        async def get_review_run(self, request: Any, **kwargs: Any) -> Any:  # noqa: ANN401
            return _poll_response(state=ReviewRunState.RUNNING, calls_done=32, calls_total=199)

    app = _app(_Runner())  # type: ignore[arg-type]
    async with _client(app) as client:
        response = await client.get(f"/api/v1/projects/{_PROJECT}/review-runs/run-1")

    payload = response.json()
    assert payload["state"] == "RUNNING"
    assert (payload["calls_done"], payload["calls_total"]) == (32, 199)


def test_every_field_of_the_run_poll_is_declared_at_the_gateway() -> None:
    """Derived from the proto: a field review-service answers the poll with and the schema does
    not name is dropped by pydantic in silence — the field-loss shape this file exists for."""
    import dataclasses

    from ai_council_proto.ai_council.review.v1 import GetReviewRunResponse
    from api_gateway.routes.review import ReviewRunResponse

    produced = {f.name for f in dataclasses.fields(GetReviewRunResponse)}
    assert produced <= set(ReviewRunResponse.model_fields), (
        f"the poll carries {sorted(produced - set(ReviewRunResponse.model_fields))} and the "
        f"gateway's schema does not declare it"
    )



# --- what is going on with the line (ADR-184), derived from the producer ---------


def _stored(**overrides: Any) -> StoredReviewRequest:
    """A request as state-service stores it — the input of review-service's own view builder."""
    fields: dict[str, Any] = {
        "id": "r1", "project_id": _PROJECT, "repo_id": "r1", "branch": "feat/x",
        "requested_by": "user-1", "requested_at": 1_790_000_000, "attempts": 2,
        "last_answer": "LINE_NOT_ANALYSED", "last_reason": "its analysis has been ordered",
        "last_tried_at": 1_790_000_300,
    }
    fields.update(overrides)
    return StoredReviewRequest(**fields)


def _activities() -> dict[str, ReviewActivity]:
    """Every shape the activity takes, each built by review-service's OWN builders.

    `_running` from a registry record and `_request_view` from a stored request — so a field
    either of them starts setting reaches the gate without anybody listing it here.
    """
    record: RunRecord[Any] = RunRecord(run_id="run-9", project_id=_PROJECT, state=RunState.RUNNING)
    record.progress.planned(14)
    record.progress.answered(5)
    running = _running(record)
    dispatched = _running(record)
    dispatched.request = _request_view(_stored(
        closed_at=1_790_000_600, closed_because=ReviewRequestClosure.DISPATCHED, run_id="run-9",
    ))
    return {
        "a run going": running,
        "a run with an unresolved outcome": ReviewActivity(incomplete_run_id="interrupted-run"),
        "a newer attempt resolved the outcome": ReviewActivity(incomplete_run_id=""),
        "a request open": ReviewActivity(request=_request_view(_stored())),
        "a request closed as refused": ReviewActivity(request=_request_view(_stored(
            closed_at=1_790_000_600, closed_because=ReviewRequestClosure.REFUSED,
            last_answer="LINE_IS_BASE", last_reason="this line is the base of its repository",
        ))),
        "a run going for a request it served": dispatched,
        "a request that could not be read": ReviewActivity(
            request_unreadable_reason="the review request could not be read: state-service",
        ),
    }


@pytest.mark.parametrize("name", sorted(_activities()))
def test_every_key_of_the_activity_is_declared_by_the_schema(name: str) -> None:
    emitted = _to_proto(never_reviewed(), activity=_activities()[name]).to_dict(casing=_SNAKE)

    assert "activity" in set(ReviewStateResponse.model_fields)
    activity = emitted["activity"]
    missing = set(activity) - set(ReviewActivitySchema.model_fields)
    assert not missing, f"the activity's {sorted(missing)} is dropped at the gateway"
    request = activity.get("request")
    if request is not None:
        missing = set(request) - set(ReviewRequestSchema.model_fields)
        assert not missing, f"the request's {sorted(missing)} is dropped at the gateway"


def _iso(seconds: int) -> str | None:
    from datetime import UTC, datetime

    return datetime.fromtimestamp(seconds, tz=UTC).isoformat() if seconds else None


@pytest.mark.asyncio
@pytest.mark.parametrize("name", sorted(_activities()))
async def test_every_value_of_the_activity_arrives_with_that_value(name: str) -> None:
    """By value, every field the producer set: times as ISO-8601 (0 is "never", so null),
    the request's state as its lower-cased name, everything else exactly."""
    activity = _activities()[name]
    every = _to_proto(never_reviewed(), activity=activity).to_dict(
        casing=_SNAKE, include_default_values=True,
    )["activity"]
    app = _app(_Review(_to_proto(never_reviewed(), activity=activity)))

    async with _client(app) as client:
        body = (await client.get(_URL)).json()["activity"]

    compared = 0
    for key in ("run_id", "calls_done", "calls_total", "request_unreadable_reason", "incomplete_run_id"):
        assert body[key] == every[key], f"the activity's {key!r} arrives as {body[key]!r}"
        compared += 1
    sent = every.get("request")
    if activity.request is None:
        assert body["request"] is None, "nobody asked, and the page must not be told otherwise"
    else:
        assert sent is not None
        arrived = body["request"]
        for key in set(sent) & set(ReviewRequestSchema.model_fields):
            want = sent[key]
            if key in ("requested_at", "closed_at"):
                want = _iso(int(want))
            elif key == "state":
                want = str(want).lower()
            assert arrived[key] == want, f"the request's {key!r} arrives as {arrived[key]!r}"
            compared += 1
    assert compared >= 4, "the walk compared nothing"


@pytest.mark.asyncio
async def test_an_activity_the_service_does_not_send_arrives_as_null() -> None:
    """A review-service built before ADR-184 says nothing; the page must not read that as
    "nothing is going on", which is a present, empty activity."""
    app = _app(_Review(_to_proto(never_reviewed())))

    async with _client(app) as client:
        body = (await client.get(_URL)).json()

    assert body["activity"] is None
