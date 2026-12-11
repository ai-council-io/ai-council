"""The export seam has ten hops; this gate walks all of them (AF-28).

A `:Convention` / `:KnowledgeEntry` property reaches another project through the
export projection, the raw snapshot dataclass, the envelope renderer, the bundle
JSON, the parser, the parsed dataclass, the FQN rekey, the gRPC request and the
property map the domain writes. Each hop used to carry its own hand-written list
of names, so a property could be absent from any one of them and every test
still passed — which is how an operator's deletion travelled into another project
as merely "switched off", and how 389 provisional entries would have arrived as
verified truth.

So this file does not check that the code says the right names. It puts a
distinct sentinel into every carried property and follows it hop by hop, asking
at each one whether the value is still there. A hop that drops a value fails
here whatever the code looks like.

The one thing it deliberately does NOT do is take the registry as its list of
expectations and stop there: an author who forgets a hop forgets the registry
entry too. So the registry is also checked AGAINST the dataclasses in both
directions, and ``test_the_symmetry_check_can_fail`` proves that check is capable
of failing.
"""

from __future__ import annotations

import dataclasses
import json
from datetime import UTC, datetime
from typing import Any

import pytest
from ai_council_proto.ai_council.graph.v1 import (
    ImportConventionRequest,
    ImportKnowledgeRequest,
)
from ai_council_shared.export import (
    CONVENTION_FIELDS,
    KNOWLEDGE_FIELDS,
    REVISION_FIELDS,
    ExportSource,
    ImportedRevision,
    Kind,
    NodeField,
    ParsedBundle,
    RawConvention,
    RawKnowledgeEntry,
    RawKnowledgeRevision,
    Verdict,
    build_export_envelope,
    carried,
    carried_properties,
    collect_author_ids,
    parse_bundle,
    rekey_carried_fqns,
)
from ai_council_shared.export.fields import (
    fqn_fields,
    required_bundle_keys,
    state_properties,
    user_id_fields,
)

# The projection lives in the DOMAIN that owns the graph (AF-124), not in the
# shared package that describes the format. The walk below therefore starts
# where the rows are really produced, which is the only place a forgotten
# property can be forgotten.
from graph_service.domain.export_subgraph import (  # noqa: E402
    EXPORT_CONVENTIONS_CYPHER,
    EXPORT_KNOWLEDGE_CYPHER,
)

SOURCE_PID = "11111111-1111-1111-1111-111111111111"
TARGET_PID = "22222222-2222-2222-2222-222222222222"

_LABELS = (
    ("Convention", CONVENTION_FIELDS, RawConvention, EXPORT_CONVENTIONS_CYPHER),
    ("KnowledgeEntry", KNOWLEDGE_FIELDS, RawKnowledgeEntry, EXPORT_KNOWLEDGE_CYPHER),
)
_LABEL_IDS = ("Convention", "KnowledgeEntry")


# ---------------------------------------------------------------------------
# Sentinels: one distinguishable value per property, valid for its kind
# ---------------------------------------------------------------------------


def _sentinel(f: NodeField, idx: int) -> str:
    """A value only this property could have produced, in Neo4j's string form."""
    if f.kind is Kind.IDENTITY:
        return f"{SOURCE_PID}::sentinel/{f.prop}"
    if f.kind is Kind.FQN:
        return f"{SOURCE_PID}::convention/sentinel-{f.prop}"
    if f.kind is Kind.TIMESTAMP:
        # Distinct per field, and deliberately in the microsecond+offset form
        # Neo4j stores so the renderer's normalisation is exercised too.
        return f"2026-01-02T03:04:{idx % 60:02d}.123456+00:00"
    if f.kind is Kind.BOOL:
        # "true" for every boolean, which also satisfies every ``emit_if``.
        return "true"
    if f.kind is Kind.JSON_LIST:
        return json.dumps([f"item-{f.prop}"])
    if f.kind is Kind.JSON_OBJECT:
        return json.dumps({"sentinel": f.prop})
    if f.kind is Kind.USER_ID:
        return f"uuid-{f.prop}"
    if f.kind is Kind.USER_ID_LIST:
        return json.dumps([f"uuid-list-{f.prop}"])
    return f"sentinel-{f.prop}"


