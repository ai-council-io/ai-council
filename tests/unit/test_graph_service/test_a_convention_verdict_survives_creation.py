"""A convention's per-condition verdict is available on READ, not only at birth (AF-213).

## The gap

`create_convention` runs `diagnose_binding` and the MCP tool renders it — so an author who
writes a dead condition is told immediately. Until 2026-08-24 that was the ONLY caller, so the
warning existed for one moment and never again.

Conditions die later. A path is renamed, a class moves, a smell stops being detected. The
listing carries `bound_count`, which answers "is the whole rule dead" — and misses precisely
the case the diagnosis exists for: a dead condition inside an `OR`, where the total stays
non-zero and nothing warns at all. The file's own create-time comment says that case "stays
silent forever"; it was silent one surface over.

## The asymmetry this does NOT close, deliberately

Knowledge caps a pattern at `MAX_PATTERN_MATCHES` and drops anything broader. Conventions do
not, and must not: `affected_patterns` are free text an agent INFERS (breadth is an accident),
while `binding_conditions` are typed and deliberate, and `node_type_match: ["Class"]` is MEANT
to match every class. Capping them would disarm the rules whose purpose is breadth. The reason
is recorded in the binding engine's header; what conventions owe instead is this verdict.

## Why the expectation is derived

Both write and read paths are driven with the SAME convention here, and required to agree.
Asserting the read path alone would restate its own guard — and the guard is exactly what a
later edit gets wrong, which is how the two halves of a pair drift apart in this codebase.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest
from graph_service.domain import conventions

PID = "11111111-1111-1111-1111-111111111111"
FQN = f"{PID}::convention/a-rule"
#: One condition that matches, one that is dead. The total stays non-zero — the silent case.
CONDITIONS: dict[str, Any] = {
    "operator": "OR",
    "conditions": [
        {"type": "fqn_match", "pattern": "ui/src/.*Page"},
        {"type": "fqn_match", "pattern": "moved/away/.*"},
    ],
}
LIVE, DEAD = 7, 0


def _repo(*, scope: str = "entity", conditions: dict[str, Any] | None = None) -> Any:
    """A graph where the first condition matches and the second matches nothing."""
    import json
    seen: list[str] = []
    repo = AsyncMock()

    async def dispatch(cypher: str, **params: Any) -> list[dict[str, Any]]:
        seen.append(cypher)
        if "c.binding_conditions AS binding_conditions" in cypher:
            return [{
                "fqn": FQN, "name": "a rule", "description": "d", "severity": "must",
                "category": "architecture", "scope": scope, "enabled": "true",
                "binding_conditions": json.dumps(conditions) if conditions else "",
                "bound_count": LIVE, "bound_entities": [], "author_ids": "[]",
            }]
        if "count(n) AS matched" in cypher:
            # The parameter name is produced by `_build_match_cypher` (`fqn_pat_<i>`), so it
            # is read from what the call ACTUALLY passed rather than guessed — the first
            # version of this stand guessed `p0`, found nothing, and reported every condition
            # dead, which is the answer it was written to detect.
            pattern = " ".join(str(v) for k, v in params.items() if k != "pid")
            return [{"matched": DEAD if "moved" in pattern else LIVE}]
        if "APPLIES_TO]->(n)" in cypher and "RETURN n.fqn AS fqn LIMIT" in cypher:
            return [{"fqn": f"{PID}::file/ai-council/ui/src/HomePage.tsx"}]
        return []

    repo.query.side_effect = dispatch
    repo.upsert_node = AsyncMock()
    repo.seen = seen
    return repo


async def _read(**kw: Any) -> dict[str, Any]:
    return await conventions.get_convention(_repo(**kw), PID, FQN)


class TestTheVerdictIsThereOnRead:
    @pytest.mark.asyncio
    async def test_reading_a_rule_names_the_condition_that_binds_nothing(self) -> None:
        entry = await _read(conditions=CONDITIONS)

        per = (entry.get("binding_diagnostics") or {}).get("per_condition") or []
        assert per, (
            "the verdict existed only at creation, so a condition that died afterwards was "
            f"invisible to the author who came back to look; got {entry.keys()}"
        )
        dead = [c for c in per if not c.get("matched")]
        assert [c["pattern"] for c in dead] == ["moved/away/.*"], (
            "an OR keeps the total non-zero, so naming WHICH condition is dead is the whole "
            f"value of the verdict; got {per}"
        )

    @pytest.mark.asyncio
    async def test_the_live_condition_is_not_reported_as_dead(self) -> None:
        """Control: a verdict that called everything dead would pass the test above."""
        per = (await _read(conditions=CONDITIONS))["binding_diagnostics"]["per_condition"]
        live = [c for c in per if c.get("matched")]
        assert [c["pattern"] for c in live] == ["ui/src/.*Page"], f"got {per}"


class TestTheGuardMatchesTheWritePath:
    """Derived: the read path attaches the verdict exactly where the write path does.

    For the rules the write path still ACCEPTS. Since ADR-148 an entity rule without conditions
    and a project rule with them are refused at creation, so for those two the pair is a refusal
    and a read: the read stays total — such rules exist from before the contract — and names the
    mismatch the write would refuse, rather than dropping the rule from the listing.
    """

    @staticmethod
    async def _write(scope: str, conditions: dict[str, Any] | None) -> dict[str, Any]:
        return await conventions.create_convention(
            _repo(scope=scope, conditions=conditions), PID, "a rule", "d",
            binding_conditions=conditions, scope=scope,
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("scope", "conditions"), [("entity", None), ("project", CONDITIONS)],
    )
    async def test_an_off_contract_rule_is_refused_on_write_and_still_read(
        self, scope: str, conditions: dict[str, Any] | None,
    ) -> None:
        with pytest.raises(conventions.ConventionContractRefused):
            await self._write(scope, conditions)
        read = await _read(scope=scope, conditions=conditions)

        assert read.get("contract_issue"), (
            f"scope={scope!r}: a stored rule the write path would refuse must say so on read; "
            f"got {read}"
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("scope", "conditions"), [("entity", CONDITIONS), ("project", None)],
    )
    async def test_both_paths_agree_on_when_a_verdict_exists(
        self, scope: str, conditions: dict[str, Any] | None,
    ) -> None:
        written = await self._write(scope, conditions)
        read = await _read(scope=scope, conditions=conditions)

        assert ("binding_diagnostics" in written) == ("binding_diagnostics" in read), (
            f"scope={scope!r}, conditions={'some' if conditions else 'none'}: the write path "
            f"{'attaches' if 'binding_diagnostics' in written else 'omits'} the verdict and "
            f"the read path {'attaches' if 'binding_diagnostics' in read else 'omits'} it — "
            "one of the two was edited without the other"
        )

    @pytest.mark.asyncio
    async def test_a_project_scope_rule_gets_no_verdict_on_either_path(self) -> None:
        """The control for the parametrised test: it must not pass by both omitting always."""
        assert "binding_diagnostics" not in await _read(scope="project", conditions=CONDITIONS)
        assert "binding_diagnostics" in await _read(scope="entity", conditions=CONDITIONS)
