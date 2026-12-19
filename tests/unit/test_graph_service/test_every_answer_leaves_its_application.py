"""An answered review request always carries `application` — its writer leaves "" for "not judged yet" (KR-45).

What it does not see: a status or a time written through a map (`SET r += row.props`, `SET r = properties(old)`),
whose keys are not in the statement's text; Cypher assembled outside graph-service; and a statement that is not a
module-level string of the service. The two writes of an answer today — `ANSWER_CYPHER` and the probes' copy of it,
`PROBE_ANSWER_CYPHER` — are named in neither list below: the population is read off the source.

Why it matters: the applier's queue and the health read's stock of open answers find what is not judged yet by the
index on `(project_id, application)` (KR-45, part B). An answer written without the property is in no index entry,
so it would never be judged and never counted — silently, with every read answering a smaller number.
"""

from __future__ import annotations

import importlib
import pkgutil
import re
from collections.abc import Iterator

import graph_service

#: A SET clause, up to the next clause of the statement.
_SET = re.compile(
    r"\bSET\b(.*?)(?=\b(?:REMOVE|RETURN|WITH|MATCH|OPTIONAL|MERGE|CREATE|UNWIND|FOREACH|CALL|DELETE|DETACH|WHERE|"
    r"ON|ORDER|LIMIT|UNION|SET)\b|$)",
    re.DOTALL,
)
#: What makes a request answered: its status set to the answered one, or the time of its answer.
_ANSWERS = re.compile(r"\.status\s*=\s*(?:\$answered\b|'answered')|\.answered_at\s*=(?!=)")
_LEAVES_APPLICATION = re.compile(r"\.application\s*=(?!=)")
#: Taking the property off an answer: what would make it fall out of the index again.
_REMOVES_APPLICATION = re.compile(r"\bREMOVE\b[^\n]*\.application\b(?!_)|\.application\s*=\s*null\b", re.IGNORECASE)


def _statements() -> Iterator[tuple[str, str]]:
    """Every module-level string of graph-service that reads as a Cypher statement, by ``module.NAME``."""
    for info in pkgutil.walk_packages(graph_service.__path__, prefix="graph_service."):
        module = importlib.import_module(info.name)
        for name, value in vars(module).items():
            if isinstance(value, str) and re.search(r":\s*ClaimReview(?:Request|Probe)\b", value) and "SET" in value:
                yield f"{info.name}.{name}", value


def answers_without_application(cypher: str) -> bool:
    """Whether ``cypher`` makes a request answered and leaves no `application` in the same statement."""
    sets = [match.group(1) for match in _SET.finditer(cypher)]
    return any(_ANSWERS.search(part) for part in sets) and not any(_LEAVES_APPLICATION.search(part) for part in sets)


def test_every_statement_that_answers_a_request_leaves_its_application() -> None:
    writers = {name for name, cypher in _statements() if any(_ANSWERS.search(p) for p in _SET.findall(cypher))}
    assert "graph_service.domain.claim_review_queue.ANSWER_CYPHER" in writers, (
        f"the writer of an answer is not among the statements read — the population is wrong: {sorted(writers)}"
    )
    wrong = sorted(name for name, cypher in _statements() if answers_without_application(cypher))
    assert not wrong, f"these answer a review request and leave it without `application`: {wrong}"


def test_no_statement_takes_the_application_off_an_answer() -> None:
    wrong = sorted(name for name, cypher in _statements() if _REMOVES_APPLICATION.search(cypher))
    assert not wrong, f"these take `application` off a request: {wrong}"


def test_the_judge_on_known_answers() -> None:
    """The judge on statements whose answer is known: an answer without the property is named; one with it, a
    filter that only reads the status, and a write of another status are not; a removal is named."""
    assert answers_without_application("MATCH (r) SET r.status = $answered, r.answered_at = $now RETURN r")
    assert answers_without_application("MATCH (r) SET r.answered_at = $now REMOVE r.lease_run")
    assert not answers_without_application(
        "MATCH (r) SET r.status = $answered, r.application = coalesce(r.application, '') RETURN r",
    )
    assert not answers_without_application("MATCH (r) WHERE r.status = $answered SET r.application = 'held'")
    assert not answers_without_application("MATCH (r) WHERE r.answered_at = $at SET r.seen = true")
    assert not answers_without_application("MATCH (r) SET r.status = $pending RETURN r")
    assert _REMOVES_APPLICATION.search("MATCH (r) REMOVE r.application, r.lease_run")
    assert _REMOVES_APPLICATION.search("MATCH (r) SET r.application = NULL")
    assert not _REMOVES_APPLICATION.search("MATCH (r) REMOVE r.application_cause")
