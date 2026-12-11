"""A convention's identity is derived from its name — and it must be one of its own (ADR-141).

Two defects shared one cause. The slug kept ``[a-z0-9]`` only, so every name with no Latin
letter got the SAME identity, ``<project>::convention/``; and create wrote through an upsert,
so each such rule silently REPLACED the one before it. Production had eight different rules
created on that single identity between April and September 2026, each creator shown a 201 and
a card, each previous author's rule simply gone. The trailing ``/`` then broke approve behind a
proxy that decodes ``%2F`` and merges ``//`` — which is how the defect was finally reported.

The population of names below is the incident's own, read off the production audit log, and the
default rulebook is read from its YAML rather than listed, so a default added later is held to
the same "your identity does not move" promise without anyone remembering to add it here.
"""

from __future__ import annotations

import json
import re
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.graph.v1 import CreateConventionRequest
from ai_council_shared.default_conventions import (
    load_default_conventions,
    load_retired_conventions,
)
from graph_service.audit import emit_rekeys
from graph_service.domain import conventions
from graph_service.domain.conventions import (
    ConventionAlreadyExists,
    _convention_fqn,
    _convention_slug,
    resolve_convention_identity,
)
from graph_service.servicer import GraphServiceImpl
from grpclib.const import Status as GRPCStatus
from grpclib.exceptions import GRPCError

PID = "ad000000-5f57-44b1-ad65-f833eccb8d0f"
OWNER = "ca78215b-6b30-4f7e-9cbd-f5399eb1e0dc"
OTHER = "b8bbec5c-6b63-47c6-a44f-881098e6f3a2"

#: Every name that landed on ``ad000000…::convention/`` or ``…/frontend`` in production, plus
#: the live rule in another project that the next all-Cyrillic create there would have destroyed.
INCIDENT_NAMES = (
    "Тонкий класс-обёртка бина — всегда пустой",
    "Кастомный нейминг — специфика модуля/фичи в имени",
    "Определять слой изменений перед реализацией",
    "Крупное изменение требует мини-контракт",
    "Не вводить ложные абстракции",
    "Стор виджета — изолированный, не инжектится напрямую другим виджетом",
    "Права проверяются под обычным пользователем — и в тестах, и руками",
    "Спека читается на месте: функции-хелперы — по исключению",
    "Синхронизация с базой знаний при исследовании кода",
    "Минимальная точка расширения для frontend-фич",
    "Frontend: нетривиальная логика требует комментариев и тестов",
)


def _legacy_slug(name: str) -> str:
    """The derivation before ADR-141 — the reference every ASCII name must still match."""
    return re.sub(r"[^a-z0-9]+", "-", name.lower().strip()).strip("-")


