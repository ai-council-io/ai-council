"""Rejoining hashed access counts to the entries they belong to (AM-2.3.b-2-a).

Telemetry records what was delivered, but AM-2.2 keeps only
``<pid>::knowledge/<type>/h<digest>``: no title, because a title is project content
and that table's contract forbids content. The aggregate alone therefore cannot
answer the question an operator asks — "which entries do agents actually read".

The rejoin is what makes that hash a live identifier rather than a dead end. The
digest is unsalted, so hashing a candidate FQN out of the graph reproduces it
exactly. That property was chosen deliberately when the identifier rule was
decided; this module is where it pays off.

## Why this lives in rag-service

The report is telemetry counts joined with graph titles — composition across two
services, i.e. business logic, and the "No smart API gateway" convention keeps that
out of the gateway. rag-service already owns knowledge semantics and already talks
to graph-service, and telemetry-service calls neither of them, so no dependency
cycle appears.

## Two failure modes that would each produce a plausible screen

**A count for an entry that no longer exists.** Entries get deleted and merged while
the aggregate keeps counting the old identifier — that is the whole point of an
aggregate that outlives its source. "Something now gone was read 40 times" is a real
fact, but it is not a row you can put a title on, so it is returned separately
rather than dropped (which would under-report reading) or shown as a hash (which
would put a meaningless string on the screen).

**A match on the digest alone.** The identifier retains the entry TYPE precisely so
the join has more than one field to agree on.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Protocol, TypeVar

from ai_council_shared.telemetry.identifiers import identifier_kind, safe_identifier
from ai_council_shared.telemetry.render_report import (
    DeliveryCounts,
    delivery_counts,
)
from ai_council_shared.tenant_scope import TenantScope

if TYPE_CHECKING:
    from ai_council_proto.ai_council.graph.v1 import GraphServiceStub
    from ai_council_proto.ai_council.telemetry.v1 import ListKnowledgeAccessResponse

__all__ = [
    "AccessReport",
    "AccessRow",
    "AddressSubject",
    "build_access_report",
    "KnowledgeCandidate",
    "knowledge_candidates",
    "MatchedAccess",
    "ResolvedAddress",
    "rejoin_access",
    "resolve_addresses",
    "resolve_feed_addresses",
]


@dataclass(frozen=True)
class AccessRow(DeliveryCounts):
    """One row of the aggregate, keyed the way telemetry stores it (hashed).

    The seven inherited counts break `access_count` down: which channel delivered the
    entry, what the client reported doing with the hook half, and how much of that half
    no client could have reported on at all. They are carried rather than used here —
    this service rejoins counts to titles and computes nothing from them — but a hop
    that does not DECLARE a field drops it, and the panel is four hops further on.
    """

    fqn: str
    access_count: int
    last_at: datetime


@dataclass(frozen=True)
class KnowledgeCandidate:
    """An entry as the graph knows it — real FQN, readable title."""

    fqn: str
    title: str
    type: str


@dataclass(frozen=True)
class MatchedAccess(DeliveryCounts):
    """An access count with the entry it belongs to."""

    fqn: str
    title: str
    type: str
    access_count: int
    last_at: datetime


@dataclass(frozen=True)
class AccessReport:
    """What the composition hop hands the servicer: rows plus how to read them.

    A record rather than a tuple, and the reason is the fourth field. `frozen_days`
    and `days_with_lost_events` are ints that mean the same kind of thing, so a swap
    between them would at least be a swap between two counts; `reports_since` is a
    `datetime | None` standing beside them whose None is load-bearing. Positional
    unpacking of five values, two of which the reader must not confuse, is a shape
    that type-checks while meaning something else — and this hop already lost a field
    once with every test green (AF-371).
    """

    #: Rows whose hashed identifier was rejoined to a live entry, most-read first.
    matched: list[MatchedAccess]
    #: Counts whose entry no longer exists. A fact, not an error — the aggregate
    #: outlives its subject by design.
    #: Knowledge identifiers with no live entry behind them — genuinely deleted or
    #: merged. The aggregate outlives its subject by design, so this is normal and is
    #: reported rather than dropped.
    vanished: list[AccessRow]
    #: Rows this report cannot resolve because they name a DIFFERENT kind — a
    #: convention, today. They exist; they were simply never knowledge entries, so
    #: counting them as vanished asserts a deletion that did not happen.
    not_knowledge: list[AccessRow]
    #: Addresses of another kind that telemetry counted and did NOT list, and their reads —
    #: since KR-50 it lists knowledge only and spends `limit` on it. Disjoint from
    #: `not_knowledge` above by construction (that bucket holds listed rows), so a reader
    #: adds the two: the bucket is the rejoin's say on what telemetry listed, these the rest.
    not_knowledge_unlisted_count: int
    not_knowledge_unlisted_access_count: int
    #: Days the aggregate can no longer recompute: their raw events are gone (AF-89).
    frozen_days: int
    #: Days a recorded ingest gap overlaps, so the reconciler counted less than
    #: happened and no re-run recovers it — those events never arrived (AF-371).
    days_with_lost_events: int
    #: The earliest day any client reported a render. `None` means no client has EVER
    #: reported here, which is NOT "these deliveries predate the first report": both
    #: states leave every row fully unreportable with a zero residual, so a reader
    #: given only the rows cannot tell a reporting channel that has never worked from
    #: one that started after these deliveries went out.
    reports_since: datetime | None


#: The one kind this report can put a title on. Named rather than inlined so the
#: matcher's declared competence and the branch that acts on it cannot drift apart.
_RESOLVABLE_KIND = "knowledge"


class _Addressable(Protocol):
    """Anything an address can name: it carries an FQN the identifier rule can hash."""

    @property
    def fqn(self) -> str: ...


_Subject = TypeVar("_Subject", bound=_Addressable)


def _by_identifier(subjects: Iterable[_Subject]) -> dict[str, _Subject]:
    """Hash each subject's FQN ONCE and key it by the form telemetry stored.

    The one implementation of the join both readers here need — the most-read panel's
    rejoin and the feed's address lookup. A second spelling of it is not a style
    question: this rejoin has already paid for one (`identifier_kind` exists because two
    readers of one identifier grammar disagreed, and the panel reported 12 live
    conventions as deleted entries for 7 856 reads).

    Hashing once is also the cost model. Both callers ask about many addresses against a
    base of thousands of entries — 1 937 addresses against 3 350 entries at the largest
    measured — so the nested loop the shape invites would turn a dashboard panel and a
    feed into CPU burners. Shape pinned by a test in each caller's own file.

    A subject whose FQN the identifier rule refuses (anything that is not project-scoped)
    is absent from the map rather than keyed under "": it could never be asked about.
    """
    out: dict[str, _Subject] = {}
    for subject in subjects:
        identifier = safe_identifier(subject.fqn)
        if identifier:
            out[identifier] = subject
    return out


@dataclass(frozen=True)
class AddressSubject:
    """A thing an address can name, as the graph knows it — a knowledge entry or a rule.

    `type` is the entry's type (`note`, `decision`, …) and is empty for a convention,
    whose identifier carries no type segment. One shape for both kinds deliberately: the
    two travel the same telemetry fields, and a reader that models only one of them is
    the reader that labels the other with its own inability.
    """

    fqn: str
    title: str
    type: str


@dataclass(frozen=True)
class ResolvedAddress:
    """One address with what it names.

    `address` is carried back because the caller's rows are keyed by it: a feed that had
    to re-hash to join would need the identifier rule implemented a second time, in the
    browser.
    """

    address: str
    fqn: str
    title: str
    type: str
    #: `knowledge` or `convention`, read off the address's own grammar rather than
    #: inferred from the shape of the fqn — `identifier_kind` is where that question has
    #: its one answer.
    kind: str


def resolve_addresses(
    addresses: list[str],
    subjects: list[AddressSubject],
) -> tuple[list[ResolvedAddress], list[str], list[str]]:
    """Resolve hashed addresses; return ``(resolved, vanished, unresolvable_kind)``.

    ## What it does NOT do

    It resolves only the kinds its caller supplied candidates for. An address of any
    other kind is separated BY NAME rather than labelled with this function's inability
    — the rule the base wrote after a knowledge-only matcher put 221 convention
    impressions in a bucket meaning the opposite of what had happened
    (`knowledge/decision/140b6657ac9a4397a464d13f54054769`).

    It also says nothing about WHY a resolvable address has no subject. Deleted, merged,
    or belonging to a branch this reader cannot see all arrive as `vanished`; the address
    is the only thing left of it either way.

    Order is the order asked, so a caller can zip its rows against the answer, and each
    address is answered at most once even when its rows repeat it.
    """
    by_identifier = _by_identifier(subjects)
    # What this call may SAY SOMETHING about, derived from the candidates it was given
    # rather than from a list somebody keeps: the kinds actually present among the
    # subjects. A project with no conventions therefore answers "I hold nothing of that
    # kind" for a convention address instead of "that rule was deleted" — the second is a
    # claim about the world, and nothing here could support it. Same for an address of a
    # kind nobody fetches candidates for at all, such as a code entity.
    competence = {
        kind for kind in (identifier_kind(subject.fqn) for subject in subjects) if kind
    }

    resolved: list[ResolvedAddress] = []
    vanished: list[str] = []
    unresolvable_kind: list[str] = []
    seen: set[str] = set()
    for address in addresses:
        if not address or address in seen:
            continue
        seen.add(address)
        kind = identifier_kind(address)
        subject = by_identifier.get(address)
        if subject is not None:
            resolved.append(
                ResolvedAddress(
                    address=address,
                    fqn=subject.fqn,
                    title=subject.title,
                    type=subject.type,
                    kind=kind,
                ),
            )
        elif kind in competence:
            # A kind we hold candidates for, with nothing behind this address.
            vanished.append(address)
        else:
            unresolvable_kind.append(address)
    return resolved, vanished, unresolvable_kind


def rejoin_access(
    rows: list[AccessRow],
    candidates: list[KnowledgeCandidate],
) -> tuple[list[MatchedAccess], list[AccessRow], list[AccessRow]]:
    """Match aggregate rows to entries; return ``(matched, vanished, not_knowledge)``.

    ## What it does NOT do

    It resolves KNOWLEDGE identifiers only, because that is all the candidate list
    holds — `knowledge_candidates` never returns a convention. So a row of any other
    kind is separated by name rather than being labelled with this function's own
    inability. That is the rule the base already wrote for a matcher one layer over
    (`knowledge/decision/140b6657ac9a4397a464d13f54054769`), after conventions mixed
    into a knowledge-only matcher put 221 impressions in a bucket meaning the
    opposite of what happened.

    Measured here 2026-09-09, project `a1000000`, the panel's own top 100: 12 of the
    23 unresolved rows were live conventions carrying 7 856 of the 12 136 reads the
    panel was attributing to deleted entries.

    Matched rows are ordered by access count, descending — the report exists to
    answer "what is read most". Entries that nobody read are simply absent: a zero
    row would be indistinguishable from one whose accesses were lost with a dropped
    partition, and those are different facts.

    Each candidate is hashed exactly once, so the cost is O(rows + candidates). The
    obvious nested loop would turn a dashboard panel into a CPU burner on a project
    with thousands of entries.
    """
    # The shared join (`_by_identifier`), not a second spelling of it: the feed's address
    # lookup asks the same question, and the two must not drift.
    by_identifier = _by_identifier(candidates)

    matched: list[MatchedAccess] = []
    vanished: list[AccessRow] = []
    not_knowledge: list[AccessRow] = []
    for row in rows:
        candidate = by_identifier.get(row.fqn)
        if candidate is None:
            # Which of the two absences this is, decided by the identifier's own
            # grammar rather than by a list of kinds somebody maintains.
            if identifier_kind(row.fqn) == _RESOLVABLE_KIND:
                vanished.append(row)
            else:
                not_knowledge.append(row)
            continue
        matched.append(
            MatchedAccess(
                fqn=candidate.fqn,
                title=candidate.title,
                type=candidate.type,
                access_count=row.access_count,
                last_at=row.last_at,
                # Spread, not listed. This is a field-by-field rebuild -- the shape that
                # silently drops whatever it does not name -- and the counts have no
                # reader in this service, so nothing here would notice their absence.
                **delivery_counts(row),
            ),
        )

    matched.sort(key=lambda m: (-m.access_count, m.fqn))
    return matched, vanished, not_knowledge


#: How long one pull of a project's entries and rules may answer later polls of the feed.
#:
#: A pull is `knowledge_candidates` and `get_conventions`; what each cost when the hold was set, and since the
#: narrow read (KR-54), is measured in `knowledge/decision/60b2b7b8fb43404194610a1fc3beace5`. The hold is 120 s
#: because a hold has to outlive the feed it serves, or it is never warm (same entry).
#:
#: What the hold costs: a title may be up to two minutes out of date. The claim that is never allowed to go stale —
#: "this entry no longer exists" — is bought with a fresh pull (`revalidated`), so the window can name an entry
#: deleted a minute ago, never deny one that is there.
CANDIDATES_HELD_FOR_S = 120.0


@dataclass(frozen=True)
class _HeldCandidates:
    """One project's entries and rules, with what we are allowed to conclude from them."""

    subjects: list[AddressSubject]
    pulled_at: float
    #: Whether this list has already been pulled again because something did not match it.
    #: A held list may make a title LATE; it may never make an entry look DELETED, so the
    #: first address it cannot match re-pulls before anything is called vanished. Once that
    #: has happened the list is trusted until it expires — otherwise a feed carrying one
    #: deleted entry (the ordinary case) would pay the whole fetch again on every chunk.
    revalidated: bool = False


