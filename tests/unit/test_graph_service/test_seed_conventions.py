"""Tests for graph-service default-convention seeding + retirement (ADR-048).

These mock ``repo.query`` to pin the Python contract: which FQNs are seeded,
the Cypher shapes, the marker + hash stamps, project-id validation, and the
created/updated/skipped/user_edited accounting. Real MERGE behaviour against
Neo4j is a separate integration concern (``tests/integration/
test_seed_idempotency.py``); here we prove the domain decision logic.

The load-bearing decision is the RE-SYNC: the FQN is a slug of the NAME, so a
re-worded default matches its own old node by name. Keying on the name alone
(the old ON-CREATE-only contract) meant a wording fix never reached an existing
project. The body hash is what makes refreshing it safe — we refresh only a copy
that still hashes to what WE seeded, and never one an operator has reworded.

Retirement rides the same pass, strictly after seeding — that order IS the
guarantee that a superseding rule exists before its predecessor is switched off.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_shared.content_hash import convention_content_hash
from ai_council_shared.default_conventions import (
    DEFAULT_CONVENTION_MARKER,
    DefaultConvention,
    load_default_conventions,
    load_retired_conventions,
)
from graph_service.domain.conventions import (
    _RESYNC_CONVENTION_CYPHER,
    _RETIRE_CONVENTION_CYPHER,
    _SEED_CONVENTION_CYPHER,
    CONVENTION_LABEL,
    _convention_fqn,
    retire_superseded_conventions,
    seed_default_conventions,
)

from tests.graph_query_doubles import with_write_transactions

# Node states a seed pass can meet at an already-occupied FQN.
CREATED = "created"          # nothing was there — the MERGE created it
CURRENT = "current"          # our copy, already carrying this exact YAML text
STALE = "stale"              # our copy, un-edited, but the YAML has moved on
USER_EDITED = "user_edited"  # our copy, reworded by the operator
FOREIGN = "foreign"          # a hand-authored convention that shares the name


def _yaml_hash(dc: DefaultConvention) -> str:
    return convention_content_hash(
        name=dc.name, description=dc.description, severity=dc.severity,
        category=dc.category, scope=dc.scope, binding_conditions=None,
    )


def _seed_row(state: str, dc: DefaultConvention) -> dict[str, Any]:
    """One ``_SEED_CONVENTION_CYPHER`` result row for a node in ``state``."""
    if state == CREATED:
        return {"created": True, "content_hash": "", "seeded_content_hash": ""}
    if state == CURRENT:
        return {
            "created": False,
            "content_hash": _yaml_hash(dc),
            "seeded_content_hash": _yaml_hash(dc),
        }
    if state == STALE:
        # Body still equals what we seeded, but that was the PREVIOUS wording.
        return {
            "created": False,
            "content_hash": "hash-of-the-previous-yaml",
            "seeded_content_hash": "hash-of-the-previous-yaml",
        }
    if state == USER_EDITED:
        # The operator reworded our copy, so its body drifted away from the
        # stamp we left behind.
        return {
            "created": False,
            "content_hash": "hash-of-the-operators-wording",
            "seeded_content_hash": "hash-of-the-previous-yaml",
        }
    if state == FOREIGN:
        # Never seeded by us — no stamp at all.
        return {
            "created": False,
            "content_hash": "hash-of-a-hand-authored-rule",
            "seeded_content_hash": "",
        }
    raise AssertionError(f"unknown state {state!r}")


def _make_repo(
    states: list[str],
    retire_hits: list[bool] | None = None,
) -> MagicMock:
    """Repo replaying one seed result per default (plus any re-sync write),
    then one result per retire query.

    ``retire_hits`` says whether each retire MATCH found an enabled node; a miss
    yields ``[]`` (already retired, or never existed in this project).
    """
    repo = MagicMock()
    defaults = load_default_conventions()
    results: list[list[dict[str, Any]]] = []
    for state, dc in zip(states, defaults, strict=False):
        results.append([_seed_row(state, dc)])
        if state == STALE:
            results.append([{"name": dc.name}])  # the re-sync write
    if states and retire_hits is None:
        retire_hits = [False] * len(load_retired_conventions())
    for hit, rc in zip(retire_hits or [], load_retired_conventions(), strict=False):
        results.append([{"name": rc.name}] if hit else [])
    repo.query = AsyncMock(side_effect=results)
    return with_write_transactions(repo)


class _RecordingTransaction:
    """Statements a seed ran inside its transaction, apart from the repository's own, and whether it was open."""

    def __init__(self, repo: MagicMock) -> None:
        self.repo = repo
        self.statements: list[str] = []
        self.opened: list[tuple[str, ...]] = []
        self.open = False
        real = repo.query

        async def repo_query(cypher: str, **params: Any) -> Any:  # noqa: ANN401
            assert not self.open, f"ran beside the seed's open transaction: {cypher[:40]}"
            return await real(cypher, **params)

        self._real = real
        repo.query = AsyncMock(side_effect=repo_query)
        repo.write_transaction = self.write_transaction

    @asynccontextmanager
    async def write_transaction(self, *labels: str) -> AsyncIterator[_RecordingTransaction]:
        self.opened.append(labels)
        self.open = True
        try:
            yield self
        finally:
            self.open = False

    async def query(self, cypher: str, **params: Any) -> Any:  # noqa: ANN401
        self.statements.append(cypher)
        return await self._real(cypher, **params)