class TestASlugIsNeverEmpty:
    def test_every_default_keeps_the_identity_it_was_seeded_under(self) -> None:
        # The seed pass finds a default by its derived FQN; a moved slug would seed a SECOND
        # copy of every default in every project and orphan the first.
        names = [dc.name for dc in load_default_conventions()]
        for rc in load_retired_conventions():
            names += [rc.name, rc.superseded_by]
        assert len(names) >= 10, "the default rulebook came back suspiciously small"
        moved = {n: (_legacy_slug(n), _convention_slug(n))
                 for n in names if _convention_slug(n) != _legacy_slug(n)}
        assert not moved, f"default identities moved: {moved}"

    def test_the_draft_repaired_by_hand_in_production_keeps_its_slug(self) -> None:
        # The node was re-keyed on 2026-09-23 before this code existed; a create of the same
        # name must land on the SAME identity, or the duplicate check would miss it.
        assert _convention_slug("Спека читается на месте: функции-хелперы — по исключению") == (
            "speka-chitaetsya-na-meste-funktsii-khelpery-po-isklyucheniyu"
        )

    def test_the_incident_names_get_distinct_non_empty_identities(self) -> None:
        slugs = [_convention_slug(n) for n in INCIDENT_NAMES]
        assert all(slugs), dict(zip(INCIDENT_NAMES, slugs, strict=True))
        assert len(set(slugs)) == len(slugs), dict(zip(INCIDENT_NAMES, slugs, strict=True))

    def test_the_old_derivation_collapsed_them(self) -> None:
        # Control: without it the test above could pass on names that never collided.
        legacy = [_legacy_slug(n) for n in INCIDENT_NAMES]
        assert legacy.count("") >= 8

    @pytest.mark.parametrize(("name", "slug"), [
        ("Їжак і ґанок", "yizhak-i-ganok"),
        ("Ёлка у съезда", "elka-u-sezda"),
        ("Щука и цапля", "shchuka-i-tsaplya"),
        ("Ўсё", "use"),
        ("SQL-запрос — одним литералом", "sql-zapros-odnim-literalom"),
    ])
    def test_cyrillic_is_transliterated(self, name: str, slug: str) -> None:
        assert _convention_slug(name) == slug

    @pytest.mark.parametrize("name", ["规范代码", "🚀🚀", "— ! —", "   "])
    def test_a_name_with_nothing_to_transliterate_gets_a_stable_hash(self, name: str) -> None:
        slug = _convention_slug(name)
        assert re.fullmatch(r"name-[0-9a-f]{10}", slug), slug
        assert _convention_slug(name) == slug

    def test_two_untransliterable_names_do_not_share_a_hash(self) -> None:
        assert _convention_slug("规范代码") != _convention_slug("代码规范")

    @pytest.mark.parametrize("name", INCIDENT_NAMES + ("规范代码", "Use Type-Hints!"))
    def test_an_identity_survives_a_proxy_that_merges_slashes(self, name: str) -> None:
        fqn = _convention_fqn(PID, name)
        tail = fqn.split("::convention/", 1)[1]
        assert tail
        assert not fqn.endswith("/")
        assert "//" not in fqn


def _row(
    fqn: str, name: str, *, enabled: str = "true", deleted_at: str | None = None,
    retired_by: str | None = None, is_draft: str | None = None, owner: str | None = None,
) -> dict[str, Any]:
    return {
        "fqn": fqn, "name": name, "enabled": enabled, "deleted_at": deleted_at,
        "retired_by": retired_by, "is_draft": is_draft, "draft_owner_id": owner,
    }


NAME = "Спека читается на месте: функции-хелперы — по исключению"
BASE = f"{PID}::convention/speka-chitaetsya-na-meste-funktsii-khelpery-po-isklyucheniyu"


class TestTheIdentityOfANewConvention:
    def test_a_free_identity_is_taken_as_derived(self) -> None:
        assert resolve_convention_identity(PID, NAME, [], OWNER) == BASE

    def test_a_live_rule_on_the_identity_refuses_and_names_itself(self) -> None:
        rows = [_row(BASE, NAME)]
        with pytest.raises(ConventionAlreadyExists) as info:
            resolve_convention_identity(PID, NAME, rows, OWNER)
        assert NAME in str(info.value)
        assert BASE in str(info.value)

    def test_a_legacy_rule_of_the_same_name_refuses_under_its_old_identity(self) -> None:
        # Stored before ADR-141 under a lossy slug; the name is the same rule all the same.
        legacy = f"{PID}::convention/sql"
        rows = [_row(legacy, "SQL-запрос — одним литералом")]
        with pytest.raises(ConventionAlreadyExists) as info:
            resolve_convention_identity(PID, "SQL-запрос — одним литералом", rows, OWNER)
        assert legacy in str(info.value)

    def test_names_that_differ_only_in_case_and_punctuation_are_one_rule(self) -> None:
        rows = [_row(f"{PID}::convention/foo-bar", "Foo bar")]
        with pytest.raises(ConventionAlreadyExists):
            resolve_convention_identity(PID, "foo-bar", rows, OWNER)

    def test_a_rule_that_is_merely_switched_off_still_refuses(self) -> None:
        rows = [_row(BASE, NAME, enabled="false")]
        with pytest.raises(ConventionAlreadyExists):
            resolve_convention_identity(PID, NAME, rows, OWNER)

    def test_the_callers_own_draft_refuses(self) -> None:
        rows = [_row(BASE, NAME, is_draft="true", owner=OWNER)]
        with pytest.raises(ConventionAlreadyExists):
            resolve_convention_identity(PID, NAME, rows, OWNER)

    def test_a_deleted_rule_keeps_its_identity_and_the_new_one_takes_a_suffix(self) -> None:
        rows = [_row(BASE, NAME, enabled="false", deleted_at="2026-09-16T09:04:25Z")]
        assert resolve_convention_identity(PID, NAME, rows, OWNER) == f"{BASE}-2"

    def test_the_first_free_suffix_is_taken(self) -> None:
        rows = [
            _row(BASE, NAME, enabled="false", deleted_at="2026-09-16T09:04:25Z"),
            _row(f"{BASE}-2", NAME, enabled="false", deleted_at="2026-09-17T09:04:25Z"),
        ]
        assert resolve_convention_identity(PID, NAME, rows, OWNER) == f"{BASE}-3"

    def test_another_users_draft_is_neither_overwritten_nor_revealed(self) -> None:
        rows = [_row(BASE, NAME, is_draft="true", owner=OTHER)]
        assert resolve_convention_identity(PID, NAME, rows, OWNER) == f"{BASE}-2"

    def test_a_retired_rule_keeps_its_identity_and_the_new_one_takes_a_suffix(self) -> None:
        rows = [_row(BASE, NAME, enabled="false", retired_by="council-default@v8")]
        assert resolve_convention_identity(PID, NAME, rows, OWNER) == f"{BASE}-2"

    def test_a_rule_of_another_name_on_a_suffix_is_not_a_conflict(self) -> None:
        rows = [_row(f"{BASE}-2", "Совсем другое правило")]
        assert resolve_convention_identity(PID, NAME, rows, OWNER) == BASE


