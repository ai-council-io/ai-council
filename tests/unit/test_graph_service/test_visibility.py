"""The visibility read and its cache (ADR-061, B2.3).

Reachability itself is proven against real Neo4j; what a fake settles is what
this module decides: what gets cached, what deliberately does not, and when the
cache is dropped.
"""
from __future__ import annotations

import subprocess
from typing import Any, cast

import pytest
from ai_council_shared.branch_vocabulary import BRANCH_ALL
from graph_service.domain import reachability_cache, visibility
from graph_service.domain.anchors import ANCHOR_PENDING

PID = "11111111-1111-1111-1111-111111111111"
OTHER_PID = "99999999-9999-9999-9999-999999999999"
REPO = "22222222-2222-2222-2222-222222222222"

_LEVER = "settings.branch_scoped_reads"


def _reads_that_skip_the_lever(*sources: str) -> list[str]:
    """The `get_*` handlers of ``sources`` that take a reader's branch and never consult the
    lever — in their own body OR in a helper they call as ``self._x(...)``.

    Following the calls is the point: a handler that delegates its layer resolution (the
    two path roads share `_delivery_reader`, ADR-169) consults the lever as surely as one
    that spells the check inline. Writes carry a branch to ANCHOR by, which is a different
    question from what a reader may see; only reads take the lever.

    ``sources`` are every module the servicer is assembled from (RF-D1 mixins): a handler and
    the helper it calls through ``self`` may live in different mixins, and a handler moved into
    a mixin must stay in sight. Each module is parsed on its own; their texts are not joined.
    """
    import ast

    bodies: dict[str, str] = {}
    calls: dict[str, set[str]] = {}
    for source in sources:
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                bodies[node.name] = ast.get_source_segment(source, node) or ""
                calls[node.name] = {
                    call.func.attr
                    for call in ast.walk(node)
                    if isinstance(call, ast.Call)
                    and isinstance(call.func, ast.Attribute)
                    and isinstance(call.func.value, ast.Name)
                    and call.func.value.id == "self"
                }

    def consults(name: str, seen: frozenset[str]) -> bool:
        if _LEVER in bodies.get(name, ""):
            return True
        return any(
            consults(callee, seen | {name})
            for callee in calls.get(name, ())
            if callee in bodies and callee not in seen
        )

    return [
        name for name, body in bodies.items()
        if name.startswith("get_")
        and ("request.branch" in body or "req.branch" in body)
        and not consults(name, frozenset())
    ]


class _Store:
    def __init__(
        self,
        *,
        branches: list[str] | None = None,
        entries: list[str] | None = None,
        hops: dict[str, int] | None = None,
        merged: set[str] | None = None,
    ) -> None:
        self.branch_queries = 0
        self.entry_queries = 0
        self._branches = branches if branches is not None else []
        self._entries = entries or []
        self._hops = hops or {}
        self._merged = merged or set()
        self.last_params: dict[str, Any] = {}

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        self.last_params = params
        if "branches:visible" in cypher:
            self.branch_queries += 1
            # Every column the traversal returns (`branches.VISIBLE_BRANCHES`): a layered read
            # names each overlay by repository and branch, and a row without them breaks it.
            return [
                {"fqn": f, "repo_id": f.split("::branch/", 1)[-1].split("/", 1)[0],
                 "name": f.split("::branch/", 1)[-1].split("/", 1)[-1], "hops": self._hops.get(f, 0),
                 "merged": f in self._merged}
                for f in self._branches
            ]
        if "visibility:entries" in cypher:
            self.entry_queries += 1
            return [{"fqn": f} for f in self._entries]
        if "visibility:reader-cutoffs" in cypher:
            # No fork recorded: every ancestor reads as before (the cutoff on a real graph —
            # `tests/integration/test_a_branch_reads_its_ancestors_as_of_its_fork_neo4j.py`).
            return []
        raise AssertionError(f"unexpected query: {cypher[:60]}")


@pytest.fixture(autouse=True)
def _clean_cache() -> None:
    reachability_cache.clear()


