"""A method moved out of a god class into a mixin is the one the class runs.

``StateRepository``, ``StateServiceImpl``, ``GraphServiceImpl`` and ``TelemetryRepository`` are
assembled from mixins (``*_storage.py``, ``*_rpcs.py``, RF-D1). A move can fail without any test
noticing, in three ways, and each one leaves a DIFFERENT function answering than the one the
author moved:

1. the method is copied into the mixin and left in the class too — the class's own copy wins;
2. two mixins that do not inherit from each other define the same name — the first base wins;
3. an RPC mixin stands after the generated service base (``StateServiceBase``,
   ``GraphServiceBase``) in the bases — the generated stub (``UNIMPLEMENTED``) wins.

One rule covers all three, derived from the method resolution order rather than from a list:
for every function a first-party base of the class defines, the first class in the MRO that
defines that name must be that base itself.

What it does not see: a mixin method shadowed by a plain attribute set in ``__init__``, and a
method defined on the class or a mixin under another name than the one callers use.
"""

from __future__ import annotations

import inspect

import pytest
from ai_council_telemetry.storage.repository import TelemetryRepository
from graph_service.servicer import GraphServiceImpl
from state_service.repository import StateRepository
from state_service.servicer import StateServiceImpl

from tests.assembled_classes import first_party_bases

_ASSEMBLED = [StateRepository, StateServiceImpl, GraphServiceImpl, TelemetryRepository]


def _functions(cls: type) -> list[str]:
    return [
        name for name, value in vars(cls).items()
        if inspect.isfunction(value) and not (name.startswith("__") and name.endswith("__"))
    ]


def shadowed_methods(cls: type) -> list[str]:
    """``"<Mixin>.<name> runs <Winner>.<name>"`` for every mixin method the class does not run."""
    found = []
    for base in first_party_bases(cls):
        for name in _functions(base):
            winner = next(c for c in cls.__mro__ if name in vars(c))
            if winner is not base:
                found.append(f"{base.__name__}.{name} runs {winner.__name__}.{name}")
    return sorted(found)


@pytest.mark.parametrize("cls", _ASSEMBLED, ids=lambda c: c.__name__)
def test_every_mixin_method_is_the_one_the_class_runs(cls: type) -> None:
    assert first_party_bases(cls), f"{cls.__name__} has no first-party mixin — the walk sees nothing"
    shadowed = shadowed_methods(cls)
    assert not shadowed, (
        f"{cls.__name__} runs another function than the mixin that was meant to answer: "
        f"{shadowed}. Delete the copy left in the class, keep one mixin per name, and put RPC "
        "mixins before the generated service base in the bases."
    )


class _Base:
    """Stands for the generated service base: its stub must lose to the mixin."""

    def answer(self) -> str:
        return "unimplemented"


_Base.__module__ = "generated.stub"


def _mixin(name: str, *methods: str) -> type:
    cls = type(name, (), {m: (lambda self: name) for m in methods})
    cls.__module__ = "fake_service.fake"
    return cls


def _assembled(name: str, bases: tuple[type, ...], body: dict[str, object]) -> type:
    cls = type(name, bases, body)
    cls.__module__ = "fake_service.servicer"
    return cls


def test_the_rule_names_each_of_the_three_ways_to_lose_a_moved_method() -> None:
    """Positive control: classes whose answer is known before the walk runs."""
    moved = _mixin("Moved", "create")
    left_in_class = _assembled("LeftInClass", (moved,), {"create": lambda self: "old copy"})
    assert shadowed_methods(left_in_class) == ["Moved.create runs LeftInClass.create"]

    first, second = _mixin("First", "list_all"), _mixin("Second", "list_all")
    twins = _assembled("Twins", (first, second), {})
    assert shadowed_methods(twins) == ["Second.list_all runs First.list_all"]

    rpc = _mixin("AnswerRpcs", "answer")
    stub_first = _assembled("StubFirst", (_Base, rpc), {})
    assert shadowed_methods(stub_first) == ["AnswerRpcs.answer runs _Base.answer"]

    clean = _assembled("Clean", (rpc, _Base), {})
    assert shadowed_methods(clean) == []