def _seed_calls(repo: MagicMock) -> list[Any]:
    return [c for c in repo.query.await_args_list if c.args[0] == _SEED_CONVENTION_CYPHER]


def _resync_calls(repo: MagicMock) -> list[Any]:
    return [
        c for c in repo.query.await_args_list if c.args[0] == _RESYNC_CONVENTION_CYPHER
    ]


@pytest.mark.asyncio
class TestOneTransactionPerProject:
    """KR-29: the label names the transaction, the rules of one project land together, and the retirement
    stays outside. Atomicity itself is judged on a real store,
    ``tests/integration/test_a_bare_writer_leaves_its_label_indexed_neo4j.py``."""

    @pytest.mark.asyncio
    async def test_every_rule_and_its_refresh_run_in_one_transaction_naming_the_label(self) -> None:
        defaults = load_default_conventions()
        recording = _RecordingTransaction(_make_repo([STALE] + [CREATED] * (len(defaults) - 1)))

        await seed_default_conventions(recording.repo, "proj-1")

        assert recording.opened == [(CONVENTION_LABEL,)]
        assert recording.statements.count(_SEED_CONVENTION_CYPHER) == len(defaults)
        assert recording.statements.count(_RESYNC_CONVENTION_CYPHER) == 1

    @pytest.mark.asyncio
    async def test_the_retirement_runs_after_the_transaction_closes(self) -> None:
        """The repository's own `query` refuses to run while the transaction is open, so a retirement moved
        inside the block, or run through a second connection beside it, is red here."""
        defaults = load_default_conventions()
        retired = load_retired_conventions()
        recording = _RecordingTransaction(
            _make_repo([CURRENT] * len(defaults), retire_hits=[False] * len(retired)),
        )

        await seed_default_conventions(recording.repo, "proj-1")

        assert _RETIRE_CONVENTION_CYPHER not in recording.statements
        assert retired, "with nothing to retire this test reads nothing"
        assert recording.repo.query.await_count == len(retired)


