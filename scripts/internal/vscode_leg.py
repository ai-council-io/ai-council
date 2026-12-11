"""Smoke leg 16zzn's drive and judge: Council in GitHub Copilot in VS Code — the bridge names the workspace's tree.

``drive <origin> <work>`` mints an API key with the smoke's session (``AIC_SESSION_TOKEN``), plants VS Code's
user folder in a throwaway HOME, installs Council there with the origin's own ``install-hooks.sh`` (it
registers ``council-hooks mcp-bridge`` in VS Code's user ``mcp.json``), puts a recording proxy between that
bridge and the stand, and opens real VS Code under ``xvfb-run`` on a git folder of its own, with an
extension (``vscode_leg_driver/``) that starts VS Code's MCP servers and calls Council's ``list_projects``
through the language-model tool API — what Copilot Chat does, without a sign-in. VS Code starts a server of
the user's ``mcp.json`` in ``HOME``, not in the workspace (measured 2026-12-04), so the bridge can name the
workspace's tree only from the client's MCP ``roots`` (HK-7.43).

Everything lands in ``<work>/evidence.json`` and the files beside it; the key is revoked and the run's
computer forgotten whatever happened. ``judge <work>`` prints one verdict per marker as JSON: ``ok`` or why not.

What it does not do: sign in to Copilot, or run its chat — the tool is invoked by the extension, as Copilot
Chat's agent mode would. Break knobs (``SMOKE_VSCODE_BREAK``): ``no-install`` — nothing installed;
``no-workspace`` — VS Code opened with no folder, so no root names the tree.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from http.server import ThreadingHTTPServer
from pathlib import Path

import copilot_leg
import hermes_leg
import leg_evidence
import leg_machine
import leg_mcp_recorder

KEY_NAME = "smoke-vscode-leg"
DRIVER = Path(__file__).with_name("vscode_leg_driver")
MCP_SEEN = "mcp-seen.jsonl"
DRIVER_LOG = "driver.log"
#: The installer's line about VS Code, as it tells the person.
REPORTED = "- GitHub Copilot in VS Code ("
PROGRAM = Path(".claude") / "hooks" / "ai-council-bin" / "council-hooks"
_GIT_PERSON = {"GIT_AUTHOR_NAME": "smoke", "GIT_AUTHOR_EMAIL": "smoke@example.com",
               "GIT_COMMITTER_NAME": "smoke", "GIT_COMMITTER_EMAIL": "smoke@example.com"}


def _user_folder(home: Path) -> Path:
    """VS Code's user folder under ``home``: what the installer finds VS Code by, and where it writes."""
    folder = home / ".config" / "Code" / "User"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _workspace(work: Path) -> Path:
    """A git folder holding one commit — the project the person opened."""
    folder = work / "workspace"
    folder.mkdir()
    (folder / "README.md").write_text("smoke\n", encoding="utf-8")
    env = {**os.environ, **_GIT_PERSON}
    for args in (["init", "-q"], ["add", "README.md"], ["commit", "-q", "-m", "smoke"]):
        subprocess.run(["git", *args], cwd=folder, env=env, check=True, capture_output=True)  # noqa: S603, S607
    return folder


def _tree_of(home: Path, folder: Path) -> str:
    """The tree id the installed program names for ``folder`` — what the bridge must send; "" without one."""
    program = home / PROGRAM
    if not program.is_file():
        return ""
    answer = subprocess.run([str(program), "place", "tree-id", str(folder)], capture_output=True, text=True,  # noqa: S603
                            timeout=30, check=False, env={**os.environ, "HOME": str(home)})
    return answer.stdout.strip()


