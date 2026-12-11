"""What a review unit is signed by, against the real filter (ADR-061, plan of step 1/4).

The file's name is the property it was written for — "an edit to an AUTHORING rule makes nothing
stale" — and that property is **withdrawn**. It held while the review reader and the authoring
reader received DISJOINT rulebooks. On 2026-09-10 the owner made the review set a SUPERSET
(`REVIEW_DELIVERY_AUDIENCES` = authoring + both + review): a rule the writer had to follow and
the reviewer never sees is a rule nobody checks (`knowledge/decision/1911848a…`). An authoring
rule now reaches the reviewer, is signed into the unit, and editing it stales the unit — a
recurring cost that entry measures and accepts.

What this file holds now is the property that replaced it: **a review unit is signed by exactly
the rules its reviewer judges it by.** Every rule bound to its file moves the fingerprint when
edited, whatever its audience; a rule bound elsewhere moves nothing; and the audience axis still
filters — the AUTHORING reader does not get the review-only rule.

**Why this is an integration test and not a unit one.** The audience filter lives in Cypher. A
unit fake that honours `$audiences` is the test author re-writing the predicate and then
checking their own writing — the exact substitution the tracker refused ("to fake it in a test
would check one's own assumption instead of the product"). Only a real Neo4j executes the
real filter, and only the real servicer turns a `reader_audience` into the audiences the domain
applies. Both are used here; nothing between the reader and the database is stood in for.

**The controls are load-bearing, both ways.** A fingerprint that moved on ANY convention write
would pass every "edit stales the unit" test here, so the rule bound to another file must leave
it identical. And a filter that handed every reader everything would pass every superset test,
so the authoring reader must still be refused the review rule.
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_proto.ai_council.graph.v1 import ConventionsForPathRequest
from graph_service.repository import Neo4jRepository
from graph_service.servicer import GraphServiceImpl
from neo4j import AsyncGraphDatabase
from review_service.domain.unit_identity import (
    OverlayWatermark,
    ReviewerIdentity,
    UnitKey,
    fingerprint,
)
from review_service.rules_reader import ReviewRuleSetReader
from testcontainers.community.neo4j import Neo4jContainer

PID = "11111111-1111-1111-1111-111111111111"
PATH = "api/routes.py"
OTHER_PATH = "api/other.py"

_REVIEWER = ReviewerIdentity(reviewer_class="claude", prompt_text="review this")
_OVERLAY = OverlayWatermark(tip_sha="tip1", base_sha="base1")


@pytest_asyncio.fixture
async def graph_repo(
    neo4j_container: Neo4jContainer,
) -> AsyncGenerator[Neo4jRepository, None]:
    uri = neo4j_container.get_connection_url()
    driver = AsyncGraphDatabase.driver(uri, auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _seed(repo: Neo4jRepository) -> None:
    """The unit's file with one rule per audience, and a rule bound to ANOTHER file.

    The third rule is the control for every "edit stales the unit" test: it is a real, enabled,
    review-audience rule in the same project, and the only thing keeping it out of this unit's
    signature is that it is bound elsewhere.
    """
    for path in (PATH, OTHER_PATH):
        await repo.query(
            "MERGE (n:Entity:File {fqn: $fqn}) SET n.project_id = $pid, n.path = $path",
            fqn=f"{PID}::file/{path}", pid=PID, path=path,
        )
    for name, audience, path in (
        ("authoring-rule", "authoring", PATH),
        ("review-rule", "review", PATH),
        ("elsewhere-rule", "review", OTHER_PATH),
    ):
        await _write_rule(repo, name, audience, body="v1")
        await repo.query(
            "MATCH (c:Convention {fqn: $cfqn}) MATCH (n:Entity {fqn: $tfqn}) "
            "MERGE (c)-[:APPLIES_TO]->(n)",
            cfqn=f"{PID}::convention/{name}", tfqn=f"{PID}::file/{path}",
        )


async def _write_rule(
    repo: Neo4jRepository, name: str, audience: str, *, body: str,
) -> None:
    """Write a rule's text AND the hash that stands for it.

    The two move together here because that is what the product does: a rule's
    `content_hash` is derived from its body on write. A test that changed one
    without the other would be asserting over a state the writer cannot produce.
    """
    await repo.query(
        "MERGE (c:Convention {fqn: $cfqn}) "
        "SET c.project_id = $pid, c.name = $name, c.enabled = 'true', "
        "    c.scope = 'entity', c.severity = 'must', c.category = 'architecture', "
        "    c.description = $body, c.content_hash = $hash, "
        "    c.audience = $audience, c.is_draft = 'false' ",
        cfqn=f"{PID}::convention/{name}", pid=PID, name=name,
        body=body, hash=f"hash-of-{body}", audience=audience,
    )


async def _fingerprint_of_the_unit(repo: Neo4jRepository) -> tuple[str, str]:
    """The unit's fingerprint, through the REAL servicer and the REAL queries.

    `GraphServiceImpl` is built by its own constructor, so whatever state a read
    reaches is there — a subject assembled by hand from the one attribute a test's
    author believed the path reads breaks the day the path reads another. What
    matters is that the audiences the domain applies are the ones the servicer
    derived from `reader_audience`, not ones this file chose.
    """
    servicer = GraphServiceImpl(repository=repo)
    reader = ReviewRuleSetReader(servicer)  # type: ignore[arg-type]

    with patch("graph_service.delivery_rpcs.settings") as mock_settings:
        mock_settings.branch_scoped_reads = False
        sets = await reader.rules_for(
            project_id=PID, repo_id="r1", branch="feat/x", paths=[PATH],
        )

    rule_set = sets[PATH]
    assert rule_set.readable, rule_set.reason
    names = ", ".join(sorted(r.identity.fqn for r in rule_set.rules or ()))
    print_value = fingerprint(
        key=UnitKey(operation="modified", path=PATH),
        material="@@ -1 +1 @@\n-a\n+b",
        # `identities`, not `rules`: a rule now travels with its BODY as well, and
        # the fingerprint signs only what identifies it — the text is already
        # covered by the content hash, and hashing it twice would make a set with
        # one rule reworded look like a set with two rules changed.
        rules=rule_set.identities,
        reviewer=_REVIEWER,
        group_anchor="api",
        overlay=_OVERLAY,
    )
    assert not print_value.unusable_reason, print_value.unusable_reason
    return print_value.value, names


async def _authoring_reader_names(repo: Neo4jRepository) -> str:
    """What the AUTHORING reader of the same file is given, through the same servicer.

    Asked with no `reader_audience`, which is how every authoring caller asks — hooks, briefs,
    the enforcement assembly — and which the producer answers with `AUTHORING_DELIVERY_AUDIENCES`.
    """
    servicer = GraphServiceImpl(repository=repo)
    with patch("graph_service.delivery_rpcs.settings") as mock_settings:
        mock_settings.branch_scoped_reads = False
        response = await servicer.get_conventions_for_path(
            ConventionsForPathRequest(
                project_id=PID, file_path=PATH, branch="feat/x", repo_id="r1",
            ),
        )
    rows = json.loads(response.json_payload or "[]")
    return ", ".join(sorted(str(row.get("fqn") or "") for row in rows))


@pytest.mark.integration
@pytest.mark.asyncio
class TestAReviewUnitIsSignedByTheRulesItsReviewerJudgesBy:
    async def test_the_review_reader_sees_every_rule_bound_to_the_file(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """Stated first because everything below rests on it.

        Both audiences' rules are bound to this file and both arrive: the review set is a
        superset of the authoring one. The rule bound to another file does not.
        """
        await _seed(graph_repo)

        _, names = await _fingerprint_of_the_unit(graph_repo)

        assert names == (
            f"{PID}::convention/authoring-rule, {PID}::convention/review-rule"
        ), "the reviewer was not handed exactly the rules bound to the unit's file"

    async def test_the_authoring_reader_is_not_given_the_review_rule(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The audience axis still FILTERS — the superset is one-directional.

        Without this, a filter that handed every reader everything would pass the test above
        and every staleness test below, and the authoring channel would silently carry the
        review rulebook.
        """
        await _seed(graph_repo)

        names = await _authoring_reader_names(graph_repo)

        assert names == f"{PID}::convention/authoring-rule"

    async def test_editing_an_authoring_rule_stales_the_unit(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The property that replaced this file's original one (2026-09-10).

        The reviewer judges the unit by the authoring rule too, so a verdict reached against its
        old text is a verdict against a rule that no longer exists. This is the recurring
        re-review cost `knowledge/decision/1911848a…` measured and accepted.
        """
        await _seed(graph_repo)
        before, _ = await _fingerprint_of_the_unit(graph_repo)

        await _write_rule(graph_repo, "authoring-rule", "authoring", body="v2")
        after, _ = await _fingerprint_of_the_unit(graph_repo)

        assert after != before, (
            "the author's rule this unit is judged by changed its text and the unit still "
            "reads as covered by the old verdict"
        )

    async def test_editing_the_review_rule_stales_the_unit(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await _seed(graph_repo)
        before, _ = await _fingerprint_of_the_unit(graph_repo)

        await _write_rule(graph_repo, "review-rule", "review", body="v2")
        after, _ = await _fingerprint_of_the_unit(graph_repo)

        assert after != before, (
            "the rule this unit is judged by changed its text and the unit still "
            "reads as covered by the old verdict"
        )

    async def test_editing_a_rule_bound_to_another_file_leaves_the_unit_identical(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The control, and without it the two tests above prove nothing.

        A fingerprint that signed the whole project rulebook — or moved on any convention write
        at all — would satisfy "an edit stales the unit" perfectly, and every unit would be
        re-reviewed on every edit anywhere.
        """
        await _seed(graph_repo)
        before, _ = await _fingerprint_of_the_unit(graph_repo)

        await _write_rule(graph_repo, "elsewhere-rule", "review", body="v2")
        after, names = await _fingerprint_of_the_unit(graph_repo)

        assert after == before, (
            f"a rule bound to another file staled this unit; the signed set was {names}"
        )

    async def test_a_rule_addressed_to_everyone_reaches_the_reviewer(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """`both` is what a RULE may say, and it must not be filtered out.

        The refusal this axis carries is about a READER claiming to be both. A filter that
        dropped `audience='both'` would quietly narrow every review, and the tests above would
        stay green, because no seeded rule there says `both`.
        """
        await _seed(graph_repo)
        await _write_rule(graph_repo, "shared-rule", "both", body="v1")
        await graph_repo.query(
            "MATCH (c:Convention {fqn: $cfqn}) MATCH (n:Entity {fqn: $tfqn}) "
            "MERGE (c)-[:APPLIES_TO]->(n)",
            cfqn=f"{PID}::convention/shared-rule", tfqn=f"{PID}::file/{PATH}",
        )

        _, names = await _fingerprint_of_the_unit(graph_repo)

        assert f"{PID}::convention/shared-rule" in names
        assert f"{PID}::convention/elsewhere-rule" not in names
