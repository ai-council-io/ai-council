"""The render report crosses five hops, or it is four columns nobody reads (Lever 4).

`knowledge_access_daily` now stores what the CLIENT reported doing with each hook
delivery — whole, quoted, named, not shown — beside `hook_count`, the server's record
of what it sent. The columns exist, the reconcile fills them, and 25 unit tests hold
the fold. None of that puts a number on a screen.

Between the aggregate and the panel stand five hops, every one of them a FILTER that
drops what it does not name, silently, with the tests on both sides green:

    repository.KnowledgeAccessRow      the producer
      -> telemetry KnowledgeAccessEntry (proto)   + read_path sets it
      -> rag AccessRow / MatchedAccess            + rejoin_access carries it
      -> rag KnowledgeAccessItem (proto)          + servicer sets it
      -> api-gateway /telemetry/knowledge-access  (a dict built key by key)
      -> ui KnowledgeAccessItem + MostReadKnowledgePanel

This exact chain has eaten a field before: `days_with_lost_events` died at the gateway
edge (AF-371) with every unit test passing, and the `matched_by` chain lost four fields
across four services. So the hops are asserted together, in one file, as a chain.

## The expectations are DERIVED, never listed

`RENDER_TIER_COLUMNS` is the one registry that says which tiers exist and what each is
called on the wire — the same mapping the reconcile writes with and the read path reads
back. Restating the four names here would make this gate agree with whatever the author
who forgot one also forgot; taking them from the registry makes a fifth tier fail every
hop until it is carried.

The anchor that keeps the derivation from passing vacuously is
`test_the_registry_still_names_the_four_tiers_it_was_written_for`: a positive control
with its answer known before the run.

## What this file does NOT check, by construction

That the numbers are RIGHT. The fold's arithmetic — one report counted once, a render
never moving `hook_count`, the cross-midnight blind spot — is held by
`tests/unit/test_telemetry_service/
test_a_report_of_what_was_shown_is_counted_apart_from_the_delivery.py`. This file only
answers whether a correct number reaches a reader, which is the half that has failed
here five times.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from ai_council_shared.telemetry.render_report import DELIVERY_COUNT_FIELDS
from ai_council_shared.tenant_scope import scope_every_company
from ai_council_telemetry.storage.knowledge_access_read_storage import (
    KnowledgeAccessReport,
    KnowledgeAccessRow,
)
from ai_council_telemetry.storage.rollup import RENDER_TIER_COLUMNS

REPO_ROOT = Path(__file__).resolve().parents[2]

#: What crosses every hop. Taken from `DELIVERY_COUNT_FIELDS` — the registry that says
#: what a delivery IS on this chain — rather than rebuilt out of the tier map, which is
#: only one part of it. Rebuilt, this tuple silently omitted whatever was not a tier,
#: and `unreportable_hook_count` (the deliveries no client could have reported on) would
#: have crossed no hop while every assertion here stayed green.
WIRE_FIELDS: tuple[str, ...] = DELIVERY_COUNT_FIELDS

#: Distinct on purpose. A mapping that mixes two tiers up, or reads one column into
#: another's field, is invisible when every fixture value is 1.
SAMPLE: dict[str, int] = {name: 10 + index for index, name in enumerate(WIRE_FIELDS)}

READ_AT = datetime(2026, 9, 8, 12, 0, tzinfo=UTC)

#: The day the tenant's first client reported a render. Distinct from every other date
#: here so a hop that carries the WRONG watermark — `collecting_since`, which sits
#: beside it and is also a `date | None` — fails instead of agreeing by coincidence.
REPORTS_SINCE = datetime(2026, 8, 30, tzinfo=UTC)
REPORTS_SINCE_DAY = REPORTS_SINCE.date()
COLLECTING_SINCE = date(2026, 7, 1)


def _producer_row() -> KnowledgeAccessRow:
    """One row shaped exactly as `list_knowledge_access` returns it."""
    return KnowledgeAccessRow(
        fqn="p::knowledge/decision/habc",
        access_count=SAMPLE["tool_count"] + SAMPLE["hook_count"],
        last_at=READ_AT,
        tool_count=SAMPLE["tool_count"],
        hook_count=SAMPLE["hook_count"],
        render={tier: SAMPLE[column] for tier, column in RENDER_TIER_COLUMNS.items()},
        unreportable_hook_count=SAMPLE["unreportable_hook_count"],
        silent_client_hook_count=SAMPLE["silent_client_hook_count"],
    )


def _producer_report(
    *, reports_since: date | None = REPORTS_SINCE_DAY,
) -> KnowledgeAccessReport:
    """The envelope `list_knowledge_access` returns, one row inside it.

    Parameterised on the watermark alone because that is the field under test: the
    default carries a day, and the `None` case is the state every install starts in.
    """
    return KnowledgeAccessReport(
        rows=[_producer_row()],
        collecting_since=COLLECTING_SINCE,
        reports_since=reports_since,
        frozen_days=0,
        days_with_lost_events=0,
        not_knowledge_count=0,
        not_knowledge_access_count=0,
    )


# ---------------------------------------------------------------------------
# The anchor
# ---------------------------------------------------------------------------


def test_the_registry_still_names_the_four_tiers_it_was_written_for() -> None:
    """The positive control, with its answer known before the run.

    Every assertion below is derived from `RENDER_TIER_COLUMNS`. If that registry were
    ever emptied — a refactor, a rename, an import that resolves to something else —
    each hop would be checked against nothing and pass by finding no fields rather than
    by carrying them. The four names are literal HERE and only here, for that reason.
    """
    assert set(RENDER_TIER_COLUMNS) == {"whole", "quoted", "named", "not_shown"}
    assert set(WIRE_FIELDS) == {
        "tool_count",
        "hook_count",
        "shown_whole",
        "shown_quoted",
        "shown_named",
        "not_shown",
        "unreportable_hook_count",
        # Added 2026-09-09. `unreportable` says a delivery could not be answered for;
        # this says WHY — the client said nothing all day, which the tenant-wide
        # watermark cannot see. Literal here on purpose: the anchor exists so that
        # widening the chain is a deliberate act rather than a silent one.
        "silent_client_hook_count",
    }


def test_the_producer_returns_every_one_of_them() -> None:
    """Hop zero: the row the rest of the chain is asked to carry.

    Asserted against the dataclass rather than against the fixture above, because a
    fixture is written by the same author as the assumption it stands for.
    """
    fields = KnowledgeAccessRow.__dataclass_fields__
    assert "tool_count" in fields
    assert "hook_count" in fields
    assert "render" in fields
    assert "unreportable_hook_count" in fields


# ---------------------------------------------------------------------------
# Hop 1 — telemetry-service: the message, and the handler that fills it
# ---------------------------------------------------------------------------


def test_the_telemetry_message_declares_every_one() -> None:
    from ai_council_proto.ai_council.telemetry.v1 import KnowledgeAccessEntry

    declared = set(KnowledgeAccessEntry.__dataclass_fields__)
    missing = set(WIRE_FIELDS) - declared
    assert not missing, (
        f"KnowledgeAccessEntry cannot carry {sorted(missing)} — the aggregate counts "
        "them and the wire between telemetry and rag-service has nowhere to put them"
    )


@pytest.mark.asyncio
async def test_the_telemetry_handler_puts_them_on_the_message() -> None:
    """EXECUTED, not read. A field declared on the message and never assigned reads
    as a confident zero, which is the same defect one line further along."""
    from ai_council_proto.ai_council.telemetry.v1 import ListKnowledgeAccessRequest
    from ai_council_telemetry.grpc_handlers.read_path import ReadPathHandler

    class _Repository:
        async def list_knowledge_access(
            self, **_kwargs: object,
        ) -> KnowledgeAccessReport:
            return _producer_report()

    handler = ReadPathHandler(_Repository())  # type: ignore[arg-type]
    response = await handler.list_knowledge_access(
        ListKnowledgeAccessRequest(scope=scope_every_company(), project_id="p"),
    )

    entry = response.entries[0]
    for name in WIRE_FIELDS:
        assert getattr(entry, name) == SAMPLE[name], (
            f"read_path did not carry {name} onto the message"
        )


# ---------------------------------------------------------------------------
# Hop 2 — rag-service: the rows it rejoins, and the message it answers with
# ---------------------------------------------------------------------------


def test_the_rag_rows_carry_every_one() -> None:
    from rag_service.knowledge_access import AccessRow, MatchedAccess

    for row_type in (AccessRow, MatchedAccess):
        missing = set(WIRE_FIELDS) - set(row_type.__dataclass_fields__)
        assert not missing, (
            f"{row_type.__name__} drops {sorted(missing)} — the rejoin is where the "
            "counts meet their titles, so a field absent here never reaches a reader"
        )


def test_the_rejoin_carries_them_onto_the_matched_entry() -> None:
    """EXECUTED. `rejoin_access` rebuilds each row as a `MatchedAccess`, field by
    field — the exact shape that drops whatever it does not name."""
    from rag_service.knowledge_access import AccessRow, KnowledgeCandidate, rejoin_access

    real_fqn = "a1000000-0000-4000-8000-000000000001::knowledge/decision/deadbeef"
    from ai_council_shared.telemetry.identifiers import safe_identifier

    identifier = safe_identifier(real_fqn)
    assert identifier, "the fixture FQN is not identifiable; nothing below could match"

    row = AccessRow(
        fqn=identifier,
        access_count=99,
        last_at=READ_AT,
        **SAMPLE,
    )
    matched, vanished, not_knowledge = rejoin_access(
        [row],
        [KnowledgeCandidate(fqn=real_fqn, title="T", type="decision")],
    )
    assert not vanished
    assert not not_knowledge
    for name in WIRE_FIELDS:
        assert getattr(matched[0], name) == SAMPLE[name], (
            f"the rejoin dropped {name} between the aggregate row and its title"
        )


def test_the_rag_message_declares_every_one() -> None:
    from ai_council_proto.ai_council.rag.v1 import KnowledgeAccessItem

    declared = set(KnowledgeAccessItem.__dataclass_fields__)
    missing = set(WIRE_FIELDS) - declared
    assert not missing, (
        f"KnowledgeAccessItem cannot carry {sorted(missing)} — this is the hop that "
        "swallowed `branches` three times and `matched_by` once"
    )


@pytest.mark.asyncio
async def test_the_rag_servicer_puts_them_on_the_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """EXECUTED against a fake of the composition, so the mapping under test is real."""
    from ai_council_proto.ai_council.rag.v1 import GetKnowledgeAccessReportRequest
    from rag_service import servicer as rag_servicer
    from rag_service.knowledge_access import AccessReport, MatchedAccess

    matched = MatchedAccess(
        fqn="p::knowledge/decision/abc",
        title="T",
        type="decision",
        access_count=99,
        last_at=READ_AT,
        **SAMPLE,
    )

    async def _fake_report(**_kwargs: object) -> AccessReport:
        return AccessReport(
            matched=[matched],
            vanished=[],
            not_knowledge=[],
            not_knowledge_unlisted_count=0,
            not_knowledge_unlisted_access_count=0,
            frozen_days=0,
            days_with_lost_events=0,
            reports_since=REPORTS_SINCE,
        )

    monkeypatch.setattr(rag_servicer, "build_access_report", _fake_report)

    service = object.__new__(rag_servicer.RagServiceImpl)
    response = await rag_servicer.RagServiceImpl.get_knowledge_access_report(
        service,
        GetKnowledgeAccessReportRequest(project_id="p", scope=scope_every_company()),
    )

    item = response.items[0]
    for name in WIRE_FIELDS:
        assert getattr(item, name) == SAMPLE[name], (
            f"the rag servicer built its item without {name}"
        )


# ---------------------------------------------------------------------------
# Hop 3 — api-gateway: a dict built key by key
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_gateway_returns_every_one() -> None:
    """EXECUTED through the real route. The body is assembled key by key, so a field
    the route does not name is absent from the JSON with nothing saying so."""
    from ai_council_proto.ai_council.common.v1 import Timestamp
    from ai_council_proto.ai_council.rag.v1 import (
        GetKnowledgeAccessReportResponse,
        KnowledgeAccessItem,
    )
    from httpx import ASGITransport, AsyncClient

    from tests.unit.api_gateway.routes.test_telemetry import _make_app, _make_pool

    rag = AsyncMock()
    rag.get_knowledge_access_report = AsyncMock(
        return_value=GetKnowledgeAccessReportResponse(
            items=[
                KnowledgeAccessItem(
                    fqn="p::knowledge/decision/abc",
                    title="T",
                    type="decision",
                    access_count=99,
                    last_at=Timestamp(seconds=int(READ_AT.timestamp())),
                    **SAMPLE,
                ),
            ],
        ),
    )
    app = _make_app(_make_pool(rag_stub=rag))

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        resp = await client.get("/api/v1/telemetry/knowledge-access?project_id=p-1")

    body = resp.json()
    assert resp.status_code == 200, body
    item = body["items"][0]
    for name in WIRE_FIELDS:
        assert item.get(name) == SAMPLE[name], (
            f"the gateway dropped {name} at the edge — the AF-371 defect exactly"
        )


# ---------------------------------------------------------------------------
# Hop 4 — the UI, which is the only surface a person actually looks at
# ---------------------------------------------------------------------------


def test_the_ui_type_declares_every_one() -> None:
    """TypeScript drops nothing at runtime, so the type is not a filter — it is the
    thing that makes the panel's use of these fields compile. A field missing here is
    a field the panel cannot render without an error."""
    src = (REPO_ROOT / "ui/src/features/telemetry/types/telemetry.ts").read_text()
    body = src.split("export interface KnowledgeAccessItem")[1].split("}")[0]
    for name in WIRE_FIELDS:
        assert f"{name}:" in body, (
            f"the UI's KnowledgeAccessItem does not declare {name}"
        )


def test_the_panel_renders_the_tiers_and_the_residual() -> None:
    """The last hop, and the one the whole chain exists for.

    Two things are asserted rather than one. The tiers must be READ — a field that
    reaches the browser and is never rendered is the same as one that never arrived
    (`a-computed-signal-must-be-rendered-where-it-is-read`). And the RESIDUAL —
    deliveries no report ever arrived for — must be computed and shown as unreported,
    never as a zero: an install whose hooks predate the render report has a residual
    equal to `hook_count`, and "shown 0 times" would be a claim about the entry made
    out of a missing client.
    """
    src = (
        REPO_ROOT / "ui/src/features/telemetry/components/MostReadKnowledgePanel.tsx"
    ).read_text()
    for name in WIRE_FIELDS:
        assert name in src, f"the panel never reads {name}"
    assert "unreported" in src.lower(), (
        "the panel does not name the residual, so a delivery nobody reported on reads "
        "as one that was shown zero times"
    )
    assert "unreportable" in src.lower(), (
        "the panel divides by `hook_count` and calls the whole residual unreported — "
        "so every delivery made before any client could report reads as a lost report, "
        "which on an install whose hooks predate the report is all of them"
    )


# ---------------------------------------------------------------------------
# The ENVELOPE field, which crosses the same five hops and is not a per-entry count
# ---------------------------------------------------------------------------
#
# `WIRE_FIELDS` above is a per-ENTRY roster: every one of those is a number on a row.
# `reports_since` is a fact about the whole listing, so no assertion above can see it
# — and it is the one field on this chain whose ABSENCE is the message. Unset means no
# client on this installation has ever reported a render, which is a different claim
# from "these deliveries predate the first report"; both leave every row with
# `unreportable_hook_count == hook_count` and a residual of zero, so a reader given
# only `entries` cannot tell a reporting channel that has NEVER worked from one that
# started after these deliveries went out. The sickest tenant would render as the
# healthiest, which is the defect `unreportable_hook_count` removed one layer down.
#
# Each hop is therefore asserted TWICE — carried when present, and absent when absent.
# The second half is the one that matters: an unset proto Timestamp is a message whose
# `seconds` is 0, so a hop that forwards it verbatim names 1970 as the day reporting
# began, and 1970 is before everything.


def test_the_telemetry_message_declares_the_watermark() -> None:
    from ai_council_proto.ai_council.telemetry.v1 import ListKnowledgeAccessResponse

    assert "reports_since" in ListKnowledgeAccessResponse.__dataclass_fields__, (
        "the telemetry response cannot carry the reporting watermark, so every reader "
        "below reads 'no client ever reported' and 'these predate the first report' "
        "as the same listing"
    )


@pytest.mark.asyncio
async def test_the_telemetry_handler_carries_the_watermark_and_its_absence() -> None:
    """EXECUTED, both states, against the real handler.

    The absent case is not a control here — it is the state of every installation
    until its first reporting client renders once, and it was this project's own
    state on 2026-09-09 with 46 365 deliveries recorded.
    """
    from ai_council_proto.ai_council.telemetry.v1 import ListKnowledgeAccessRequest
    from ai_council_telemetry.grpc_handlers.read_path import ReadPathHandler

    class _Repository:
        def __init__(self, reports_since: date | None) -> None:
            self._reports_since = reports_since

        async def list_knowledge_access(
            self, **_kwargs: object,
        ) -> KnowledgeAccessReport:
            return _producer_report(reports_since=self._reports_since)

    request = ListKnowledgeAccessRequest(scope=scope_every_company(), project_id="p")

    handler = ReadPathHandler(_Repository(REPORTS_SINCE_DAY))  # type: ignore[arg-type]
    carried = await handler.list_knowledge_access(request)
    assert carried.reports_since.seconds == int(REPORTS_SINCE.timestamp()), (
        "the handler did not put the reporting watermark on the message"
    )

    handler = ReadPathHandler(_Repository(None))  # type: ignore[arg-type]
    absent = await handler.list_knowledge_access(request)
    assert absent.reports_since.seconds == 0, (
        "the handler stamped a day on a tenant no client has ever reported for — "
        "naming a moment when reporting began where none did"
    )


def test_the_rag_report_declares_the_watermark() -> None:
    from rag_service.knowledge_access import AccessReport

    assert "reports_since" in AccessReport.__dataclass_fields__, (
        "the composition hop drops the watermark between the two proto messages"
    )


def test_the_rag_message_declares_the_watermark() -> None:
    from ai_council_proto.ai_council.rag.v1 import GetKnowledgeAccessReportResponse

    assert "reports_since" in GetKnowledgeAccessReportResponse.__dataclass_fields__


@pytest.mark.asyncio
async def test_the_rag_servicer_carries_the_watermark_and_its_absence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """EXECUTED. The servicer must leave the field unset rather than stamp the epoch."""
    from ai_council_proto.ai_council.rag.v1 import (
        GetKnowledgeAccessReportRequest,
        GetKnowledgeAccessReportResponse,
    )
    from rag_service import servicer as rag_servicer
    from rag_service.knowledge_access import AccessReport

    async def _answer(
        reports_since: datetime | None,
    ) -> GetKnowledgeAccessReportResponse:
        async def _fake_report(**_kwargs: object) -> AccessReport:
            return AccessReport(
                matched=[],
                vanished=[],
                not_knowledge=[],
                not_knowledge_unlisted_count=0,
                not_knowledge_unlisted_access_count=0,
                frozen_days=0,
                days_with_lost_events=0,
                reports_since=reports_since,
            )

        monkeypatch.setattr(rag_servicer, "build_access_report", _fake_report)
        service = object.__new__(rag_servicer.RagServiceImpl)
        return await rag_servicer.RagServiceImpl.get_knowledge_access_report(
            service,
            GetKnowledgeAccessReportRequest(project_id="p", scope=scope_every_company()),
        )

    carried = await _answer(REPORTS_SINCE)
    assert carried.reports_since.seconds == int(REPORTS_SINCE.timestamp())

    absent = await _answer(None)
    assert absent.reports_since.seconds == 0, (
        "the rag servicer stamped the epoch for a tenant that has never reported"
    )


@pytest.mark.asyncio
async def test_the_gateway_returns_the_watermark_and_null_for_its_absence() -> None:
    """EXECUTED through the real route, both states.

    `null` is the only honest JSON for "no client has ever reported". `_ts_to_float`
    would answer `0.0` here, and the panel would read that as a day on which reporting
    began — a channel that has worked, on an install where it never has.
    """
    from ai_council_proto.ai_council.common.v1 import Timestamp
    from ai_council_proto.ai_council.rag.v1 import GetKnowledgeAccessReportResponse
    from httpx import ASGITransport, AsyncClient

    from tests.unit.api_gateway.routes.test_telemetry import _make_app, _make_pool

    async def _body(response: GetKnowledgeAccessReportResponse) -> dict:
        rag = AsyncMock()
        rag.get_knowledge_access_report = AsyncMock(return_value=response)
        app = _make_app(_make_pool(rag_stub=rag))
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test",
        ) as client:
            resp = await client.get(
                "/api/v1/telemetry/knowledge-access?project_id=p-1",
            )
        assert resp.status_code == 200, resp.text
        return resp.json()

    carried = await _body(
        GetKnowledgeAccessReportResponse(
            reports_since=Timestamp(seconds=int(REPORTS_SINCE.timestamp())),
        ),
    )
    assert carried["reports_since"] == pytest.approx(REPORTS_SINCE.timestamp())

    absent = await _body(GetKnowledgeAccessReportResponse())
    assert absent["reports_since"] is None, (
        "the gateway turned an unset Timestamp into 1970 — the AF-371 edge again, "
        "except this time the field arrives and lies instead of vanishing"
    )


def test_the_ui_declares_and_reads_the_watermark() -> None:
    """The last hop. A field that reaches the browser and changes no sentence is the
    same as one that never arrived — and the sentence it changes is the one that today
    tells every reader their deliveries predate a report that does not exist."""
    types = (REPO_ROOT / "ui/src/features/telemetry/types/telemetry.ts").read_text()
    envelope = types.split("export interface KnowledgeAccessResponse")[1].split("}")[0]
    assert "reports_since" in envelope, (
        "the UI response type does not declare the reporting watermark"
    )

    panel = (
        REPO_ROOT / "ui/src/features/telemetry/components/MostReadKnowledgePanel.tsx"
    ).read_text()
    assert "reports_since" in panel, (
        "the panel never reads the watermark, so an install whose reporting channel "
        "has NEVER worked is told its deliveries predate the first render report"
    )


# ---------------------------------------------------------------------------
# The BUCKETS, which are counts about the listing rather than about an entry
# ---------------------------------------------------------------------------
#
# `rejoin_access` splits every aggregate row three ways: rejoined to a live entry,
# a knowledge identifier with no entry behind it (deleted or merged), and a row of
# another KIND entirely — a convention, today. The third exists because the second
# used to swallow it: measured live 2026-09-09 on project `a1000000`, 12 of 23
# unresolved rows were live conventions carrying 7 856 of the 12 136 reads the panel
# was reporting as belonging to entries that no longer exist.
#
# Splitting the bucket in the producer fixed the false claim and created a second,
# quieter one: `not_knowledge` crossed no hop, so those 7 856 reads left the panel
# altogether. A row that is neither shown nor accounted for is exactly the shape
# `a-computed-signal-must-be-rendered-where-it-is-read` forbids — the count is
# computed, and the reader is told nothing.
#
# Derived from the report dataclass, never listed: a fourth bucket added tomorrow
# fails every hop below until it is carried.


def _unresolved_buckets() -> tuple[str, ...]:
    """Every bucket of rows the report could NOT rejoin to a title.

    Read off `AccessReport`'s annotations rather than named here. `matched` is
    excluded by its element type (`MatchedAccess`, a row that HAS a title), so the
    derivation follows the meaning rather than a list somebody maintains.
    """
    from rag_service.knowledge_access import AccessReport

    return tuple(
        name
        for name, field in AccessReport.__dataclass_fields__.items()
        if "list[AccessRow]" in str(field.type).replace(" ", "")
    )


def _bucket_fields(bucket: str) -> tuple[str, str]:
    return f"{bucket}_count", f"{bucket}_access_count"


def test_the_report_still_names_the_two_unresolved_buckets() -> None:
    """The anchor, with its answer known before the run.

    Every assertion below is derived from `_unresolved_buckets`. If the annotation
    string ever changes shape — a rename, an alias, `from __future__` rendering it
    differently — the derivation returns nothing and each hop is checked against an
    empty set, which passes by finding no fields rather than by carrying them.
    """
    assert set(_unresolved_buckets()) == {"vanished", "not_knowledge"}


def test_the_rag_message_declares_both_buckets() -> None:
    from ai_council_proto.ai_council.rag.v1 import GetKnowledgeAccessReportResponse

    declared = set(GetKnowledgeAccessReportResponse.__dataclass_fields__)
    for bucket in _unresolved_buckets():
        missing = [name for name in _bucket_fields(bucket) if name not in declared]
        assert not missing, (
            f"the rag response cannot carry {missing} — rows the rejoin put in "
            f"`{bucket}` are counted by the producer and have nowhere to go"
        )


@pytest.mark.asyncio
async def test_the_rag_servicer_counts_both_buckets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """EXECUTED. Distinct sizes and distinct access counts, so a servicer that reads
    one bucket into the other's field fails instead of agreeing by coincidence."""
    from ai_council_proto.ai_council.rag.v1 import GetKnowledgeAccessReportRequest
    from rag_service import servicer as rag_servicer
    from rag_service.knowledge_access import AccessReport, AccessRow

    def _rows(count: int, each: int) -> list[AccessRow]:
        return [
            AccessRow(
                fqn=f"p::x/{index}", access_count=each, last_at=READ_AT,
                **{name: 0 for name in WIRE_FIELDS},
            )
            for index in range(count)
        ]

    sizes = {"vanished": (2, 7), "not_knowledge": (3, 11)}

    async def _fake_report(**_kwargs: object) -> AccessReport:
        return AccessReport(
            matched=[],
            vanished=_rows(*sizes["vanished"]),
            not_knowledge=_rows(*sizes["not_knowledge"]),
            not_knowledge_unlisted_count=0,
            not_knowledge_unlisted_access_count=0,
            frozen_days=0,
            days_with_lost_events=0,
            reports_since=REPORTS_SINCE,
        )

    monkeypatch.setattr(rag_servicer, "build_access_report", _fake_report)

    service = object.__new__(rag_servicer.RagServiceImpl)
    response = await rag_servicer.RagServiceImpl.get_knowledge_access_report(
        service,
        GetKnowledgeAccessReportRequest(project_id="p", scope=scope_every_company()),
    )

    for bucket in _unresolved_buckets():
        rows, each = sizes[bucket]
        count_field, access_field = _bucket_fields(bucket)
        assert getattr(response, count_field) == rows, (
            f"the servicer did not count the rows in `{bucket}`"
        )
        assert getattr(response, access_field) == rows * each, (
            f"the servicer did not sum the reads in `{bucket}`"
        )


