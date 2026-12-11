"""What leaves a project, decided by the domain that owns the graph (AF-124).

Two claims are worth proving here and nowhere else, because nowhere else can:

* **The draft rule reaches the export.** Every other read of knowledge carries
  ``draft_visibility_filter``; the export did not, and a bundle therefore
  carried every user's private drafts to whoever could click Export (AF-123).
  The filter runs in Cypher, so the rows never cross the service boundary —
  which means the test has to look at the query, not at a filtered list.
* **The projection is the registry's.** A property declared CARRIED in
  ``ai_council_shared.export.fields`` must appear in the RETURN clause. Derived
  from the registry rather than listed, so the next property is covered by a
  test nobody had to remember to update.

The row → entry mapping is exercised against a fake store: enough to prove the
registry drives it and that edges default sanely, without pretending a fake
knows Cypher.
"""

from __future__ import annotations

from typing import Any

import pytest
from ai_council_shared.export.fields import (
    CONVENTION_FIELDS,
    KNOWLEDGE_FIELDS,
    carried_properties,
)
from graph_service.domain.export_subgraph import (
    EXPORT_CONVENTIONS_ALL_DRAFTS_CYPHER,
    EXPORT_CONVENTIONS_CYPHER,
    EXPORT_KNOWLEDGE_ALL_DRAFTS_CYPHER,
    EXPORT_KNOWLEDGE_CYPHER,
    WITHHELD_FOREIGN_DRAFT,
    classify_import_targets,
    fetch_subgraph,
)

PID = "11111111-1111-1111-1111-111111111111"


class _Repo:
    """Answers by the sentinel comment each export query carries."""

    def __init__(
        self,
        *,
        conventions: list[dict[str, Any]] | None = None,
        knowledge: list[dict[str, Any]] | None = None,
        withheld: list[int] | None = None,
        targets: list[dict[str, Any]] | None = None,
    ) -> None:
        self._conventions = conventions or []
        self._knowledge = knowledge or []
        self._withheld = withheld or [0, 0]
        self._targets = targets or []
        self.queries: list[tuple[str, dict[str, Any]]] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        self.queries.append((cypher, params))
        if "export:conventions" in cypher:
            return self._conventions
        if "export:knowledge" in cypher:
            return self._knowledge
        if "export:withheld-drafts" in cypher:
            return [{"withheld": n} for n in self._withheld]
        if "export:classify-import-targets" in cypher:
            return self._targets
        raise AssertionError(f"unexpected query: {cypher[:60]}")


class TestTheDraftRuleIsTheProductsRule:
    """Not a rule invented here — the one every knowledge query already had."""

    @pytest.mark.parametrize(
        ("cypher", "alias"),
        [(EXPORT_CONVENTIONS_CYPHER, "c"), (EXPORT_KNOWLEDGE_CYPHER, "k")],
        ids=["Convention", "KnowledgeEntry"],
    )
    def test_the_ordinary_export_hides_other_peoples_drafts(
        self, cypher: str, alias: str,
    ) -> None:
        assert f"{alias}.is_draft" in cypher
        assert f"{alias}.draft_owner_id = $uid" in cypher

    @pytest.mark.parametrize(
        "cypher",
        [EXPORT_CONVENTIONS_ALL_DRAFTS_CYPHER, EXPORT_KNOWLEDGE_ALL_DRAFTS_CYPHER],
        ids=["Convention", "KnowledgeEntry"],
    )
    def test_the_backup_form_carries_no_such_filter(self, cypher: str) -> None:
        """The control case. A backup that omits rows is not a backup, and the
        two forms have to be visibly different or the exception is theatre."""
        assert "draft_owner_id = $uid" not in cypher

    @pytest.mark.asyncio
    async def test_the_caller_identity_is_bound_to_the_query(self) -> None:
        repo = _Repo()
        await fetch_subgraph(repo, PID, "user-42")  # type: ignore[arg-type]

        assert [p["uid"] for _c, p in repo.queries] == ["user-42"] * 3
        assert {p["pid"] for _c, p in repo.queries} == {PID}

    @pytest.mark.asyncio
    async def test_withheld_rows_are_counted_not_swallowed(self) -> None:
        repo = _Repo(withheld=[2, 5])
        result = await fetch_subgraph(repo, PID, "user-42")  # type: ignore[arg-type]

        assert result["withheld"] == {WITHHELD_FOREIGN_DRAFT: 7}

    @pytest.mark.asyncio
    async def test_a_reason_that_removed_nothing_is_not_reported(self) -> None:
        """Zero would read as "we looked and there were none", which is a
        different claim from "this export applies no such rule"."""
        repo = _Repo(withheld=[0, 0])
        result = await fetch_subgraph(repo, PID, "user-42")  # type: ignore[arg-type]

        assert result["withheld"] == {}

    @pytest.mark.asyncio
    async def test_the_backup_does_not_pay_for_the_withheld_count(self) -> None:
        repo = _Repo()
        await fetch_subgraph(repo, PID, "", all_drafts=True)  # type: ignore[arg-type]

        assert not any("withheld-drafts" in c for c, _p in repo.queries)