def _expected_parsed(f: NodeField, sentinel: str) -> Any:
    """What the sentinel must look like once it comes back out of the bundle."""
    if f.kind is Kind.BOOL:
        return True
    if f.kind in (Kind.JSON_LIST,):
        return json.loads(sentinel)
    if f.kind is Kind.JSON_OBJECT:
        return json.loads(sentinel)
    if f.kind is Kind.USER_ID:
        return _email_for(sentinel)
    if f.kind is Kind.USER_ID_LIST:
        return [_email_for(uid) for uid in json.loads(sentinel)]
    if f.kind is Kind.TIMESTAMP:
        return "2026-01-02T03:04:" + sentinel.split(":")[2].split(".")[0] + "Z"
    return sentinel


def _email_for(uuid: str) -> str:
    return f"{uuid}@example.test"


def _sentinel_record(
    fields: tuple[NodeField, ...], cls: type,
) -> tuple[Any, dict[str, str]]:
    """A ``Raw*`` record whose every carried property holds its own sentinel."""
    values = {
        f.prop: _sentinel(f, idx)
        for idx, f in enumerate(carried_properties(fields))
    }
    return cls(**values), values


def _minimal_value(f: NodeField, label: str) -> str:
    """Nothing set except what a record cannot exist without.

    The identity has to be real — a bundle entry with no FQN is not something the
    format can describe — and ``enabled`` has to be said, because a convention
    whose enabled flag is missing reads as disabled.
    """
    if f.kind is Kind.IDENTITY:
        return f"{SOURCE_PID}::minimal/{label}"
    if f.prop == "enabled":
        return "true"
    return ""


def _resolver(uuids: list[str]) -> dict[str, str]:
    return {uid: _email_for(uid) for uid in uuids}


def _bundle(
    conventions: list[RawConvention], knowledge: list[RawKnowledgeEntry],
) -> ParsedBundle:
    raw = build_export_envelope(
        source=ExportSource(
            project_id=SOURCE_PID,
            project_name="source",
            canonical_url="https://example.test/source",
            repositories=(),
        ),
        exporter_mode="user_export",
        exporter_version="0.1.0",
        exported_at=datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC),
        conventions=conventions,
        knowledge_entries=knowledge,
        author_resolver=_resolver,
    )
    return parse_bundle(raw)


# ---------------------------------------------------------------------------
# Hop 1 — the export projection
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("label", "fields", "cls", "cypher"), _LABELS, ids=_LABEL_IDS,
)
def test_every_carried_property_is_projected(
    label: str, fields: tuple[NodeField, ...], cls: type, cypher: str,
) -> None:
    """The Cypher that runs must return an alias for each carried property."""
    missing = [
        f.prop for f in carried_properties(fields) if f"AS {f.prop}" not in cypher
    ]
    assert not missing, f"{label}: not projected by the export Cypher: {missing}"


@pytest.mark.parametrize(
    ("label", "fields", "cls", "cypher"), _LABELS, ids=_LABEL_IDS,
)
def test_nothing_uncarried_is_projected(
    label: str, fields: tuple[NodeField, ...], cls: type, cypher: str,
) -> None:
    """A RECOMPUTED or SOURCE_LOCAL property must not leak into the bundle.

    The other direction of the same gate: ``validation_state`` reaching the
    target would let an unlooked-at body claim it was validated, which is the
    specific lie ADR-054 exists to stop.
    """
    leaked = [
        f.prop
        for f in fields
        if f.verdict is not Verdict.CARRIED and f"AS {f.prop}" in cypher
    ]
    assert not leaked, f"{label}: deliberately-absent properties projected: {leaked}"


# ---------------------------------------------------------------------------
# Hop 2 — the raw snapshot dataclass, checked in BOTH directions
# ---------------------------------------------------------------------------


def _symmetry_gap(
    fields: tuple[NodeField, ...], cls: type,
) -> tuple[list[str], list[str]]:
    declared = {f.prop for f in carried(fields)}
    actual = {f.name for f in dataclasses.fields(cls)}
    return sorted(declared - actual), sorted(actual - declared)


@pytest.mark.parametrize(
    ("label", "fields", "cls", "cypher"), _LABELS, ids=_LABEL_IDS,
)
def test_registry_and_raw_dataclass_agree(
    label: str, fields: tuple[NodeField, ...], cls: type, cypher: str,
) -> None:
    absent, undeclared = _symmetry_gap(fields, cls)
    assert not absent, f"{label}: declared carried but not on {cls.__name__}: {absent}"
    assert not undeclared, (
        f"{label}: on {cls.__name__} with no verdict in the registry: {undeclared}. "
        f"Add a NodeField — including for a property you do NOT want carried, "
        f"which is what the RECOMPUTED and SOURCE_LOCAL verdicts are for."
    )


