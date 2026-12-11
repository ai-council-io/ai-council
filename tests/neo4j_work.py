"""The work a graph pass costs, counted by the database rather than timed (KR-21, ADR-195).

A comparison of two passes by their seconds judges noise on this machine: one warmed pass over the
same world took 0.6 s or 2 s (2026-10-28), so the ratio of two such passes moved from 0.32x to 1.37x
on the same code, at any slack. What the database counts does not move with the machine: `PROFILE`
returns the plan a statement ran on, every operator with the store accesses it made (`dbHits`).

`WorkCountingRepository` is graph-service's own repository with every statement it issues — through
`query`, `query_readonly` and a `write_transaction` — run as `PROFILE <statement>` in the same session
or transaction while a count is open. PROFILE executes the statement: what it writes lands and what
it returns is returned. Two numbers are counted, and a judge needs both:

- **statements** — a statement per position is a round trip per position, and it can cost the same
  db hits as the one statement it replaced;
- **db hits** — a statement that reads every position for every position is still one statement.

What it does NOT count: index DDL (`_ensure_label_index` runs in a session of its own, once per
label and process — not the work of a pass), and anything issued around the repository through a
bare driver. `PROFILE` cannot run `CALL … IN TRANSACTIONS`; no path counted here issues one.

What it requires of the store (KR-24): the schema the product writes. A count names its world —
`counting(project_id)` — and is refused when a type of that world's nodes has no fqn index, because
the product's write path gives every type one and a count on a store without it measures a plan the
product never runs. Build a world's nodes inside `write_transaction(<their labels>)`, which ensures
the indexes as the product does; the refusal names the label that was forgotten.

What it names rather than refuses (KR-24): the tokens the store has never seen. A statement reading a
property key or relationship type nothing has written yet pays an access per row it reads, and a
fresh installation is exactly such a store, so the count goes on and says so — `Work.unknown_tokens`,
from the planner's own notifications. That needs a driver which delivers them; the product's mutes
them, and a count on it is refused (`MutedNotificationsError`). Neo4j sends no such notification for
a statement that writes, so a writing statement is marked not judged (`Work.unjudged_writes`) rather
than counted as naming nothing, and the store judges it instead: every count holds the tokens its
store had when it began (`Work.store_tokens`), and `Work.tokens_beyond` names what one store held
that another did not.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import AsyncIterator, Iterable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final, LiteralString, cast
from unittest.mock import patch

from ai_council_shared.graph_labels import specific_label
from graph_service.domain import reachability_cache
from graph_service.domain.project_read_cache import ProjectReadCache
from graph_service.repository import Neo4jRepository, _Neo4jTransaction, with_reading_posture
from neo4j import NotificationClassification

if TYPE_CHECKING:
    from graph_service.observed_session import ObservedTransaction
    from graph_service.repository import GraphTransaction
    from neo4j import AsyncDriver, AsyncResult, ResultSummary


def db_hits(plan: Mapping[str, Any]) -> int:
    """Store accesses over a profiled plan tree — every operator's `dbHits`, children included."""
    return int(plan.get("dbHits", 0)) + sum(db_hits(child) for child in plan.get("children", ()))


def plan_operators(plan: Mapping[str, Any]) -> list[str]:
    """The plan tree as one line per operator, its details cut to a readable width."""
    details = str((plan.get("args") or {}).get("Details", ""))
    return [f"{plan.get('operatorType')} {details}"[:140]] + [
        line for child in plan.get("children", ()) for line in plan_operators(child)
    ]


#: Scans bounded by no single label: every node, every relationship, a union of labels.
_UNBOUNDED_SCAN = re.compile(
    r"^(AllNodesScan|AllRelationshipsScan|DirectedAllRelationshipsScan|UndirectedAllRelationshipsScan"
    r"|UnionNodeByLabelsScan)$",
)
#: A scan of labels whose only positive one is `Entity` reads every node: `NodeByLabelScan n:Entity`,
#: `SubtractionNodeByLabelsScan n:Entity&!Convention`.
_LABEL_SCAN = re.compile(r"^(NodeByLabelScan|SubtractionNodeByLabelsScan|IntersectionNodeByLabelsScan)$")
_SCANNED_LABELS = re.compile(r"\w+:([\w&!|]+)")


