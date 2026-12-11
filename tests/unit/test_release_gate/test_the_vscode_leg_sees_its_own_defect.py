"""Smoke leg 16zzn (Council in GitHub Copilot in VS Code — the bridge names the workspace's tree, HK-7.43) goes
red on each promise it makes.

The leg drives real VS Code under ``xvfb-run``, which this gate cannot assume a machine has, so it is driven the
way ``test_the_copilot_leg_sees_its_own_defect.py`` drives Copilot's: a real bash ``source``, the real
``vscode_leg``, the real judge (``scripts/internal/vscode_leg.py judge``) and the real PASS/FAIL lines — and
only ``_vscode_leg_drive``, the part that runs VS Code, is replaced by evidence.

## The evidence is a real run's, trimmed

``vscode_leg_evidence/`` holds what the drive left on 2026-12-04 against the dev stand (hooks archive
``c2b32c99…``) with VS Code 1.122.1: the installer's lines about VS Code, the driver extension's log
(the workspace folder, Council's tool as VS Code lists it, Council's answer to ``list_projects``), and what
the leg's recording proxy wrote down about each request Council's bridge sent — its method, session and tree.
Trimmed for the repository and nothing else: the installer's log keeps only its VS Code lines, the stand's
project list is the run's first project, machine paths are ``<work>``. The same leg on the archive before
the bridge asked for roots (``2d57d5d3…`` plus that day's work) answered 2/1, red exactly on the tree: every
request went up with no tree, because VS Code starts the server in ``HOME``.

## The mutations, each asserted to redden exactly its marker

    vscode[installed]                      the installer did not name VS Code with mcp, or failed
    vscode[call-reaches-council]           list_projects was refused instead of answered, or never called
    vscode[call-names-the-workspace-tree]  the tool call carried no tree, or another tree; the opening
                                           requests alone carried it; the install registered no bridge
                                           address to record at; the program named no tree for the folder
"""
from __future__ import annotations

import json
import shutil
import subprocess
import textwrap
from collections.abc import Callable
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "vscode-leg.sh"
EVIDENCE = Path(__file__).with_name("vscode_leg_evidence")
_MARKERS = ("vscode[installed]", "vscode[call-reaches-council]", "vscode[call-names-the-workspace-tree]")
_ALL = len(_MARKERS)


def _run(tmp_path: Path, mutate: Callable[[Path], object] | None = None) -> str:
    """Source the real leg with the drive replaced by ``EVIDENCE`` (after ``mutate``); return its output."""
    recorded = tmp_path / "recorded"
    shutil.copytree(EVIDENCE, recorded)
    if mutate is not None:
        mutate(recorded)
    driver = tmp_path / "driver.sh"
    driver.write_text(textwrap.dedent(f"""\
        set -uo pipefail
        PASS=0; FAIL=0; WARN=0; ERRORS=""; TOKEN=""
        SCRIPT_DIR={LEG.parent}
        c() {{ shift; echo "$*"; }}
        warn() {{ WARN=$((WARN + 1)); echo "WARN: $*"; }}
        source {LEG.parent / "agent-leg-lib.sh"}
        source {LEG}
        _vscode_leg_drive() {{ cp -r "{recorded}/." "$2/"; return 0; }}
        vscode_leg http://origin.invalid || true
        echo "TOTALS pass=$PASS fail=$FAIL warn=$WARN"
    """))
    proc = subprocess.run(  # noqa: S603 — fixed argv, no shell
        ["bash", str(driver)], cwd=str(REPO), capture_output=True, text=True, timeout=120, check=False,
        env={"PATH": "/usr/bin:/bin", "TMPDIR": str(tmp_path)},
    )
    return proc.stdout + proc.stderr


def _assert_only(out: str, red: str) -> None:
    """``red`` is the line the leg prints on failure, spelled out at each call site: the marker gate
    reads its coverage from these literals."""
    assert red in out, out
    reddened = red.split("FAIL", 1)[1].strip()
    assert reddened in _MARKERS, f"{reddened!r} is not one of the leg's markers"
    for marker in _MARKERS:
        if marker != reddened:
            assert f"PASS  {marker}" in out, f"{marker} did not pass:\n{out}"
    assert f"TOTALS pass={_ALL - 1} fail=1 warn=0" in out, out