_held_candidates: dict[str, _HeldCandidates] = {}
#: One waiter per project: the feed's chunks arrive together, and without this each of them
#: would find an empty cache and pull the project's lists of its own.
_candidate_pulls: dict[str, asyncio.Lock] = {}


def forget_project_candidates(project_id: str | None = None) -> None:
    """Drop what is held for *project_id*, or for every project when none is named."""
    if project_id is None:
        _held_candidates.clear()
        return
    _held_candidates.pop(project_id, None)


async def knowledge_candidates(graph: GraphServiceStub, project_id: str) -> list[KnowledgeCandidate]:
    """Every knowledge entry graph-service lists for the project, as fqn, title and type — the one read of them both
    the access panel and the MCP Live feed make.

    `ListKnowledgeTitles` is the listing's selection with four properties of each entry (KR-54, KR-55), of which
    these readers take three — the content hash is the vector reconcile's: the listing they used before carried
    9 775 667 characters and 14 statements for ai_council on 2026-11-17, its review positions read by nobody here.
    Read WITHOUT a caller, like the listing it replaces: it answers for the project, and who may see the titles is
    decided by whoever shows them.
    """
    from ai_council_proto.ai_council.graph.v1 import ListKnowledgeRequest  # noqa: PLC0415

    answer = await graph.list_knowledge_titles(ListKnowledgeRequest(project_id=project_id))
    return [
        KnowledgeCandidate(fqn=str(entry["fqn"]), title=str(entry.get("title", "")), type=str(entry.get("type", "")))
        for entry in json.loads(answer.json_payload or "{}").get("entries") or []
        if entry.get("fqn")
    ]