def test_the_symmetry_check_can_fail() -> None:
    """Proof the check above is capable of failing.

    A gate that only ever passes says nothing about the code it guards, and this
    file exists because several tests on this seam turned out to be exactly that.
    """
    doctored = (*CONVENTION_FIELDS, NodeField("invented_property", Verdict.CARRIED))
    absent, _ = _symmetry_gap(doctored, RawConvention)
    assert absent == ["invented_property"]


# ---------------------------------------------------------------------------
# Hops 3–4 — the sentinel survives render → JSON → parse
# ---------------------------------------------------------------------------


def test_every_carried_convention_property_survives_the_round_trip() -> None:
    record, values = _sentinel_record(CONVENTION_FIELDS, RawConvention)
    parsed = _bundle([record], [])
    assert len(parsed.conventions) == 1
    imported = parsed.conventions[0]
    for f in carried_properties(CONVENTION_FIELDS):
        assert getattr(imported, f.attr) == _expected_parsed(f, values[f.prop]), (
            f"convention property {f.prop!r} did not survive export → parse"
        )


def test_every_carried_knowledge_property_survives_the_round_trip() -> None:
    record, values = _sentinel_record(KNOWLEDGE_FIELDS, RawKnowledgeEntry)
    parsed = _bundle([], [record])
    assert len(parsed.knowledge_entries) == 1
    imported = parsed.knowledge_entries[0]
    for f in carried_properties(KNOWLEDGE_FIELDS):
        assert getattr(imported, f.attr) == _expected_parsed(f, values[f.prop]), (
            f"knowledge property {f.prop!r} did not survive export → parse"
        )


# ---------------------------------------------------------------------------
# A revision (ADR-233, BR-D4) travels inside its entry's `revisions` (format 1.4)
# ---------------------------------------------------------------------------

#: The map the knowledge projection builds per revision: the part of the Cypher after the revision's label.
_REVISION_PROJECTION = EXPORT_KNOWLEDGE_CYPHER.split(":KnowledgeRevision)", 1)[-1]


def test_every_carried_revision_property_is_projected() -> None:
    missing = [
        f.prop for f in carried_properties(REVISION_FIELDS) if f"{f.prop}: " not in _REVISION_PROJECTION
    ]
    assert not missing, f"KnowledgeRevision: not projected by the export Cypher: {missing}"


def test_nothing_uncarried_of_a_revision_is_projected() -> None:
    leaked = [
        f.prop for f in REVISION_FIELDS
        if f.verdict is not Verdict.CARRIED and f"r.{f.prop}" in _REVISION_PROJECTION
    ]
    assert not leaked, f"KnowledgeRevision: deliberately-absent properties projected: {leaked}"


@pytest.mark.parametrize("cls", [RawKnowledgeRevision, ImportedRevision], ids=lambda c: c.__name__)
def test_the_registry_and_the_revision_dataclasses_agree(cls: type) -> None:
    declared = {f.attr if cls is ImportedRevision else f.prop for f in carried(REVISION_FIELDS)}
    actual = {f.name for f in dataclasses.fields(cls)}
    assert declared == actual, (
        f"{cls.__name__}: declared carried but absent {sorted(declared - actual)}, "
        f"present with no verdict {sorted(actual - declared)}"
    )


def test_every_carried_revision_property_survives_the_round_trip() -> None:
    revision, values = _sentinel_record(REVISION_FIELDS, RawKnowledgeRevision)
    entry, _ = _sentinel_record(KNOWLEDGE_FIELDS, RawKnowledgeEntry)
    parsed = _bundle([], [dataclasses.replace(entry, revisions=[revision])])
    (imported,) = parsed.knowledge_entries[0].revisions
    for f in carried_properties(REVISION_FIELDS):
        assert getattr(imported, f.attr) == _expected_parsed(f, values[f.prop]), (
            f"revision property {f.prop!r} did not survive export → parse"
        )


def test_a_revision_s_users_are_resolved_to_emails() -> None:
    revision, values = _sentinel_record(REVISION_FIELDS, RawKnowledgeRevision)
    entry, _ = _sentinel_record(KNOWLEDGE_FIELDS, RawKnowledgeEntry)
    referenced = set(collect_author_ids([], [dataclasses.replace(entry, revisions=[revision])]))
    for f in user_id_fields(REVISION_FIELDS):
        value = values[f.prop]
        uuids = json.loads(value) if f.kind is Kind.USER_ID_LIST else [value]
        assert set(uuids) <= referenced, f"revision property {f.prop!r} is not resolved to an email"


