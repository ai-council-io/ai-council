"""The ELF reader behind `--cpu-baseline` must answer from the bytes, not from hope.

`scripts/internal/image_cpu_baseline.py` decides whether a release can run on
an older CPU. Two failure directions, and only one of them is loud:

* it reads a level too HIGH  -> a release is refused that would have worked;
* it reads a level too LOW   -> a release ships that cannot start on the target
  host, which is the failure the whole knob exists to prevent.

The second is the one this file is built around, so every case that should
produce a raised level is asserted against a synthesized object carrying the
real property bytes — never against a fake the reader could satisfy by
accident. Two positive controls sit next to the negatives: an object with NO
property must read `baseline`, and non-ELF input must read `None` rather than
`baseline`, or "I could not parse this" and "this needs nothing" become the
same answer.

The synthesized objects are built here rather than checked in as fixtures
because the bytes ARE the specification: a reader that agrees with a fixture
somebody generated with the same misunderstanding agrees with nothing.
"""
from __future__ import annotations

import importlib.util
import struct
import subprocess
from pathlib import Path
from typing import Any

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[3]
_SCRIPT = _REPO_ROOT / "scripts" / "internal" / "image_cpu_baseline.py"


def _load_module() -> Any:
    """Import the script by path — it lives in scripts/, not in a package."""
    spec = importlib.util.spec_from_file_location("image_cpu_baseline", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


mod = _load_module()

_EM_X86_64 = 62
_EM_AARCH64 = 183
_PT_NOTE = 4
_PT_LOAD = 1
_NT_GNU_PROPERTY_TYPE_0 = 5
_NT_GNU_BUILD_ID = 3
_GNU_PROPERTY_X86_ISA_1_NEEDED = 0xC0008002

#: Bit positions in GNU_PROPERTY_X86_ISA_1_NEEDED, low to high.
BASELINE, V2, V3, V4 = 1 << 0, 1 << 1, 1 << 2, 1 << 3


def _note(n_type: int, name: bytes, desc: bytes) -> bytes:
    """One ELF64 note. Name padded to 4, descriptor padded to 8."""
    name_field = name + b"\x00"
    name_padded = name_field + b"\x00" * (-len(name_field) % 4)
    desc_padded = desc + b"\x00" * (-len(desc) % 8)
    return (
        struct.pack("<III", len(name_field), len(desc), n_type)
        + name_padded
        + desc_padded
    )


def _isa_property(bits: int) -> bytes:
    """A GNU_PROPERTY_X86_ISA_1_NEEDED property descriptor."""
    return (
        struct.pack("<II", _GNU_PROPERTY_X86_ISA_1_NEEDED, 4)
        + struct.pack("<I", bits)
        + b"\x00" * 4
    )


def _elf(
    notes: bytes = b"",
    *,
    machine: int = _EM_X86_64,
    elf_class: int = 2,
    segment_type: int = _PT_NOTE,
) -> bytes:
    """A minimal ELF64 object with one program header covering `notes`."""
    ehsize, phentsize = 64, 56
    phoff = ehsize
    notes_off = phoff + phentsize

    header = bytearray(64)
    header[0:4] = b"\x7fELF"
    header[4] = elf_class
    header[5] = 1  # little endian
    header[6] = 1  # EI_VERSION
    struct.pack_into("<H", header, 16, 3)  # e_type = ET_DYN
    struct.pack_into("<H", header, 18, machine)
    struct.pack_into("<I", header, 20, 1)  # e_version
    struct.pack_into("<Q", header, 32, phoff)
    struct.pack_into("<H", header, 52, ehsize)
    struct.pack_into("<H", header, 54, phentsize)
    struct.pack_into("<H", header, 56, 1)  # e_phnum

    phdr = bytearray(phentsize)
    struct.pack_into("<I", phdr, 0, segment_type)
    struct.pack_into("<Q", phdr, 8, notes_off)
    struct.pack_into("<Q", phdr, 32, len(notes))

    return bytes(header) + bytes(phdr) + notes


class TestTheLevelIsReadFromThePropertyBits:
    @pytest.mark.parametrize(
        ("bits", "expected"),
        [
            (BASELINE, "baseline"),
            (BASELINE | V2, "x86-64-v2"),
            (BASELINE | V2 | V3, "x86-64-v3"),
            (BASELINE | V2 | V3 | V4, "x86-64-v4"),
            # A toolchain is free to set only the highest bit it needs. Reading
            # the MAXIMUM set bit rather than counting them is what makes both
            # spellings of "needs v3" answer the same.
            (V3, "x86-64-v3"),
        ],
    )
    def test_each_bit_maps_to_its_level(self, bits: int, expected: str) -> None:
        blob = _elf(_note(_NT_GNU_PROPERTY_TYPE_0, b"GNU", _isa_property(bits)))
        assert mod.isa_level_of_elf(blob) == expected

    def test_an_object_with_no_property_note_is_baseline(self) -> None:
        """The positive control for the whole file.

        Every "too low" assertion below is only meaningful if a genuinely
        unmarked object reads `baseline` — otherwise the reader could be
        returning `baseline` because it parses nothing at all.
        """
        assert mod.isa_level_of_elf(_elf()) == "baseline"

    def test_a_load_segment_carrying_the_same_bytes_is_ignored(self) -> None:
        """Only PT_NOTE is scanned; the same bytes elsewhere are data."""
        notes = _note(_NT_GNU_PROPERTY_TYPE_0, b"GNU", _isa_property(V3))
        assert mod.isa_level_of_elf(_elf(notes, segment_type=_PT_LOAD)) == "baseline"


class TestTheNoteWalkSurvivesANeighbour:
    """The alignment bug this class exists for is silent and total.

    ELF64 pads a note's DESCRIPTOR to 8 bytes, not 4. A reader that pads to 4
    lands mid-note on its next step and then reads garbage for the rest of the
    segment — so it misses every note after the first. With one note in the
    segment that reader looks perfect, which is exactly why the single-note
    cases above cannot catch it.
    """

    def test_a_property_note_after_a_build_id_note_is_still_found(self) -> None:
        # 4-byte build id: descsz=4 pads to 8 in ELF64 and to 4 in ELF32. A
        # reader using the wrong padding starts the next note 4 bytes early.
        build_id = _note(_NT_GNU_BUILD_ID, b"GNU", b"\xde\xad\xbe\xef")
        prop = _note(_NT_GNU_PROPERTY_TYPE_0, b"GNU", _isa_property(V3))
        assert mod.isa_level_of_elf(_elf(build_id + prop)) == "x86-64-v3"

    def test_a_note_from_another_vendor_does_not_derail_the_walk(self) -> None:
        other = _note(_NT_GNU_PROPERTY_TYPE_0, b"Xen", b"\x01\x02\x03")
        prop = _note(_NT_GNU_PROPERTY_TYPE_0, b"GNU", _isa_property(V2))
        assert mod.isa_level_of_elf(_elf(other + prop)) == "x86-64-v2"

    def test_a_truncated_note_stops_the_walk_instead_of_reading_past_it(self) -> None:
        prop = _note(_NT_GNU_PROPERTY_TYPE_0, b"GNU", _isa_property(V3))
        assert mod.isa_level_of_elf(_elf(prop[:-6])) == "baseline"


class TestWhatIsNotAnAnswer:
    """`None` and `baseline` must never be confused.

    `measure_image` counts a file as having ANSWERED when the level is not
    None. If a non-ELF file returned "baseline" instead, a JPEG at /bin/sh
    would satisfy the measurement and the image would ship as baseline on no
    evidence at all.
    """

    @pytest.mark.parametrize(
        ("blob", "why"),
        [
            (b"", "empty"),
            (b"#!/bin/sh\necho hi\n" + b"x" * 200, "a shell script"),
            (b"\x7fELF" + b"\x00" * 200, "an ELF with a zero class byte"),
        ],
    )
    def test_non_elf_input_answers_none(self, blob: bytes, why: str) -> None:
        assert mod.isa_level_of_elf(blob) is None, why

    def test_a_32_bit_object_answers_none(self) -> None:
        assert mod.isa_level_of_elf(_elf(elf_class=1)) is None

    def test_a_non_x86_object_answers_none(self) -> None:
        """An arm64 image is not a baseline x86 image; it is a different question."""
        assert mod.isa_level_of_elf(_elf(machine=_EM_AARCH64)) is None


class TestTheLevelsAreOrdered:
    def test_levels_run_low_to_high(self) -> None:
        """The release build ranks levels by this order; it must not be resorted."""
        assert mod.LEVELS == ("baseline", "x86-64-v2", "x86-64-v3", "x86-64-v4")

    def test_unknown_is_not_one_of_the_levels(self) -> None:
        """`unknown` must never sort as a level — it is the refusal to answer."""
        assert mod.UNKNOWN not in mod.LEVELS


class TestTheDocstringDeclaresTheBlindSpot:
    """Required by the project rule that a mechanism names its limits where it is read.

    Asserted rather than trusted because the docstring is the ONLY place a
    caller learns that a `baseline` verdict is not a statement about every file
    in the image.
    """

    def test_it_says_it_does_not_read_every_file(self) -> None:
        text = _SCRIPT.read_text(encoding="utf-8")
        head = text[: text.index('"""', text.index('"""') + 3)]
        assert "does not look at every file" in head
        assert "Go binaries carry no GNU property note" in head


class TestTheCommandLine:
    def test_no_arguments_is_a_usage_error_not_a_verdict(self) -> None:
        proc = subprocess.run(
            ["python3", str(_SCRIPT)], capture_output=True, text=True, check=False
        )
        assert proc.returncode == 1
        assert proc.stdout == "", "a usage error must not print a level"

    def test_an_unmeasurable_image_exits_2_and_says_unknown_not_baseline(
        self, tmp_path: Path
    ) -> None:
        """The distinguishing case: docker answers, the image yields nothing.

        A fake `docker` that creates a container with no readable ELF stands in
        for a scratch image. The wrong implementation here is the tempting one
        — treat "nothing found" as "nothing required" — and it would report
        `baseline`, which is precisely the verdict that ships a broken release.
        """
        fake_bin = tmp_path / "bin"
        fake_bin.mkdir()
        docker = fake_bin / "docker"
        docker.write_text(
            "#!/bin/sh\n"
            'case "$1" in\n'
            "  create) echo deadbeefcafe ;;\n"
            "  inspect) echo null; echo null ;;\n"
            "  cp) exit 1 ;;\n"  # no file in the image is readable
            "  rm) exit 0 ;;\n"
            "  *) exit 1 ;;\n"
            "esac\n"
        )
        docker.chmod(0o755)

        proc = subprocess.run(
            ["python3", str(_SCRIPT), "scratch-like:local"],
            capture_output=True,
            text=True,
            check=False,
            env={"PATH": f"{fake_bin}:/usr/bin:/bin"},
        )
        assert proc.returncode == 2, proc.stderr
        assert "UNKNOWN, not baseline" in proc.stderr
        assert "baseline\t" not in proc.stdout


@pytest.mark.skipif(
    subprocess.run(["which", "docker"], capture_output=True, check=False).returncode != 0,
    reason="docker is not installed — the real-image control cannot run, and this "
    "is a DECLARED skip: the reader has not been checked against a real image",
)
class TestAgainstRealImages:
    """The one check that cannot be satisfied by agreeing with my own fixtures.

    The synthesized objects above were written by the same author as the
    reader, so they cannot contradict it. These two images can: they are the
    exact pair the release knob chooses between, and their answers must
    DIFFER. A run where both come back the same is a broken instrument, not a
    discovery — which is why the pair is asserted together rather than one
    value at a time.
    """

    def test_the_pinned_pair_reads_as_measured(self) -> None:
        expected = {
            "neo4j:5.26.30-community-ubi10": "x86-64-v3",
            "neo4j:5.26.30-community-trixie": "baseline",
        }
        for image in expected:
            present = subprocess.run(
                ["docker", "image", "inspect", image], capture_output=True, check=False
            )
            if present.returncode != 0:
                pytest.skip(f"{image} is not present locally; a unit test will not pull it")

        measured = {}
        for image in expected:
            proc = subprocess.run(
                ["python3", str(_SCRIPT), image],
                capture_output=True,
                text=True,
                check=False,
            )
            assert proc.returncode == 0, proc.stderr
            measured[image] = proc.stdout.split("\t")[0]

        assert measured == expected
        assert len(set(measured.values())) == 2, (
            "both images reported the same level — the reader is not discriminating, "
            f"which makes every other assertion in this file meaningless: {measured}"
        )