async def _pull_candidates(graph_host: str, project_id: str) -> list[AddressSubject]:
    """Both candidate lists, straight from graph-service.

    BOTH kinds, and that is the point rather than an implementation detail. Measured
    2026-10-15 over the last 2 000 calls on the stand, `delivered_knowledge` carried 1 903
    knowledge addresses and 97 convention ones; a resolver given only knowledge candidates
    would answer "that entry no longer exists" for each of those 97, which is exactly the
    false sentence the access panel used to put on screen for 12 live rules.

    Two plain unary calls, so both take the generic transport default: neither carries an
    application-level budget and neither is a stream.
    """
    from ai_council_proto.ai_council.graph.v1 import (  # noqa: PLC0415
        GraphServiceStub,
        ProjectRequest,
    )
    from ai_council_shared.grpc_client import (  # noqa: PLC0415
        close_channel_safely,
        create_stub,
    )

    graph, channel = create_stub(GraphServiceStub, graph_host)
    try:
        entries = await knowledge_candidates(graph, project_id)
        ruled = await graph.get_conventions(ProjectRequest(project_id=project_id))
    finally:
        await close_channel_safely(channel)

    subjects = [AddressSubject(fqn=entry.fqn, title=entry.title, type=entry.type) for entry in entries]
    rules = json.loads(ruled.json_payload or "{}").get("conventions") or []
    subjects.extend(
        # A convention's readable name is `name`, and its identifier carries no type
        # segment — hence the empty `type`, rather than a word invented here.
        AddressSubject(fqn=str(rule.get("fqn", "")), title=str(rule.get("name", "")), type="")
        for rule in rules
        if rule.get("fqn")
    )
    return subjects