class TestTheProjectionIsTheRegistrys:
    @pytest.mark.parametrize(
        ("cypher", "fields"),
        [
            (EXPORT_CONVENTIONS_CYPHER, CONVENTION_FIELDS),
            (EXPORT_KNOWLEDGE_CYPHER, KNOWLEDGE_FIELDS),
        ],
        ids=["Convention", "KnowledgeEntry"],
    )
    def test_every_carried_property_is_projected(
        self, cypher: str, fields: tuple[Any, ...],
    ) -> None:
        missing = [
            f.prop for f in carried_properties(fields) if f"AS {f.prop}" not in cypher
        ]
        assert not missing, (
            f"declared CARRIED but never projected: {missing} — the property "
            f"would be absent from every bundle while the registry says it travels"
        )

    @pytest.mark.asyncio
    async def test_a_row_becomes_exactly_the_declared_properties(self) -> None:
        row: dict[str, Any] = {
            f.prop: f"v-{f.prop}" for f in carried_properties(KNOWLEDGE_FIELDS)
        }
        row["documents"] = ["b", "a"]
        row["branches"] = []
        row["something_the_query_also_returned"] = "noise"
        repo = _Repo(knowledge=[row])

        result = await fetch_subgraph(repo, PID, "u")  # type: ignore[arg-type]

        entry = result["knowledge_entries"][0]
        assert "something_the_query_also_returned" not in entry, (
            "the registry decides what an export carries; passing the row "
            "through would let a query quietly widen the bundle"
        )
        assert entry["documents"] == ["a", "b"], "edges are sorted at the source"

    @pytest.mark.asyncio
    async def test_branch_anchors_are_ordered_and_stringified(self) -> None:
        """The bundle's bytes have to be stable, and Neo4j promises no ordering
        for a pattern comprehension."""
        row: dict[str, Any] = {
            f.prop: "" for f in carried_properties(KNOWLEDGE_FIELDS)
        }
        row["documents"] = []
        row["branches"] = [
            {"name": "main", "repo_id": "r2", "incarnation": 3},
            {"name": "main", "repo_id": "r1", "incarnation": None},
        ]
        repo = _Repo(knowledge=[row])

        entry = (await fetch_subgraph(repo, PID, "u"))["knowledge_entries"][0]  # type: ignore[arg-type]

        assert [a["repo_id"] for a in entry["branches"]] == ["r1", "r2"]
        assert entry["branches"][0]["incarnation"] == ""


@pytest.mark.asyncio
class TestClassifyImportTargets:
    async def test_it_reports_the_facts_and_judges_nothing(self) -> None:
        repo = _Repo(targets=[{
            "source_fqn": "src::convention/a",
            "target_fqn": "tgt::convention/a",
            "occupied": True,
            "existing_source_fqn": "src::convention/a",
            "existing_content_hash": "h",
            "existing_label": "A rule",
        }])

        result = await classify_import_targets(
            repo,  # type: ignore[arg-type]
            PID,
            [{"target_fqn": "tgt::convention/a",
              "source_fqn": "src::convention/a"}],
        )

        assert result["targets"] == [{
            "source_fqn": "src::convention/a",
            "target_fqn": "tgt::convention/a",
            "occupied": True,
            "existing_source_fqn": "src::convention/a",
            "existing_content_hash": "h",
            "existing_label": "A rule",
        }]

    async def test_an_empty_selection_asks_the_graph_nothing(self) -> None:
        repo = _Repo()
        assert await classify_import_targets(repo, PID, []) == {"targets": []}  # type: ignore[arg-type]
        assert repo.queries == []