@pytest.mark.asyncio
class TestTheCache:
    async def test_the_traversal_is_reused_across_calls(self) -> None:
        """The hooks ask about every file of a turn. One traversal per file is
        how a correctness phase becomes the reason the product feels slow."""
        store = _Store(branches=[f"{PID}::branch/{REPO}/main"])

        for _ in range(3):
            await visibility.visible_branches(
                store, project_id=PID, repo_id=REPO, branch="feat/x",
            )

        assert store.branch_queries == 1

    async def test_the_layers_and_the_lines_read_the_same_traversal(self) -> None:
        """The set, the layers a layered read stacks and the lines a nearest-position read ranks
        are one traversal's answer. Kept for the set alone, the other two walked the graph on
        every call: 288–320 ms on a base line with 2 444 merged branches, on every Read and Edit."""
        store = _Store(branches=[f"{PID}::branch/{REPO}/main"])

        for _ in range(3):
            await visibility.visible_branches(store, project_id=PID, repo_id=REPO, branch="feat/x")
            await visibility.read_layers(store, project_id=PID, repo_id=REPO, branch="feat/x")
            await visibility.reader_lines(store, project_id=PID, repo_id=REPO, branch="feat/x")

        assert store.branch_queries == 1
        reachability_cache.invalidate_project(PID)
        await visibility.read_layers(store, project_id=PID, repo_id=REPO, branch="feat/x")
        assert store.branch_queries == 2, "a write of the branch graph must reach the layers too"

    async def test_entries_are_never_cached(self) -> None:
        """An agent that writes an entry and cannot find it has been handed a
        knowledge base that hides what it was just told. The entry lookup is one
        indexed match — caching it buys little and costs that."""
        store = _Store(
            branches=[f"{PID}::branch/{REPO}/main"], entries=["k1"],
        )

        for _ in range(3):
            await visibility.visible_entry_fqns(
                store, project_id=PID, repo_id=REPO, branch="feat/x",
            )

        assert store.branch_queries == 1
        assert store.entry_queries == 3

    async def test_a_merge_into_an_ancestor_invalidates_my_answer(self) -> None:
        """The hole in keying the cache on my own tip: someone merges feat/y into
        stable, my visible set grows, and feat/x has not moved at all. Only a
        project-wide drop on branch-graph writes catches this."""
        store = _Store(branches=[f"{PID}::branch/{REPO}/stable"])
        await visibility.visible_branches(
            store, project_id=PID, repo_id=REPO, branch="feat/x",
        )

        reachability_cache.invalidate_project(PID)
        await visibility.visible_branches(
            store, project_id=PID, repo_id=REPO, branch="feat/x",
        )

        assert store.branch_queries == 2

    async def test_invalidation_does_not_reach_another_project(self) -> None:
        store = _Store(branches=[f"{PID}::branch/{REPO}/main"])
        await visibility.visible_branches(
            store, project_id=PID, repo_id=REPO, branch="feat/x",
        )
        await visibility.visible_branches(
            store, project_id=OTHER_PID, repo_id=REPO, branch="feat/x",
        )

        dropped = reachability_cache.invalidate_project(PID)

        assert dropped == 1
        assert reachability_cache.size() == 1

    async def test_a_stale_entry_expires(self, monkeypatch: Any) -> None:
        """Backstop for a branch graph written by another process. Without it the
        design is correct only because graph-service happens to run singly."""
        store = _Store(branches=[f"{PID}::branch/{REPO}/main"])
        clock = [1000.0]
        monkeypatch.setattr(reachability_cache.time, "monotonic", lambda: clock[0])

        await visibility.visible_branches(
            store, project_id=PID, repo_id=REPO, branch="feat/x",
        )
        clock[0] += reachability_cache.CACHE_TTL_SECONDS + 1
        await visibility.visible_branches(
            store, project_id=PID, repo_id=REPO, branch="feat/x",
        )

        assert store.branch_queries == 2

    async def test_the_cache_stays_bounded(self, monkeypatch: Any) -> None:
        """A long-lived process must not accumulate one entry per branch of every
        project it has ever served."""
        monkeypatch.setattr(reachability_cache, "CACHE_MAX_ENTRIES", 3)
        store = _Store(branches=["b"])

        for i in range(6):
            await visibility.visible_branches(
                store, project_id=PID, repo_id=REPO, branch=f"feat/{i}",
            )

        assert reachability_cache.size() <= 3