def _record_mcp(home: Path, work: Path) -> ThreadingHTTPServer | None:
    """A recording proxy between VS Code's Council bridge and the stand; None when the install registered no
    bridge address in VS Code's ``mcp.json`` (nothing is recorded then)."""
    config = _user_folder(home) / "mcp.json"
    try:
        upstream = str(json.loads(config.read_text(encoding="utf-8"))["servers"]["ai-council"]["env"]
                       ["AI_COUNCIL_MCP_URL"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    recorder = leg_mcp_recorder.start(upstream, work / MCP_SEEN)
    leg_mcp_recorder.point(config, "ai-council", f"http://127.0.0.1:{recorder.server_address[1]}/mcp",
                           key="servers")
    return recorder


def _run_code(code: str, work: Path, home: Path, folder: Path | None) -> int:
    (work / DRIVER_LOG).touch()
    # On a Wayland desktop Electron prefers WAYLAND_DISPLAY to the DISPLAY xvfb-run sets, and the window
    # opens on the person's screen: the session is taken away and X11 named outright.
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("VSCODE_", "ELECTRON_")) and k not in ("WAYLAND_DISPLAY", "XDG_SESSION_TYPE")}
    env.update(HOME=str(home), DRIVER_LOG=str(work / DRIVER_LOG), DRIVER_TOOL="list_projects")
    command = ["timeout", "180", "xvfb-run", "-a", "-s", "-screen 0 1280x800x24", code, "--ozone-platform=x11",
               "--wait", "--new-window",
               "--extensions-dir", str(work / "extensions"), f"--extensionDevelopmentPath={DRIVER}",
               "--disable-workspace-trust", "--skip-welcome", "--skip-release-notes"]
    if folder is not None:
        command.append(str(folder))
    with (work / "code.log").open("w") as log:
        return subprocess.run(command, cwd=str(home), env=env, stdout=log, stderr=subprocess.STDOUT,  # noqa: S603
                              timeout=240, check=False).returncode


def drive(origin: str, work: Path) -> dict:
    code = os.environ.get("SMOKE_VSCODE_BIN") or shutil.which("code") or ""
    if not code or not shutil.which("xvfb-run"):
        return {"skipped": "VS Code (SMOKE_VSCODE_BIN or code) or xvfb-run is not on this machine"}
    broken, token, home = os.environ.get("SMOKE_VSCODE_BREAK", ""), os.environ["AIC_SESSION_TOKEN"], work / "home"
    minted = hermes_leg._call(origin, "POST", f"/api/v1/profile/api-keys?name={KEY_NAME}", token)
    recorder = None
    try:
        _user_folder(home)
        install_rc = 0 if broken == "no-install" else copilot_leg._install(origin, work, home, minted["raw_key"])
        recorder = _record_mcp(home, work)
        folder = _workspace(work)
        code_rc = _run_code(code, work, home, None if broken == "no-workspace" else folder)
        tree = _tree_of(home, folder)
    finally:
        if recorder is not None:
            recorder.shutdown()
        leg_machine.forget(origin, token, home)
        hermes_leg._revoke(origin, token, minted)
    return {"break": broken, "version": hermes_leg._version(code), "install_rc": install_rc, "code_rc": code_rc,
            "workspace_tree": tree, "mcp_recorded": recorder is not None}


def _tree(work: Path, evidence: dict) -> str:
    """The verdict on the bridge naming the workspace: a ``tools/call`` it sent carried the tree of the folder
    VS Code had open, which it can learn only from the client's roots — its own folder is ``HOME``."""
    if not evidence.get("mcp_recorded"):
        return "the install registered no address of Council's MCP bridge in VS Code's mcp.json"
    wanted = evidence.get("workspace_tree", "")
    if not wanted:
        return "the installed program named no tree for the workspace folder"
    calls = [row for row in leg_mcp_recorder.rows(work / MCP_SEEN) if row.get("method") == "tools/call"]
    return hermes_leg._seen(any(row.get("tree") == wanted for row in calls),
                            f"no tools/call of Council's bridge named the workspace's tree {wanted}: {calls[:3]!r}")


def judge(work: Path) -> dict:
    evidence = json.loads((work / "evidence.json").read_text(encoding="utf-8"))
    if "error" in evidence:
        return dict.fromkeys(("installed", "call", "tree"), evidence["error"])
    log, said = hermes_leg._read(work, "install.log"), hermes_leg._read(work, DRIVER_LOG)
    reported = [line.strip() for line in log.splitlines() if line.strip().startswith(REPORTED)]
    answered = [line for line in said.splitlines() if line.startswith("result ") and "<projects" in line]
    installed = evidence["install_rc"] == 0 and any("Council installed mcp" in line for line in reported)
    return {
        "installed": hermes_leg._seen(installed, f"install exit {evidence['install_rc']}; no line naming GitHub "
                                                 f"Copilot in VS Code with mcp: {reported!r}"),
        "call": hermes_leg._seen(bool(answered), f"Council's list_projects did not answer VS Code: {said[-300:]!r}"),
        "tree": _tree(work, evidence),
    }


def main(argv: list[str]) -> int:
    if len(argv) == 4 and argv[1] == "drive":
        work = Path(argv[3])
        leg_evidence.record(work, drive(argv[2].rstrip("/"), work))
        return 0
    if len(argv) == 3 and argv[1] == "judge":
        print(json.dumps(judge(Path(argv[2]))))
        return 0
    print("usage: vscode_leg.py drive <origin> <work> | judge <work>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
