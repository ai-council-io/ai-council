"""The Machines API describes the Council server's local agent in words true for every installation.

The local agent is registered and updated by whatever installed AI Council: the open build's own
command or the offline bundle's installer. The API's field descriptions (the OpenAPI page) and its
refusal to a non-admin are read by both audiences, so they name neither installer's file.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from api_gateway.routes.vms import _placement_for
from api_gateway.schemas.vms import CreateVMRequest, VMResponse
from fastapi import HTTPException

_INSTALLER_FILES = ("install.sh", "quickstart.sh")


@pytest.mark.parametrize("model", [CreateVMRequest, VMResponse])
def test_the_placement_description_names_no_installer_file(model: type) -> None:
    description = model.model_fields["placement"].description or ""

    assert "council_host" in description, "control: this is the field that describes the local agent"
    assert not [name for name in _INSTALLER_FILES if name in description], description


def test_the_refusal_to_claim_the_council_server_names_no_installer_file() -> None:
    request = SimpleNamespace(state=SimpleNamespace(user_role="member"))

    with pytest.raises(HTTPException) as refused:
        _placement_for(request, CreateVMRequest(name="laptop", scopes=["exec"], placement="council_host"))  # type: ignore[arg-type]

    assert refused.value.status_code == 403
    detail = str(refused.value.detail)
    assert "local agent" in detail
    assert not [name for name in _INSTALLER_FILES if name in detail], detail
