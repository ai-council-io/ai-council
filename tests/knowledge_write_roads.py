"""The writes that reach an EXISTING knowledge entry, derived from the servicer — one derivation for every gate.

Every RPC handler of `GraphServiceImpl` (read off its MRO, RF-D1) defined in a knowledge write module
(`graph_service.knowledge_*_rpcs`, the read module aside) whose request message names an existing entry:
an ``fqn``-like field, or ``upsert_by_title``. Inventory BR-0.1 took the same population by hand.

Read by the writer's-line gate (BR-1.1, 1.2) and the audit-row gate (BR-1.6). What it cannot see: a write
handler placed in the read module, and a request that addresses an entry by a field outside ``ADDRESS_FIELDS``.
"""

from __future__ import annotations

import dataclasses
import inspect
import textwrap
import typing

import betterproto
from graph_service.servicer import GraphServiceImpl

from tests.assembled_classes import first_party_bases

#: Request fields that name an EXISTING entry: by address, or by title for an upsert.
ADDRESS_FIELDS = frozenset({
    "fqn", "fqns", "target_fqn", "source_fqns", "superseded_fqn", "superseded_by_fqn", "upsert_by_title",
})
READ_MODULE = "graph_service.knowledge_read_rpcs"


def request_type(handler: object) -> type[betterproto.Message] | None:
    """The request message a handler takes, from its type hints."""
    params = [p for p in inspect.signature(handler).parameters if p != "self"]  # type: ignore[arg-type]
    if not params:
        return None
    hinted = typing.get_type_hints(handler).get(params[0])
    if isinstance(hinted, type) and issubclass(hinted, betterproto.Message):
        return hinted
    return None


def field_types(message: type[betterproto.Message]) -> dict[str, object]:
    return {f.name: f.type for f in dataclasses.fields(message)}  # type: ignore[arg-type]


def handlers() -> dict[str, object]:
    """RPC handler name → the function, for every handler of a knowledge write module."""
    found: dict[str, object] = {}
    for base in first_party_bases(GraphServiceImpl):
        module = base.__module__
        if not module.startswith("graph_service.knowledge_") or module == READ_MODULE:
            continue
        for name, handler in vars(base).items():
            if not name.startswith("_") and inspect.iscoroutinefunction(handler):
                found[name] = handler
    return found


def writes_by_an_existing_entry() -> dict[str, type[betterproto.Message]]:
    """RPC handler name → its request message, for every knowledge write naming an existing entry."""
    found: dict[str, type[betterproto.Message]] = {}
    for name, handler in handlers().items():
        message = request_type(handler)
        if message is not None and ADDRESS_FIELDS & set(field_types(message)):
            found[name] = message
    return found


def handler_source(rpc: str) -> str:
    """The dedented source of one knowledge write handler."""
    handler = handlers().get(rpc)
    if handler is None:
        raise AssertionError(f"no knowledge write handler {rpc}")
    return textwrap.dedent(inspect.getsource(handler))  # type: ignore[arg-type]