def is_store_wide(operator: str, details: str) -> bool:
    """Whether a plan operator reads the whole store: every node or relationship, a union of labels,
    or a label scan whose only positive label is `Entity`, which every node carries."""
    if _UNBOUNDED_SCAN.search(operator):
        return True
    if not _LABEL_SCAN.search(operator):
        return False
    scanned = _SCANNED_LABELS.search(details)
    positive = {
        label for label in re.split(r"[&|]", scanned.group(1)) if label and not label.startswith("!")
    } if scanned else set()
    return positive == {"Entity"}


def store_wide_operators(plan: Mapping[str, Any]) -> list[str]:
    """Every operator of a plan tree that reads the whole store, as `<operator> <details>`."""
    operator = str(plan.get("operatorType", "")).split("@", 1)[0]
    details = " ".join(str((plan.get("args") or {}).get("Details", "")).split())
    found = [f"{operator} {details}"] if is_store_wide(operator, details) else []
    return found + [line for child in plan.get("children", ()) for line in store_wide_operators(child)]


def unrecognized_tokens(summary: ResultSummary) -> frozenset[str]:
    """What the planner said, in its own words, about tokens the store has never held.

    Neo4j raises a notification of class UNRECOGNIZED when a statement names a property key
    (GQL 01N52), relationship type (01N51) or label (01N50) the store has no token for; the token's
    name is in the description, which is kept whole rather than parsed."""
    return frozenset(
        status.status_description
        for status in summary.gql_status_objects
        if status.is_notification and status.classification == NotificationClassification.UNRECOGNIZED
    )


@dataclass(frozen=True)
class StoreTokens:
    """The tokens a store holds: every property key, relationship type and label anything has written
    there, whether or not a node or relationship still carries it — Neo4j keeps a token once made, and
    a statement reading one pays as for a known token from then on."""

    property_keys: frozenset[str] = frozenset()
    relationship_types: frozenset[str] = frozenset()
    labels: frozenset[str] = frozenset()

    def beyond(self, other: StoreTokens) -> dict[str, list[str]]:
        """By kind, the tokens this store holds and ``other`` does not; a kind with none is left out."""
        kinds = {
            "property keys": self.property_keys - other.property_keys,
            "relationship types": self.relationship_types - other.relationship_types,
            "labels": self.labels - other.labels,
        }
        return {kind: sorted(tokens) for kind, tokens in kinds.items() if tokens}

    def __str__(self) -> str:
        return f"{len(self.property_keys)}/{len(self.relationship_types)}/{len(self.labels)}"


#: Read before a count, outside it. Not `db.labels()` / `db.relationshipTypes()`: they list what is in
#: use, and the planner prices what is a token. Measured 2026-10-30 on 5.26.30: a relationship type
#: and a label whose last relationship and node were deleted left both lists, while the planner still
#: knew them (no UNRECOGNIZED notification) and `db.stats.retrieve('TOKENS')` still listed them
#: (pinned by the snapshot test of the tokens file).
STORE_TOKENS_CYPHER: Final = "CALL db.stats.retrieve('TOKENS') YIELD data RETURN data"