@pytest.mark.asyncio
class TestCodeIsReadFromTheReadersOwnLine:
    """Knowledge flows along a merge; code does not. A branch merged into a line is visible to its
    readers — its knowledge, its positions — but its overlay is its own copy of the files it changed,
    as of its tip. The line holds those commits in its own code and moves on, so layered over the
    line that copy hides every later change to those files (the live smoke leg, 2026-10-08)."""

    MAIN = f"{PID}::branch/{REPO}/main"
    MERGED = f"{PID}::branch/{REPO}/feat/merged"
    INTO_PARENT = f"{PID}::branch/{REPO}/feat/a-merged-into-parent"
    PARENT = f"{PID}::branch/{REPO}/feat/parent"
    MINE = f"{PID}::branch/{REPO}/feat/mine"

    def _store(self) -> _Store:
        """The traversal's answer for a reader on ``feat/mine``, cut from ``feat/parent``, cut from
        ``main``: farthest first; what was merged into a line sits at that line's distance."""
        return _Store(
            branches=[self.MAIN, self.MERGED, self.INTO_PARENT, self.PARENT, self.MINE],
            hops={self.MAIN: 2, self.MERGED: 2, self.INTO_PARENT: 1, self.PARENT: 1, self.MINE: 0},
            merged={self.MERGED, self.INTO_PARENT},
        )

    async def test_a_merged_line_is_no_layer_of_code(self) -> None:
        layers = await visibility.read_layers(self._store(), project_id=PID, repo_id=REPO, branch="feat/mine")

        assert [(layer.kind, layer.branch) for layer in layers] == [
            ("base", ""), ("ancestor", "main"), ("ancestor", "feat/parent"), ("branch", "feat/mine"),
        ]

    async def test_a_merged_line_is_still_seen_for_its_knowledge(self) -> None:
        store = self._store()

        seen = await visibility.visible_branches(store, project_id=PID, repo_id=REPO, branch="feat/mine")
        nearest = await visibility.reader_lines(store, project_id=PID, repo_id=REPO, branch="feat/mine")

        assert {self.MERGED, self.INTO_PARENT} <= set(seen)
        assert {self.MERGED, self.INTO_PARENT} <= set(nearest)


@pytest.mark.asyncio
class TestWhatIsVisible:
    async def test_pending_entries_are_excluded(self) -> None:
        """Their work is committed nowhere Council can see, so they belong to
        their own task stand and nowhere else (ADR-061 §4)."""
        store = _Store(branches=[f"{PID}::branch/{REPO}/main"], entries=["k1"])

        await visibility.visible_entry_fqns(
            store, project_id=PID, repo_id=REPO, branch="feat/x",
        )

        assert store.last_params["pending"] == ANCHOR_PENDING

    async def test_a_branch_nobody_has_swept_sees_nothing_and_asks_nothing(
        self,
    ) -> None:
        """No reachable branches means no entries by construction. Running the
        entry query anyway would scan for a match that cannot exist."""
        store = _Store(branches=[])

        assert await visibility.visible_entry_fqns(
            store, project_id=PID, repo_id=REPO, branch="feat/x",
        ) == []
        assert store.entry_queries == 0