def test_a_1_0_shaped_record_still_parses() -> None:
    """Nothing added after 1.0 may become mandatory.

    Every field this block introduced is omitted when empty, so a bundle written
    by the old exporter has to keep parsing — otherwise the format bump silently
    invalidates every stored backup.
    """
    conv = RawConvention(
        fqn=f"{SOURCE_PID}::convention/x",
        name="x", description="", severity="must", category="architecture",
        binding_conditions="", scope="entity", enabled="true",
        author_ids="[]", created_at="2026-01-01T00:00:00Z",
        updated_at="2026-01-01T00:00:00Z",
    )
    entry = RawKnowledgeEntry(
        fqn=f"{SOURCE_PID}::knowledge/note/x",
        type="note", title="t", content="c", format="markdown",
        tags="[]", affected_patterns="[]", author_ids="[]",
        created_at="2026-01-01T00:00:00Z", updated_at="2026-01-01T00:00:00Z",
    )
    parsed = _bundle([conv], [entry])
    assert parsed.conventions[0].deleted_at == ""
    assert parsed.conventions[0].retired_by == ""
    assert parsed.knowledge_entries[0].provisional_until == ""
    assert parsed.knowledge_entries[0].branch_anchors == []


@pytest.mark.parametrize(
    ("label", "fields", "cls", "cypher"), _LABELS, ids=_LABEL_IDS,
)
def test_required_keys_are_the_ones_always_rendered(
    label: str, fields: tuple[NodeField, ...], cls: type, cypher: str,
) -> None:
    """The parser's mandatory set is derived, so it cannot outgrow the renderer.

    Built from the far side: render a record with nothing optional set, and every
    key the parser demands has to be in the output.
    """
    minimal = cls(**{
        f.prop: _minimal_value(f, label)
        for f in carried_properties(fields)
    })
    parsed = _bundle(
        [minimal] if label == "Convention" else [],
        [] if label == "Convention" else [minimal],
    )
    assert parsed is not None  # parse_bundle raises on a missing required key
    assert set(required_bundle_keys(fields)) <= {
        f.key for f in carried(fields)
    }


# ---------------------------------------------------------------------------
# Hop — author resolution
# ---------------------------------------------------------------------------


def test_every_user_reference_is_resolved_to_an_email() -> None:
    """A user-bearing property left out of the resolve set renders as "".

    ``deleted_by`` and ``archived_by`` are UUIDs, and a bundle keys people by
    email (spec §2.3). Derived from ``Kind``, so the next such property is
    resolved without anyone remembering this test exists.
    """
    conv, conv_values = _sentinel_record(CONVENTION_FIELDS, RawConvention)
    entry, entry_values = _sentinel_record(KNOWLEDGE_FIELDS, RawKnowledgeEntry)
    collected = set(collect_author_ids([conv], [entry]))

    for fields, values in (
        (CONVENTION_FIELDS, conv_values), (KNOWLEDGE_FIELDS, entry_values),
    ):
        for f in user_id_fields(fields):
            raw = values[f.prop]
            expected = json.loads(raw) if f.kind is Kind.USER_ID_LIST else [raw]
            missing = [uid for uid in expected if uid not in collected]
            assert not missing, (
                f"{f.prop!r} holds user ids the author resolver never sees: "
                f"{missing} — they would render as an empty email"
            )


# ---------------------------------------------------------------------------
# Hop — FQN rekey
# ---------------------------------------------------------------------------


def test_every_carried_fqn_is_rekeyed_to_the_target_project() -> None:
    """A carried FQN left un-rekeyed points back at the source project.

    ``superseded_by_fqn`` is the case: a retirement whose replacement is a
    convention the target cannot see is a retirement it cannot explain.

    Exercised through ``rekey_carried_fqns`` — the helper the IMPORT DISPATCH
    calls. That distinction was paid for: the first version of this test used a
    whole-bundle transform (``rekey_parsed_bundle``) which had no production
    caller, so it passed while the live path shipped an un-rekeyed pointer into
    another project. Found on the real stack, not here. The orphan itself is
    gone with AF-126, so this test can no longer be re-pointed at it.
    """
    conv, _ = _sentinel_record(CONVENTION_FIELDS, RawConvention)
    entry, _ = _sentinel_record(KNOWLEDGE_FIELDS, RawKnowledgeEntry)
    parsed = _bundle([conv], [entry])
    for fields, records in (
        (CONVENTION_FIELDS, parsed.conventions),
        (KNOWLEDGE_FIELDS, parsed.knowledge_entries),
    ):
        for record in records:
            rekeyed = rekey_carried_fqns(record, fields, SOURCE_PID, TARGET_PID)
            assert set(rekeyed) == {f.attr for f in fqn_fields(fields)}, (
                "the helper must return every carried FQN, so a new one cannot "
                "be skipped by omission"
            )
            for attr, value in rekeyed.items():
                assert value.startswith(f"{TARGET_PID}::"), (
                    f"{attr!r} still points at the source project: {value!r}"
                )


