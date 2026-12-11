"""What an agent leg's drive leaves in its work directory names no session, message or request of the run.

An agent leg (16zq Codex … 16zz Crush) drives a real agent against a stand-in model and leaves the run in
``<work>``: ``evidence.json``, the logs beside it, the model requests under ``model/`` and the second run's
outputs under ``trusted/``. A person copies part of that into ``tests/unit/test_release_gate/*_leg_evidence/``
as the fixture of the leg's own gate. A real agent names its sessions, turns and messages with UUIDs and
``msg_…`` ids, and twice such a copy reached the open tree as it was (defects ``07f18197``, ``13e9f68c``).
So the drive leaves them neutral itself: every driver writes its evidence through
``leg_evidence.record``, which neutralizes the evidence files with ``neutral_recording`` in one pass.

The population is derived: every module of ``scripts/internal`` with top-level ``drive``, ``judge`` and
``main``. Each driver's real ``main`` runs with only ``drive`` replaced; the replacement leaves that
leg's own recorded model request with its neutral identifiers swapped for real-shaped ones made at run
time, a log line, a second-run output and a file in the agent's sandbox, and returns evidence naming
the same session.
"""
from __future__ import annotations

import ast
import importlib
import inspect
import json
import re
import secrets
import string
import subprocess
import sys
import uuid
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parents[3]
LEGS = REPO / "scripts" / "internal"
NEUTRALIZER = LEGS / "neutral_recording.py"
EVIDENCE = Path(__file__).parent
ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|(?:msg|req|toolu)_[0-9A-Za-z]{20,}")
_BASE62 = string.ascii_letters + string.digits


def _drivers() -> list[str]:
    found = []
    for path in sorted(LEGS.glob("*.py")):
        names = {node.name for node in ast.parse(path.read_text(encoding="utf-8")).body
                 if isinstance(node, ast.FunctionDef)}
        if {"drive", "judge", "main"} <= names:
            found.append(path.stem)
    return found


DRIVERS = _drivers()


def _leg(name: str) -> ModuleType:
    if str(LEGS) not in sys.path:
        sys.path.insert(0, str(LEGS))
    return importlib.import_module(name)


def _real_like(value: str) -> str:
    """A value of ``value``'s shape that a real run would carry: random, so not neutral."""
    if value[8:9] == "-":
        fresh = str(uuid.uuid4())
        return fresh[:14] + value[14] + fresh[15:]
    prefix, tail = value.split("_", 1)
    return f"{prefix}_{''.join(secrets.choice(_BASE62) for _ in range(len(tail)))}"


def _recorded_request(name: str) -> str:
    """The leg's recorded model request holding the most identifiers, each made real-shaped again.

    A leg that drives no model (16zzn: VS Code is driven by an extension, ``vscode_leg_driver/``) has no
    request of its own and gets the smallest one carrying an identifier; what is judged — that its real
    ``main`` writes the evidence through ``leg_evidence.record`` — does not depend on the request's shape."""
    requests = sorted(EVIDENCE.glob(f"{name}_evidence/**/model/request-*.json"))
    if not requests and not (LEGS / f"{name}.py").read_text(encoding="utf-8").count("_model("):
        return json.dumps({"id": str(uuid.uuid4())})
    assert requests, f"{name} has no recorded model request under {EVIDENCE}"
    text = max((path.read_text(encoding="utf-8") for path in requests), key=lambda t: len(ID.findall(t)))
    assert ID.search(text), f"no recorded request of {name} carries an identifier"
    swapped = {value: _real_like(value) for value in set(ID.findall(text))}
    return ID.sub(lambda m: swapped[m[0]], text)


def _neutralizer_names(paths: list[Path]) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(NEUTRALIZER), *map(str, paths)], capture_output=True, text=True)


def _evidence_files(work: Path) -> list[Path]:
    return [path for path in (*work.glob("*"), *work.glob("model/*"), *work.glob("trusted/*")) if path.is_file()]


