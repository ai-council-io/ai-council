"""A line's findings are read where the writer puts them, through one match (2026-10-24).

Every review read finds a line's model findings by their ADDRESS — `<line scope>::finding/model/…`,
through `Entity(project_id, fqn)` — rather than by their label, which has no project index
(`review_service.line_findings`). That trades a scan for a promise: a finding the writer addressed
any other way would be invisible to every read, with no error anywhere. So the promise is checked at
the seam, both sides executed: the prefix the RENDERED match asks the store for, against the fqn the
REAL writer (`author_finding`) gives a finding.

And every review query that names `:Finding` goes through that one match — derived from the package,
so a query added tomorrow with its own `(f:Finding {project_id: …})` fails here before it scans the
store. What it costs on a real Neo4j is `tests/integration/test_a_review_read_costs_its_line_s_findings_neo4j.py`.
"""

from __future__ import annotations

import importlib
import pkgutil
import re

import pytest
import review_service
from ai_council_shared.overlays import branch_overlay_id
from ai_council_shared.severity import Severity
from review_service.domain.anchoring import Anchor
from review_service.domain.authored import SOURCE_KIND, author_finding
from review_service.domain.finding import Place
from review_service.domain.persist import FINDING_LABEL
from review_service.domain.reply import RawFinding
from review_service.line_findings import line_findings_match

PROJECT = "11111111-2222-3333-4444-555555555555"


def _written_fqn_and_kind(repo: str, branch: str) -> tuple[str, str]:
    authoring = author_finding(
        project_id=PROJECT, repo_id=repo, branch=branch, rule="convention/no-smart-gateway",
        raw=RawFinding(
            file_path="api/main.py", fragment="db.execute(sql)", comment="reaches the database directly",
            category="architecture", severity=Severity.HIGH,
        ),
        anchor=Anchor(place=Place(file_path="api/main.py", line=40)),
        speaks_for=("api/main.py",),
    )
    assert authoring.finding is not None, authoring.refused_reason
    return authoring.finding.fqn, authoring.finding.properties[SOURCE_KIND]


@pytest.mark.parametrize(("repo", "branch"), [("repo-1", "feat/x"), ("repo-1", "release/2026.10/rc-1")])
def test_the_writer_puts_a_finding_under_the_prefix_the_match_asks_for(repo: str, branch: str) -> None:
    scope = branch_overlay_id(PROJECT, repo, branch)
    match = line_findings_match("f", "$overlay_scope")
    (segment,) = re.findall(r"f\.fqn STARTS WITH \$overlay_scope \+ '([^']+)'", match)
    (asked_kind,) = re.findall(r"f\.source_kind = '([^']+)'", match)
    fqn, kind = _written_fqn_and_kind(repo, branch)

    assert fqn.startswith(scope + segment), f"the writer addressed {fqn!r}; the readers ask for {scope + segment!r}"
    assert kind == asked_kind, "the readers ask for the source the writer stamps"
    assert f"f:{FINDING_LABEL} " in match, "the readers ask for the label the writer gives"


def test_it_seeks_the_scope_and_the_address_together() -> None:
    match = line_findings_match("f", "s.project_id", optional=True)
    # SEEK: a plain `USING INDEX` may be satisfied by a scan of the whole index.
    assert match.startswith("OPTIONAL MATCH (f:Entity) USING INDEX SEEK f:Entity(project_id, fqn) ")
    assert "WHERE f.project_id = s.project_id AND f.fqn STARTS WITH s.project_id + " in match
    assert "NOT f:KnowledgeEntry" in match, "the Query RPC refuses an :Entity match that names no exclusion"


@pytest.mark.parametrize("scope", ["$overlay_scope}) DETACH DELETE n //", "'x'", "s.project_id OR true"])
def test_a_scope_that_is_not_a_parameter_or_a_property_is_refused(scope: str) -> None:
    with pytest.raises(ValueError, match="not a parameter or a property"):
        line_findings_match("f", scope)


def _review_queries() -> dict[str, str]:
    found: dict[str, str] = {}
    for module_info in pkgutil.walk_packages(review_service.__path__, "review_service."):
        module = importlib.import_module(module_info.name)
        for name, value in vars(module).items():
            if name.isupper() and isinstance(value, str) and "// review:" in value:
                found[f"{module_info.name}.{name}"] = value
    return found


def test_every_review_query_that_names_a_finding_finds_it_through_the_one_match() -> None:
    queries = _review_queries()
    assert len(queries) > 10, f"the population is derived from the package and came out as {sorted(queries)}"
    renderings = {
        line_findings_match(variable, scope, optional=optional).strip()
        for variable in {v for text in queries.values() for v in re.findall(r"(\w+):Finding\b", text)}
        for scope in ("$overlay_scope", "s.project_id")
        for optional in (False, True)
    }
    naming = {name: text for name, text in queries.items() if re.search(r"\w:Finding\b", text)}
    assert len(naming) >= 6, f"the reads of a line's findings came out as {sorted(naming)}"

    stray: dict[str, list[str]] = {}
    for name, text in naming.items():
        rest = text
        for rendering in renderings:
            rest = rest.replace(rendering, "")
        if lines := [line.strip() for line in rest.splitlines() if re.search(r"\w:Finding\b", line)]:
            stray[name] = lines
    assert not stray, f"these find a line's findings some other way than `line_findings_match`: {stray}"