class TestTheSwitchIsOneLever:
    """ADR-061 B2.5. Branch visibility is a product-level policy, and the phase
    invariant — a rule applied to some readers and not others lies selectively —
    is held by a single setting rather than by remembering to flip N callers."""

    def test_it_is_on_by_default(self) -> None:
        """Branch visibility is the point of the phase, so it is the default.

        The earlier default was off, on the grounds that turning it on would
        change what users see the moment it ships, for every project whose
        branch graph is not yet built. That objection is answered by
        ``read_scope``, not waved away: a project with no branch graph is not
        filtered at all, and the first authoritative sweep binds every
        pre-existing entry to the default branches before filtering can begin
        (§14). Both halves are pinned below and in ``TestTurningItOnIsSafe``.
        """
        from graph_service.config import Settings

        assert Settings().branch_scoped_reads is True

    def test_every_branch_aware_read_consults_the_same_setting(self) -> None:
        """One filtered path and one not is precisely the selective lie.

        Derived, not counted. The first version asserted ``count(...) == 2`` and
        broke the moment a third branch-aware read was added — a hand-maintained
        number that says nothing about the invariant and has to be edited every
        time the invariant is HONOURED. What matters is that no handler reads a
        branch without also consulting the lever.
        """
        import inspect

        from graph_service.servicer import GraphServiceImpl

        from tests.assembled_classes import assembly_modules

        offenders = _reads_that_skip_the_lever(
            *(inspect.getsource(module) for module in assembly_modules(GraphServiceImpl)),
        )

        assert not offenders, (
            f"{offenders} take a reader's branch but never consult "
            "settings.branch_scoped_reads — branch visibility would then be on "
            "for some readers and off for others, which lies selectively."
        )

    def test_the_lever_is_found_where_a_handler_delegates_it(self) -> None:
        """The instrument, on an input where each answer is known before the run.

        ADR-169 moved both path roads' layer resolution into one helper
        (`_delivery_reader`), which consults the lever for both. Reading each handler's
        own text, the gate called them offenders — the invariant held and the instrument
        could not see it. It now follows `self._helper(...)` calls within the module;
        these two synthetic servicers are the control that it does, in both directions.
        """
        delegated = '''
class S:
    async def get_rules(self, req):
        return await self._layers(req.branch)

    async def _layers(self, branch):
        if settings.branch_scoped_reads and branch:
            return 1
        return None
'''
        forgotten = delegated.replace("settings.branch_scoped_reads and ", "")

        assert _reads_that_skip_the_lever(delegated) == []
        assert _reads_that_skip_the_lever(forgotten) == ["get_rules"]

    def test_the_guard_actually_finds_the_branch_aware_reads(self) -> None:
        """A guard that matches nothing passes forever.

        Asked of the GUARD'S OWN WALK, not of the source text. It used to be
        ``src.count("settings.branch_scoped_reads") >= 3`` — a proxy, and one that
        answers a different question than the guard asks (audit AF-172): three
        mentions inside comments satisfy it, and it stays green even if the walk
        above stops recognising a single handler. A control that can pass while the
        thing it controls is blind is not a control.
        """
        aware = self._branch_aware_reads()

        assert len(aware) >= 3, (
            f"the walk recognised only {sorted(aware)} as branch-aware reads. Either "
            "graph-service really has fewer than three, or the predicate above no "
            "longer matches them — and then the guard beside this test is judging "
            "almost nothing."
        )

    @staticmethod
    def _branch_aware_reads() -> set[str]:
        """Handlers the guard's own predicate counts as branch-aware reads.

        Shared with the guard deliberately: a control derived from a DIFFERENT rule
        would pass while the guard's rule was broken, which is the failure it exists
        to catch.
        """
        import ast  # noqa: PLC0415
        import inspect  # noqa: PLC0415

        from graph_service.servicer import GraphServiceImpl  # noqa: PLC0415

        from tests.assembled_classes import assembly_modules  # noqa: PLC0415

        found: set[str] = set()
        for module in assembly_modules(GraphServiceImpl):
            src = inspect.getsource(module)
            for node in ast.walk(ast.parse(src)):
                if not isinstance(node, ast.AsyncFunctionDef):
                    continue
                body = ast.get_source_segment(src, node) or ""
                if ("request.branch" in body or "req.branch" in body) and (
                    "settings.branch_scoped_reads" in body
                ) and node.name.startswith("get_"):
                    found.add(node.name)
        return found


