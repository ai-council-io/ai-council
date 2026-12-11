"""run_builds.py ARCHIVE — does every Linux build of the hook program in a hooks archive START on its
own platform? (HK-D9.) `verify-builds.sh` says the builds are there; this runs each of them.

Each Linux line of the table the archive carries (ai-council-builds/platforms.txt) runs in a
container of its platform, the image taken by digest — gnu on Ubuntu 22.04 and 26.04, musl on
Alpine 3.20 — under qemu where the architecture is not this machine's. In each: `version` names the
line's own target, `describe` names `update-notice`, the real hook `update-notice` prints a
planted notice once, and the real hook `knowledge-tree` hands its reading to a detached copy of
itself, whose line (`recorded …: http=000`, no Council is there) reaches the side log. In Alpine
the glibc build of the same architecture must NOT start: that control
is what makes the musl build passing there mean "it runs where glibc is missing". Afterwards the
local `ubuntu` and `alpine` tags must still be this machine's architecture: a pull for another
platform moves a shared tag, and everything started from it later runs emulated without a word.

Prints one line per run, `ok <platform> <image>` or `fail <platform> <image>: <why>`, and per tag
problem `fail tags: …`. Exit 0 when nothing failed, 1 when something did, 2 when the archive
cannot be read or its table names no Linux build.

What it does not do: run the macOS and Windows builds (the owner's Mac and `win2022-scan` run them
live); see a real arm64 kernel — qemu translates instructions and this machine's kernel answers the
system calls, so a missing loader is exit 255 here and 127 on a real kernel; see whether the detached
copy outlives its hook being taken down — the container keeps the hook alive to its exit, and the
survival is held by `council-hooks/tests/detach.rs` and the measurement HK-0.3.
"""
from __future__ import annotations

import platform
import subprocess
import sys
import tarfile
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

Runner = Callable[[list[str]], "subprocess.CompletedProcess[str]"]

#: (libc, docker architecture) -> the images a build of it runs on, by digest, per architecture.
IMAGES: dict[tuple[str, str], list[tuple[str, str]]] = {
    ("gnu", "amd64"): [
        ("ubuntu 22.04", "ubuntu@sha256:b682e31336cc8e0a73ed91ab32b7a95e32591c5ff09994490a20accf9b3600f9"),
        ("ubuntu 26.04", "ubuntu@sha256:0d5255be560e2d2ddcfbfda88549e9e815ef29e7cd7fc62183d5709e6e2963c6"),
    ],
    ("gnu", "arm64"): [
        ("ubuntu 22.04", "ubuntu@sha256:2926e8e6ef0b816e19849e33ccc728c72b921a428286e6595d52fa92c5716626"),
        ("ubuntu 26.04", "ubuntu@sha256:7e7957462d7b6db141de67623f46135d82a6bc131bc2ff369aedfccfa91c0a1b"),
    ],
    ("musl", "amd64"): [
        ("alpine 3.20", "alpine@sha256:c64c687cbea9300178b30c95835354e34c4e4febc4badfe27102879de0483b5e"),
    ],
    ("musl", "arm64"): [
        ("alpine 3.20", "alpine@sha256:45e09956dc667c5eff3583c9d94830261fb1ca0be10a0a7db36266edf5de9e1d"),
    ],
}
#: The tags whose architecture must not move: the repositories the images above come from.
SHARED_REPOSITORIES = ("ubuntu", "alpine")
_DOCKER_ARCH = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}
_QEMU = {"amd64": "qemu-x86_64", "arm64": "qemu-aarch64"}
NOTICE = "run-builds-notice"
#: The entry the probe write names; the detached copy writes it into its side log line.
DETACH_PROBE_FQN = "p::knowledge/note/run-builds"

