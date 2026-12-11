"""A mixin of an assembled service class lives in a module the rules bound to that class reach.

Conventions bind to code by a substring of the FQN. MUST rules reach the code mixed into
``StateRepository``, ``StateServiceImpl``, ``GraphServiceImpl`` and ``TelemetryRepository`` only
through the name of its module: "Resilience at every service boundary" through ``_rpcs`` and "A
user-visible entity is created whole or not at all" through ``state_service.<name>_storage`` and
``ai_council_telemetry.storage.<name>_storage`` (knowledge entry 23540f10: until 2026-11-17
neither reached the mixins already extracted). A mixin in a module named otherwise
is code those rules silently stop governing.

The roster is the classes' own bases, read from the MRO, so a new mixin is judged the day it is
added. What it does not see: whether the bindings on the stand still use these patterns — that
is a question for the knowledge base (the query in entry 23540f10), not for this tree.
"""

from __future__ import annotations

import pytest
from ai_council_telemetry.storage.repository import TelemetryRepository
from graph_service.servicer import GraphServiceImpl
from state_service.repository import StateRepository
from state_service.servicer import StateServiceImpl

from tests.assembled_classes import first_party_bases


def misnamed_mixins(cls: type, suffix: str) -> list[str]:
    """``"<module>.<class>"`` for every first-party base whose module does not end in ``suffix``."""
    return sorted(
        f"{base.__module__}.{base.__name__}"
        for base in first_party_bases(cls)
        if not base.__module__.endswith(suffix)
    )


@pytest.mark.parametrize(
    ("cls", "suffix"),
    [
        (StateRepository, "_storage"),
        (StateServiceImpl, "_rpcs"),
        (GraphServiceImpl, "_rpcs"),
        (TelemetryRepository, "_storage"),
    ],
    ids=["StateRepository", "StateServiceImpl", "GraphServiceImpl", "TelemetryRepository"],
)
def test_every_mixin_module_carries_the_suffix_its_rules_bind_by(cls: type, suffix: str) -> None:
    assert first_party_bases(cls), f"{cls.__name__} has no first-party mixin — the walk sees nothing"
    misnamed = misnamed_mixins(cls, suffix)
    assert not misnamed, (
        f"{misnamed} are mixed into {cls.__name__} from a module not named *{suffix}.py, so the "
        "conventions bound to that class by module name do not reach them. Rename the module, or "
        "extend the conventions' binding_conditions in the same change."
    )


def test_the_rule_tells_a_misnamed_module_from_a_well_named_one() -> None:
    """Positive control: one base per verdict, known before the walk runs."""
    good = type("GoodStorage", (), {})
    good.__module__ = "fake_service.project_storage"
    bad = type("Helpers", (), {})
    bad.__module__ = "fake_service.project_helpers"
    foreign = type("Base", (), {})
    foreign.__module__ = "generated.stub"
    assembled = type("Assembled", (good, bad, foreign), {})
    assembled.__module__ = "fake_service.repository"
    assert misnamed_mixins(assembled, "_storage") == ["fake_service.project_helpers.Helpers"]