@pytest.mark.asyncio
class TestTheBriefingQuery:
    """`brief_me_on`'s knowledge fetch, moved into graph-service (B2.4.c.2).

    It used to run its own Cypher in rag-service through the generic Query RPC,
    so the project's main reading tool saw neither the branch scope nor the
    draft filter. Both live here; the query had to move to reach them.
    """

    async def _rows(self, monkeypatch: Any, **kw: Any) -> tuple[str, dict[str, Any]]:
        from graph_service.domain.knowledge import reads as knowledge_reads

        seen: dict[str, Any] = {}

        class _Repo:
            async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
                seen["cypher"] = cypher
                seen["params"] = params
                return []

        async def _scope(*_a: Any, **_k: Any) -> Any:
            return visibility.ReadScope(branch_fqns=["b1"])

        monkeypatch.setattr(knowledge_reads, "_read_scope", _scope)
        # The domain takes the concrete repository; this fake stands in for it
        # to capture the query, which is the whole subject of these tests.
        await knowledge_reads.get_knowledge_for_briefing(
            cast("Any", _Repo()), PID, "proj::file/a.py", "u1", **kw,
        )
        return seen["cypher"], seen["params"]

    async def test_it_filters_drafts(self, monkeypatch: Any) -> None:
        """The old copy did not, so a brief could show another user's draft."""
        cypher, params = await self._rows(monkeypatch)

        assert "is_draft" in cypher
        assert params["uid"] == "u1"

    async def test_it_carries_the_branch_predicate(self, monkeypatch: Any) -> None:
        cypher, _params = await self._rows(monkeypatch, apply_branch_scope=True)

        assert "ANCHORED_IN" in cypher

    async def test_it_keeps_the_briefing_s_own_shape(self, monkeypatch: Any) -> None:
        """NOT the 5-row context query: the brief takes 50 ordered by
        ``created_at`` and ranks them itself. Collapsing the two would cut every
        brief to five entries in a different order. The target's own entries come
        before those only about its file (`holder_only`, ADR-186 amendment 2026-10-27)."""
        cypher, _params = await self._rows(monkeypatch)

        assert "LIMIT 50" in cypher
        assert "created_at" in cypher
        assert "ORDER BY holder_only, k.created_at DESC" in cypher


class _ScopeStore:
    """Answers the two questions ``read_scope`` asks, and nothing else."""

    def __init__(
        self, *, visible: list[str] | None = None,
        defaults: list[tuple[str, str]] | None = None,
    ) -> None:
        self._visible = visible or []
        self._defaults = defaults or []

    async def query(self, cypher: str, **_params: Any) -> list[dict[str, Any]]:
        if "branches:visible" in cypher:
            return [{"fqn": f} for f in self._visible]
        if "branches:defaults" in cypher:
            return [
                {"repo_id": repo, "name": name} for repo, name in self._defaults
            ]
        raise AssertionError(f"unexpected query: {cypher[:60]}")


