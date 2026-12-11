"""A calibration fixture is staged only while its facts hold in the run's checkout (KC-2.36).

The fixture's known answer is true on the code the graph read; the reviewer reads the checkout. So the
staging checks the facts in the files of that checkout — named by the run, in its repository's
coordinates — and stages the fixture with its paths as the checkout holds them, or says why its known
answer is lost. The payload is the one graph-service answers (`claim_review_fixtures.fixture_as_entry`),
not a dict written here.

WHAT TURNS THESE RED: a fixture staged though its signature changed, or though a renamed declaration
is now in the file; facts read outside the checkout or in project coordinates; a fixture staged with no
checkout to check it in; an entry checked as a fixture; the body naming files by the graph's paths.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from ai_council_proto.ai_council.graph.v1 import DomainJsonResponse
from ai_council_shared.calibration_fixture import UNMET_CAUSE
from ai_council_shared.staging import KNOWLEDGE_REVIEW_AREA, REVIEW_CHECKOUT_AREA
from graph_service.domain.claim_review_fixtures import fixture_as_entry, function_fixture
from graph_service.domain.claim_review_queue import PROBE_FIXTURE_HOLDS, PROBE_FIXTURE_OUTDATED
from orchestrator_service.activities import knowledge_review as steps
from orchestrator_service.config import settings

pytestmark = pytest.mark.requirement("R-KR-51", "R-KR-10")

PID, REPO, RUN = "p-1", "r-1", "run-1"
GRAPH_PATH = "ai-council/services/users.py"
CHECKOUT_PATH = "services/users.py"
SOURCE = "class UserService:\n    def create_user(self, name: str, email: str) -> User:\n        ...\n"
ROW = {
    "fqn": f"{PID}::python_function/users.UserService.create_user", "name": "create_user",
    "path": GRAPH_PATH, "signature": "def create_user(self, name: str, email: str) -> User",
    "language": "python", "cls": "UserService",
}


class _Graph:
    """graph-service's GetKnowledge: a fixture answered as `fixture_as_entry` answers it."""

    def __init__(self, entries: dict[str, dict[str, Any]]) -> None:
        self.entries = entries

    async def get_knowledge(self, request: Any) -> DomainJsonResponse:  # noqa: ANN401
        return DomainJsonResponse(json_payload=json.dumps(self.entries[request.fqn]))


class _Repo:
    """The one read `fixture_as_entry` makes, answered with the node the set wrote."""

    def __init__(self, node: dict[str, Any]) -> None:
        self.node = node

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        del cypher, params
        return [{"fixture": self.node}]


async def _payload(kind: str) -> tuple[str, dict[str, Any]]:
    fixture = function_fixture(ROW, project_id=PID, calibration_id="c1", kind=kind)
    assert fixture is not None
    node = fixture.as_properties(project_id=PID, calibration_fqn="cal", written_at="2026-10-16T08:00:00+00:00")
    entry = await fixture_as_entry(_Repo(node), PID, fixture.fqn, with_facts=True)  # type: ignore[arg-type]
    assert entry is not None
    return fixture.fqn, entry


