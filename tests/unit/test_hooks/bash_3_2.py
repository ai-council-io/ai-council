"""bash 3.2.57 — the shell macOS runs every hook under — on this host, beside the host's own tools.

Every hook is registered by its path, so on macOS its `#!/bin/bash` line runs it, and that is the
bash 3.2.57 Apple ships. The interpreter is taken out of the official `bash:3.2` image and started
through that image's own musl loader: only the bash version differs from a normal run, while
`date`, `stat`, `python3`, `curl` and git stay the host's. Running the hooks INSIDE the image would
change the userland too (BusyBox) and has no python3 for the gate's classifier.

What it is not: Apple's build. Apple patches 3.2.57, and a difference between the two cannot be
seen here — a real Mac is HK-5.1. Nor does it see a hook started through its shebang rather than
through `bash` on PATH: those still run under the host's `/bin/bash`.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

#: Pinned by digest: the tag `3.2` names whichever build was pushed last.
IMAGE = "bash:3.2@sha256:2556c2da19c32c1614d318645c73a7bf64d38be21cf69e98e3ca51f053983719"

_DOCKER_TIMEOUT_S = 300


def _docker(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        ["docker", *args],  # noqa: S607
        capture_output=True, text=True, check=False, timeout=_DOCKER_TIMEOUT_S,
    )


def _image_present() -> str:
    """Empty when the image is here (pulled now if it was not), otherwise why it is not."""
    if _docker("image", "inspect", IMAGE).returncode == 0:
        return ""
    pulled = _docker("pull", IMAGE)
    return "" if pulled.returncode == 0 else f"could not pull {IMAGE}: {pulled.stderr.strip()[:300]}"


def _libraries() -> list[str]:
    """Absolute paths, inside the image, of the loader and every library bash links."""
    listed = _docker("run", "--rm", "--entrypoint", "/bin/sh", IMAGE, "-c", "ldd /usr/local/bin/bash")
    paths = []
    for line in listed.stdout.splitlines():
        words = line.split()
        named = words[words.index("=>") + 1] if "=>" in words else (words[0] if words else "")
        if named.startswith("/") and named not in paths:
            paths.append(named)
    return paths


def _copy_out(lib: Path, libraries: list[str]) -> str:
    """Copy bash and its libraries out of a stopped container; empty on success."""
    created = _docker("create", IMAGE)
    if created.returncode != 0:
        return f"docker create failed: {created.stderr.strip()[:300]}"
    container = created.stdout.strip()
    try:
        for source, target in [("/usr/local/bin/bash", "bash"), *((p, Path(p).name) for p in libraries)]:
            copied = _docker("cp", "-L", f"{container}:{source}", str(lib / target))
            if copied.returncode != 0:
                return f"docker cp {source} failed: {copied.stderr.strip()[:300]}"
    finally:
        _docker("rm", "-f", container)
    return ""


def install_bash_3_2(where: Path) -> Path | str:
    """Put a `bash` that IS 3.2 into `where/bin` and return that directory — or say why not.

    The answer is checked rather than assumed: the wrapper must report `3.2.` as its version, so a
    pull that brought something else cannot pass for the instrument.
    """
    if shutil.which("docker") is None:
        return "docker is not on PATH, so bash 3.2 cannot be taken out of its image"
    missing = _image_present()
    if missing:
        return missing
    libraries = _libraries()
    loader = next((p for p in libraries if Path(p).name.startswith("ld-musl-")), "")
    if not loader:
        return f"no musl loader among the libraries {IMAGE} names for bash: {libraries}"
    lib, bin_dir = where / "lib", where / "bin"
    lib.mkdir(parents=True, exist_ok=True)
    bin_dir.mkdir(parents=True, exist_ok=True)
    failed = _copy_out(lib, libraries)
    if failed:
        return failed
    wrapper = bin_dir / "bash"
    wrapper.write_text(
        f'#!/bin/sh\nexec "{lib / Path(loader).name}" --library-path "{lib}" "{lib / "bash"}" "$@"\n',
    )
    wrapper.chmod(0o755)
    version = subprocess.run(  # noqa: S603
        [str(wrapper), "-c", 'printf %s "$BASH_VERSION"'],
        capture_output=True, text=True, check=False, timeout=30,
    ).stdout
    if not version.startswith("3.2."):
        return f"the bash taken out of {IMAGE} reports {version!r}, not 3.2"
    return bin_dir


def main(argv: list[str]) -> int:
    """`python -m tests.unit.test_hooks.bash_3_2 DIR`: print the bin directory, or why there is none.

    The release gate's run of the hook tests under bash 3.2 (`run-tests.sh hooks-bash32`) takes the
    instrument from here, so the gate and the tests use one implementation of it.
    """
    if len(argv) != 1:
        print("usage: python -m tests.unit.test_hooks.bash_3_2 DIR", file=sys.stderr)
        return 2
    found = install_bash_3_2(Path(argv[0]))
    if isinstance(found, str):
        print(found, file=sys.stderr)
        return 1
    print(found)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
