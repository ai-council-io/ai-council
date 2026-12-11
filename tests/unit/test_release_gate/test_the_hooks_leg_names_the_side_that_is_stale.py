"""Leg 16p's skew skip must name WHICH copy of the installer is stale — the remedy differs by side.

The leg installs FROM what the UI origin serves, so it first checks that the served
``install-hooks.sh`` and the copy inside the served hooks archive are one file, and declares a
skip when they are not. The skip is honest; what it told the operator to do was not. It said
"the stand serves a mounted installer beside a baked archive — rebuild the ui image", and on a
dev stand that is false on both counts: the override bind-mounts ``infrastructure/agent-artifacts``
over the archive the ui image bakes, so the served archive is whatever was last PUBLISHED there,
and rebuilding the image reaches nothing that is served. Measured 2026-09-23:

    served installer        e1720582…   = the tree's (bind-mounted)
    served archive          fadd23ec…   = infrastructure/agent-artifacts, published 2026-09-22
      its installer         3bf203ae…   = HEAD's — the tree was edited after the publish
    archive baked in ui     e099b492…   its installer e1720582…, hidden by the mount
    ui image rebuilt 11:31Z, the skew stood — two sessions followed the advice that day

So the leg now compares both copies against the tree the smoke runs from and names the stale
side and its own remedy. The five arms below are each other's controls: every arm asserts its
remedy AND the absence of the other arms' remedies, so a leg that printed one fixed sentence
could satisfy at most one of them.

The REAL leg is ``source``-d under ``set -euo pipefail``; only the UI origin is stubbed (an
in-process HTTP server), and the "tree" is a directory this test lays out, pointed at through
``SCRIPT_DIR`` exactly as the smoke points it at the checkout.
"""
from __future__ import annotations

import hashlib
import io
import os
import subprocess
import tarfile
import textwrap
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "hooks-install-leg.sh"

TREE = "#!/usr/bin/env bash\n# the tree's installer\n"
OLDER = "#!/usr/bin/env bash\n# an installer published before the tree moved\n"
OTHER = "#!/usr/bin/env bash\n# an installer from somewhere else entirely\n"

_REPUBLISH = "agent-files"
_RECREATE = "recreate ui"


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _archive(installer: str | None) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        members = {"ai-council-conventions/context.sh": "# a hook\n"}
        if installer is not None:
            members["install-hooks.sh"] = installer
        for name, text in members.items():
            data = text.encode("utf-8")
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o755
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


@dataclass(frozen=True)
class Stand:
    """What the UI origin serves, and what the checkout holds (``None``: absent)."""

    served: str
    archived: str | None
    tree: str | None


class _Origin(BaseHTTPRequestHandler):
    stand: Stand
    #: Built ONCE per stand. gzip stamps the current time into its header, so an archive
    #: rebuilt per request changes bytes when a second ticks between the archive fetch and
    #: the digest fetch — seen once as a red `digest-advertised` under load.
    archive: bytes

    def do_GET(self) -> None:  # noqa: N802 — http.server's hook name
        archive = self.archive
        bodies = {
            "/install-hooks.sh": self.stand.served.encode("utf-8"),
            # The Windows loader, this tree's: what this file judges is the shell loader's skew.
            "/install-hooks.ps1": (REPO / "scripts" / "install-hooks.ps1").read_bytes(),
            "/agent/ai-council-hooks.tar.gz": archive,
            # The digest alone: both producers write `sha256sum … | cut -d' ' -f1`
            # (scripts/stage-agent-files.sh, ui/Dockerfile's agent-files stage).
            "/agent/ai-council-hooks.tar.gz.sha256": (
                hashlib.sha256(archive).hexdigest() + "\n"
            ).encode("utf-8"),
        }
        body = bodies.get(self.path)
        self.send_response(200 if body is not None else 404)
        self.send_header("Content-Length", str(len(body or b"")))
        self.end_headers()
        self.wfile.write(body or b"")

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 — base signature
        return


