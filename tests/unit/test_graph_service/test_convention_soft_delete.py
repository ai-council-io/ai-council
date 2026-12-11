"""Deleting a convention is reversible (AM-1.6.a-followup, user decision 2026-08-13).

`delete_convention` used to `DETACH DELETE` the node and every `APPLIES_TO` edge:
irreversible, no preview, and no way back — while the reversible mechanism sat in
the same module and was used by the policy path. ADR-053 states the reason
retirement disables rather than deletes: authorship, bindings and audit history
survive and an operator can re-enable with one click. The manual path now says
the same thing.

Two things make this cheap rather than a rewrite:

* every DELIVERY query filters `enabled='true'`, so switching the flag stops the
  rule reaching agents at once;
* the ADMIN listing (`LIST_CONVENTIONS_CYPHER`) does NOT filter it, so a deleted
  convention stays visible — which is what makes restore findable rather than
  theoretical. Restore itself already existed: `UpdateConvention(enabled=true)`.

The invariant these tests exist to protect is the one that is easy to lose:
**a convention can now be inactive for three different reasons, and they must
stay distinguishable in the data.** Collapse them into one flag and the
default-set re-sync starts reviving rules an operator deliberately removed.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast
from unittest.mock import AsyncMock

import pytest
from graph_service.domain import conventions as conv

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository


def _as_repo(fake: object) -> Neo4jRepository:
    """Present a fake as the repository the domain declares.

    The fakes implement the only method the domain uses (`query`), so
    structurally they fit; the annotation is nominal, so pyright refuses.
    The sibling tests avoid this by using MagicMock, which types as `Any` —
    but keeping these fakes precisely typed is what caught the field-shift
    bug, so cast once here rather than loosening them.
    """
    return cast("Neo4jRepository", fake)


class _Repo:
    """Records queries; answers the ownership probe from ``node``."""

    def __init__(self, node: dict[str, Any] | None = None) -> None:
        self.node = node if node is not None else {"is_draft": None, "draft_owner_id": None}
        self.queries: list[tuple[str, dict[str, Any]]] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        self.queries.append((cypher, params))
        if "RETURN c.is_draft AS is_draft" in cypher:
            return [self.node]
        # the delete/soft-delete statement's RETURN
        return [{"deleted": 1, "fqn": params.get("fqn", "")}]

    def cypher_text(self) -> str:
        return "\n".join(c for c, _ in self.queries)


@pytest.mark.asyncio
async def test_delete_switches_the_rule_off_instead_of_removing_it() -> None:
    repo = _Repo()
    result = await conv.delete_convention(
        _as_repo(repo), "proj", "proj::convention/no-smart-gateway", caller_user_id="u1",
    )

    text = repo.cypher_text()
    assert "DETACH DELETE" not in text, (
        "the manual path still hard-deletes; authorship, bindings and history "
        "would not survive and there would be no way back"
    )
    assert "c.enabled = 'false'" in text or "c.enabled = $" in text
    assert result.get("deleted") is True


@pytest.mark.asyncio
async def test_delete_stamps_who_and_when_so_it_is_attributable_and_undoable() -> None:
    repo = _Repo()
    await conv.delete_convention(_as_repo(repo), "proj", "proj::convention/x", caller_user_id="u-42")

    text = repo.cypher_text()
    assert "deleted_at" in text, "no timestamp — 'when' is unrecoverable"
    assert "deleted_by" in text, "no actor — the audit log says who called, the node should too"
    params = [p for c, p in repo.queries if "deleted_at" in c][0]
    assert "u-42" in params.values(), f"caller not passed through: {params}"


@pytest.mark.asyncio
async def test_bindings_are_not_touched() -> None:
    """A restored convention must come back already bound.

    Dropping the APPLIES_TO edges would make restore a half-measure: the rule
    would return to the listing and reach nobody until a rebind ran.
    """
    repo = _Repo()
    await conv.delete_convention(_as_repo(repo), "proj", "proj::convention/x")

    assert "DELETE r" not in repo.cypher_text()
    assert "APPLIES_TO" not in repo.cypher_text().replace("OPTIONAL MATCH", "")


@pytest.mark.asyncio
async def test_a_draft_is_still_removed_outright() -> None:
    """Deliberate asymmetry: a draft is the author's scratch, not project policy.

    Soft-deleting it would leave litter nobody can see or clean, so the owner
    clearing their own draft keeps removing it for real.
    """
    repo = _Repo({"is_draft": "true", "draft_owner_id": "u1"})
    await conv.delete_convention(_as_repo(repo), "proj", "proj::convention/d", caller_user_id="u1")

    assert "DETACH DELETE" in repo.cypher_text(), "a draft should still be removed outright"


@pytest.mark.asyncio
async def test_another_users_draft_is_still_refused() -> None:
    repo = _Repo({"is_draft": "true", "draft_owner_id": "owner"})
    result = await conv.delete_convention(_as_repo(repo), "proj", "proj::convention/d", caller_user_id="intruder",
    )

    assert "error" in result
    # The marker, not only the sentence: a refusal nothing downstream can act on travelled as
    # an ordinary payload, and the gateway's write helper hands a payload back as a 200.
    assert result.get("forbidden") is True, (
        "the refusal carries no marker, so the servicer cannot answer PERMISSION_DENIED"
    )
    assert "DETACH DELETE" not in repo.cypher_text()
    assert "enabled" not in repo.cypher_text().replace("c.enabled AS enabled", "")


class _EmptyRepo:
    """A graph holding no such rule: the ownership probe answers nothing."""

    def __init__(self) -> None:
        self.queries: list[str] = []

    async def query(self, cypher: str, **_params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        self.queries.append(cypher)
        return []


class _VanishingRepo:
    """The rule is there at the probe and gone at the write — the only race this path has."""

    async def query(self, cypher: str, **_params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        if "RETURN c.is_draft AS is_draft" in cypher:
            return [{"is_draft": None, "draft_owner_id": None}]
        return []


@pytest.mark.asyncio
async def test_a_rule_that_went_between_the_probe_and_the_write_offers_no_restore() -> None:
    """`restorable` is a promise about THIS rule, so it is made only when one was matched.

    The receipt used to carry `restorable: True` unconditionally — including for the delete
    that switched nothing off, where there is nothing to restore and the reader is sent to
    look for a rule in the bin.
    """
    result = await conv.delete_convention(
        _as_repo(_VanishingRepo()), "proj", "proj::convention/x", caller_user_id="u1",
    )

    assert result["deleted"] is False
    assert result["restorable"] is False, "a restore was promised for a rule nobody switched off"


@pytest.mark.asyncio
async def test_a_rule_that_is_not_there_is_refused_rather_than_receipted() -> None:
    """The second half of the 2026-10-13 report, and the louder half.

    A delete of a rule nobody could find answered `deleted: False` with no `error` key at all,
    plus `already_deleted: False` and `restorable: True` — a receipt about a node that was
    never matched, carried back as an HTTP 200. The UI's mutation read the status and toasted
    "Convention deleted"; the MCP tool guessed not-found from the falsy flag.
    """
    repo = _EmptyRepo()

    result = await conv.delete_convention(
        _as_repo(repo), "proj", "proj::convention/never-existed", caller_user_id="u1",
    )

    assert result.get("not_found") is True, "the servicer cannot answer NOT_FOUND without this"
    assert result.get("error")
    assert "restorable" not in result, "a restore was offered for a rule nobody found"
    assert "deleted" not in result, "a receipt was written for a statement that never ran"
    assert not any(" SET " in cypher or "DELETE" in cypher for cypher in repo.queries), (
        "the delete statement ran against a rule the probe had already not found"
    )


# ---------------------------------------------------------------------------
# The invariant: three reasons to be inactive, all distinguishable
# ---------------------------------------------------------------------------


def test_row_conversion_distinguishes_deleted_from_retired_from_disabled() -> None:
    """One flag for three causes is how the re-sync starts reviving deletions."""
    hashes: dict[str, str] = {}

    retired = conv._row_to_convention(
        {"fqn": "f1", "name": "n", "description": "d", "severity": "must",
         "category": "architecture", "scope": "project", "enabled": "false",
         "retired_by": "council-default@v4", "superseded_by_fqn": "f9"},
        hashes,
    )
    deleted = conv._row_to_convention(
        {"fqn": "f2", "name": "n", "description": "d", "severity": "must",
         "category": "architecture", "scope": "project", "enabled": "false",
         "deleted_at": "2026-08-13T00:00:00Z", "deleted_by": "u-42"},
        hashes,
    )
    disabled = conv._row_to_convention(
        {"fqn": "f3", "name": "n", "description": "d", "severity": "must",
         "category": "architecture", "scope": "project", "enabled": "false"},
        hashes,
    )

    assert retired.get("retired_by")
    assert not retired.get("deleted_at")
    assert deleted.get("deleted_at") == "2026-08-13T00:00:00Z"
    assert deleted.get("deleted_by") == "u-42"
    assert not deleted.get("retired_by")
    assert not disabled.get("deleted_at") and not disabled.get("retired_by")


def test_the_admin_listing_still_returns_a_deleted_convention() -> None:
    """Restore is only real if the operator can find what they deleted.

    Delivery queries filter `enabled='true'`; this one must not, and it must
    carry the deletion stamps so the UI can label and offer a restore.
    """
    assert "enabled: 'true'" not in conv.LIST_CONVENTIONS_CYPHER
    for field in ("c.enabled", "c.deleted_at", "c.deleted_by"):
        assert field in conv.LIST_CONVENTIONS_CYPHER, (
            f"{field} is not returned, so a deleted convention cannot be "
            "labelled or restored from the listing"
        )


def test_every_delivery_path_carries_the_enabled_filter() -> None:
    """The whole mechanism rests on this: switching the flag stops delivery.

    The population is DERIVED — every Cypher in the module that projects a
    convention's body — rather than named. Its predecessor listed three
    constants by hand and was already blind to two more that deliver whole
    bodies: `_PARENT_CHAIN_CYPHER` and the live-overlay selector. A test that
    names its subjects cannot see the subject nobody added to it.

    `test_convention_audience.py` owns the derivation and judges all three
    predicates against it; this keeps the soft-delete half asserted here, where
    a reader of the deletion mechanism will look for it.
    """
    from tests.unit.test_graph_service.test_convention_audience import (
        _NOT_DELIVERY,
        _body_reads,
    )

    delivery = {n: q for n, q in _body_reads().items() if n not in _NOT_DELIVERY}
    assert len(delivery) >= 4, f"derived only {sorted(delivery)} — the derivation is wrong"
    for name, cypher in delivery.items():
        assert "enabled: 'true'" in cypher, f"{name} would deliver a deleted rule"


def test_the_default_resync_cannot_revive_an_operator_deletion() -> None:
    """The trap this block was designed around.

    A seeded default that an operator deletes is still un-edited, so the
    re-sync will refresh its TEXT on the next graph-service start. It must not
    also switch it back on — otherwise policy silently overrides a human
    decision and the rule reappears with no trace of why.
    """
    assert "enabled" in conv._RESYNC_EXCLUDED_PROPS, (
        "the re-sync would write `enabled` and revive operator-deleted defaults"
    )
    assert "deleted_at" in conv._RESYNC_EXCLUDED_PROPS, (
        "the re-sync would clear the deletion stamp, so the node would look "
        "merely disabled and the reason for its state would be lost"
    )
    assert "deleted_by" in conv._RESYNC_EXCLUDED_PROPS


@pytest.mark.asyncio
async def test_retirement_skips_an_already_deleted_convention() -> None:
    """Retirement matches `enabled='true'`, so a deleted rule is left alone.

    Without that, retiring a rule an operator had already deleted would stamp
    `retired_by` over the deletion and make it look like policy did it.
    """
    assert "c.enabled = 'true'" in conv._RETIRE_CONVENTION_CYPHER

    repo = AsyncMock()
    repo.query = AsyncMock(return_value=[])
    retired = await conv.retire_superseded_conventions(_as_repo(repo), "proj")
    assert retired == [], "a no-match retire must report nothing, not guess"


class _StatefulRepo:
    """Repo that remembers `enabled`, so a delete→restore→delete cycle is real."""

    def __init__(self, enabled: str = "true", deleted_at: str | None = None) -> None:
        self.enabled = enabled
        self.deleted_at = deleted_at
        self.queries: list[tuple[str, dict[str, Any]]] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        self.queries.append((cypher, params))
        if "RETURN c.is_draft AS is_draft" in cypher:
            return [{"is_draft": None, "draft_owner_id": None}]
        was = self.enabled
        self.enabled = "false"
        if was == "true":
            self.deleted_at = params.get("now")
        return [{"deleted": 1, "was_enabled": was, "deleted_at": self.deleted_at}]


@pytest.mark.asyncio
async def test_re_deleting_a_restored_convention_records_the_new_time() -> None:
    """Restore keeps `deleted_at` as history, which a naive coalesce misreads.

    delete at T1 → restore → delete at T2 must report T2. Keying the stamp on
    "does a stamp exist" instead of "was it enabled" made the record claim the
    rule was removed at T1 — months before the removal being looked at. Found by
    actually exercising restore, not by reading the query.
    """
    repo = _StatefulRepo(enabled="true", deleted_at="2026-01-01T00:00:00+00:00")
    repo.enabled = "true"  # restored, but the old stamp is still on the node

    result = await conv.delete_convention(_as_repo(repo), "proj", "proj::convention/x", caller_user_id="u2")

    stamp_params = [p for c, p in repo.queries if "deleted_at" in c][0]
    assert repo.deleted_at == stamp_params["now"], (
        f"re-delete kept the old stamp {repo.deleted_at!r} instead of {stamp_params['now']!r}"
    )
    assert repo.deleted_at != "2026-01-01T00:00:00+00:00"
    assert result["already_deleted"] is False, "a restored rule is not 'already deleted'"


@pytest.mark.asyncio
async def test_deleting_an_already_deleted_convention_is_a_true_no_op() -> None:
    repo = _StatefulRepo(enabled="false", deleted_at="2026-01-01T00:00:00+00:00")

    result = await conv.delete_convention(_as_repo(repo), "proj", "proj::convention/x", caller_user_id="u3")

    assert repo.deleted_at == "2026-01-01T00:00:00+00:00", "history was rewritten"
    assert result["already_deleted"] is True, "the caller was not told it was already deleted"


# ---------------------------------------------------------------------------
# The listing summary describes the rulebook, not the bin
# ---------------------------------------------------------------------------


class _ListRepo:
    """Returns a fixed set of rows from the admin listing cypher."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        return self.rows


