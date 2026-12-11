"""Every field state-service puts on a ``DeveloperVm`` reaches the VMs page, or is withheld by decision.

The VM row crosses two filters on its way to the page: ``_proto_vm_to_dict`` (a hand-written
projection) and the route's ``response_model`` (pydantic drops what it does not declare). Both
have eaten fields before — the host-resource numbers were in the protocol for months and on no
screen. So the expectation is derived from the PRODUCER: the generated proto message, every
field set to a value that cannot be mistaken for a default, run through the real mapper and
the real schema. A field added to the proto fails here until it is carried or named below.
"""
from __future__ import annotations

import dataclasses
import json
import typing

from ai_council_proto.ai_council.state.v1 import DeveloperVm
from api_gateway.routes.vms import _proto_vm_to_dict
from api_gateway.schemas.vms import VMResponse
from api_gateway.vm_access import FULL_ACCESS

#: Proto field → REST key, where the page reads it under another name.
RENAMED = {
    "metadata_json": "metadata",  # parsed into an object
    "updated_at": "toolkit_updated_at",  # the proto's name predates the other timestamps
}

#: Proto fields the page deliberately does not get, each with the reason.
WITHHELD = {
    # The gateway already filters the list by the caller's company (ADR-041 phase 7.2); the agent's
    # scope is read from the ledger over gRPC, never from this body.
    "company_id": "tenant scoping happens before the row is listed",
}

#: Values that must survive both filters unchanged; the rest of the proto is strings and ints.
_ENUMS = {"placement": "council_host"}


def _every_field_set() -> DeveloperVm:
    values: dict[str, object] = {}
    for index, f in enumerate(dataclasses.fields(DeveloperVm)):
        if f.name in _ENUMS:
            values[f.name] = _ENUMS[f.name]
        elif f.name == "metadata_json":
            values[f.name] = json.dumps({"os": "linux"})
        elif f.type in ("str", str):
            values[f.name] = f"value-of-{f.name}"
        elif f.type in ("float", float):
            values[f.name] = 12.5 + index
        elif typing.get_origin(f.type) is list or str(f.type).startswith(("List[", "list[")):
            values[f.name] = [f"value-of-{f.name}"]
        else:
            values[f.name] = 1_000 + index
    return DeveloperVm(**values)  # type: ignore[arg-type]


def test_every_key_the_mapper_returns_is_declared_by_the_schema() -> None:
    row = _proto_vm_to_dict(_every_field_set(), access=FULL_ACCESS)
    undeclared = sorted(set(row) - set(VMResponse.model_fields))
    assert not undeclared, f"VMResponse drops {undeclared}: declare them or stop producing them"


def test_every_proto_field_reaches_the_page_or_is_withheld_by_name() -> None:
    vm = _every_field_set()
    page = VMResponse.model_validate(_proto_vm_to_dict(vm, access=FULL_ACCESS)).model_dump()
    lost = []
    for f in dataclasses.fields(DeveloperVm):
        if f.name in WITHHELD:
            assert WITHHELD[f.name], f"{f.name} is withheld without a reason"
            continue
        key = RENAMED.get(f.name, f.name)
        if key not in page:
            lost.append(f.name)
            continue
        expected = json.loads(vm.metadata_json) if f.name == "metadata_json" else getattr(vm, f.name)
        assert page[key] == expected, f"{f.name} reached the page as {page[key]!r}"
    assert not lost, (
        f"DeveloperVm fields {lost} never reach the VMs page: carry them in _proto_vm_to_dict "
        "and VMResponse, or name them in WITHHELD with the reason"
    )


def test_the_instrument_sees_a_dropped_field() -> None:
    """Control: the same comparison on a page missing ``placement`` reports it."""
    vm = _every_field_set()
    page = VMResponse.model_validate(_proto_vm_to_dict(vm, access=FULL_ACCESS)).model_dump()
    page.pop("placement")
    missing = [
        f.name for f in dataclasses.fields(DeveloperVm)
        if f.name not in WITHHELD and RENAMED.get(f.name, f.name) not in page
    ]
    assert missing == ["placement"]
