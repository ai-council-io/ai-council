#!/usr/bin/env python3
"""Report the x86-64 microarchitecture level a container image REQUIRES to run.

WHAT IT DOES NOT DO — read this first
-------------------------------------
It does not look at every file in the image. It reads a small named set of ELF
objects: the dynamic loader, libc, the image's own entrypoint/cmd binary, and
the shell. A single hand-built binary marked ``x86-64-v3`` inside an otherwise
baseline image is therefore NOT seen, and this tool will call that image
baseline.

That is the deliberate shape, because the failure it exists for is not a stray
binary: it is a whole DISTRIBUTION built to a raised baseline. Red Hat
Enterprise Linux 10 — the base of ``neo4j:*-ubi10`` — is compiled for
``x86-64-v3``, so its glibc declares the requirement and the dynamic loader
refuses to start ANY process on an older CPU. One read of libc answers that.

Second limit: Go binaries carry no GNU property note at all (the runtime does
its own CPU feature detection), so a static Go image reads as baseline. For the
default ``GOAMD64=v1`` that is the right answer; a binary built with
``GOAMD64=v3`` would be missed.

Third limit: it answers about the image's amd64 manifest as the local daemon
resolved it. On an arm64 host you are measuring a different artifact.

HOW IT ANSWERS
--------------
``x86 ISA needed`` is a bitmask in the ELF ``.note.gnu.property`` note
(``GNU_PROPERTY_X86_ISA_1_NEEDED``, 0xc0008002), written by the toolchain when
code is compiled with ``-march=x86-64-vN``. glibc's loader enforces it, which
is why reading it predicts the refusal rather than describing it.

It NEVER guesses. If not one ELF64/x86-64 object could be read out of the
image, the answer is ``unknown`` and the exit status is 2 — "I could not
measure" must not be spendable as "baseline, safe to ship".

USAGE
    python3 scripts/internal/image_cpu_baseline.py <image-ref> [<image-ref> …]

Prints one ``<level>\\t<image>`` line per image; exit 0 when every image was
measured, 2 when any was not, 1 on a usage or docker error.

Levels, low to high: ``baseline`` < ``x86-64-v2`` < ``x86-64-v3`` < ``x86-64-v4``.
"""
from __future__ import annotations

import io
import json
import struct
import subprocess
import sys
import tarfile

#: Low to high. Index is the rank, so comparison is a list lookup.
LEVELS: tuple[str, ...] = ("baseline", "x86-64-v2", "x86-64-v3", "x86-64-v4")
UNKNOWN = "unknown"

#: ELF objects worth reading, in the order they are tried. Every one of them is
#: loaded by essentially every process in the image, so any of them carrying the
#: mark means the image cannot start on a lesser CPU.
_CANDIDATE_PATHS: tuple[str, ...] = (
    "/lib64/ld-linux-x86-64.so.2",
    "/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2",
    "/lib/ld-musl-x86_64.so.1",
    "/lib64/libc.so.6",
    "/lib/x86_64-linux-gnu/libc.so.6",
    "/usr/lib/libc.musl-x86_64.so.1",
    "/bin/sh",
    "/bin/busybox",
)

_NT_GNU_PROPERTY_TYPE_0 = 5
_GNU_PROPERTY_X86_ISA_1_NEEDED = 0xC0008002
_EM_X86_64 = 62
_PT_NOTE = 4


class DockerError(RuntimeError):
    """A docker invocation this tool cannot work without failed."""


def _docker(*args: str, check: bool = True) -> subprocess.CompletedProcess[bytes]:
    proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
        ("docker", *args), capture_output=True, check=False,
    )
    if check and proc.returncode != 0:
        raise DockerError(
            f"docker {' '.join(args)} failed ({proc.returncode}): "
            f"{proc.stderr.decode('utf-8', 'replace').strip()}"
        )
    return proc


def isa_level_of_elf(blob: bytes) -> str | None:
    """The highest x86-64 level this ELF object declares it NEEDS.

    Returns ``"baseline"`` for a valid ELF64/x86-64 object that declares
    nothing, and ``None`` when the bytes are not one — so a caller can tell
    "this file says baseline" from "this file did not answer".
    """
    if len(blob) < 64 or blob[:4] != b"\x7fELF" or blob[4] != 2:  # ELFCLASS64
        return None
    little = blob[5] == 1
    endian = "<" if little else ">"
    (e_machine,) = struct.unpack_from(f"{endian}H", blob, 18)
    if e_machine != _EM_X86_64:
        return None

    e_phoff, = struct.unpack_from(f"{endian}Q", blob, 32)
    e_phentsize, e_phnum = struct.unpack_from(f"{endian}HH", blob, 54)

    rank = 0
    for i in range(e_phnum):
        off = e_phoff + i * e_phentsize
        if off + 56 > len(blob):
            break
        p_type, = struct.unpack_from(f"{endian}I", blob, off)
        if p_type != _PT_NOTE:
            continue
        p_offset, = struct.unpack_from(f"{endian}Q", blob, off + 8)
        p_filesz, = struct.unpack_from(f"{endian}Q", blob, off + 32)
        rank = max(rank, _scan_notes(blob[p_offset : p_offset + p_filesz], endian))
    return LEVELS[rank]