def _replace(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text, f"control: {old!r} is in {path.name}"
    path.write_text(text.replace(old, new), encoding="utf-8")


def _evidence(recorded: Path) -> dict:
    return json.loads((recorded / "evidence.json").read_text(encoding="utf-8"))


def _write_evidence(recorded: Path, **changes: object) -> None:
    (recorded / "evidence.json").write_text(json.dumps({**_evidence(recorded), **changes}), encoding="utf-8")


def _rows(recorded: Path) -> list[dict]:
    return [json.loads(line) for line in (recorded / "mcp-seen.jsonl").read_text().splitlines() if line.strip()]


def _write_rows(recorded: Path, rows: list[dict]) -> None:
    (recorded / "mcp-seen.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def test_the_recorded_run_passes_every_marker(tmp_path: Path) -> None:
    out = _run(tmp_path)
    for marker in _MARKERS:
        assert f"PASS  {marker}" in out, out
    assert f"TOTALS pass={_ALL} fail=0 warn=0" in out, out


def test_the_recorded_call_carried_the_workspace_s_tree(tmp_path: Path) -> None:
    """Control on the evidence: the tool call named the folder's tree, the opening handshake none — VS Code
    asked about roots only after it."""
    rows, wanted = _rows(EVIDENCE), _evidence(EVIDENCE)["workspace_tree"]
    assert wanted and [row["tree"] for row in rows if row["method"] == "tools/call"] == [wanted]
    assert [row["tree"] for row in rows if row["method"] == "initialize"] == [""]


def test_an_installer_that_left_vs_code_out_reddens_only_the_install(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / "install.log", "Council installed mcp", "Council installed nothing"))
    _assert_only(out, "FAIL  vscode[installed]")


def test_a_failed_install_reddens_only_the_install(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _write_evidence(d, install_rc=1))
    _assert_only(out, "FAIL  vscode[installed]")


def test_a_refused_call_reddens_only_the_call(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _replace(d / "driver.log", "<projects count", "<error count"))
    _assert_only(out, "FAIL  vscode[call-reaches-council]")


def test_a_call_with_no_tree_reddens_only_the_tree(tmp_path: Path) -> None:
    """What the bridge sent before it asked the client for roots: VS Code starts it in HOME."""
    def no_tree(d: Path) -> None:
        _write_rows(d, [{**row, "tree": ""} for row in _rows(d)])

    out = _run(tmp_path, no_tree)
    _assert_only(out, "FAIL  vscode[call-names-the-workspace-tree]")


def test_a_call_naming_another_tree_reddens_only_the_tree(tmp_path: Path) -> None:
    def other(d: Path) -> None:
        _write_rows(d, [{**row, "tree": "0000000000000000" if row["tree"] else ""} for row in _rows(d)])

    out = _run(tmp_path, other)
    _assert_only(out, "FAIL  vscode[call-names-the-workspace-tree]")


def test_the_tree_only_on_an_opening_request_reddens_only_the_tree(tmp_path: Path) -> None:
    def opening_only(d: Path) -> None:
        wanted = _evidence(d)["workspace_tree"]
        _write_rows(d, [{**row, "tree": wanted if row["method"] != "tools/call" else ""} for row in _rows(d)])

    out = _run(tmp_path, opening_only)
    _assert_only(out, "FAIL  vscode[call-names-the-workspace-tree]")


def test_an_install_with_no_bridge_address_reddens_only_the_tree(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: _write_evidence(d, mcp_recorded=False))
    _assert_only(out, "FAIL  vscode[call-names-the-workspace-tree]")


def test_a_folder_the_program_named_no_tree_for_reddens_only_the_tree(tmp_path: Path) -> None:
    """An empty expectation must not match the empty tree of every untreed request."""
    def unnamed(d: Path) -> None:
        _write_evidence(d, workspace_tree="")
        _write_rows(d, [{**row, "tree": ""} for row in _rows(d)])

    out = _run(tmp_path, unnamed)
    _assert_only(out, "FAIL  vscode[call-names-the-workspace-tree]")


def test_a_drive_that_failed_reddens_every_marker_with_its_cause(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: (d / "evidence.json").write_text('{"error": "the drive failed: boom"}'))
    for marker in _MARKERS:
        assert f"FAIL  {marker}" in out, out
    assert "the drive failed: boom" in out
    assert f"TOTALS pass=0 fail={_ALL} warn=0" in out, out


def test_a_machine_without_vs_code_warns_and_verifies_nothing(tmp_path: Path) -> None:
    out = _run(tmp_path, lambda d: (d / "evidence.json").write_text('{"skipped": "VS Code is not on this machine"}'))
    assert "vscode[...] — Council in GitHub Copilot in VS Code is NOT verified on this run" in out, out
    assert "TOTALS pass=0 fail=0 warn=1" in out, out