class TestSeedDefaultConventions:
    async def test_seeds_every_default_with_derived_fqn_and_marker(self) -> None:
        defaults = load_default_conventions()
        retired = load_retired_conventions()
        repo = _make_repo([CREATED] * len(defaults))

        result = await seed_default_conventions(repo, "proj-1")

        assert result == {
            "created": len(defaults),
            "updated": [],
            "skipped": 0,
            "user_edited": 0,
            "total": len(defaults),
            "retired": [],
        }
        assert repo.query.await_count == len(defaults) + len(retired)

        # Each seed call: ON-CREATE Cypher, FQN derived from (project_id, name),
        # props carry the versioned marker + both hash stamps.
        for call, dc in zip(_seed_calls(repo), defaults, strict=True):
            cypher = call.args[0]
            kwargs = call.kwargs
            assert cypher == _SEED_CONVENTION_CYPHER
            assert "ON CREATE SET" in cypher
            assert kwargs["fqn"] == _convention_fqn("proj-1", dc.name)
            props = kwargs["props"]
            assert props["seeded_default"] == DEFAULT_CONVENTION_MARKER
            assert props["name"] == dc.name
            assert props["scope"] == "project"
            assert props["project_id"] == "proj-1"
            # Both stamps, equal at creation: content_hash tracks the node's body
            # from now on, seeded_content_hash remembers what WE wrote here.
            assert props["content_hash"] == _yaml_hash(dc)
            assert props["seeded_content_hash"] == _yaml_hash(dc)

    async def test_retirement_runs_strictly_after_every_seed(self) -> None:
        # Order is the safety property: the successor must be in the graph before
        # its predecessor is switched off.
        defaults = load_default_conventions()
        retired = load_retired_conventions()
        repo = _make_repo([CREATED] * len(defaults))

        await seed_default_conventions(repo, "proj-1")

        cyphers = [call.args[0] for call in repo.query.await_args_list]
        assert cyphers[: len(defaults)] == [_SEED_CONVENTION_CYPHER] * len(defaults)
        assert cyphers[len(defaults) :] == [_RETIRE_CONVENTION_CYPHER] * len(retired)

    async def test_reports_conventions_it_switched_off(self) -> None:
        defaults = load_default_conventions()
        retired = load_retired_conventions()
        # Only the first retired rule still exists+enabled in this project.
        hits = [True] + [False] * (len(retired) - 1)
        repo = _make_repo([CURRENT] * len(defaults), retire_hits=hits)

        result = await seed_default_conventions(repo, "proj-1")

        assert result["retired"] == [
            {
                "fqn": _convention_fqn("proj-1", retired[0].name),
                "name": retired[0].name,
                "superseded_by_fqn": _convention_fqn("proj-1", retired[0].superseded_by),
            },
        ]

    async def test_steady_state_run_writes_nothing(self) -> None:
        # Every default already carries this exact YAML text → no re-sync writes.
        defaults = load_default_conventions()
        repo = _make_repo([CURRENT] * len(defaults))

        result = await seed_default_conventions(repo, "proj-1")

        assert result["created"] == 0
        assert result["skipped"] == len(defaults)
        assert result["updated"] == []
        assert result["user_edited"] == 0
        assert result["total"] == len(defaults)
        assert _resync_calls(repo) == []

    async def test_mixed_created_and_skipped_counts(self) -> None:
        defaults = load_default_conventions()
        # First already exists (unchanged), the rest are newly created.
        states = [CURRENT] + [CREATED] * (len(defaults) - 1)
        repo = _make_repo(states)

        result = await seed_default_conventions(repo, "proj-1")

        assert result["created"] == len(defaults) - 1
        assert result["skipped"] == 1

    async def test_reworded_yaml_refreshes_an_unedited_copy(self) -> None:
        """THE regression this exists for: the FQN is a slug of the name, so a
        re-worded default matches its own old node — and used to be skipped
        forever.  An un-edited copy (body still hashes to what we seeded) is
        refreshed to the new text.
        """
        defaults = load_default_conventions()
        states = [STALE] + [CURRENT] * (len(defaults) - 1)
        repo = _make_repo(states)

        result = await seed_default_conventions(repo, "proj-1")

        target = defaults[0]
        assert result["updated"] == [
            {"fqn": _convention_fqn("proj-1", target.name), "name": target.name},
        ]
        assert result["user_edited"] == 0

        resync = _resync_calls(repo)
        assert len(resync) == 1
        kwargs = resync[0].kwargs
        assert kwargs["fqn"] == _convention_fqn("proj-1", target.name)
        assert kwargs["pid"] == "proj-1"
        props = kwargs["props"]
        assert props["description"] == target.description
        assert props["content_hash"] == _yaml_hash(target)
        assert props["seeded_content_hash"] == _yaml_hash(target)

    async def test_resync_never_touches_operator_state(self) -> None:
        """The text is Council policy; the on/off toggle and authorship are the
        operator's.  Re-writing ``enabled`` here would silently resurrect a rule
        they switched off, and ``created_at`` would reset the node's age.
        """
        defaults = load_default_conventions()
        repo = _make_repo([STALE] + [CURRENT] * (len(defaults) - 1))

        await seed_default_conventions(repo, "proj-1")

        props = _resync_calls(repo)[0].kwargs["props"]
        assert "enabled" not in props
        assert "created_at" not in props
        assert "author_ids" not in props
        assert "updated_at" in props

    async def test_operator_edited_copy_is_left_alone(self) -> None:
        """The chosen policy: never clobber human work.  A default the operator
        reworded keeps their wording, and is reported so the divergence is
        visible rather than silent.
        """
        defaults = load_default_conventions()
        repo = _make_repo([USER_EDITED] + [CURRENT] * (len(defaults) - 1))

        result = await seed_default_conventions(repo, "proj-1")

        assert result["user_edited"] == 1
        assert result["updated"] == []
        assert _resync_calls(repo) == []

    async def test_hand_authored_convention_sharing_the_name_is_left_alone(
        self,
    ) -> None:
        """No ``seeded_content_hash`` means we never wrote this node — it is not
        ours to refresh, whatever its name.  (A legacy node the backfill could
        not prove un-edited lands in this same branch, by design.)
        """
        defaults = load_default_conventions()
        repo = _make_repo([FOREIGN] + [CURRENT] * (len(defaults) - 1))

        result = await seed_default_conventions(repo, "proj-1")

        assert result["user_edited"] == 1
        assert result["updated"] == []
        assert _resync_calls(repo) == []

    async def test_empty_project_id_rejected(self) -> None:
        repo = _make_repo([])
        with pytest.raises(ValueError, match="project_id"):
            await seed_default_conventions(repo, "")
        repo.query.assert_not_awaited()

    async def test_no_binding_conditions_serialised(self) -> None:
        # Project-scope defaults have no entity binding → empty binding_conditions.
        defaults = load_default_conventions()
        repo = _make_repo([CREATED] * len(defaults))
        await seed_default_conventions(repo, "proj-1")
        for call in _seed_calls(repo):
            assert call.kwargs["props"]["binding_conditions"] == ""