async def _project_candidates(
    graph_host: str,
    project_id: str,
    *,
    stale: _HeldCandidates | None = None,
) -> tuple[_HeldCandidates, bool]:
    """What is held for this project, pulling it when nothing fresh is held.

    Returns the list and whether THIS call pulled it, because the two answer different
    questions: a list pulled a moment ago is as current as the graph can make it, and an
    address it cannot match is genuinely gone. A list that was already being held is the
    one that has to be checked again before saying so.

    Passing *stale* asks for a pull past what is held — the revalidation an unmatched
    address demands. The waiter is taken either way, so chunks arriving together share one
    pull instead of racing into five.
    """
    lock = _candidate_pulls.setdefault(project_id, asyncio.Lock())
    async with lock:
        held = _held_candidates.get(project_id)
        if held is not None and held is not stale:
            if time.monotonic() - held.pulled_at < CANDIDATES_HELD_FOR_S:
                return held, False
            # Older than it may answer for. Keeping a deleted entry's title on screen for
            # half a minute is cheap; keeping it for an afternoon is the panel lying.
            _held_candidates.pop(project_id, None)
        pulled = _HeldCandidates(
            subjects=await _pull_candidates(graph_host, project_id),
            pulled_at=time.monotonic(),
            # Whether this pull WAS a revalidation: if it was, the next chunk carrying the
            # same dead address must not buy another one.
            revalidated=stale is not None,
        )
        _held_candidates[project_id] = pulled
        return pulled, True