def _row(
    fqn: str,
    severity: str = "must",
    *,
    enabled: str = "true",
    bound: int = 3,
    deleted_at: str | None = None,
    retired_by: str | None = None,
) -> dict[str, Any]:
    return {
        "fqn": fqn, "name": fqn, "description": "d", "severity": severity,
        "category": "architecture", "scope": "project", "enabled": enabled,
        "bound_count": bound, "deleted_at": deleted_at, "retired_by": retired_by,
    }


@pytest.mark.asyncio
async def test_a_deleted_convention_is_listed_but_not_counted() -> None:
    """Both halves matter and they pull in opposite directions.

    It must stay in `conventions`, or the operator cannot find what they deleted
    and Restore is theoretical. It must stay OUT of the counts, because the
    counts answer "what rules are in force here" — and the answer is not
    "however many were ever created".
    """
    repo = _ListRepo([
        _row("active-must"),
        _row("active-should", "should"),
        _row("gone", enabled="false", deleted_at="2026-08-13T09:00:00Z"),
    ])

    result = await conv.list_conventions(_as_repo(repo), "proj")

    listed = [c["fqn"] for c in result["conventions"]]
    assert "gone" in listed, "a deleted rule vanished from the admin listing — restore is now unreachable"

    assert result["total"] == 2, f"the deleted rule was counted: total={result['total']}"
    assert result["by_severity"] == {"must": 1, "should": 1}, result["by_severity"]
    assert result["deleted"] == 1, "no count of deletions, so the UI affordance has no number"


