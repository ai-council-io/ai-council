"""The release gate runs every Linux build of the hook program in a container of its own platform
(HK-D9, HK-3.0 part 0v): `council-hooks/run_builds.py`.

The judge's container runs are replaced here by a runner that answers as each kind of machine
does — a glibc image runs a gnu build and refuses a musl-only one nothing, an Alpine image refuses
the gnu build — so what is tested is what the judge does with the answers: which images each line
of the table gets, what it calls a failure, the control that the Alpine image has no glibc, the
emulation it needs and the shared tags it must leave alone. The real containers run in the gate and
were run live (the HK-3.0 item).
"""
from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parents[3]
JUDGE = REPO / "council-hooks" / "run_builds.py"
TABLE = (REPO / "council-hooks" / "platforms.txt").read_text(encoding="utf-8")


def _judge() -> ModuleType:
    spec = importlib.util.spec_from_file_location("run_builds", JUDGE)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # a dataclass looks its module up there
    spec.loader.exec_module(module)
    return module


rb = _judge()


def _answer(**facts: str) -> str:
    return "".join(f"{key}={value}\n" for key, value in facts.items())


class Machine:
    """A docker that answers the judge's container runs as a real machine of that image would:
    `version` names the build's own target, `update-notice` prints the notice once."""

    def __init__(self, *, wrong_version: str = "", notice_twice: bool = False, glibc_in_alpine: bool = False,
                 tags: dict[str, str] | None = None, detached: str = "") -> None:
        self.wrong_version, self.notice_twice, self.glibc_in_alpine = wrong_version, notice_twice, glibc_in_alpine
        self.detached = detached or f"recorded {rb.DETACH_PROBE_FQN}: http=000"
        self.tags = tags if tags is not None else {"ubuntu:22.04": "amd64", "alpine:3.20": "amd64"}
        self.runs: list[list[str]] = []

    def __call__(self, args: list[str]) -> subprocess.CompletedProcess[str]:
        self.runs.append(args)
        if args[:2] == ["image", "ls"]:
            return subprocess.CompletedProcess(args, 0, "\n".join(self.tags), "")
        if args[:2] == ["image", "inspect"]:
            return subprocess.CompletedProcess(args, 0, self.tags[args[-1]] + "\n", "")
        env = dict(arg.split("=", 1) for arg in args if "=" in arg and arg.split("=", 1)[0] in ("NAME", "CONTROL"))
        name, image = env["NAME"], next(arg for arg in args if "@sha256:" in arg)
        line = next(line for line in rb.table_lines(TABLE) if line.name == name)
        version = self.wrong_version or f"council-hooks 0.1.0 {rb.triple_of(line.target)}"
        facts = {"version_rc": "0", "version": version, "describe": '{"hooks":[{"name":"update-notice"}]}',
                 "notice1": "run-builds-notice", "notice2": "run-builds-notice" if self.notice_twice else "",
                 "tree_rc": "0", "detached": "" if self.detached == "none" else self.detached}
        if env.get("CONTROL"):
            facts["control_rc"] = "0" if self.glibc_in_alpine or "alpine" not in image else "127"
        return subprocess.CompletedProcess(args, 0, _answer(**facts), "")


def _emulated(tmp_path: Path, flags: str = "POF") -> Path:
    binfmt = tmp_path / "binfmt_misc"
    binfmt.mkdir()
    handler = "enabled\ninterpreter /usr/libexec/qemu-binfmt/aarch64-binfmt-P\n"
    (binfmt / "qemu-aarch64").write_text(f"{handler}flags: {flags}\n")
    return binfmt


def _run(tmp_path: Path, machine: Machine, binfmt: Path | None = None) -> list[str]:
    return rb.judge(TABLE, Path("/builds"), machine, host_arch="amd64", binfmt=binfmt or _emulated(tmp_path))