#: What a container runs; one `key=value` a line for `_facts`. NAME is the build, CONTROL a build
#: that must not start there.
_IN_CONTAINER = """
b="/b/$NAME/council-hooks"
v=$("$b" version 2>&1); echo "version_rc=$?"; echo "version=$v" | head -1
echo "describe=$("$b" describe 2>&1 | head -1)"
export HOME=/tmp/run-builds-home; mkdir -p "$HOME/.claude/hooks"
printf '%s\\n' "$NOTICE" > "$HOME/.claude/hooks/.ai-council-update-notice"
p='{"session_id":"run-builds","hook_event_name":"UserPromptSubmit","prompt":"hi","cwd":"/tmp"}'
echo "notice1=$(printf %s "$p" | "$b" --agent claude-code update-notice 2>/dev/null | head -1)"
echo "notice2=$(printf %s "$p" | "$b" --agent claude-code update-notice 2>/dev/null | head -1)"
export AI_COUNCIL_STATE_ROOT=/tmp/run-builds-state AI_COUNCIL_HOOK_LOG_FILE=/tmp/run-builds-log/hooks.log
export AI_COUNCIL_API_TOKEN=run-builds AI_COUNCIL_URL=http://127.0.0.1:9 CLAUDE_PROJECT_DIR=/tmp/run-builds-work
mkdir -p "$CLAUDE_PROJECT_DIR" "$AI_COUNCIL_STATE_ROOT/_projects"
printf p-run-builds > "$AI_COUNCIL_STATE_ROOT/_projects/resolved-run-builds-work@%tmp%run-builds-work"
side=/tmp/run-builds-log/ai-council-knowledge-tree-hook.log
k='{"session_id":"run-builds","hook_event_name":"PostToolUse","tool_name":"mcp__ai-council__store_knowledge",\
"cwd":"/tmp/run-builds-work","tool_response":"<knowledge_stored fqn=\\"{fqn}\\">"}'
printf %s "$k" | "$b" --agent claude-code knowledge-tree >/dev/null 2>&1; echo "tree_rc=$?"
i=0; while [ $i -lt 100 ] && ! grep -q recorded "$side" 2>/dev/null; do sleep 0.1; i=$((i+1)); done
echo "detached=$(grep -o 'recorded .*' "$side" 2>/dev/null | head -1)"
if [ -n "${CONTROL:-}" ]; then "$CONTROL" version >/dev/null 2>&1; echo "control_rc=$?"; fi
""".replace("{fqn}", DETACH_PROBE_FQN)


@dataclass(frozen=True)
class Line:
    """One line of platforms.txt: the platform's name and its cargo-zigbuild target."""

    name: str
    target: str


def table_lines(table: str) -> list[Line]:
    rows = [row.split() for row in table.splitlines() if row.strip() and not row.lstrip().startswith("#")]
    return [Line(row[0], row[1]) for row in rows if len(row) >= 2]  # noqa: PLR2004 — name and target


def is_linux(line: Line) -> bool:
    return "-linux-" in line.target


def triple_of(target: str) -> str:
    """The target the build names in `version`: the table's target without zigbuild's glibc floor."""
    return target.split(".", 1)[0]


def arch_of(line: Line) -> str:
    return _DOCKER_ARCH.get(line.target.split("-", 1)[0], line.target.split("-", 1)[0])


def libc_of(line: Line) -> str:
    return "musl" if triple_of(line.target).endswith("-musl") else "gnu"


def images_for(line: Line) -> list[tuple[str, str]]:
    return IMAGES.get((libc_of(line), arch_of(line)), [])


def emulation_problem(arch: str, host_arch: str, binfmt: Path) -> str:
    """Why this machine cannot run `arch` in a container, "" when it can (or needs no emulation)."""
    if arch == host_arch:
        return ""
    handler = binfmt / _QEMU.get(arch, f"qemu-{arch}")
    try:
        text = handler.read_text(encoding="utf-8")
    except OSError:
        return (f"this machine has no emulation for {arch} ({handler} is missing): "
                "sudo apt-get install -y qemu-user-static")
    flags = next((row.split(":", 1)[1].strip() for row in text.splitlines() if row.startswith("flags:")), "")
    if not text.startswith("enabled") or "F" not in flags:
        return (f"the emulation for {arch} is not usable in containers ({handler}: needs 'enabled' and flag F, "
                f"has flags '{flags}'): sudo apt-get install -y qemu-user-static")
    return ""


def _facts(output: str) -> dict[str, str]:
    return dict(row.split("=", 1) for row in output.splitlines() if "=" in row)


def _run_problems(facts: dict[str, str], line: Line, controlled: bool) -> list[str]:
    """What the container's answers say is wrong with the build of `line`."""
    problems = []
    words = facts.get("version", "").split()
    if facts.get("version_rc") != "0" or words[:1] != ["council-hooks"] or words[-1:] != [triple_of(line.target)]:
        problems.append(f"answered 'version' with exit {facts.get('version_rc', '?')}: {facts.get('version', '')!r}, "
                        f"not council-hooks … {triple_of(line.target)}")
    if "update-notice" not in facts.get("describe", ""):
        problems.append(f"'describe' names no update-notice: {facts.get('describe', '')!r}")
    if facts.get("notice1") != NOTICE:
        problems.append(f"update-notice did not print the planted notice: {facts.get('notice1', '')!r}")
    elif facts.get("notice2"):
        problems.append("update-notice printed the notice again on the next prompt")
    if facts.get("tree_rc") != "0":
        problems.append(f"knowledge-tree exited {facts.get('tree_rc', '?')}, not 0")
    if facts.get("detached") != f"recorded {DETACH_PROBE_FQN}: http=000":
        problems.append(f"knowledge-tree's detached copy wrote no line of its own: {facts.get('detached', '')!r}")
    if controlled and facts.get("control_rc") in ("0", None):
        problems.append(f"control: the glibc build started here (exit {facts.get('control_rc')}), "
                        "so this image is not a machine without glibc")
    return problems


