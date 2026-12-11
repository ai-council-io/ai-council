"""The hook program's archive carries the licence notices of every crate the builds link (OC-6.18).

`council-hooks/third-party-licenses.sh` writes `ai-council-builds/THIRD-PARTY-LICENSES.txt` from what
`cargo tree` resolves out of `Cargo.lock` for the targets of `platforms.txt`, with the licence and
notice files each crate's source ships. Two kinds of run here:

- with a stand-in `cargo` and a registry of the test's own, so each answer is known before the run:
  a crate's files are carried, a crate without them is said to have none, a crate whose source is
  not on disk stops the script rather than being left out;
- with the real `cargo` over the real crate, so the format the script reads is the one cargo prints.
  Without `cargo` or its registry on the machine that run is skipped and says so: the release gate,
  which builds the program, has both.

WHAT THIS DOES NOT SEE: that the image build runs the script — `build-platforms.sh` is held here by
its text; the archive judge (`verify-builds.sh`, with tests of its own in the paid build) refuses an archive
without the file.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.council_hooks_program import PLATFORM_TABLE

REPO = Path(__file__).resolve().parents[3]
CRATE = REPO / "council-hooks"
SCRIPT = CRATE / "third-party-licenses.sh"

#: What `cargo tree --prefix none --format '{p}|{l}|{r}'` prints: the crate itself (a path crate),
#: a dependency listed twice (`(*)`), and the blank line between the trees of two targets.
_TREE = """council-hooks v0.1.0 (/src)|Apache-2.0|
itoa v1.0.15|MIT OR Apache-2.0|https://github.com/dtolnay/itoa
ring v0.17.14|Apache-2.0 AND ISC|https://github.com/briansmith/ring

itoa v1.0.15|MIT OR Apache-2.0|https://github.com/dtolnay/itoa (*)
bare v0.1.0|MIT|
"""


def _stand_in(tmp_path: Path, tree: str = _TREE) -> dict[str, str]:
    """A `cargo` that answers `tree` with `tree` and records its arguments, and a registry holding
    the sources `tree` names (bare ships no licence file)."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (tmp_path / "tree.txt").write_text(tree, encoding="utf-8")
    cargo = bindir / "cargo"
    cargo.write_text(
        f'#!/bin/sh\necho "$*" > "{tmp_path}/cargo-args"\n[ "$1" = tree ] || exit 64\ncat "{tmp_path}/tree.txt"\n',
        encoding="utf-8",
    )
    cargo.chmod(0o755)
    src = tmp_path / "cargo-home" / "registry" / "src" / "index.crates.io-0000"
    for crate, files in {
        "itoa-1.0.15": {"LICENSE-MIT": "MIT text of itoa\n", "LICENSE-APACHE": "Apache text of itoa\n"},
        "ring-0.17.14": {"LICENSE": "ring licence text\n", "src/lib.rs": "// not a licence\n"},
        "bare-0.1.0": {"Cargo.toml": "[package]\n"},
    }.items():
        for name, text in files.items():
            (src / crate / name).parent.mkdir(parents=True, exist_ok=True)
            (src / crate / name).write_text(text, encoding="utf-8")
    return {"PATH": f"{bindir}:/usr/bin:/bin", "CARGO_HOME": str(tmp_path / "cargo-home")}


def _run(env: dict[str, str], out: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["sh", str(SCRIPT), str(out)], cwd=CRATE, env=env, capture_output=True, text=True, check=False
    )