@pytest.mark.asyncio
async def test_the_gateway_returns_both_buckets() -> None:
    """EXECUTED through the real route, which assembles its body key by key."""
    from ai_council_proto.ai_council.rag.v1 import GetKnowledgeAccessReportResponse
    from httpx import ASGITransport, AsyncClient

    from tests.unit.api_gateway.routes.test_telemetry import _make_app, _make_pool

    # `dict[str, Any]`, not `dict[str, int]`: pyright checks a `**` unpack against
    # EVERY parameter of the target, and this message also carries a `Timestamp`
    # (`reports_since`) that no key here names. The values really are counts.
    sample: dict[str, Any] = {
        name: 20 + index
        for index, bucket in enumerate(_unresolved_buckets())
        for name in _bucket_fields(bucket)
    }
    # Set by name rather than unpacked into the constructor: `**sample` is a
    # `dict[str, int]`, so pyright must assume it could supply ANY parameter — and
    # `reports_since` is a `Timestamp`, which an int is not. Assigning after
    # construction keeps the field list derived while letting the type checker see
    # one assignment per int field.
    message = GetKnowledgeAccessReportResponse(items=[])
    for name, value in sample.items():
        setattr(message, name, value)
    rag = AsyncMock()
    rag.get_knowledge_access_report = AsyncMock(return_value=message)
    app = _make_app(_make_pool(rag_stub=rag))

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        resp = await client.get("/api/v1/telemetry/knowledge-access?project_id=p-1")

    body = resp.json()
    assert resp.status_code == 200, body
    for name, value in sample.items():
        assert body.get(name) == value, (
            f"the gateway dropped {name} at the edge — the AF-371 defect exactly"
        )


def test_the_ui_declares_and_names_both_buckets() -> None:
    """The last hop. A bucket the panel does not name is a population of reads the
    reader is never told about — and here it is the larger of the two."""
    types = (REPO_ROOT / "ui/src/features/telemetry/types/telemetry.ts").read_text()
    envelope = types.split("export interface KnowledgeAccessResponse")[1].split("}")[0]
    panel = (
        REPO_ROOT / "ui/src/features/telemetry/components/MostReadKnowledgePanel.tsx"
    ).read_text()

    for bucket in _unresolved_buckets():
        for name in _bucket_fields(bucket):
            assert name in envelope, f"the UI response type does not declare {name}"
        assert any(name in panel for name in _bucket_fields(bucket)), (
            f"the panel never reads `{bucket}`, so those reads are absent from the "
            "only surface a person looks at"
        )