def test_the_import_dispatch_is_what_rekeys_carried_fqns() -> None:
    """The gate above is only worth anything if the live path calls that helper.

    Asserted on the module that dispatches the RPC, because "the helper is
    correct" and "the product uses the helper" are different claims, and this
    seam has already produced a built-and-uncalled function once.
    """
    import inspect

    from rag_service import import_project_knowledge as module

    source = inspect.getsource(module)
    assert "rekey_carried_fqns(" in source, (
        "the import dispatch no longer rekeys carried FQN properties — a "
        "retired convention will name a replacement in the source project"
    )


# ---------------------------------------------------------------------------
# Hop — the gRPC import request
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("label", "request_cls"),
    [("Convention", ImportConventionRequest), ("KnowledgeEntry", ImportKnowledgeRequest)],
)
def test_the_import_request_carries_the_state_map(
    label: str, request_cls: type,
) -> None:
    """State crosses the wire as one map, so a new property needs no proto edit.

    The alternative — a field per property — is what this seam did before, and it
    is the reason twelve of them were missing at once.
    """
    names = {f.name for f in dataclasses.fields(request_cls)}
    assert "carried_state" in names
    # And the map is the ONLY way state travels: a leftover scalar field would
    # mean two places to look and one of them silently authoritative.
    stale = {f.prop for f in state_properties(
        CONVENTION_FIELDS if label == "Convention" else KNOWLEDGE_FIELDS,
    )} & names
    assert not stale, (
        f"{request_cls.__name__} still has scalar fields for carried state: "
        f"{sorted(stale)} — they compete with carried_state"
    )


def test_the_knowledge_request_carries_branch_anchors() -> None:
    names = {f.name for f in dataclasses.fields(ImportKnowledgeRequest)}
    assert "branches" in names


# ---------------------------------------------------------------------------
# Hop — the gRPC import request: the BODY
# ---------------------------------------------------------------------------


def _body_token(f: NodeField) -> str:
    """The part of a property's sentinel that survives any re-encoding on its way to the wire."""
    if f.kind is Kind.JSON_LIST:
        return f"item-{f.prop}"
    if f.kind is Kind.JSON_OBJECT:
        return f'"sentinel": "{f.prop}"'
    return f"sentinel-{f.prop}"