RunLeg = Callable[..., str]


@pytest.fixture
def run_leg(tmp_path: Path) -> Iterator[RunLeg]:
    servers: list[ThreadingHTTPServer] = []

    def run(stand: Stand, extra_env: dict[str, str] | None = None) -> str:
        handler = type("Origin", (_Origin,), {"stand": stand, "archive": _archive(stand.archived)})
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        servers.append(server)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        tree = tmp_path / f"tree-{len(servers)}"
        (tree / "scripts" / "internal").mkdir(parents=True)
        if stand.tree is not None:
            (tree / "scripts" / "install-hooks.sh").write_text(stand.tree, encoding="utf-8")
        (tree / "scripts" / "install-hooks.ps1").write_bytes((REPO / "scripts" / "install-hooks.ps1").read_bytes())
        driver = tmp_path / f"driver-{len(servers)}.sh"
        driver.write_text(textwrap.dedent(f"""\
            set -euo pipefail
            PASS=0; FAIL=0; WARN=0; ERRORS=""; WARNINGS=""
            SCRIPT_DIR={tree / "scripts" / "internal"}
            SMOKE_UI_URL=http://127.0.0.1:{server.server_address[1]}
            TMPDIR={tmp_path}
            c() {{ shift; echo "$*"; }}
            warn() {{ echo "WARN  $1"; echo "      $2"; WARN=$((WARN + 1)); }}
            assert_json() {{
              local label="$1" expr="$2" expected="$3" body="$4" actual
              actual=$(echo "$body" | python3 -c "import sys,json; d=json.load(sys.stdin); print($expr)" \\
                2>/dev/null || echo "__error__")
              if [ "$actual" = "$expected" ]; then echo "PASS  $label"; PASS=$((PASS + 1));
              else echo "FAIL  $label — got '$actual'"; FAIL=$((FAIL + 1)); fi
            }}
            source {LEG}
            hooks_install_leg
            echo "TOTALS pass=$PASS fail=$FAIL warn=$WARN"
        """))
        proc = subprocess.run(  # noqa: S603 — fixed argv
            ["/bin/bash", str(driver)], capture_output=True, text=True, timeout=60, check=False,
            env={**os.environ, **(extra_env or {})},
        )
        return proc.stdout + proc.stderr + f"\nexit={proc.returncode}"

    yield run
    for server in servers:
        server.shutdown()
        server.server_close()


# (arm, stand, words the warning must carry, remedies it must NOT carry)
_ARMS = [
    (
        "archive-older-than-the-tree",
        Stand(served=TREE, archived=OLDER, tree=TREE),
        ("archive is older than this tree", "infrastructure/agent-artifacts", _REPUBLISH),
        (_RECREATE, "rebuild the ui image"),
    ),
    (
        "served-installer-older-than-the-tree",
        Stand(served=OLDER, archived=TREE, tree=TREE),
        ("served installer is older than this tree", _RECREATE),
        (_REPUBLISH, "rebuild the ui image"),
    ),
    (
        "neither-is-the-tree",
        Stand(served=OLDER, archived=OTHER, tree=TREE),
        ("neither copy is this tree's", "not built from this tree"),
        (_REPUBLISH, _RECREATE),
    ),
    (
        "tree-unreadable",
        Stand(served=TREE, archived=OLDER, tree=None),
        ("could not be read", "unknown"),
        (_REPUBLISH, _RECREATE),
    ),
    (
        "archive-without-an-installer",
        Stand(served=TREE, archived=None, tree=TREE),
        ("carries no install-hooks.sh",),
        (_REPUBLISH, _RECREATE, "older than this tree"),
    ),
]


