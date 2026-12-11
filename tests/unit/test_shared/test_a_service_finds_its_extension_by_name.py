"""A service finds its paid extension by name, and a broken one stops it (ADR-230).

Three inputs, each with its answer known before the run: no extension module, a working one,
and one that fails to import. The packages are written into a temporary directory put first
on the import path, so the real import machinery answers.
"""

from __future__ import annotations

import importlib
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from ai_council_shared.extensions import ExtensionContractError, extension_module_name, load_extension

_CONTRACT = "class Contract:\n    def greeting(self):\n        return 'open'\n"
_PAID = (
    "from demo_contract import Contract\n\n\n"
    "class _Paid(Contract):\n    def greeting(self):\n        return 'paid'\n\n\n"
    "extension = _Paid()\n"
)


@pytest.fixture
def write_module(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[str, str], None]]:
    """Writes a top-level module into a directory on the import path; forgets it afterwards."""
    written: list[str] = []

    def write(name: str, body: str) -> None:
        (tmp_path / name).mkdir()
        (tmp_path / name / "__init__.py").write_text(body)
        written.append(name)
        importlib.invalidate_caches()

    monkeypatch.syspath_prepend(str(tmp_path))
    yield write
    for name in written:
        sys.modules.pop(name, None)


@pytest.fixture
def contract(write_module: Callable[[str, str], None]) -> type:
    write_module("demo_contract", _CONTRACT)
    return importlib.import_module("demo_contract").Contract


def test_the_extension_module_is_named_after_the_service_package() -> None:
    assert extension_module_name("authz_service") == "authz_service_ee"


def test_without_an_extension_the_service_gets_the_open_behaviour(contract: type) -> None:
    extension = load_extension("demo_service", contract)

    assert type(extension) is contract
    assert extension.greeting() == "open"


def test_an_extension_that_is_there_is_what_the_service_gets(
    contract: type, write_module: Callable[[str, str], None]
) -> None:
    write_module("demo_service_ee", _PAID)

    extension = load_extension("demo_service", contract)

    assert isinstance(extension, contract)
    assert extension.greeting() == "paid"


def test_an_extension_missing_one_of_its_own_imports_stops_the_service(
    contract: type, write_module: Callable[[str, str], None]
) -> None:
    write_module("demo_service_ee", "import a_module_nobody_ships\n" + _PAID)

    with pytest.raises(ModuleNotFoundError, match="a_module_nobody_ships"):
        load_extension("demo_service", contract)


def test_an_extension_that_raises_while_importing_stops_the_service(
    contract: type, write_module: Callable[[str, str], None]
) -> None:
    write_module("demo_service_ee", "raise RuntimeError('extension settings unreadable')\n")

    with pytest.raises(RuntimeError, match="extension settings unreadable"):
        load_extension("demo_service", contract)


@pytest.mark.parametrize(
    "body",
    ["", "extension = object()\n", "from demo_contract import Contract\n\nextension = Contract\n"],
    ids=["no extension attribute", "an object of another type", "the class instead of an instance"],
)
def test_an_extension_that_does_not_keep_the_contract_stops_the_service(
    contract: type, write_module: Callable[[str, str], None], body: str
) -> None:
    write_module("demo_service_ee", body)

    with pytest.raises(ExtensionContractError, match="demo_service_ee") as raised:
        load_extension("demo_service", contract)
    assert "Contract" in str(raised.value)