class TestWhatEachLineGets:
    def test_every_linux_line_and_only_those(self) -> None:
        names = [line.name for line in rb.table_lines(TABLE) if rb.is_linux(line)]
        assert names == ["linux-x86_64", "linux-aarch64", "linux-x86_64-musl", "linux-aarch64-musl"]

    @pytest.mark.parametrize(("name", "images"), [
        ("linux-x86_64", ["ubuntu 22.04", "ubuntu 26.04"]),
        ("linux-aarch64", ["ubuntu 22.04", "ubuntu 26.04"]),
        ("linux-x86_64-musl", ["alpine 3.20"]),
        ("linux-aarch64-musl", ["alpine 3.20"]),
    ])
    def test_a_line_runs_on_the_images_of_its_libc(self, name: str, images: list[str]) -> None:
        line = next(line for line in rb.table_lines(TABLE) if line.name == name)
        assert [label for label, _ in rb.images_for(line)] == images

    def test_every_image_is_taken_by_digest_and_per_architecture(self) -> None:
        """A shared tag pulled for another platform moves to it on this machine (HK-D9): by digest only."""
        seen = set()
        for (libc, arch), images in rb.IMAGES.items():
            for _label, image in images:
                assert "@sha256:" in image and ":" not in image.split("@")[0], image
                seen.add((libc, arch, image))
        assert len({image for *_, image in seen}) == len(seen), "two platforms share one digest"


class TestTheVerdict:
    def test_a_healthy_set_of_builds_passes_every_run_and_control(self, tmp_path: Path) -> None:
        lines = _run(tmp_path, Machine())
        assert not [line for line in lines if line.startswith("fail")], lines
        assert len([line for line in lines if line.startswith("ok ")]) == 8, lines  # noqa: PLR2004 — 6 runs, 2 controls

    def test_a_build_naming_another_target_fails(self, tmp_path: Path) -> None:
        lines = _run(tmp_path, Machine(wrong_version="council-hooks 0.1.0 x86_64-unknown-linux-gnu"))
        failed = [line for line in lines if line.startswith("fail")]
        assert any("linux-x86_64-musl" in line and "answered 'version'" in line for line in failed), failed
        assert any("linux-aarch64 " in line for line in failed), failed

    def test_a_build_whose_hook_detaches_nothing_fails(self, tmp_path: Path) -> None:
        """`knowledge-tree` hands its reading to a detached copy of itself; on a platform where that copy
        never runs, the hook exits 0 all the same, and only the line the copy writes tells."""
        lines = _run(tmp_path, Machine(detached="none"))
        failed = [line for line in lines if line.startswith("fail")]
        assert len(failed) == 6 and all("detached" in line for line in failed), failed  # noqa: PLR2004 — 6 runs

    def test_the_container_drives_the_real_hook_to_its_detached_line(self) -> None:
        script = rb._IN_CONTAINER  # noqa: SLF001 — what the container runs is the subject
        assert "--agent claude-code knowledge-tree" in script and rb.DETACH_PROBE_FQN in script
        assert "ai-council-knowledge-tree-hook.log" in script, "the line is read where the copy writes it"

    def test_a_notice_printed_twice_fails(self, tmp_path: Path) -> None:
        lines = _run(tmp_path, Machine(notice_twice=True))
        assert any(line.startswith("fail") and "again" in line for line in lines), lines

    def test_an_alpine_that_runs_the_glibc_build_fails_the_control(self, tmp_path: Path) -> None:
        """Then the image is not a machine without glibc, and the musl build passing there says nothing."""
        lines = _run(tmp_path, Machine(glibc_in_alpine=True))
        assert any(line.startswith("fail") and "control" in line for line in lines), lines

    @pytest.mark.parametrize("binfmt", ["missing", "no-F"])
    def test_no_emulation_for_arm64_fails_in_words(self, tmp_path: Path, binfmt: str) -> None:
        where = tmp_path / "none" if binfmt == "missing" else _emulated(tmp_path, flags="PO")
        lines = rb.judge(TABLE, Path("/builds"), Machine(), host_arch="amd64", binfmt=where)
        arm = [line for line in lines if "aarch64" in line]
        assert arm and all(line.startswith("fail") for line in arm), arm
        assert any("qemu-user-static" in line for line in arm), arm
        assert any(line.startswith("ok linux-x86_64 ") for line in lines), "control: the native line still ran"

    def test_a_shared_tag_moved_to_another_architecture_fails_by_name(self, tmp_path: Path) -> None:
        lines = _run(tmp_path, Machine(tags={"ubuntu:22.04": "amd64", "alpine:3.20": "arm64"}))
        assert "fail tags: alpine:3.20 now points at arm64, not this machine's amd64" in lines, lines

    def test_every_run_names_the_platform_by_digest(self, tmp_path: Path) -> None:
        machine = Machine()
        _run(tmp_path, machine)
        runs = [args for args in machine.runs if args[:1] == ["run"]]
        assert len(runs) == 6, runs  # noqa: PLR2004 — 2 gnu lines × 2 images, 2 musl lines × 1
        for args in runs:
            assert args[args.index("--platform") + 1] in ("linux/amd64", "linux/arm64"), args