@pytest.mark.parametrize(
    ("label", "fields", "cls", "cypher"), _LABELS, ids=_LABEL_IDS,
)
@pytest.mark.asyncio
async def test_every_carried_body_property_reaches_the_import_request(
    label: str, fields: tuple[NodeField, ...], cls: type, cypher: str,
) -> None:
    """The body crosses as fields of its own, not inside ``carried_state`` — so no map carries a new
    body property for free, and the dispatch has to send each one.

    ``path_globs`` was left out at exactly this hop — the request had no field for it — so an
    imported path rule arrived governing nothing (2026-09-23, ADR-148). One hop earlier the renderer
    nulled it too; the writer round trip below holds that half. The walk runs the REAL dispatch with
    a stub that only records, and judges by VALUE, because the knowledge body's ``type`` crosses as
    ``entry_type`` and a comparison of names would need a hand-kept list of renames.
    """
    from unittest.mock import AsyncMock, MagicMock

    from ai_council_proto.ai_council.graph.v1 import (
        ImportConventionResponse,
        ImportKnowledgeResponse,
    )
    from ai_council_proto.ai_council.state.v1 import (
        CreateUserResponse,
        GetProjectResponse,
        GetUserByEmailResponse,
        Project,
        UserInfo,
    )
    from ai_council_shared.export.fields import _BODY_PROPS
    from rag_service.import_project_knowledge import ImportServices, import_project_knowledge

    del cypher
    record, _ = _sentinel_record(fields, cls)
    graph = MagicMock()
    graph.import_convention = AsyncMock(return_value=ImportConventionResponse(final_fqn="t"))
    graph.import_knowledge = AsyncMock(return_value=ImportKnowledgeResponse(final_fqn="t"))
    state = MagicMock()
    state.get_project = AsyncMock(return_value=GetProjectResponse(project=Project(id=TARGET_PID)))
    state.get_user_by_email = AsyncMock(return_value=GetUserByEmailResponse(found=False))
    state.create_user = AsyncMock(return_value=CreateUserResponse(user=UserInfo(id="u", email="e")))
    indexer = MagicMock()
    indexer.index = AsyncMock(return_value="point")
    bundle = _bundle([record], []) if label == "Convention" else _bundle([], [record])
    await import_project_knowledge(
        bundle=bundle, target_project_id=TARGET_PID,
        services=ImportServices(
            graph=lambda: (graph, MagicMock()), state=lambda: (state, MagicMock()), indexer=indexer,
        ),
    )
    rpc = graph.import_convention if label == "Convention" else graph.import_knowledge
    request = rpc.await_args.args[0]

    wire = " ".join(
        str(getattr(request, f.name))
        for f in dataclasses.fields(request) if f.name != "carried_state"
    )
    body = [f for f in carried_properties(fields) if f.prop in _BODY_PROPS]
    assert body, f"no carried body property on {label} — the walk would pass on nothing"
    missing = [f.prop for f in body if _body_token(f) not in wire]
    assert not missing, (
        f"{label} body properties the import request does not carry: {missing} — the bundle "
        "keeps them and the copy loses them; give the request a field and send it"
    )


# ---------------------------------------------------------------------------
# Hops 3–4 again — with the values the WRITER stores, not sentinels
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("scope", "conditions", "globs"),
    [
        ("path", None, ["scripts/hooks/**", "scripts/install-hooks.sh"]),
        ("entity", {"operator": "OR", "conditions": [{"type": "fqn_match", "pattern": "a/.*"}]}, None),
    ],
    ids=["path-rule", "entity-rule"],
)
def test_a_convention_as_its_writer_stores_it_survives_the_round_trip(
    scope: str, conditions: dict[str, Any] | None, globs: list[str] | None,
) -> None:
    """The sentinels above are chosen by each property's declared ``Kind``, so a property declared
    with the WRONG kind round-trips its sentinel and loses its real value. ``path_globs`` was
    declared an object; the writer stores a list; the encoder turned every list into ``null`` —
    every exported path rule lost its globs, with all the gates above green (2026-09-23, ADR-148).
    Here the record is what the writer (``_build_convention_props``) actually stores."""
    from graph_service.domain.conventions import _build_convention_props

    props = _build_convention_props(
        "Written rule", "Body", "must", "architecture",
        binding_conditions=conditions, scope=scope, project_id=SOURCE_PID,
        author_ids=[], path_globs=globs,
    )
    values: dict[str, Any] = {
        f.prop: str(props.get(f.prop) or "") for f in carried_properties(CONVENTION_FIELDS)
    }
    values["fqn"] = f"{SOURCE_PID}::convention/written-rule"
    imported = _bundle([RawConvention(**values)], []).conventions[0]
    assert imported.scope == scope
    assert (imported.path_globs or []) == (globs or [])
    assert imported.binding_conditions == conditions


def test_a_bundle_rendered_while_the_globs_were_nulled_still_parses() -> None:
    """Bundles rendered between ADR-111 and ADR-148 carry ``"path_globs": null`` for every path
    rule — the one value the object encoder could make of a list — and nightly backups are such
    bundles. The field is optional, so null reads as absent: a backup from that week restores its
    rules (without the globs it never carried) rather than failing as a whole."""
    record, _ = _sentinel_record(CONVENTION_FIELDS, RawConvention)
    raw = build_export_envelope(
        source=ExportSource(
            project_id=SOURCE_PID, project_name="source", canonical_url="https://example.test/s",
            repositories=(),
        ),
        exporter_mode="user_export",
        exporter_version="0.1.0",
        exported_at=datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC),
        conventions=[record],
        knowledge_entries=[],
        author_resolver=_resolver,
    )
    bundle = json.loads(raw)
    bundle["conventions"][0]["path_globs"] = None
    parsed = parse_bundle(json.dumps(bundle).encode())
    assert parsed.conventions[0].path_globs == []