@pytest.mark.asyncio
class TestTurningItOnIsSafe:
    """What lets ``branch_scoped_reads`` default to ON (B2.5).

    The lever changes what users see, so the reason it can ship enabled has to
    be a property of the code rather than a hope about deployments. There are
    two, and each is a different degradation that must not be collapsed into
    the other.
    """

    async def test_a_project_with_no_branch_graph_is_not_filtered(self) -> None:
        """Nothing has ever been swept. Filtering here would empty the knowledge
        base of every project that has not run an analysis since this shipped —
        the single objection that kept the default off."""
        scope = await visibility.read_scope(
            cast("Any", _ScopeStore()),
            project_id=PID, line=visibility.ReaderLine(branch="feat/x", repo_id=REPO),
        )

        assert not scope.filtered
        assert "no branch graph yet" in scope.unfiltered_reason

    async def test_asking_for_every_branch_drops_reachability_and_nothing_else(
        self,
    ) -> None:
        """The analyst's view, and it has to be ASKED for.

        "No branch named" had to mean two things at once: a reader who wants the
        whole picture, and an agent that did not say where it is standing. Both
        got the base layer — silently short for the first, correct for the
        second. Widening the silent case would be the worse fix: the reader most
        likely to say nothing is the one with the least claim to see everything.

        It is still FILTERED. Implemented first as "no filter", it thereby also
        dropped the incarnation and pending rules — which have nothing to do
        with reachability — and served archived work under a branch name that
        had since been taken over by somebody else (found end-to-end
        2026-08-05).
        """
        scope = await visibility.read_scope(
            cast("Any", _ScopeStore(defaults=[(REPO, "main")])),
            project_id=PID, line=visibility.ReaderLine(branch=BRANCH_ALL, repo_id=REPO),
        )

        assert scope.wide
        assert scope.filtered
        assert scope.branch_fqns == []
        assert scope.predicate == visibility.WIDE_ANCHOR_PREDICATE

    async def test_the_wide_predicate_keeps_the_rules_reachability_does_not_own(
        self,
    ) -> None:
        """Stated against the Cypher itself: the two predicates must differ in
        exactly one clause. A copy that drifts is how the guards were lost."""
        wide = visibility.WIDE_ANCHOR_PREDICATE
        narrow = visibility.UNCUT_ANCHOR_PREDICATE

        # The cut predicate reads its uncut lines by the uncut predicate itself, under their own list.
        assert narrow.replace("$branch_fqns", "$uncut_fqns") in visibility.VISIBLE_ANCHOR_PREDICATE
        assert "b.fqn IN $branch_fqns" in narrow
        assert "b.fqn IN $branch_fqns" not in wide
        for kept in ("$pending", "a.task_id", "incarnation"):
            assert kept in wide, f"the wide view dropped {kept}"

    async def test_an_unswept_project_asking_for_everything_is_unfiltered(
        self,
    ) -> None:
        """Nothing to narrow BY. Applying the predicate here would answer a
        project that has never been swept with silence — the same objection that
        governs every other reader."""
        scope = await visibility.read_scope(
            cast("Any", _ScopeStore()),
            project_id=PID, line=visibility.ReaderLine(branch=BRANCH_ALL, repo_id=REPO),
        )

        assert not scope.filtered
        assert not scope.wide
        assert "no branch graph yet" in scope.unfiltered_reason

    async def test_a_branch_literally_named_star_cannot_exist(self) -> None:
        """The sentinel is safe precisely because git refuses it in a ref name,
        so no repository can produce a branch this would shadow. Pinned so a
        later change of sentinel has to face the question."""
        assert BRANCH_ALL == "*"
        proc = subprocess.run(  # noqa: S603
            ["git", "check-ref-format", "--branch", BRANCH_ALL],  # noqa: S607
            check=False, capture_output=True,
        )
        assert proc.returncode != 0

    async def test_an_unplaceable_branch_gets_the_base_layer(self) -> None:
        """A local branch nobody pushed. This reader is narrowed — to the
        defaults, which is what a reader without branches saw before the phase.
        Showing everything instead would leak other people's feature work."""
        scope = await visibility.read_scope(
            cast("Any", _ScopeStore(defaults=[(REPO, "main")])),
            project_id=PID, line=visibility.ReaderLine(branch="feat/never-pushed", repo_id=REPO),
        )

        assert scope.filtered
        assert scope.branch_fqns == [f"{PID}::branch/{REPO}/main"]

    async def test_every_repository_default_is_in_the_base_layer(self) -> None:
        """Multi-repo: an entry bound to one repository's default must not be
        invisible to a reader in another (ADR-046)."""
        scope = await visibility.read_scope(
            cast("Any", _ScopeStore(defaults=[(REPO, "main"), ("other", "master")])),
            project_id=PID, line=visibility.ReaderLine(branch="", repo_id=""),
        )

        assert scope.branch_fqns == [
            f"{PID}::branch/{REPO}/main",
            f"{PID}::branch/other/master",
        ]

    async def test_a_placeable_branch_is_narrowed_to_its_own_line(self) -> None:
        scope = await visibility.read_scope(
            cast("Any", _ScopeStore(visible=[f"{PID}::branch/{REPO}/feat/x"])),
            project_id=PID, line=visibility.ReaderLine(branch="feat/x", repo_id=REPO),
        )

        assert scope.branch_fqns == [f"{PID}::branch/{REPO}/feat/x"]
        assert scope.unfiltered_reason == ""