def _scan_notes(segment: bytes, endian: str) -> int:
    """Highest ISA rank declared by the GNU property notes in one PT_NOTE."""
    rank = 0
    pos = 0
    while pos + 12 <= len(segment):
        n_namesz, n_descsz, n_type = struct.unpack_from(f"{endian}III", segment, pos)
        name_start = pos + 12
        desc_start = name_start + ((n_namesz + 3) // 4) * 4
        desc_end = desc_start + n_descsz
        if desc_end > len(segment):
            break
        name = segment[name_start : name_start + n_namesz].rstrip(b"\x00")
        if n_type == _NT_GNU_PROPERTY_TYPE_0 and name == b"GNU":
            rank = max(rank, _scan_properties(segment[desc_start:desc_end], endian))
        # ELF64 notes pad the descriptor to 8, not 4 — getting this wrong walks
        # off into the next note's middle and reads nothing for the rest of the
        # segment, silently.
        pos = desc_start + ((n_descsz + 7) // 8) * 8
    return rank


def _scan_properties(desc: bytes, endian: str) -> int:
    rank = 0
    pos = 0
    while pos + 8 <= len(desc):
        pr_type, pr_datasz = struct.unpack_from(f"{endian}II", desc, pos)
        data_start = pos + 8
        data_end = data_start + pr_datasz
        if data_end > len(desc):
            break
        if pr_type == _GNU_PROPERTY_X86_ISA_1_NEEDED and pr_datasz >= 4:
            bits, = struct.unpack_from(f"{endian}I", desc, data_start)
            for bit in range(len(LEVELS)):
                if bits & (1 << bit):
                    rank = max(rank, bit)
        pos = data_start + ((pr_datasz + 7) // 8) * 8
    return rank


def _entrypoint_paths(image: str) -> list[str]:
    """Absolute argv[0] of the image's own Entrypoint and Cmd, if any.

    A scratch/distroless image carries no shell and no libc, and its single
    static binary is then the only thing there is to read.
    """
    fmt = "{{json .Config.Entrypoint}}\n{{json .Config.Cmd}}"
    proc = _docker("inspect", "--format", fmt, image)
    paths: list[str] = []
    for line in proc.stdout.decode("utf-8", "replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            argv = json.loads(line)
        except json.JSONDecodeError:
            continue
        # A null Entrypoint/Cmd decodes to None; only argv[0] is a program.
        if isinstance(argv, list) and argv and isinstance(argv[0], str) and argv[0].startswith("/"):
            paths.append(argv[0])
    return paths


def _read_from_image(container: str, path: str) -> bytes | None:
    """One file out of a created (never started) container, or None."""
    proc = _docker("cp", f"{container}:{path}", "-", check=False)
    if proc.returncode != 0:
        return None
    try:
        with tarfile.open(fileobj=io.BytesIO(proc.stdout), mode="r|") as tar:
            for member in tar:
                if not member.isfile():
                    continue
                handle = tar.extractfile(member)
                if handle is None:
                    continue
                # The notes live in the first pages; a 512 KiB prefix covers
                # every loader and libc without streaming a 100 MB binary.
                return handle.read(512 * 1024)
    except tarfile.TarError:
        return None
    return None


def measure_image(image: str) -> tuple[str, list[str]]:
    """(level, paths that answered). ``UNKNOWN`` when nothing answered."""
    created = _docker("create", "--entrypoint", "/nonexistent-entrypoint", image, check=False)
    if created.returncode != 0:
        # Older daemons refuse an entrypoint override on some images; fall back
        # to a plain create with an explicit command.
        created = _docker("create", image, "/bin/true")
    container = created.stdout.decode().strip()
    if not container:
        raise DockerError(f"docker create produced no container id for {image}")

    try:
        candidates = list(_CANDIDATE_PATHS) + _entrypoint_paths(image)
        seen: list[str] = []
        rank = -1
        for path in dict.fromkeys(candidates):
            blob = _read_from_image(container, path)
            if blob is None:
                continue
            level = isa_level_of_elf(blob)
            if level is None:
                continue
            seen.append(path)
            rank = max(rank, LEVELS.index(level))
    finally:
        _docker("rm", "-f", container, check=False)

    if rank < 0:
        return UNKNOWN, []
    return LEVELS[rank], seen


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__, file=sys.stderr)
        return 1
    status = 0
    for image in argv[1:]:
        try:
            level, seen = measure_image(image)
        except DockerError as exc:
            print(f"{image}: {exc}", file=sys.stderr)
            return 1
        if level == UNKNOWN:
            print(
                f"{image}: no ELF64/x86-64 object could be read out of this image "
                f"(tried {len(_CANDIDATE_PATHS)} well-known paths and its entrypoint) — "
                "the required CPU level is UNKNOWN, not baseline",
                file=sys.stderr,
            )
            status = 2
        else:
            print(f"{level}\t{image}\t{','.join(seen)}")
    return status


if __name__ == "__main__":  # pragma: no cover - exercised through subprocess
    sys.exit(main(sys.argv))