async def resolve_feed_addresses(
    *,
    graph_host: str,
    project_id: str,
    addresses: list[str],
) -> tuple[list[ResolvedAddress], list[str], list[str]]:
    """Resolve *addresses* against the project's entries and rules.

    ## What it does NOT do

    It does not pull the project for every chunk any more, and the price of that is a
    bounded staleness: a title may be up to `CANDIDATES_HELD_FOR_S` seconds out of date, so
    an entry deleted in the last half-minute can still be shown by name. The opposite
    mistake is NOT allowed — see `revalidated`: nothing is called vanished from a list that
    has not been pulled again since something failed to match it. Within one held list the
    revalidation happens once, so an entry WRITTEN during that window and asked about after
    the revalidation reads as gone until the list expires; the feed polls, and the next poll
    corrects it.

    Visibility: the lists are read WITHOUT a caller, like the most-read panel's, so this
    answers for the project rather than for a person. Its one reader today is MCP Live,
    which an administrator opens; a per-person view would have to pass the caller down and
    is not what the feed asks.
    """
    if not addresses:
        # Nothing asked, nothing fetched: an empty feed must not cost a project's whole
        # entry list.
        return [], [], []

    held, pulled_now = await _project_candidates(graph_host, project_id)
    resolved, vanished, unresolvable = resolve_addresses(addresses, held.subjects)
    if vanished and not pulled_now and not held.revalidated:
        # Something did not match a list we were already HOLDING. "This entry no longer
        # exists" is a claim about the world — the access panel has made it falsely for
        # twelve live rules — so the list is pulled again before the claim is made, once
        # per held list: a feed whose addresses include one deleted entry is the ordinary
        # case, and it must not pay the pull on every chunk.
        held, _ = await _project_candidates(graph_host, project_id, stale=held)
        resolved, vanished, unresolvable = resolve_addresses(addresses, held.subjects)
    return resolved, vanished, unresolvable