def _run_main(leg: ModuleType, name: str, work: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Run ``leg.main`` as the leg's shell does, with ``drive`` replaced by one that leaves a real run."""
    session, message = str(uuid.uuid4()), "msg_01" + "".join(secrets.choice(_BASE62) for _ in range(22))
    request = _recorded_request(name).replace("{", f'{{"session_id": "{session}", ', 1)

    def drive(*args: object) -> dict:
        where = args[-1]
        assert isinstance(where, Path)
        (where / "model").mkdir(parents=True)
        (where / "model" / "request-1.json").write_text(request, encoding="utf-8")
        # Another id before the session: a replacement numbered per file would then differ from the request's.
        (where / "install.log").write_text(f"machine {uuid.uuid4()}\nsession {session}\n", encoding="utf-8")
        (where / "trusted").mkdir()
        (where / "trusted" / "agent.out").write_text(json.dumps({"id": message}), encoding="utf-8")
        (where / "home").mkdir()
        (where / "home" / "session.json").write_text(session, encoding="utf-8")
        return {"session": session, "install_rc": 0}

    # A drive that takes the agent first (``plugin_leg``) is reached with the agent's name before the origin.
    agent = [next(iter(leg.AGENTS))] if len(inspect.signature(leg.drive).parameters) == 3 else []
    monkeypatch.setattr(leg, "drive", drive)
    argv = [f"{name}.py", "drive", *agent, "http://127.0.0.1:9", str(work)]
    assert leg.main(argv) == 0, f"{name}.main refused {argv}"
    return {"session": session, "message": message}


@pytest.mark.parametrize("name", DRIVERS)
def test_a_drive_leaves_its_evidence_with_no_identifier_of_the_run(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = tmp_path / "work"
    work.mkdir()
    real = _run_main(_leg(name), name, work, monkeypatch)

    files = _evidence_files(work)
    found = _neutralizer_names(files)

    assert {p.name for p in files} >= {"evidence.json", "install.log", "request-1.json", "agent.out"}
    assert found.returncode == 0, f"{name}'s drive left identifiers of the run:\n{found.stdout}{found.stderr}"
    text = "".join(path.read_text(encoding="utf-8") for path in files)
    assert real["session"] not in text and real["message"] not in text
    evidence = json.loads((work / "evidence.json").read_text(encoding="utf-8"))
    request = json.loads((work / "model" / "request-1.json").read_text(encoding="utf-8"))
    assert evidence["session"] == request["session_id"], "one value, one replacement — what the judge compares"
    assert f"session {evidence['session']}\n" in (work / "install.log").read_text(encoding="utf-8")
    assert (work / "home" / "session.json").read_text(encoding="utf-8") == real["session"], (
        "the agent's sandbox is not evidence and is left as the run left it"
    )


def test_what_the_drive_printed_to_its_own_log_is_neutral_too(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The leg's shell sends the drive's output to ``<work>/drive.log``; what is still in the buffer
    when the evidence is recorded lands there neutral, and nothing printed before it is lost."""
    work = tmp_path / "work"
    work.mkdir()
    session = str(uuid.uuid4())
    with (work / "drive.log").open("w", encoding="utf-8") as log:
        monkeypatch.setattr(sys, "stdout", log)
        print(f"started {session}")
        _leg("leg_evidence").record(work, {"session": session})
        print("done")
        monkeypatch.undo()

    text = (work / "drive.log").read_text(encoding="utf-8")
    assert session not in text
    assert re.fullmatch(r"started 00000000-0000-4000-8000-0{11}1\ndone\n", text), text


def test_the_planted_run_is_one_the_neutralizer_sees(tmp_path: Path) -> None:
    """The control: what the replaced drive plants is named as a real run before the record."""
    planted = tmp_path / "request-1.json"
    planted.write_text(_recorded_request("codex_leg"), encoding="utf-8")

    assert _neutralizer_names([planted]).returncode == 1


def test_every_agent_leg_is_in_the_population() -> None:
    """The population is derived; these are the legs it must at least hold (one with an agent argument)."""
    assert {"codex_leg", "qwen_leg", "plugin_leg", "crush_leg"} <= set(DRIVERS), DRIVERS