def _repo(rows: list[dict[str, Any]], *, created: bool = True) -> MagicMock:
    repo = MagicMock()

    async def query(cypher: str, **_: Any) -> list[dict[str, Any]]:
        if "RETURN c.fqn AS fqn, c.name AS name" in cypher:
            return rows
        return []

    repo.query = AsyncMock(side_effect=query)
    repo.create_node_if_absent = AsyncMock(return_value=created)
    repo.upsert_node = AsyncMock()
    return repo


@pytest.mark.asyncio
class TestCreateNeverOverwrites:
    async def test_a_new_name_is_created_on_its_derived_identity(self) -> None:
        repo = _repo([])
        result = await conventions.create_convention(
            repo, PID, name=NAME, description="d", scope="project", author_ids=[OWNER],
        )
        assert result["fqn"] == BASE
        label, fqn, props = repo.create_node_if_absent.await_args.args
        assert (label, fqn, props["name"]) == ("Convention", BASE, NAME)
        repo.upsert_node.assert_not_awaited()

    async def test_a_duplicate_is_refused_before_anything_is_written(self) -> None:
        repo = _repo([_row(BASE, NAME)])
        with pytest.raises(ConventionAlreadyExists):
            await conventions.create_convention(
                repo, PID, name=NAME, description="overwrite", scope="project",
                author_ids=[OWNER],
            )
        repo.create_node_if_absent.assert_not_awaited()
        repo.upsert_node.assert_not_awaited()

    async def test_a_lost_race_is_the_same_refusal(self) -> None:
        # Checked free, then taken by a create committed in between: the write refuses rather
        # than lands on the other rule's node.
        repo = _repo([], created=False)
        with pytest.raises(ConventionAlreadyExists):
            await conventions.create_convention(
                repo, PID, name=NAME, description="d", scope="project", author_ids=[OWNER],
            )

    async def test_a_draft_is_judged_by_its_owner(self) -> None:
        repo = _repo([_row(BASE, NAME, is_draft="true", owner=OTHER)])
        result = await conventions.create_convention(
            repo, PID, name=NAME, description="d", scope="project",
            author_ids=[OWNER], is_draft=True, draft_owner_id=OWNER,
        )
        assert result["fqn"] == f"{BASE}-2"


EMPTY = f"{PID}::convention/"