@dataclass
class Work:
    """What the statements run inside one count cost the database — in total and by statement, each
    named by its tag line (``// claim-reviews:raise``) or, without one, by its opening words — and,
    by the same names, what the planner said about tokens the store has never held, which statements
    it could say nothing about because they write, and the tokens the store held when the count began."""

    statements: int = 0
    db_hits: int = 0
    by_statement: Counter[str] = field(default_factory=Counter)
    hits_by_statement: Counter[str] = field(default_factory=Counter)
    unknown_tokens: dict[str, frozenset[str]] = field(default_factory=dict)
    unjudged_writes: frozenset[str] = frozenset()
    store_tokens: StoreTokens = field(default_factory=StoreTokens)
    #: The statements whose plan read the whole store, with the operators that did.
    store_wide: dict[str, list[str]] = field(default_factory=dict)

    async def take(self, cypher: str, result: AsyncResult) -> list[dict[str, Any]]:
        """The records of a profiled statement, its cost added to this count.

        Its tokens are judged only when the server calls the statement reading (`query_type` "r"):
        for one that writes, Neo4j sends no UNRECOGNIZED notification even about a token it only reads
        (5.26.30, measured 2026-10-30), so its name goes to ``unjudged_writes`` and never among the
        named ones, where an empty set would say every token it read was known."""
        records = await result.data()
        summary = await result.consume()
        assert summary.profile, "PROFILE returned no plan: the statement's work cannot be counted"
        name, hits = statement_name(cypher), db_hits(summary.profile)
        self.statements += 1
        self.db_hits += hits
        self.by_statement[name] += 1
        self.hits_by_statement[name] += hits
        if wide := store_wide_operators(summary.profile):
            self.store_wide[name] = wide
        if summary.query_type != "r":
            self.unjudged_writes |= {name}
        elif tokens := unrecognized_tokens(summary):
            self.unknown_tokens[name] = self.unknown_tokens.get(name, frozenset()) | tokens
        return records

    def tokens_beyond(self, other: Work) -> dict[str, list[str]]:
        """The tokens this count's store held when it began and ``other``'s did not — what one store
        paid for and the other did not, writing statements included."""
        return self.store_tokens.beyond(other.store_tokens)

    def statements_beyond(self, other: Work) -> dict[str, int]:
        """The statements this count ran more often than ``other``, and how many times more."""
        return dict(self.by_statement - other.by_statement)

    def hits_beyond(self, other: Work, *, most: int = 3) -> dict[str, int]:
        """The statements whose store accesses grew most against ``other``, with the growth."""
        return dict((self.hits_by_statement - other.hits_by_statement).most_common(most))

    def __str__(self) -> str:
        """Always ends with the store's tokens, the unknown ones and the writes not judged, at zero too:
        a count that names none says so."""
        return (
            f"{self.statements} statements, {self.db_hits} db hits, store tokens {self.store_tokens}, "
            f"unknown tokens in {len(self.unknown_tokens)} statements, "
            f"not judged in {len(self.unjudged_writes)} writing statements"
        )


def statement_name(cypher: str) -> str:
    """A statement's tag line without its slashes, or its first 60 characters when it has none."""
    lines = [line.strip() for line in cypher.strip().splitlines()]
    tag = next((line[2:].strip() for line in lines if line.startswith("//")), "")
    return tag or " ".join(" ".join(lines).split())[:60]


#: The labels of every node a world wrote — its project's nodes that carry an fqn, whatever wrote them.
#: Read off the store rather than listed: a label the world forgot to declare is the one a list would
#: forget too.
WORLD_LABELS_CYPHER = (
    "MATCH (n) WHERE n.project_id = $project_id AND n.fqn IS NOT NULL RETURN DISTINCT labels(n) AS labels"
)
INDEX_NAMES_CYPHER = "SHOW INDEXES YIELD name RETURN name"


class MissingLabelIndexError(AssertionError):
    """The store a count would measure lacks an index the product's write path gives a node type."""


class MutedNotificationsError(AssertionError):
    """The driver a count would run on delivers no planner notification about an unknown token."""


#: A property key nothing writes — not the product, not a test. The counter reads it to check its own
#: driver; anything that wrote it would make every later count in that store refuse.
NEVER_WRITTEN_KEY: Final = "work_count_self_check_never_written"
#: Planned, not run: `EXPLAIN` creates no token, so the key stays unknown for the next check.
DRIVER_CHECK_CYPHER: Final = f"EXPLAIN MATCH (n) RETURN n.{NEVER_WRITTEN_KEY} AS probe LIMIT 1"
MUTED_DRIVER = (
    f"the driver under this count delivered no UNRECOGNIZED notification for {NEVER_WRITTEN_KEY}, a property "
    "key nothing writes: it mutes the planner's notifications, as the product's driver does "
    "(Neo4jRepository.connect, notifications_disabled_classifications=[UNRECOGNIZED]), so the unknown tokens "
    "a statement pays for could not be named; count on a driver built as AsyncGraphDatabase.driver(url, "
    f"auth=…) with no notifications_* settings — or, if something wrote {NEVER_WRITTEN_KEY}, stop writing it"
)