@pytest.mark.asyncio
async def test_bindings_of_a_deleted_rule_are_not_counted_as_coverage() -> None:
    """Its `APPLIES_TO` edges are kept on purpose, but they deliver nothing.

    Summing them overstates how much of the codebase the rulebook actually
    reaches — the one number an operator uses to judge exactly that.
    """
    repo = _ListRepo([
        _row("active", bound=5),
        _row("gone", enabled="false", bound=40, deleted_at="2026-08-13T09:00:00Z"),
    ])

    result = await conv.list_conventions(_as_repo(repo), "proj")

    assert result["total_bindings"] == 5, (
        f"bindings of a deleted rule counted as coverage: {result['total_bindings']}"
    )


@pytest.mark.asyncio
async def test_retired_and_disabled_rules_are_still_counted() -> None:
    """Deliberately unchanged: they are in the book, just not in force.

    Only an operator deletion is treated as removal here. Folding retirement and
    the plain toggle into the same bucket would quietly redefine what the
    severity chips have always meant, which is a separate product decision.
    """
    repo = _ListRepo([
        _row("retired", enabled="false", retired_by="council-default@v4"),
        _row("disabled", enabled="false"),
    ])

    result = await conv.list_conventions(_as_repo(repo), "proj")

    assert result["total"] == 2
    assert result["deleted"] == 0


@pytest.mark.asyncio
async def test_a_restored_rule_counts_again_although_the_stamp_remains() -> None:
    """The retained-stamp trap, in the counting path this time."""
    repo = _ListRepo([_row("restored", enabled="true", deleted_at="2026-01-01T00:00:00Z")])

    result = await conv.list_conventions(_as_repo(repo), "proj")

    assert result["total"] == 1, "a restored rule is still being treated as deleted"
    assert result["deleted"] == 0
