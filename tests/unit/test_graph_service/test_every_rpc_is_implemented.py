"""Every RPC the contract declares has a handler behind it.

Adding an RPC is three edits in three files — the `.proto`, the servicer, and
the caller — and betterproto's generated base class does not complain about the
one you forget: an unimplemented method inherits the base's `UNIMPLEMENTED`, so
the omission is discovered by a user, at runtime, as a 501 from a service that
looks healthy.

Derived from the generated base rather than from a list, so an RPC added
tomorrow is covered without anyone remembering this file exists — the same
direction this repository uses for hook definitions and the governed-label
registry.
"""

from __future__ import annotations

import inspect

from ai_council_proto.ai_council.graph.v1 import GraphServiceBase
from graph_service.servicer import GraphServiceImpl

from tests.unit.test_graph_service.build_population import extension_servicer_classes


def _rpc_names(cls: type) -> set[str]:
    return {
        name
        for name, _ in inspect.getmembers(cls, inspect.isfunction)
        if not name.startswith("_")
    }


def test_the_contract_has_rpcs_to_check() -> None:
    """Guards the guard: an empty contract would pass forever."""
    assert len(_rpc_names(GraphServiceBase)) > 50


def _implemented(cls: type, base: type) -> set[str]:
    """What ``cls`` defines itself — not what it inherits from the generated base.

    The servicer SUBCLASSES the base, so every base method is also a member of the servicer: a
    roster read off the servicer's members contains every declared RPC by inheritance, and the
    comparison could never find one missing. Measured 2026-10-07: with twelve handlers deleted
    and their RPCs still declared, the inherited-member version stayed green.
    """
    return {name for name in _rpc_names(base) if getattr(cls, name) is not getattr(base, name)}


def test_every_declared_rpc_has_an_implementation() -> None:
    missing = sorted(_rpc_names(GraphServiceBase) - _implemented(GraphServiceImpl, GraphServiceBase))
    assert not missing, (
        "declared in graph.proto with no handler in GraphServiceImpl, so calling "
        f"one answers UNIMPLEMENTED from a healthy-looking service: {missing}"
    )


def _generated_base(cls: type) -> type:
    """The betterproto base a servicer implements: the class of its MRO the stub generator wrote."""
    for base in cls.__mro__[1:]:
        if base.__module__.startswith("ai_council_proto") and base.__name__.endswith("Base"):
            return base
    raise AssertionError(f"{cls.__qualname__} subclasses no generated service base — the gate cannot read its RPCs")


def test_every_rpc_of_a_service_the_build_adds_has_an_implementation() -> None:
    """A build's extension serves its own services beside the open one (`build_population`); each is held to the
    same rule. The open build adds none, and this passes there with nothing to judge."""
    missing = {
        cls.__qualname__: sorted(_rpc_names(base) - _implemented(cls, base))
        for cls in extension_servicer_classes()
        for base in (_generated_base(cls),)
    }
    assert not any(missing.values()), f"declared with no handler in the build's servicer: {missing}"