def _repair_repo(
    *, empty: list[dict[str, Any]], siblings: list[dict[str, Any]], moves: bool = True,
) -> tuple[MagicMock, list[dict[str, Any]]]:
    writes: list[dict[str, Any]] = []

    async def query(cypher: str, **params: Any) -> list[dict[str, Any]]:
        if "c.fqn = c.project_id + '::convention/'" in cypher:
            return empty
        if "RETURN c.fqn AS fqn, c.name AS name" in cypher:
            return siblings
        if "SET c.fqn = $new" in cypher:
            writes.append(params)
            return [{"fqn": params["new"]}] if moves else []
        return []

    repo = MagicMock()
    repo.query = AsyncMock(side_effect=query)
    return repo, writes


@pytest.mark.asyncio
class TestTheEmptyIdentityIsRepairedAtStartup:
    """Nodes already stored under ``…::convention/`` — production held two on 2026-09-23."""

    async def test_an_empty_slug_rule_moves_to_an_identity_of_its_own(self) -> None:
        repo, writes = _repair_repo(
            empty=[{"project_id": PID, "fqn": EMPTY, "name": NAME}],
            siblings=[_row(EMPTY, NAME)],
        )
        moved = await conventions.rekey_unaddressable_conventions(repo)
        assert moved == [{"project_id": PID, "old_fqn": EMPTY, "new_fqn": BASE, "name": NAME}]
        assert (writes[0]["old"], writes[0]["new"], writes[0]["pid"]) == (EMPTY, BASE, PID)

    async def test_a_taken_identity_moves_the_rule_to_a_suffix(self) -> None:
        # A repair never refuses: the rule is already stored and has to become addressable.
        repo, writes = _repair_repo(
            empty=[{"project_id": PID, "fqn": EMPTY, "name": NAME}],
            siblings=[_row(EMPTY, NAME), _row(BASE, NAME)],
        )
        moved = await conventions.rekey_unaddressable_conventions(repo)
        assert moved[0]["new_fqn"] == f"{BASE}-2"
        assert writes[0]["new"] == f"{BASE}-2"

    async def test_nothing_to_repair_writes_nothing(self) -> None:
        repo, writes = _repair_repo(empty=[], siblings=[])
        assert await conventions.rekey_unaddressable_conventions(repo) == []
        assert writes == []

    async def test_a_move_the_graph_refused_is_not_reported_as_made(self) -> None:
        repo, _ = _repair_repo(
            empty=[{"project_id": PID, "fqn": EMPTY, "name": NAME}],
            siblings=[_row(EMPTY, NAME)], moves=False,
        )
        assert await conventions.rekey_unaddressable_conventions(repo) == []


class _Recording:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def emit(self, **kwargs: Any) -> None:
        self.calls.append(kwargs)


@pytest.mark.asyncio
async def test_a_repair_is_audited_under_both_identities() -> None:
    # Under the OLD identity too: that is where the history of every rule the empty slug
    # swallowed lives, and a reader following it must learn where the survivor went.
    audit = _Recording()
    await emit_rekeys(audit, [{"project_id": PID, "old_fqn": EMPTY, "new_fqn": BASE, "name": NAME}])
    assert [c["entity_id"] for c in audit.calls] == [EMPTY, BASE]
    assert {c["action"] for c in audit.calls} == {"update"}
    assert all(c["payload_before"]["fqn"] == EMPTY for c in audit.calls)
    assert all(c["payload_after"]["fqn"] == BASE for c in audit.calls)
    assert all(c["project_id"] == PID for c in audit.calls)


@pytest.mark.asyncio
async def test_the_refusal_reaches_the_wire_as_already_exists_and_is_not_audited() -> None:
    audit = _Recording()
    servicer = GraphServiceImpl(repository=_repo([_row(BASE, NAME)]), audit=audit)
    with pytest.raises(GRPCError) as info:
        await servicer.create_convention(CreateConventionRequest(
            project_id=PID, name=NAME, description="d", scope="project",
            author_ids=json.dumps([OWNER]),
        ))
    assert info.value.status is GRPCStatus.ALREADY_EXISTS
    assert NAME in (info.value.message or "")
    assert audit.calls == []