class TestTheCutPredicateReadsListsNotAMap:
    """The cut lines reach Neo4j as a list beside the uncut ones, never as a map indexed by a graph value (BR-3.3c;
    the measurement behind the form: `knowledge/note/006c02a5466a43d392cdcf5e5ee72551`)."""

    def test_the_scope_splits_its_lines_by_whether_they_are_cut(self) -> None:
        main, feat = f"{PID}::branch/{REPO}/main", f"{PID}::branch/{REPO}/feat/x"
        scope = visibility.ReadScope(branch_fqns=[feat, main], cutoffs={main: {"seq": 3, "tip": True}})

        params = scope.params()

        assert params["uncut_fqns"] == [feat]
        assert params["cut_fqns"] == [main]
        assert params["cut_lines"] == [{"fqn": main, "seq": 3, "tip": True}]
        assert params["branch_fqns"] == [feat, main]
        assert scope.predicate == visibility.VISIBLE_ANCHOR_PREDICATE

    def test_a_scope_with_no_cut_reads_by_the_uncut_predicate(self) -> None:
        scope = visibility.ReadScope(branch_fqns=[f"{PID}::branch/{REPO}/main"])

        assert scope.predicate == visibility.UNCUT_ANCHOR_PREDICATE
        assert scope.params()["cut_lines"] == []


@pytest.mark.asyncio
class TestAReaderWithoutABranchSeesWhatTheDefaultSees(TestTurningItOnIsSafe):
    """"The base layer" means what the default branch SEES (D22).

    ADR-061 §13 gives a reader whose branch cannot be placed the base layer, and
    the base layer is the default branch's view. It was built as the default
    branch's NODE: the bare FQN, without the traversal that a named reader gets.

    So the two readers who should be identical were not. Measured live the
    moment ``branch_scoped_reads`` was defaulted on (2026-08-03): a reader on
    ``master`` drew from 11 branches and saw 53 entries, a reader who named no
    branch drew from 2 and saw 40. The 14 missing ones were all written on
    branches that had been MERGED INTO master — work that is in master, whose
    knowledge is part of the default branch's history by construction.

    The branchless reader is the common one: the UI, any MCP call that omits
    ``branch``, and the curator's own fetch. Off by default this cost nothing;
    on by default it silently hides every merged branch's knowledge from almost
    everybody.
    """

    async def test_it_draws_from_everything_merged_into_the_default(self) -> None:
        merged_in = [
            f"{PID}::branch/{REPO}/main",
            f"{PID}::branch/{REPO}/feat/done",
        ]
        scope = await visibility.read_scope(
            cast("Any", _ScopeStore(visible=merged_in, defaults=[(REPO, "main")])),
            project_id=PID, line=visibility.ReaderLine(branch="", repo_id=""),
        )

        assert scope.branch_fqns == merged_in

    async def test_it_matches_a_reader_who_names_the_default(self) -> None:
        """The two are the same reader described two ways."""
        merged_in = [
            f"{PID}::branch/{REPO}/main",
            f"{PID}::branch/{REPO}/feat/done",
        ]
        store = _ScopeStore(visible=merged_in, defaults=[(REPO, "main")])

        named = await visibility.read_scope(
            cast("Any", store), project_id=PID, line=visibility.ReaderLine(branch="main", repo_id=REPO),
        )
        reachability_cache.clear()
        unnamed = await visibility.read_scope(
            cast("Any", store), project_id=PID, line=visibility.ReaderLine(branch="", repo_id=""),
        )

        assert set(named.branch_fqns) == set(unnamed.branch_fqns)

    async def test_every_repository_contributes_its_own_reachable_set(self) -> None:
        """Multi-repo: the base layer is the union over repositories, and each
        one brings what its own default absorbed."""
        scope = await visibility.read_scope(
            cast("Any", _ScopeStore(
                visible=[f"{PID}::branch/{REPO}/main"],
                defaults=[(REPO, "main"), ("other", "master")],
            )),
            project_id=PID, line=visibility.ReaderLine(branch="", repo_id=""),
        )

        assert f"{PID}::branch/{REPO}/main" in scope.branch_fqns
