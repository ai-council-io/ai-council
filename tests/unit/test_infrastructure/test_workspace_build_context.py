"""Everything the workspace image COPYs must be in the tarball that ships it.

The per-task workspace image is not built from the repo. It is built on the VM
from `ai-council-workspace-build.tar.gz`, which Council serves over HTTP — so the
build context is assembled by hand, in TWO places (ui/Dockerfile and
scripts/stage-agent-files.sh), and a file the Dockerfile needs but the tarball
omits fails at COPY on the VM, far from whoever added it.

This has now happened twice. The comment in ui/Dockerfile records the first:
the staging step lived only in the shell script, so the released ui image shipped
without the tarball at all. The second was 2026-07-29 — a systemd unit added to
the workspace Dockerfile, both packagers still listing files by hand, and a VM
build that died on "failed to compute cache key".

Both packagers now take the whole `infrastructure/docker/workspace/` directory,
so files added THERE cannot drift. This test covers what that does not: a COPY
source from somewhere else in the repo (workspace_discovery.py is already one).
"""
from __future__ import annotations

import re
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[3]
_WORKSPACE_DIR = _REPO_ROOT / "infrastructure" / "docker" / "workspace"
_WORKSPACE_DOCKERFILE = _WORKSPACE_DIR / "Dockerfile"
_UI_DOCKERFILE = _REPO_ROOT / "ui" / "Dockerfile"
_STAGE_SCRIPT = _REPO_ROOT / "scripts" / "stage-agent-files.sh"


def _copy_sources() -> list[str]:
    """Repo-relative sources of every COPY in the workspace Dockerfile.

    Handles line continuations and the ``COPY a b dest`` multi-source form; the
    final token of each statement is the destination, not a source.
    """
    text = _WORKSPACE_DOCKERFILE.read_text(encoding="utf-8")
    text = re.sub(r"\\\n", " ", text)
    sources: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.upper().startswith("COPY "):
            continue
        tokens = [t for t in stripped.split()[1:] if not t.startswith("--")]
        sources.extend(tokens[:-1])
    return sources


def test_the_dockerfile_actually_has_copies() -> None:
    """Guards the guard: a regex that matches nothing passes everything."""
    assert len(_copy_sources()) >= 2


def test_every_copied_path_exists() -> None:
    missing = [s for s in _copy_sources() if not (_REPO_ROOT / s).exists()]
    assert not missing, f"workspace Dockerfile COPYs paths that do not exist: {missing}"


def test_every_copied_path_is_packaged() -> None:
    """Each COPY source is either inside the packaged directory or named
    explicitly by BOTH packagers."""
    ui_text = _UI_DOCKERFILE.read_text(encoding="utf-8")
    script_text = _STAGE_SCRIPT.read_text(encoding="utf-8")
    packaged_dir = "infrastructure/docker/workspace"

    for source in _copy_sources():
        if source.startswith(packaged_dir):
            continue  # carried wholesale by both packagers
        assert source in ui_text, (
            f"{source} is COPYed by the workspace Dockerfile from outside "
            f"{packaged_dir}/, and ui/Dockerfile does not stage it into "
            "ai-council-workspace-build.tar.gz. The VM build will fail at COPY."
        )
        assert source in script_text, (
            f"{source} is COPYed by the workspace Dockerfile but "
            "scripts/stage-agent-files.sh does not stage it. The two packagers "
            "must agree — they feed the same artifact."
        )


def test_both_packagers_take_the_directory_wholesale() -> None:
    """The anti-drift property itself, not just its current effect.

    Re-introducing a hand-kept list would pass every test above right up until
    someone adds the next file.
    """
    ui_text = _UI_DOCKERFILE.read_text(encoding="utf-8")
    script_text = _STAGE_SCRIPT.read_text(encoding="utf-8")
    assert "COPY infrastructure/docker/workspace/ ./infrastructure/docker/workspace/" in ui_text
    assert 'cp -a "${REPO_ROOT}/infrastructure/docker/workspace/."' in script_text


class TestAgentScriptsArePublishedWholesale:
    """A file the installer downloads must actually be served.

    The `council-agent-*` names were enumerated in THREE places — twice in
    ui/Dockerfile and once in the shell packager — so adding an
    agent-side unit meant remembering all three. That is the same drift that
    already shipped a workspace image missing a systemd unit it COPYs, and the
    failure mode here is worse: the installer 404s on a VM, far from whoever
    added the file.
    """

    _INSTALLER = _REPO_ROOT / "infrastructure" / "scripts" / "install-council-agent.sh"
    _SCRIPTS_DIR = _REPO_ROOT / "infrastructure" / "scripts"

    def test_the_family_is_taken_by_pattern_not_by_name(self) -> None:
        ui = _UI_DOCKERFILE.read_text(encoding="utf-8")
        staged = _STAGE_SCRIPT.read_text(encoding="utf-8")
        assert "COPY infrastructure/scripts/council-agent-* /agent-files/" in ui
        # The served directory is the staged one, whole.
        assert "COPY --from=agent-files /agent-files/ /usr/share/nginx/html/agent/" in ui
        assert 'infrastructure/scripts/council-agent-* "${ARTIFACT_DIR}/"' in staged

    def test_every_literally_downloaded_artefact_exists(self) -> None:
        """Each `council-agent-*` the installer FETCHES must be a real source file.

        Matched on the download shape (`${base}/…`, `/agent/…`) rather than on the
        name anywhere in the file: the installer also mentions a mktemp template, a
        netplan profile and a publish-time symlink, none of which are artefacts —
        the first version of this test failed on all four and would have taught
        whoever hit it to loosen the assertion.
        """
        import re

        text = self._INSTALLER.read_text(encoding="utf-8")
        fetched = set(
            re.findall(r"(?:\$\{base\}|/agent)/(council-agent-[A-Za-z0-9._-]+)", text),
        )
        assert fetched, "no literal agent artefact found — has the fetch shape changed?"
        missing = [f for f in sorted(fetched) if not (self._SCRIPTS_DIR / f).is_file()]
        assert not missing, (
            f"install-council-agent.sh downloads {missing}, which do not exist in "
            "infrastructure/scripts/ — the VM would 404 on them"
        )