@pytest.mark.parametrize(
    ("stand", "must", "must_not"),
    [pytest.param(stand, must, must_not, id=arm) for arm, stand, must, must_not in _ARMS],
)
def test_the_skew_skip_names_the_stale_side_and_its_remedy(
    run_leg: RunLeg, stand: Stand, must: tuple[str, ...], must_not: tuple[str, ...],
) -> None:
    out = run_leg(stand)
    warning = "\n".join(line for line in out.splitlines() if line.startswith(("WARN", "      ")))
    lowered = warning.lower()

    # channel-served, windows-loader-served, digest-advertised; the skew is the one warning.
    assert "TOTALS pass=3 fail=0 warn=1" in out, out
    assert "exit=0" in out, out
    for words in must:
        assert words.lower() in lowered, f"the warning does not say {words!r}:\n{warning}"
    for words in must_not:
        assert words.lower() not in lowered, (
            f"the warning names a remedy for another side ({words!r}):\n{warning}"
        )


def test_the_skew_warning_carries_the_three_digests(run_leg: RunLeg) -> None:
    """The operator compares against the stand by content, so the numbers travel with the verdict."""
    out = run_leg(Stand(served=TREE, archived=OLDER, tree=TREE))

    for label, text in (("served", TREE), ("archived", OLDER), ("tree", TREE)):
        assert f"{label} {_sha(text)[:12]}" in out, out


def test_the_stub_digest_has_the_form_both_producers_write() -> None:
    """The stub serves a bare hex digest; this pins that the real producers write exactly that.

    The arms above count `digest-advertised` as a PASS, so a stub that served the digest in a
    form no producer writes would make those totals true of nothing.
    """
    staged = (REPO / "scripts" / "stage-agent-files.sh").read_text(encoding="utf-8")
    dockerfile = (REPO / "ui" / "Dockerfile").read_text(encoding="utf-8")

    assert "| cut -d' ' -f1 \\\n  > \"${ARTIFACT_DIR}/ai-council-hooks.tar.gz.sha256\"" in staged
    assert "| cut -d' ' -f1 \\\n        > /agent-files/ai-council-hooks.tar.gz.sha256" in dockerfile


def test_the_installs_it_runs_never_see_the_operators_claude_config(
    run_leg: RunLeg, tmp_path: Path,
) -> None:
    """The leg promises a throwaway HOME; `CLAUDE_CONFIG_DIR` outranks HOME, so it must not pass.

    Claude Code keeps user-scope MCP servers in `$CLAUDE_CONFIG_DIR/.claude.json` when that is
    set, and the installer registers through `claude mcp remove/add --scope user` and edits the
    same file (`install-hooks.sh`, `_user_config`). An operator running the release gate with the
    variable exported would have had their REAL registration removed and replaced with one
    pointing at the stand. The probe installer records what it was handed; the operator's
    directory is a sentinel that must stay empty.
    """
    probe_out = tmp_path / "config-dir-seen"
    operator_config = tmp_path / "operator-claude-config"
    operator_config.mkdir()
    probe = "#!/usr/bin/env bash\necho \"${CLAUDE_CONFIG_DIR-<unset>}\" >> \"$PROBE_OUT\"\n"

    out = run_leg(
        Stand(served=probe, archived=probe, tree=probe),
        {"CLAUDE_CONFIG_DIR": str(operator_config), "PROBE_OUT": str(probe_out)},
    )

    assert probe_out.exists(), f"the installer never ran, so this proves nothing:\n{out}"
    seen = probe_out.read_text(encoding="utf-8").splitlines()
    assert seen, out
    assert set(seen) == {"<unset>"}, f"an install was handed the operator's config dir: {seen}\n{out}"
    assert not any(operator_config.iterdir())


def test_one_installer_everywhere_passes_the_skew_guard(run_leg: RunLeg) -> None:
    """The control: no skew, no skew warning — the guard lets the leg go on to install.

    The install that follows needs a real hooks package this stub does not serve, so what comes
    after the guard is not asserted here; the whole-smoke fixture drives that road.
    """
    out = run_leg(Stand(served=TREE, archived=TREE, tree=TREE))

    assert "different files" not in out, out