def _control_for(line: Line, lines: list[Line]) -> str:
    """For a musl line, the gnu build of its architecture, which must not start beside it."""
    if libc_of(line) != "musl":
        return ""
    return next((other.name for other in lines if is_linux(other) and libc_of(other) == "gnu"
                 and arch_of(other) == arch_of(line)), "")


def _run_line(line: Line, image: str, control: str, builds: Path, run: Runner) -> list[str]:
    args = ["run", "--rm", "--platform", f"linux/{arch_of(line)}", "-v", f"{builds}:/b:ro",
            "-e", f"NAME={line.name}", "-e", f"NOTICE={NOTICE}"]
    if control:
        args += ["-e", f"CONTROL=/b/{control}/council-hooks"]
    done = run([*args, image, "/bin/sh", "-c", _IN_CONTAINER])
    if done.returncode != 0:
        return [f"the container did not run (exit {done.returncode}): {done.stderr.strip()[:300]}"]
    return _run_problems(_facts(done.stdout), line, bool(control))


def tag_problems(run: Runner, host_arch: str) -> list[str]:
    """The local tags of the shared repositories that no longer point at this machine's architecture."""
    listed = run(["image", "ls", "--format", "{{.Repository}}:{{.Tag}}", *SHARED_REPOSITORIES])
    problems = []
    for tag in sorted({row.strip() for row in listed.stdout.splitlines() if row.strip()}):
        if tag.endswith(":<none>"):
            continue
        arch = run(["image", "inspect", "--format", "{{.Architecture}}", tag]).stdout.strip()
        if arch != host_arch:
            problems.append(f"{tag} now points at {arch}, not this machine's {host_arch}")
    return problems


def judge(table: str, builds: Path, run: Runner, *, host_arch: str, binfmt: Path) -> list[str]:
    """The verdict lines for every Linux line of `table`, its builds under `builds`."""
    lines = table_lines(table)
    verdict = []
    for line in (line for line in lines if is_linux(line)):
        images = images_for(line) or [("no image", "")]
        blocked = emulation_problem(arch_of(line), host_arch, binfmt)
        for label, image in images:
            problems = ([blocked] if blocked else
                        [f"no image runs {libc_of(line)} {arch_of(line)}"] if not image else
                        _run_line(line, image, _control_for(line, lines), builds, run))
            verdict += ([f"ok {line.name} {label}"] if not problems else
                        [f"fail {line.name} {label}: {problem}" for problem in problems])
            if not problems and _control_for(line, lines):
                verdict.append(f"ok {line.name} {label}: the glibc build does not start there (control)")
    return verdict + [f"fail tags: {problem}" for problem in tag_problems(run, host_arch)]


def _docker(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["docker", *args], capture_output=True, text=True, check=False)  # noqa: S603, S607


def main(argv: list[str]) -> int:
    if len(argv) != 2:  # noqa: PLR2004 — the program and the archive
        print("usage: run_builds.py ARCHIVE", file=sys.stderr)
        return 2
    with tempfile.TemporaryDirectory() as scratch:
        try:
            with tarfile.open(argv[1]) as archive:
                members = [m for m in archive.getmembers()
                           if m.name.removeprefix("./").startswith("ai-council-builds/")]
                archive.extractall(scratch, members=members, filter="data")
        except (OSError, tarfile.TarError) as exc:
            print(f"the archive cannot be read: {exc}", file=sys.stderr)
            return 2
        builds = Path(scratch) / "ai-council-builds"
        table = (builds / "platforms.txt").read_text(encoding="utf-8") if (builds / "platforms.txt").is_file() else ""
        if not any(is_linux(line) for line in table_lines(table)):
            print("the archive's table names no Linux build", file=sys.stderr)
            return 2
        host = _DOCKER_ARCH.get(platform.machine(), platform.machine())
        verdict = judge(table, builds, _docker, host_arch=host, binfmt=Path("/proc/sys/fs/binfmt_misc"))
    print("\n".join(verdict))
    return 1 if any(line.startswith("fail") for line in verdict) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
