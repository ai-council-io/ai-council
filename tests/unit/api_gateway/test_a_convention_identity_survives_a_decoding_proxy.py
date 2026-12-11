"""A convention's identity survives a proxy that decodes ``%2F`` and merges ``//`` (ADR-141).

Measured 2026-09-23 on production: the customer's TLS proxy in front of our ui-nginx forwarded
``…/conventions/<pid>%3A%3Aconvention%2F/approve`` as ``…/conventions/<pid>::convention/approve``
— decoded, with ``//`` merged — so the gateway's ``{convention_fqn:path}`` captured
``<pid>::convention``, graph-service answered "Convention not found", and the person saw "Failed
to approve convention". Our own nginx forwards ``$request_uri`` raw, which is why no stand
reproduced it.

The identity is taken from the PRODUCER (graph-service's ``_convention_fqn``), and the path is
matched by the gateway's own router — nothing here restates either side. The control shows the
instrument sees the defect: the pre-ADR-141 identity of an all-Cyrillic name comes back cut.
"""
from __future__ import annotations

import re

import pytest
from api_gateway.routes.conventions import router
from graph_service.domain.conventions import _convention_fqn
from starlette.routing import Match

PID = "ad000000-5f57-44b1-ad65-f833eccb8d0f"

NAMES = (
    "Спека читается на месте: функции-хелперы — по исключению",
    "Синхронизация с базой знаний при исследовании кода",
    "Права проверяются под обычным пользователем — и в тестах, и руками",
    "Frontend: нетривиальная логика требует комментариев и тестов",
    "规范代码",
    "No smart API gateway",
)


def _as_the_proxy_delivers(path: str) -> str:
    """Decoded already (we build it raw) and with every run of slashes merged to one."""
    return re.sub(r"/{2,}", "/", path)


def _approved_identity(path: str) -> str | None:
    scope = {
        "type": "http", "path": path, "method": "POST", "root_path": "",
        "headers": [], "query_string": b"",
    }
    for route in router.routes:
        match, child = route.matches(scope)
        if match is Match.FULL and getattr(route, "name", "") == "approve_convention":
            return str(child["path_params"]["convention_fqn"])
    return None


@pytest.mark.parametrize("name", NAMES)
def test_approve_reaches_the_identity_create_derived(name: str) -> None:
    fqn = _convention_fqn(PID, name)
    path = _as_the_proxy_delivers(f"/api/v1/projects/{PID}/conventions/{fqn}/approve")
    assert _approved_identity(path) == fqn


def test_control_the_empty_slug_identity_is_what_the_proxy_cut() -> None:
    path = _as_the_proxy_delivers(f"/api/v1/projects/{PID}/conventions/{PID}::convention//approve")
    assert _approved_identity(path) == f"{PID}::convention"