def fqn_index(label: str) -> str:
    """The name of a label's fqn index, as `Neo4jRepository._ensure_label_index` creates it."""
    return f"idx_fqn_{label.lower()}"


def unindexed_types(world_labels: Iterable[Iterable[str]], index_names: Iterable[str]) -> list[str]:
    """The node types among ``world_labels`` with no fqn index among ``index_names``.

    A node is judged by its type (`graph_labels.specific_label`), never by the markers set beside it:
    the write path indexes the type it is given, and `:BaseEntity`, `:CodeModule`, `:CodePackage` carry
    no fqn index of their own on the stand either (probe of 2026-10-30, KR-24)."""
    names = set(index_names)
    types = {specific_label(labels) for labels in world_labels}
    return sorted(label for label in types if label is not None and fqn_index(label) not in names)


def _refusal(missing: list[str]) -> str:
    listed = ", ".join(missing)
    return (
        f"the store under measurement lacks the label index the product's write path creates for {listed} "
        f"({', '.join(fqn_index(label) for label in missing)} absent); "
        f"build the world through write_transaction({listed})"
    )


def _profiled(cypher: str) -> LiteralString:
    return cast("LiteralString", f"PROFILE {cypher}")


class _ProfiledTransaction:
    """A write transaction whose every statement is profiled into one count."""

    def __init__(self, tx: ObservedTransaction, work: Work) -> None:
        self._tx = tx
        self._work = work

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401 — Cypher params are dynamic
        return await self._work.take(cypher, await self._tx.run(_profiled(cypher), with_reading_posture(params)))