@pytest.mark.asyncio
class TestRetireSupersededConventions:
    async def test_disables_only_enabled_nodes_and_stamps_provenance(self) -> None:
        retired = load_retired_conventions()
        repo = _make_repo([], retire_hits=[True] * len(retired))

        result = await retire_superseded_conventions(repo, "proj-1")

        assert repo.query.await_count == len(retired)
        for call, rc in zip(repo.query.await_args_list, retired, strict=True):
            cypher = call.args[0]
            kwargs = call.kwargs
            assert cypher == _RETIRE_CONVENTION_CYPHER
            # Only an enabled node is a candidate: re-running is a no-op, and a
            # node already switched off never re-emits an audit entry.
            assert "c.enabled = 'true'" in cypher
            assert "c.enabled = 'false'" in cypher
            assert kwargs["fqn"] == _convention_fqn("proj-1", rc.name)
            assert kwargs["superseded_fqn"] == _convention_fqn("proj-1", rc.superseded_by)
            assert kwargs["marker"] == DEFAULT_CONVENTION_MARKER
            assert kwargs["pid"] == "proj-1"
        assert [r["name"] for r in result] == [rc.name for rc in retired]

    async def test_no_match_reports_nothing(self) -> None:
        # Already retired, or the project never had the rule → empty result, so
        # the caller emits no audit entry.
        retired = load_retired_conventions()
        repo = _make_repo([], retire_hits=[False] * len(retired))

        assert await retire_superseded_conventions(repo, "proj-1") == []

    async def test_empty_project_id_rejected(self) -> None:
        repo = _make_repo([])
        with pytest.raises(ValueError, match="project_id"):
            await retire_superseded_conventions(repo, "")
        repo.query.assert_not_awaited()