class TestWithAStandInCargo:
    def test_every_crate_is_named_once_with_its_license_and_files(self, tmp_path: Path) -> None:
        out = tmp_path / "THIRD-PARTY-LICENSES.txt"
        proc = _run(_stand_in(tmp_path), out)
        assert proc.returncode == 0, proc.stderr
        text = out.read_text(encoding="utf-8")
        lines = text.splitlines()
        assert [line for line in lines if line in {"itoa 1.0.15", "ring 0.17.14", "bare 0.1.0"}] == [
            "bare 0.1.0",
            "itoa 1.0.15",
            "ring 0.17.14",
        ]
        assert "License: Apache-2.0 AND ISC" in lines
        assert "MIT text of itoa" in text and "Apache text of itoa" in text and "ring licence text" in text
        assert "not a licence" not in text
        assert out.stat().st_mode & 0o777 == 0o644, "whoever installs the archive must be able to read it"

    def test_the_program_itself_is_not_a_third_party(self, tmp_path: Path) -> None:
        out = tmp_path / "THIRD-PARTY-LICENSES.txt"
        _run(_stand_in(tmp_path), out)
        assert "council-hooks 0.1.0" not in out.read_text(encoding="utf-8").splitlines()

    def test_a_crate_without_a_license_file_says_so(self, tmp_path: Path) -> None:
        out = tmp_path / "THIRD-PARTY-LICENSES.txt"
        _run(_stand_in(tmp_path), out)
        text = out.read_text(encoding="utf-8")
        bare = text[text.index("\nbare 0.1.0\n") :]
        bare = bare[: bare.index("\nitoa 1.0.15\n")]
        assert "ships no license file" in bare and "https://crates.io/crates/bare/0.1.0" in bare

    def test_a_crate_whose_source_is_not_on_disk_stops_the_script(self, tmp_path: Path) -> None:
        out = tmp_path / "THIRD-PARTY-LICENSES.txt"
        proc = _run(_stand_in(tmp_path, _TREE + "ghost v9.9.9|MIT|\n"), out)
        assert proc.returncode != 0
        assert "ghost 9.9.9" in proc.stderr
        assert not out.exists(), "a partial list was left where the archive picks it up"

    def test_it_asks_for_the_linked_crates_of_every_platform_built(self, tmp_path: Path) -> None:
        _run(_stand_in(tmp_path), tmp_path / "out.txt")
        args = (tmp_path / "cargo-args").read_text(encoding="utf-8").split()
        assert args[:2] == ["tree", "--locked"] and "-e" in args and args[args.index("-e") + 1] == "normal"
        targets = {args[i + 1] for i, arg in enumerate(args) if arg == "--target"}
        # The table's cargo-zigbuild targets as rustc names them: no glibc suffix, universal2 is both Macs.
        expected: set[str] = set()
        for line in PLATFORM_TABLE.read_text(encoding="utf-8").splitlines():
            if line.strip() and not line.lstrip().startswith("#"):
                target = re.sub(r"\.2\..*$", "", line.split()[1])
                darwins = {"x86_64-apple-darwin", "aarch64-apple-darwin"}
                expected |= darwins if target == "universal2-apple-darwin" else {target}
        assert "x86_64-pc-windows-gnu" in expected, "the table names no Windows target — the control row is missing"
        assert targets == expected


def _real_cargo_env() -> dict[str, str] | None:
    if shutil.which("cargo") is None:
        return None
    home = Path(os.environ.get("CARGO_HOME", Path.home() / ".cargo"))
    if not (home / "registry" / "src").is_dir():
        return None
    return {**os.environ, "CARGO_HOME": str(home), "CARGO_NET_OFFLINE": "true"}


def test_the_real_crate_names_every_crate_cargo_resolves(tmp_path: Path) -> None:
    env = _real_cargo_env()
    if env is None:
        pytest.skip("no cargo or no cargo registry on this machine; the release gate builds the program and has both")
    out = tmp_path / "THIRD-PARTY-LICENSES.txt"
    proc = _run(env, out)
    assert proc.returncode == 0, proc.stderr
    tree = subprocess.run(
        [
            "cargo",
            "tree",
            "--locked",
            "-e",
            "normal",
            "--prefix",
            "none",
            "--format",
            "{p}",
            "--target",
            "x86_64-unknown-linux-gnu",
            "--target",
            "x86_64-pc-windows-gnu",
        ],
        cwd=CRATE,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    expected = {
        line.removesuffix(" (*)").removesuffix(" (proc-macro)").replace(" v", " ", 1)
        for line in tree.splitlines()
        if line and "(/" not in line
    }
    headers = set(out.read_text(encoding="utf-8").splitlines())
    assert expected, "cargo resolved nothing — the control row is missing"
    assert sorted(expected - headers) == []


def test_the_build_writes_the_notices_beside_the_builds() -> None:
    text = (CRATE / "build-platforms.sh").read_text(encoding="utf-8")
    assert 'sh third-party-licenses.sh "$dest/THIRD-PARTY-LICENSES.txt"' in text
    assert text.index("third-party-licenses.sh") < text.index("touch -h -d @0")