class WorkCountingRepository(Neo4jRepository):
    """The repository graph-service runs, counting the work of what runs inside `counting()`."""

    def __init__(self, driver: AsyncDriver) -> None:
        super().__init__(driver=driver)
        self._work: Work | None = None

    @asynccontextmanager
    async def counting(self, project_id: str) -> AsyncIterator[Work]:
        """Count what runs inside, on the schema the product writes, on plans made for the store as it
        is now and with no answer kept from before it. ``project_id`` names the world being counted.

        The schema first, because a count is the count of a plan and the plan follows the indexes.
        Every node type the product writes reaches Neo4j with its fqn index — the write path ensures
        it (`Neo4jRepository._ensure_label_index`); a world written with bare Cypher skips that path,
        and then whether the index exists depends on which tests ran before. Measured 2026-10-28: one
        pass of the ten-times sweep world cost 38 476 717 store accesses in a run of its own and about
        356 000 after other files — an honest count of a store the product never runs on. So the
        count is REFUSED (`MissingLabelIndexError`, naming the type) when a type of the world's nodes —
        its project's nodes carrying an fqn — has no fqn index. Refused, not repaired: an index the
        counter made would be a schema neither the world nor the product chose. What it cannot see:
        a statement that looks a node up by another property than fqn, through another index or a scan,
        which passes this check (the plan gate of KR-22 judges the ones it pins), and nodes outside the
        world.
        The indexes that do exist are awaited online before anything is counted.

        Tokens the store has never held are NAMED, not refused. A statement reading a property key or
        relationship type nothing has written yet pays one store access per row it reads; once it is
        written, none. Measured 2026-10-30: the ten-times KR-12 pass cost 15 132 more per arm in a run
        of its own than after four other files had written those tokens, on the same plans. A fresh
        installation is such a store too, so this count goes on, and `Work.unknown_tokens` keeps what
        the planner said, by statement. The error's direction: on a store younger than the product's,
        each arm costs (unknown tokens × rows read) more; both arms of one count get the same addition,
        so an arm's ratio to its control is pulled toward 1 by no more than it — at most 4.2 % on
        2026-10-30, against ceilings of 1.25–1.5. Naming needs a driver that delivers the planner's
        notifications, and the product's mutes them (`Neo4jRepository.connect`); so the count is first
        REFUSED (`MutedNotificationsError`) when its driver does not report a key nothing writes.

        A statement that writes is named nowhere among them: Neo4j 5.26.30 sends no UNRECOGNIZED
        notification for one (`query_type` "w", at `EXPLAIN` and at `PROFILE`, even about a token the
        statement only reads — measured 2026-10-30), so the count marks it not judged
        (`Work.unjudged_writes`) and the store judges it instead. Before anything is counted, and not
        counted, the count takes the store's tokens (`Work.store_tokens`, `db.stats.retrieve('TOKENS')`
        — the in-use lists of `db.labels()` and `db.relationshipTypes()` drop a token the planner
        still knows); two counts on the same plans
        and the same tokens pay the same, and `Work.tokens_beyond` names what one store held that the
        other did not — by store, not by statement. On 2026-10-30 that is what told the ten-times
        KR-12 pass's two writing carriers apart from a plan: `claim-reviews:close-out-of-scope`
        (+2 520) and `claim-reviews:pair-scans-init` (+2), named by no notification.

        Three more things would otherwise make the count depend on what ran before and how long ago:
        - the index statistics the planner reads, which Neo4j resamples in the background on a
          clock of its own. On one code and world a statement's plan followed them: in a run of
          five files `claim-reviews:replaced-from` read every position for every position
          (6.3 million store accesses at ten times the volume) on some passes and seeked on others
          (measured 2026-10-28). `db.prepareForReplanning` resamples every index, waits for it and
          clears the plan cache, so every count is planned on the statistics of the store as it is;
        - the plan cache — a plan chosen on another world is reused until the planner decides to
          replan, on elapsed time as well as on statistics; cleared by the same call;
        - graph-service's own cache of branch reachability (`reachability_cache`, 30 s), cleared
          first and kept from expiring by the clock while counting. Whether a pass met it warm
          depended on the seconds since the previous one: on one world the same pass ran its
          `branches:visible` read on some passes and not on others (measured 2026-10-28). The
          product's sweep runs hourly, so its pass starts cold; inside the count the cache still
          drops what a write invalidates, which does not depend on the clock.
        """
        await self._refuse_a_driver_that_mutes_the_planner()
        await self._refuse_a_schema_the_product_does_not_write(project_id)
        await super().query("CALL db.awaitIndexes(300)")
        await super().query("CALL db.prepareForReplanning()")
        held = await self._store_tokens()
        reachability_cache.clear()
        self.read_cache = ProjectReadCache()
        self._work = Work(store_tokens=held)
        try:
            with patch.object(reachability_cache, "CACHE_TTL_SECONDS", math.inf):
                yield self._work
        finally:
            self._work = None

    async def _refuse_a_driver_that_mutes_the_planner(self) -> None:
        async with self._get_session() as session:
            summary = await (await session.run(DRIVER_CHECK_CYPHER)).consume()
        if not unrecognized_tokens(summary):
            raise MutedNotificationsError(MUTED_DRIVER)

    async def _store_tokens(self) -> StoreTokens:
        [row] = await super().query(STORE_TOKENS_CYPHER)
        held = row["data"]
        return StoreTokens(
            property_keys=frozenset(held["propertyKeys"]),
            relationship_types=frozenset(held["relationshipTypes"]),
            labels=frozenset(held["labels"]),
        )

    async def _refuse_a_schema_the_product_does_not_write(self, project_id: str) -> None:
        world = await super().query(WORLD_LABELS_CYPHER, project_id=project_id)
        names = [row["name"] for row in await super().query(INDEX_NAMES_CYPHER)]
        missing = unindexed_types((row["labels"] for row in world), names)
        if missing:
            raise MissingLabelIndexError(_refusal(missing))

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401 — Cypher params are dynamic
        if self._work is None:
            return await super().query(cypher, **params)
        async with self._get_session() as session:
            return await self._work.take(cypher, await session.run(_profiled(cypher), with_reading_posture(params)))

    async def query_readonly(self, cypher: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        if self._work is None:
            return await super().query_readonly(cypher, params)
        async with self._driver_session(read_only=True) as session:
            return await self._work.take(cypher, await session.run(_profiled(cypher), with_reading_posture(params)))

    @asynccontextmanager
    async def write_transaction(self, *labels: str) -> AsyncIterator[GraphTransaction]:
        async with super().write_transaction(*labels) as tx:
            if self._work is None:
                yield tx
            else:
                assert isinstance(tx, _Neo4jTransaction), f"the repository opened a {type(tx).__name__}"
                yield _ProfiledTransaction(tx._tx, self._work)
