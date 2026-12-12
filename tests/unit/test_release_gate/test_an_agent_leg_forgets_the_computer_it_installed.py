"""An agent leg forgets the computer its install reported, so a run leaves nothing on the stand.

Every install reports the machine it ran on (HK-D11). Until 2026-11-27 only the Qwen leg forgot
it: the Codex, Grok, Hermes, Gemini CLI, Antigravity and plugin legs left one computer per run
in Profile > My computers and on System Health > Machines (191 on the dev stand that day).

The population is read off the legs themselves — every ``scripts/internal/*_leg.py`` whose
``drive`` mints a key — so a leg added later is held without being named here.
"""
from __future__ import annotations

import ast
import importlib.util
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

INTERNAL = Path(__file__).resolve().parents[3] / "scripts" / "internal"


def _drive(path: Path) -> ast.FunctionDef | None:
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.FunctionDef) and node.name == "drive":
            return node
    return None


def _mints(drive: ast.FunctionDef) -> bool:
    return "/api/v1/profile/api-keys" in ast.unparse(drive) or "_mint(" in ast.unparse(drive)


def _legs() -> list[Path]:
    found = []
    for path in sorted(INTERNAL.glob("*_leg.py")):
        drive = _drive(path)
        if drive is not None and _mints(drive):
            found.append(path)
    return found


def test_the_population_holds_the_legs_known_to_mint() -> None:
    names = {path.stem for path in _legs()}
    assert {"codex_leg", "qwen_leg", "grok_leg", "hermes_leg"} <= names, names


def _forgets(path: Path, drive: ast.FunctionDef) -> bool:
    """Whether ``drive``'s finally forgets the computer — directly, or through one helper it calls.

    A leg may keep its cleanup in a helper (`qwen_leg._clear` takes back its entries, its computer
    and its key together); what is asked is that the finally reaches `leg_machine.forget`, not
    that the call stands on the finally's own line.
    """
    helpers = {
        node.name: ast.unparse(node)
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name != "drive"
    }
    for node in ast.walk(drive):
        if not isinstance(node, ast.Try):
            continue
        for stmt in node.finalbody:
            text = ast.unparse(stmt)
            if "leg_machine.forget(" in text:
                return True
            called = {
                call.func.id for call in ast.walk(stmt)
                if isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
            }
            if any("leg_machine.forget(" in helpers.get(name, "") for name in called):
                return True
    return False


@pytest.mark.parametrize("leg", _legs(), ids=lambda path: path.stem)
def test_a_leg_that_mints_a_key_forgets_its_computer(leg: Path) -> None:
    drive = _drive(leg)
    assert drive is not None
    assert _forgets(leg, drive), (
        f"{leg.name}: drive() must call leg_machine.forget(origin, token, home) in its finally "
        "(directly or through a helper it calls there), or every run leaves the computer its "
        "install reported on the stand"
    )


def _module():  # noqa: ANN202 — a module loaded from a path
    spec = importlib.util.spec_from_file_location("leg_machine_under_test", INTERNAL / "leg_machine.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def origin() -> Iterator[tuple[str, list[tuple[str, str]]]]:
    deleted: list[tuple[str, str]] = []

    class Route(BaseHTTPRequestHandler):
        def do_DELETE(self) -> None:  # noqa: N802 — http.server's name
            deleted.append((self.path, self.headers.get("Authorization", "")))
            self.send_response(204)
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002 — the stdlib's name
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Route)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}", deleted
    server.shutdown()


def test_forget_deletes_the_computer_the_install_recorded(tmp_path: Path, origin: tuple[str, list]) -> None:
    url, deleted = origin
    module = _module()
    (tmp_path / module.MACHINE_ID).parent.mkdir(parents=True)
    (tmp_path / module.MACHINE_ID).write_text("m-123\n")
    module.forget(url, "session", tmp_path)
    assert deleted == [("/api/v1/profile/machines/m-123", "Bearer session")]


def test_forget_asks_nothing_when_the_install_reported_no_computer(tmp_path: Path, origin: tuple[str, list]) -> None:
    url, deleted = origin
    _module().forget(url, "session", tmp_path)
    assert deleted == []


def test_forget_never_raises_when_the_origin_is_gone(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    module = _module()
    (tmp_path / module.MACHINE_ID).parent.mkdir(parents=True)
    (tmp_path / module.MACHINE_ID).write_text("m-9")
    module.forget("http://127.0.0.1:9", "session", tmp_path)
    assert "m-9" in capsys.readouterr().err
