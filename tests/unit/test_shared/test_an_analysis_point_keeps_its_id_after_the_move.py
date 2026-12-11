"""The analysis point id rule moved to `ai_council_shared` and gives the ids it gave (2026-10-28).

Every analysis vector in Qdrant is stored under this id, so a rule that changed in the move would
orphan every stored point: the next vector pass would write each one again under a new id and leave
the old ones behind. The values below were printed by `analysis_worker.storage.generate_point_id`
before it moved — one real keycloak-bench class, and the fixture name the worker's tests use.
"""

from __future__ import annotations

import uuid

import pytest
from ai_council_shared.vector_point_ids import analysis_point_id


@pytest.mark.parametrize(("fqn", "label", "before_the_move"), [
    (
        "ba39dd43-02f0-4106-9977-8a373ac2725e::java_class/org.keycloak.services.resources.admin.UserResource",
        "Class",
        "521099fa06077c47aae09b3fe9a68f0f",
    ),
    ("pkg.Keep", "Class", "de817892ee3f8a5804ed336dc1223a9e"),
])
def test_the_id_is_the_one_the_worker_gave_before(fqn: str, label: str, before_the_move: str) -> None:
    assert analysis_point_id(fqn, label) == before_the_move


def test_the_project_and_the_label_are_both_part_of_it() -> None:
    """A copy of a project gets its own points; a node relabelled gets a new one."""
    fqn = "11111111-1111-1111-1111-111111111111::java_class/a.B"
    assert analysis_point_id(fqn, "Class") != analysis_point_id(fqn.replace("1111", "2222", 1), "Class")
    assert analysis_point_id(fqn, "Class") != analysis_point_id(fqn, "JavaFile")


def test_qdrant_stores_it_as_a_uuid() -> None:
    stored = str(uuid.UUID(analysis_point_id("pkg.Keep", "Class")))
    assert stored.replace("-", "") == analysis_point_id("pkg.Keep", "Class")