async def build_access_report(
    *,
    telemetry_host: str,
    graph_host: str,
    project_id: str,
    scope: TenantScope,
    limit: int,
) -> AccessReport:
    """Fetch both sides and rejoin them; also carry how much of it is frozen.

    Two plain unary calls, so both take the generic transport default: neither
    carries an application-level time budget, and neither is a stream.

    The last two values are both COVERAGE, and they answer DIFFERENT losses on the
    same data. `frozen_days` counts days the aggregate can no longer recompute because
    their raw events are gone (AF-89). `days_with_lost_events` counts days a recorded
    ingest gap overlaps, so the reconciler counted less than happened and no re-run
    recovers it — those events never arrived at all (AF-371).

    Both travel rather than being dropped, for the reason the vanished counts above
    do: the panel is where this aggregate is READ, and a number that never leaves the
    server is a number nobody sees. And BOTH, not one — a reader shown only the first
    reads "nothing is frozen" as "these numbers are whole", which is exactly how one
    coverage figure makes another loss invisible.

    `reports_since` travels for a third reason again. The two above are counts, and a
    count that stops travelling reads as zero; this one is a watermark whose ABSENCE
    is the fact, and absence cannot be reconstructed downstream at all. A tenant no
    client has ever reported for and a tenant whose deliveries all predate its first
    report produce identical rows — both leave every row's whole hook count
    unreportable and its residual at zero — so the reader that is not told which of
    the two it is has to guess, and either guess renders the sickest tenant as the
    healthiest or a working channel as one that was never installed.

    This hop is held by `tests/unit/test_rag/
    test_the_composition_hop_carries_both_coverage_figures.py`, written after a
    mutation replacing the forwarded figure with `0` left 1000 rag tests green.
    """
    from ai_council_proto.ai_council.graph.v1 import GraphServiceStub  # noqa: PLC0415
    from ai_council_proto.ai_council.telemetry.v1 import (  # noqa: PLC0415
        ListKnowledgeAccessRequest,
        TelemetryServiceStub,
    )
    from ai_council_shared.grpc_client import (  # noqa: PLC0415
        close_channel_safely,
        create_stub,
    )

    stub, channel = create_stub(TelemetryServiceStub, telemetry_host)
    try:
        access = await stub.list_knowledge_access(
            ListKnowledgeAccessRequest(
                scope=scope, project_id=project_id, limit=limit,
            ),
        )
    finally:
        await close_channel_safely(channel)

    rows = [
        AccessRow(
            fqn=entry.fqn,
            access_count=entry.access_count,
            last_at=_ts_to_datetime(entry.last_at),
            **delivery_counts(entry),
        )
        for entry in access.entries
    ]
    if not rows:
        # Nothing was read, so there is nothing to look titles up for. Skipping the
        # graph call keeps an empty dashboard panel from costing a full entry list.
        return _report(access, [], [], [])

    graph, graph_channel = create_stub(GraphServiceStub, graph_host)
    try:
        candidates = await knowledge_candidates(graph, project_id)
    finally:
        await close_channel_safely(graph_channel)
    return _report(access, *rejoin_access(rows, candidates))


def _report(
    access: ListKnowledgeAccessResponse,
    matched: list[MatchedAccess],
    vanished: list[AccessRow],
    not_knowledge: list[AccessRow],
) -> AccessReport:
    """The report: the rejoin's three buckets, and every figure telemetry's answer carries beside its rows.

    One place for both returns of `build_access_report`, because each return is a place a figure can stop
    existing. BOTH coverage figures travel, not just the one this service once knew about — they answer
    different losses on the same data (AF-371): the raw behind these days was erased, or a recorded ingest
    gap overlaps them and the reconciler counted less than happened. So do the reporting watermark and what
    telemetry counted and did not list (KR-50): a project whose reads all went to its rules lists nothing,
    and the panel's one line about it is that count.
    """
    return AccessReport(
        matched=matched,
        vanished=vanished,
        not_knowledge=not_knowledge,
        not_knowledge_unlisted_count=access.not_knowledge_count,
        not_knowledge_unlisted_access_count=access.not_knowledge_access_count,
        frozen_days=access.frozen_days,
        days_with_lost_events=access.days_with_lost_events,
        reports_since=_reports_since(access),
    )


def _reports_since(access: object) -> datetime | None:
    """The reporting watermark, or `None` when no client has ever reported.

    An unset proto Timestamp arrives as a message whose `seconds` is 0, not as an
    absent attribute — so "never" and "the epoch" are the same bytes unless something
    reads the zero as the absence it is. That is done HERE, once, rather than at each
    reader: the panel and the gateway would each have to know the encoding, and a
    reader that forgets it prints a 1970 date next to a coverage claim.
    """
    stamp = getattr(access, "reports_since", None)
    seconds = int(getattr(stamp, "seconds", 0) or 0)
    if not seconds:
        return None
    return datetime.fromtimestamp(seconds, tz=UTC)


def _ts_to_datetime(value: object) -> datetime:
    """Proto timestamp to datetime, tolerant of an absent one."""
    seconds = int(getattr(value, "seconds", 0) or 0)
    nanos = int(getattr(value, "nanos", 0) or 0)
    return datetime.fromtimestamp(seconds + nanos / 1e9, tz=UTC)
