"""Unit tests for the agent bundle manifest generator (T-VMU, RN-D25).

The manifest's ``bundle_id`` is the spine of the remote toolkit update: it MUST be
content-derived (changes iff anything we install on a VM changes) and identical
across the dev and the image build paths. What a VM installs is the host-runtime
archive — the same one the Council host's local agent runs — plus the root-side
``council-agent-*`` scripts, so both are in the identity.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
from types import ModuleType

import pytest

_SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "_emit_agent_manifest.py"
_RUNTIME = "host-runtime.tar.zst"


def _load_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("_emit_agent_manifest", _SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


mod = _load_module()


def _write_runtime(tmp_path: Path, body: bytes = b"runtime") -> None:
    (tmp_path / _RUNTIME).write_bytes(body)


def _build(tmp_path: Path) -> dict:
    return mod.build_manifest(
        tmp_path,
        runtime=_RUNTIME,
        repo_root=tmp_path,  # no .git here → git fields empty, deterministic
        built_at="2026-10-31T00:00:00Z",
    )


def test_bundle_id_is_content_derived_and_stable(tmp_path: Path) -> None:
    _write_runtime(tmp_path)
    m1 = _build(tmp_path)
    m2 = _build(tmp_path)
    assert m1["bundle_id"] == m2["bundle_id"]
    assert m1["bundle_id"].startswith("b")
    assert len(m1["bundle_id"]) == 13  # "b" + 12 hex


def test_bundle_id_changes_when_the_runtime_changes(tmp_path: Path) -> None:
    _write_runtime(tmp_path, b"A")
    before = _build(tmp_path)["bundle_id"]
    _write_runtime(tmp_path, b"A-changed")
    assert _build(tmp_path)["bundle_id"] != before


def test_the_runtime_carries_sha256_size_and_its_url(tmp_path: Path) -> None:
    _write_runtime(tmp_path, b"AAA")
    runtime = _build(tmp_path)["runtime"]
    assert runtime == {
        "filename": _RUNTIME,
        "url": f"/agent/{_RUNTIME}",
        "sha256": hashlib.sha256(b"AAA").hexdigest(),
        "size": 3,
        "claude_code": "",
    }


def test_the_runtime_names_the_claude_code_it_carries(tmp_path: Path) -> None:
    """The release build leaves claude-version.txt beside the archive; the manifest is
    how the offline bundle learns the version from the ui image it actually ships,
    instead of from a file that exists only where the release build made the archive."""
    _write_runtime(tmp_path)
    (tmp_path / "claude-version.txt").write_text("2.1.308 (Claude Code)\n")
    manifest = _build(tmp_path)
    assert manifest["runtime"]["claude_code"] == "2.1.308 (Claude Code)"
    # A fact about the archive, not something a VM installs: not in the identity.
    (tmp_path / "claude-version.txt").write_text("9.9.9 (Claude Code)\n")
    assert _build(tmp_path)["bundle_id"] == manifest["bundle_id"]


def test_no_wheels_and_no_constraints_are_listed(tmp_path: Path) -> None:
    """A VM installs the archive, not packages from PyPI (RN-D10, RN-D25): a stray
    wheel or constraints file next to it is not part of what a VM is told to fetch."""
    _write_runtime(tmp_path)
    (tmp_path / "council_agent-0.1.0-py3-none-any.whl").write_bytes(b"w")
    (tmp_path / "constraints.txt").write_text("grpclib==0.4.9\n")
    m = _build(tmp_path)
    assert "wheels" not in m
    assert "constraints" not in m
    assert "install_order" not in m


def test_display_version_falls_back_to_bundle_id_without_git(tmp_path: Path) -> None:
    _write_runtime(tmp_path)
    m = _build(tmp_path)
    assert m["display_version"] == m["bundle_id"]
    assert m["git"]["describe"] == ""


def test_a_missing_runtime_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        _build(tmp_path)


def test_main_writes_manifest_file(tmp_path: Path) -> None:
    _write_runtime(tmp_path)
    rc = mod.main(
        [
            "--artifact-dir", str(tmp_path),
            "--runtime", _RUNTIME,
            "--repo-root", str(tmp_path),
            "--built-at", "2026-10-31T00:00:00Z",
        ],
    )
    assert rc == 0
    out = json.loads((tmp_path / "manifest.json").read_text())
    assert out["schema_version"] == 3
    assert out["bundle_id"] == _build(tmp_path)["bundle_id"]
    assert out["runtime"]["filename"] == _RUNTIME


class TestRootSideArtefactsAreInTheIdentity:
    """A bundle id that ignores half the bundle cannot ship the other half.

    Until 2026-07-31 the id hashed only the agent's own code, so every root-side
    script — the reaper, the updater, the boot guard — was undeliverable: change
    one, rebuild, and a VM fetched the manifest, saw its own id, and exited
    "already current" without looking further.
    """

    def test_changing_a_root_side_script_changes_the_bundle(
        self, tmp_path: Path,
    ) -> None:
        _write_runtime(tmp_path)
        (tmp_path / "council-agent-reap.sh").write_text("old")
        before = _build(tmp_path)["bundle_id"]

        (tmp_path / "council-agent-reap.sh").write_text("new")
        after = _build(tmp_path)["bundle_id"]

        assert before != after, (
            "a changed root-side script left the bundle id alone — every VM will "
            "report itself already current and never fetch the fix"
        )

    def test_adding_a_root_side_file_changes_the_bundle(
        self, tmp_path: Path,
    ) -> None:
        _write_runtime(tmp_path)
        before = _build(tmp_path)["bundle_id"]
        (tmp_path / "council-agent-new.timer").write_text("x")
        assert _build(tmp_path)["bundle_id"] != before

    def test_a_symlink_is_not_part_of_the_identity(self, tmp_path: Path) -> None:
        """A link names a file already hashed; counting it twice would let a dev
        artifact dir and the image disagree about identical content."""
        _write_runtime(tmp_path)
        (tmp_path / "council-agent-reap.sh").write_text("same")
        without = _build(tmp_path)["bundle_id"]

        (tmp_path / "council-agent-reap-latest.sh").symlink_to("council-agent-reap.sh")
        assert _build(tmp_path)["bundle_id"] == without

    def test_the_manifest_lists_what_it_hashed(self, tmp_path: Path) -> None:
        """Otherwise "which bundle is this" is unanswerable from the manifest and
        the id has to be taken on faith."""
        _write_runtime(tmp_path)
        (tmp_path / "council-agent-reap.sh").write_text("x")
        (tmp_path / "council-agent-update.service").write_text("y")

        manifest = _build(tmp_path)
        listed = {e["filename"] for e in manifest["root_side"]}
        assert listed == {"council-agent-reap.sh", "council-agent-update.service"}
        assert all(e["url"].startswith("/agent/") for e in manifest["root_side"])


_WHEELS = ("council_agent-0.1.0-py3-none-any.whl", "claude_bridge-0.1.0-py3-none-any.whl")


def _write_network_source(tmp_path: Path) -> None:
    """The pieces the open build serves instead of the archive, as the stager names them."""
    for wheel in _WHEELS:
        (tmp_path / wheel).write_bytes(wheel.encode())
    (tmp_path / mod.REQUIREMENTS_NAME).write_text("grpclib==0.4.9 \\\n    --hash=sha256:aa\n")
    (tmp_path / mod.RECIPE_NAME).write_bytes(b"recipe")


class TestWithoutTheArchiveTheAgentComesFromTheNetwork:
    """The open build carries no host-runtime archive (OC-D8), and the owner decided on
    2026-12-01 that the same installer then builds the agent on the VM from the network.
    The manifest is what tells it so, and its bundle_id is what makes Update see a new
    toolkit — so the pieces a VM builds from are the identity, as the archive is."""

    def test_the_manifest_names_the_pieces_and_no_runtime(self, tmp_path: Path) -> None:
        _write_network_source(tmp_path)
        manifest = _build(tmp_path)

        assert "runtime" not in manifest, (
            "a manifest naming a runtime sends the installer after an archive that is not served"
        )
        source = manifest["from_network"]
        assert {w["filename"] for w in source["wheels"]} == set(_WHEELS)
        assert source["requirements"]["filename"] == mod.REQUIREMENTS_NAME
        assert source["recipe"]["filename"] == mod.RECIPE_NAME
        for entry in [*source["wheels"], source["requirements"], source["recipe"]]:
            assert entry["url"] == f"/agent/{entry['filename']}"
            body = (tmp_path / entry["filename"]).read_bytes()
            assert entry["sha256"] == hashlib.sha256(body).hexdigest()
            assert entry["size"] == len(body)

    @pytest.mark.parametrize(
        "piece", [_WHEELS[0], "agent-requirements.txt", "agent-runtime-recipe.tar.gz"],
    )
    def test_every_piece_is_in_the_identity(self, tmp_path: Path, piece: str) -> None:
        _write_network_source(tmp_path)
        before = _build(tmp_path)["bundle_id"]
        assert _build(tmp_path)["bundle_id"] == before
        (tmp_path / piece).write_bytes(b"changed")
        assert _build(tmp_path)["bundle_id"] != before, (
            f"a changed {piece} left the bundle id alone — Update would never offer it"
        )

    def test_the_root_side_family_is_in_the_identity_too(self, tmp_path: Path) -> None:
        _write_network_source(tmp_path)
        (tmp_path / "council-agent-reap.sh").write_text("old")
        before = _build(tmp_path)
        (tmp_path / "council-agent-reap.sh").write_text("new")
        assert _build(tmp_path)["bundle_id"] != before["bundle_id"]
        assert [e["filename"] for e in before["root_side"]] == ["council-agent-reap.sh"]

    @pytest.mark.parametrize("missing", ["wheels", "agent-requirements.txt", "agent-runtime-recipe.tar.gz"])
    def test_an_incomplete_source_is_refused_by_name(self, tmp_path: Path, missing: str) -> None:
        """A manifest that names half a source sends every VM into an install that cannot finish."""
        _write_network_source(tmp_path)
        if missing == "wheels":
            for wheel in _WHEELS:
                (tmp_path / wheel).unlink()
        else:
            (tmp_path / missing).unlink()
        with pytest.raises(FileNotFoundError, match=missing.replace(".", r"\.")):
            _build(tmp_path)

    def test_with_the_archive_the_manifest_is_the_archive_s(self, tmp_path: Path) -> None:
        """Control: the paid build keeps its manifest byte for byte — the archive wins."""
        _write_runtime(tmp_path)
        archive_only = _build(tmp_path)
        _write_network_source(tmp_path)
        both = _build(tmp_path)
        assert "from_network" not in both
        assert both == archive_only


def test_the_image_build_stages_before_emitting() -> None:
    """The image must hash the set it serves. Ordering is the whole property: the
    root-side family used to be copied in AFTER the manifest was emitted, which
    was harmless while the id ignored those files and silently wrong the moment
    it stopped."""
    text = (Path(__file__).resolve().parents[3] / "ui" / "Dockerfile").read_text()
    staged = text.index("COPY infrastructure/scripts/council-agent-* /agent-files/")
    runtime = text.index("COPY --from=agent-runtime")
    network = text.index("_stage_agent_network_source.py --out /agent-files")
    emitter = text.index("_emit_agent_manifest.py --artifact-dir")
    assert max(staged, runtime, network) < emitter
    # The version file travels in the same context as the archive and reaches the
    # emitter with it.
    copy_line = text[runtime:text.index("\n", runtime)]
    assert "claude-version.tx[t]" in copy_line, copy_line