@pytest.fixture
def checkout(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setattr(settings, "clones_dir", str(tmp_path))

    async def close(channel: object) -> None:
        del channel

    monkeypatch.setattr(steps, "close_channel_safely", close)
    tree = tmp_path / REVIEW_CHECKOUT_AREA / PID / REPO / RUN
    (tree / "services").mkdir(parents=True)
    (tree / CHECKOUT_PATH).write_text(SOURCE)
    return tree


def _serve(monkeypatch: pytest.MonkeyPatch, entries: dict[str, dict[str, Any]]) -> None:
    monkeypatch.setattr(steps, "create_stub", lambda cls, host, timeout=None: (_Graph(entries), object()))


async def test_a_fixture_whose_facts_hold_is_staged_naming_its_files_as_the_checkout_holds_them(
    checkout: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    fqn, entry = await _payload(PROBE_FIXTURE_HOLDS)
    _serve(monkeypatch, {fqn: entry})

    [body] = (await steps.stage_knowledge_review_bodies(PID, RUN, [fqn], [PID, REPO, RUN], "ai-council")).bodies

    assert (body.known_answer_lost, body.unreadable) == ("", "")
    staged = (tmp_path / KNOWLEDGE_REVIEW_AREA / PID / RUN / body.body_ref).read_text()
    assert f"`{CHECKOUT_PATH}`" in staged and GRAPH_PATH not in staged


@pytest.mark.parametrize(("kind", "change"), [
    (PROBE_FIXTURE_HOLDS, ("email: str", "email: str, admin: bool")),
    (PROBE_FIXTURE_OUTDATED, ("name: str, email", "name_value: str, email")),
])
async def test_a_fixture_whose_facts_moved_is_not_staged_and_says_why(
    checkout: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, kind: str, change: tuple[str, str],
) -> None:
    fqn, entry = await _payload(kind)
    _serve(monkeypatch, {fqn: entry})
    (checkout / CHECKOUT_PATH).write_text(SOURCE.replace(*change))

    [body] = (await steps.stage_knowledge_review_bodies(PID, RUN, [fqn], [PID, REPO, RUN], "ai-council")).bodies

    assert body.known_answer_lost.startswith(UNMET_CAUSE)
    assert body.body_ref == ""
    assert not (tmp_path / KNOWLEDGE_REVIEW_AREA / PID / RUN / "0.md").exists()


async def test_a_fixture_with_no_checkout_to_check_it_in_is_not_staged(
    checkout: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    fqn, entry = await _payload(PROBE_FIXTURE_HOLDS)
    _serve(monkeypatch, {fqn: entry})

    [body] = (await steps.stage_knowledge_review_bodies(PID, RUN, [fqn])).bodies

    assert "named no checkout" in body.known_answer_lost


async def test_a_fact_is_read_in_the_repository_s_coordinates_not_the_project_s(
    checkout: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Told no repository directory, the graph's path is read as it is — and is not in the checkout."""
    fqn, entry = await _payload(PROBE_FIXTURE_HOLDS)
    _serve(monkeypatch, {fqn: entry})

    [body] = (await steps.stage_knowledge_review_bodies(PID, RUN, [fqn], [PID, REPO, RUN], "")).bodies

    assert "could not be read in this checkout" in body.known_answer_lost


async def test_a_fact_is_never_read_outside_the_checkout(
    checkout: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    """The paths come from the graph: one that climbs out of the checkout finds nothing there, even where
    a file outside holds the very words."""
    fqn, entry = await _payload(PROBE_FIXTURE_HOLDS)
    (tmp_path / "users.py").write_text(SOURCE)
    escape = "ai-council/" + "../" * len(checkout.relative_to(tmp_path).parts) + "users.py"
    assert (checkout / escape.removeprefix("ai-council/")).resolve() == (tmp_path / "users.py").resolve()
    entry["calibration_facts"] = entry["calibration_facts"].replace(GRAPH_PATH, escape) if isinstance(
        entry["calibration_facts"], str,
    ) else [{**fact, "path": escape} for fact in entry["calibration_facts"]]
    _serve(monkeypatch, {fqn: entry})
    (checkout / CHECKOUT_PATH).unlink()

    [body] = (await steps.stage_knowledge_review_bodies(PID, RUN, [fqn], [PID, REPO, RUN], "ai-council")).bodies

    assert "could not be read in this checkout" in body.known_answer_lost


async def test_an_entry_is_never_checked_as_a_fixture(checkout: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    entry = {"fqn": "e1", "content": "how users are made", "content_hash": "h", "updated_at": "t"}
    _serve(monkeypatch, {"e1": entry})

    [body] = (await steps.stage_knowledge_review_bodies(PID, RUN, ["e1"])).bodies

    assert (body.known_answer_lost, body.body_ref) == ("", "0.md")
